"""模型封装层。

把实测踩到的 5 个坑封死，上层不用关心：
  1. 模型名必须小写
  2. max_tokens 必须给「思考」留预算（思考可能占 99% 的输出 token）
  3. finish_reason == length 视为可重试错误，绝不返回半截内容
  4. 只读 content，忽略 reasoning_content
  5. json_schema 不生效，只能 json_object + 客户端校验 + 重试
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

from .config import CFG

MIN_MAX_TOKENS = 600          # 低于这个数一定被思考吃掉
DEFAULT_MAX_TOKENS = 1500


class LLMError(RuntimeError):
    """不可重试。"""


class LLMTruncated(LLMError):
    """输出被截断，可换更大的 max_tokens 重试。"""


class LLMBadJSON(LLMError):
    """模型没吐出合法 JSON。"""


def _post(payload: dict, timeout: int) -> dict:
    if not CFG.llm_key:
        raise LLMError("LLM_KEY 未设置")
    req = urllib.request.Request(
        CFG.llm_base.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": "Bearer " + CFG.llm_key,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        raise LLMError(f"HTTP {e.code}: {body}") from e
    except Exception as e:  # noqa: BLE001
        raise LLMError(f"请求失败: {e!r}") from e


def _call(
    messages: list[dict],
    *,
    tools: list[dict] | None = None,
    json_mode: bool = False,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    temperature: float = 0.1,
    timeout: int = 180,
) -> tuple[dict, float]:
    # 坑 1：模型名大小写敏感，服务端只认小写
    payload: dict[str, Any] = {
        "model": CFG.llm_model.lower(),
        "messages": messages,
        "max_tokens": max(MIN_MAX_TOKENS, max_tokens),
        "temperature": temperature,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if json_mode:
        # 坑 5：json_schema 在这个网关上被静默忽略，只用 json_object
        payload["response_format"] = {"type": "json_object"}

    t0 = time.time()
    js = _post(payload, timeout)
    cost = time.time() - t0

    choice = (js.get("choices") or [{}])[0]
    finish = choice.get("finish_reason")
    usage = js.get("usage") or {}

    # 坑 3：被截断时 content 里只会剩思考碎片，必须当错误抛
    if finish == "length":
        raise LLMTruncated(
            f"输出被截断 max_tokens={payload['max_tokens']} "
            f"reasoning={usage.get('completion_tokens_details', {}).get('reasoning_tokens')}"
        )
    return js, cost


def _call_growing(messages: list[dict], *, max_tokens: int, cap: int = 16000, **kw):
    """输出被思考链吃掉时，自动加倍预算重试。

    实测：一条真实短视频的框架，仅 reasoning 就能吃掉 3000 token，
    给固定的 max_tokens 会在内容复杂的视频上稳定失败。
    """
    budget = max(MIN_MAX_TOKENS, max_tokens)
    last: Exception | None = None
    for _ in range(4):
        try:
            return _call(messages, max_tokens=budget, **kw)
        except LLMTruncated as e:
            last = e
            if budget >= cap:
                raise
            budget = min(cap, budget * 2)
    raise last or LLMError("重试耗尽")


def _message(js: dict) -> dict:
    return (js.get("choices") or [{}])[0].get("message") or {}


def chat(messages: list[dict], *, max_tokens: int = DEFAULT_MAX_TOKENS, **kw) -> str:
    """纯文本对话。只取 content，reasoning_content 一律丢弃（坑 4）。"""
    js, cost = _call(messages, max_tokens=max_tokens, **kw)
    content = (_message(js).get("content") or "").strip()
    if not content:
        raise LLMError("模型返回空内容")
    return content


def chat_json(
    messages: list[dict],
    *,
    validator=None,
    retries: int = 2,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    **kw,
) -> dict:
    """结构化输出。json_object + 客户端校验，失败带错误回喂重试。"""
    msgs = list(messages)
    last = ""
    for attempt in range(retries + 1):
        js, _ = _call_growing(msgs, json_mode=True, max_tokens=max_tokens, **kw)
        raw = (_message(js).get("content") or "").strip()
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as e:
            last = f"JSON 解析失败: {e}; 原始输出前 200 字: {raw[:200]}"
            msgs = msgs + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": f"上一条不是合法 JSON（{e}）。只输出 JSON，不要任何解释。"},
            ]
            continue
        if validator is not None:
            problem = validator(obj)
            if problem:
                last = problem
                msgs = msgs + [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": f"上次输出有问题：{problem}。修正后只输出 JSON。"},
                ]
                continue
        return obj
    raise LLMBadJSON(last or "未知原因")


def tool_call(
    messages: list[dict],
    tools: list[dict],
    *,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    **kw,
) -> list[dict]:
    """返回 [{'name': ..., 'arguments': {...}}, ...]，没有工具调用则返回空列表。"""
    js, _ = _call(messages, tools=tools, max_tokens=max_tokens, **kw)
    msg = _message(js)
    out = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
        out.append({"name": fn.get("name"), "arguments": args or {}})
    return out
