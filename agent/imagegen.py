"""阿里百炼出图。

接口来源：D:\\Miqianshou-Demo\\docs\\百炼API接口清单.md
  有底图 → 图生图（同步）
  没底图 → 文生图（异步 + 轮询）

出参两处都要兜：output.choices[0].message.content[].image / output.results[].url
返回的是临时 URL，必须当次下载落盘。
"""
from __future__ import annotations

import base64
import io
import json
import time
import urllib.error
import urllib.request

from PIL import Image

from .config import CFG

BASE = CFG.dashscope_base
KEY = CFG.dashscope_key

MAX_B64_BYTES = 10 * 1024 * 1024      # 接口硬限制
TARGET_BYTES = 6 * 1024 * 1024        # 自己的安全线
MAX_SIDE = 1600


class ImageGenError(RuntimeError):
    pass


def _post(path: str, payload: dict, extra: dict | None = None, timeout: int = 240):
    if not KEY:
        raise ImageGenError("DASHSCOPE_API_KEY 未配置")
    req = urllib.request.Request(BASE.rstrip("/") + path,
                                 data=json.dumps(payload).encode(), method="POST")
    req.add_header("Authorization", "Bearer " + KEY)
    req.add_header("Content-Type", "application/json")
    for k, v in (extra or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:400]
        raise ImageGenError(f"HTTP {e.code}: {body}") from e
    except Exception as e:  # noqa: BLE001
        raise ImageGenError(f"请求失败：{e!r}") from e


def _get(path: str, timeout: int = 60):
    req = urllib.request.Request(BASE.rstrip("/") + path)
    req.add_header("Authorization", "Bearer " + KEY)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise ImageGenError(f"HTTP {e.code}: {e.read().decode()[:300]}") from e


def _check(json_obj: dict) -> None:
    code = json_obj.get("code")
    if code and str(code) not in ("Success", "200"):
        msg = json_obj.get("message") or json_obj.get("error", {}).get("message") or str(code)
        raise ImageGenError(msg)


def shrink(raw: bytes) -> tuple[bytes, int, int]:
    """压到能过接口限制：最长边 ≤1600，JPEG，≤6MB。返回 (bytes, w, h)。"""
    im = Image.open(io.BytesIO(raw))
    im = im.convert("RGB")
    if max(im.size) > MAX_SIDE:
        im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    for q in (88, 80, 72, 64):
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=q, optimize=True)
        data = buf.getvalue()
        if len(data) <= TARGET_BYTES:
            return data, im.size[0], im.size[1]
        if len(data) <= MAX_B64_BYTES:
            last = data
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=55, optimize=True)
    return buf.getvalue(), im.size[0], im.size[1]


def _extract_url(js: dict) -> str | None:
    out = js.get("output") or {}
    try:
        for item in out["choices"][0]["message"]["content"]:
            if isinstance(item, dict) and item.get("image"):
                return item["image"]
    except Exception:  # noqa: BLE001
        pass
    try:
        return out["results"][0]["url"]
    except Exception:  # noqa: BLE001
        return None


def _download(url: str) -> tuple[bytes, str]:
    with urllib.request.urlopen(url, timeout=90) as r:
        data = r.read()
        ctype = r.headers.get("Content-Type", "image/png")
    return data, ctype


def generate(prompt: str, *, ref_images: list[bytes] | None = None,
             negative: str = "文字, 水印, 变形",
             size: str = "1024*1024",
             model: str | None = None) -> dict:
    """返回 {"image": bytes, "content_type": str, "model": str, "seconds": float}。"""
    refs = ref_images or []
    t0 = time.time()

    if refs:
        model = model or CFG.model_img2img
        content = []
        for raw in refs[:6]:
            small, _w, _h = shrink(raw)
            content.append({"image": "data:image/jpeg;base64," + base64.b64encode(small).decode()})
        content.append({"text": prompt})
        js = _post("/api/v1/services/aigc/multimodal-generation/generation", {
            "model": model,
            "input": {"messages": [{"role": "user", "content": content}]},
            "parameters": {"negative_prompt": negative, "watermark": False,
                           "n": 1, "size": size},
        })
        _check(js)
        url = _extract_url(js)
        if not url:
            raise ImageGenError(f"没拿到图片地址：{json.dumps(js, ensure_ascii=False)[:300]}")
        data, ctype = _download(url)
        return {"image": data, "content_type": ctype, "model": model,
                "seconds": round(time.time() - t0, 1), "mode": "img2img"}

    # 文生图：异步
    model = model or CFG.model_txt2img
    js = _post("/api/v1/services/aigc/text2image/image-synthesis", {
        "model": model,
        "input": {"prompt": prompt, "negative_prompt": negative},
        "parameters": {"size": size, "n": 1, "prompt_extend": True, "watermark": False},
    }, extra={"X-DashScope-Async": "enable"})
    _check(js)
    task_id = (js.get("output") or {}).get("task_id")
    if not task_id:
        raise ImageGenError(f"没拿到 task_id：{json.dumps(js, ensure_ascii=False)[:300]}")

    wait, deadline = 2.5, time.time() + 180
    while True:
        if time.time() > deadline:
            raise ImageGenError(f"轮询超时，task_id={task_id}，稍后到控制台查")
        time.sleep(wait)
        wait = min(8.0, wait + 1.5)
        st = _get(f"/api/v1/tasks/{task_id}")
        out = st.get("output") or {}
        status = out.get("task_status")
        if status == "SUCCEEDED":
            url = _extract_url(st)
            if not url:
                raise ImageGenError("任务成功但没拿到图片地址")
            data, ctype = _download(url)
            return {"image": data, "content_type": ctype, "model": model,
                    "seconds": round(time.time() - t0, 1), "mode": "txt2img"}
        if status in ("FAILED", "CANCELED", "UNKNOWN"):
            raise ImageGenError(f"任务失败 {status}: {out.get('message', '')}")


def probe() -> dict:
    """便宜的连通性自检，用对话接口而不是出图。"""
    if not KEY:
        return {"ok": False, "reason": "DASHSCOPE_API_KEY 未配置"}
    try:
        js = _post("/compatible-mode/v1/chat/completions", {
            "model": CFG.dashscope_llm,
            "messages": [{"role": "user", "content": "回复 ok"}],
            "temperature": 0, "max_tokens": 8,
        }, timeout=20)
        return {"ok": True, "model": (js.get("choices") or [{}])[0].get("message", {}).get("content")}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": str(e)[:200]}
