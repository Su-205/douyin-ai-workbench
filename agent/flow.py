"""业务流程编排。

选品链路用 LangGraph 的 StateGraph（节点边界已经很清楚，后面加节点是加法）。
视频拆解暂时是顺序函数——它还没分支，等接上 Seedance 再改成图。
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from .llm import LLMError, chat, chat_json
from .providers import ShotRequest, get_douyin, get_video_generator

# =====================================================================
# 选品链路
# =====================================================================


class SelectState(TypedDict, total=False):
    slots: dict[str, Any]
    products: list[dict]
    details: list[dict]
    ranked: list[dict]
    steps: list[dict]
    log: list[str]


def _tick(steps: list[dict], title: str, detail: str, ms: float, status: str = "ok") -> None:
    steps.append({"title": title, "detail": detail, "ms": round(ms, 1), "status": status})


def node_search(state: SelectState) -> dict:
    t0 = time.perf_counter()
    s = state["slots"]
    src = get_douyin()
    items = src.search_products(
        keyword=s.get("keyword") or "",
        sort_by=s.get("sort_by") or "sales",
        limit=max(int(s.get("top_n") or 10) * 2, 20),
    )
    ms = (time.perf_counter() - t0) * 1000
    steps = list(state.get("steps") or [])
    _tick(steps, "搜索商品列表", f"{src.name} · 拿到 {len(items)} 条", ms)
    return {"products": items, "steps": steps}


def node_detail(state: SelectState) -> dict:
    t0 = time.perf_counter()
    src = get_douyin()
    n = max(int((state["slots"].get("top_n") or 10) * 2), 20)
    out = [src.get_product_detail(p["product_id"]) for p in state["products"][:n]]
    ms = (time.perf_counter() - t0) * 1000
    steps = list(state.get("steps") or [])
    _tick(steps, "补全商品详情", f"{len(out)} 条 · 字段缺失标 null", ms)
    return {"details": out, "steps": steps}


def node_rank(state: SelectState) -> dict:
    t0 = time.perf_counter()
    s = state["slots"]
    key = {"sales": "sales_30d", "commission": "commission_rate", "price": "price"}.get(
        s.get("sort_by") or "sales", "sales_30d")
    rows = sorted(state["products"], key=lambda x: x.get(key) or 0,
                  reverse=(key != "price"))
    top = int(s.get("top_n") or 10)
    ranked = rows[:top]
    ms = (time.perf_counter() - t0) * 1000
    steps = list(state.get("steps") or [])
    _tick(steps, f"按 {key} 排序取前 {top}", f"从 {len(rows)} 条中取 {len(ranked)} 条", ms)
    return {"ranked": ranked, "steps": steps}


def build_select_graph():
    g = StateGraph(SelectState)
    g.add_node("search", node_search)
    g.add_node("detail", node_detail)
    g.add_node("rank", node_rank)
    g.set_entry_point("search")
    g.add_edge("search", "detail")
    g.add_edge("detail", "rank")
    g.add_edge("rank", END)
    return g.compile()


SELECT_APP = build_select_graph()


def run_select(slots: dict) -> dict:
    t0 = time.perf_counter()
    out = SELECT_APP.invoke({"slots": slots, "steps": []})
    src = get_douyin().name
    return {
        "steps": out.get("steps", []),
        "rows": out.get("ranked", []),
        "source": src,
        "total_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


# =====================================================================
# 意图解析
# =====================================================================

SLOT_SYSTEM = """你是电商选品助手的参数抽取器。
把用户的一句话转成 JSON，字段固定如下，不确定的填 null：
  keyword         string   搜索关键词，必填
  category        string   类目，没有就 null（不要和 keyword 重复）
  price_min       number   最低价
  price_max       number   最高价
  commission_min  number   佣金率下限，百分比数字
  sort_by         string   只能是 sales | commission | price | video_plays
  top_n           integer  取前几个，默认 10，范围 1-50
  need_video      boolean  是否要拆解爆款视频
  requirements    string   用户额外要求，原样归纳
只输出 JSON，不要解释。"""


def _validate_slots(obj: dict) -> str | None:
    kw = obj.get("keyword")
    if not isinstance(kw, str) or not kw.strip():
        return "keyword 必须是非空字符串"
    if obj.get("sort_by") not in ("sales", "commission", "price", "video_plays"):
        obj["sort_by"] = "sales"
    try:
        n = int(obj.get("top_n") or 10)
    except (TypeError, ValueError):
        return "top_n 必须是整数"
    obj["top_n"] = max(1, min(50, n))
    if obj.get("category") == obj.get("keyword"):
        obj["category"] = None
    return None


def extract_slots(text: str) -> dict:
    t0 = time.perf_counter()
    slots = chat_json(
        [
            {"role": "system", "content": SLOT_SYSTEM},
            {"role": "user", "content": text},
        ],
        validator=_validate_slots,
        max_tokens=1500,
    )
    return {
        "slots": slots,
        "ms": round((time.perf_counter() - t0) * 1000, 1),
    }


# =====================================================================
# 视频拆解（顺序执行，等接上 Seedance 再改成图）
# =====================================================================

_REFERENCE_FULL = (Path(__file__).resolve().parent / "prompt_examples" / "seedance_storyboard.txt").read_text(
    encoding="utf-8")
_cut = _REFERENCE_FULL.find("【镜头 3")
# 只带两个镜头的节选就够定字段和粒度；全篇会显著拖慢多模态长输出。
_REFERENCE_EXCERPT = (_REFERENCE_FULL[:_cut] if _cut > 0 else _REFERENCE_FULL).strip()

FW_SYSTEM = """你是电商短视频拆解与分镜师。根据本次视频的真实逐句转写和关键帧，既做结构分析，也直接产出一份可交给 Seedance 的完整成品提示词。

输出 JSON，字段固定如下（一个都不能少）：
{
  "hook":{"type":"痛点提问|反常识|价格锚点|视觉冲击|结果前置","transcript":"原文","visual":"画面","why_it_works":"为什么能留住人"},
  "structure":[{"segment":"分段名","start":秒,"end":秒,"purpose":"这段的目的"}],
  "rhythm":{"shot_count":整数,"avg_shot_seconds":数字,"transitions":["硬切"],"pace":"快|中|慢"},
  "copywriting":{"total_chars":整数,"chars_per_second":数字,"sentence_style":"句式描述"},
  "trust_building":["真人出镜"],
  "price_anchor":{"original":"原价","final":"到手价","technique":"锚定手法"},
  "cta":{"position":"位置","script":"话术"},
  "bgm":{"mood":"情绪","beat_sync":"卡点描述"},
  "seedance_prompt":"完整、可直接使用、没有占位符的成品提示词"
}

seedance_prompt 的硬性规则：
1. 必须严格按下方参考格式，开头固定是：
   【Seedance全局控制】纯净画面，无字幕、花字、水印、标识及任何可读文字；全部台词只生成声音。
2. 每个镜头标题固定为【镜头 N｜起-止秒】，N 从 1 连续递增；时间来自本次视频，必须首尾相接并覆盖整条视频。
   整条视频合并成 4–12 个镜头即可，优先按真实硬切和完整动作分段；不要为同一个小动作拆出十几镜，也不要为了凑数拆镜。
3. 每镜必须写全这些字段，顺序不变：
   场景、构图、主体、微表情、动作、道具、光线、背景动态、镜头、转场、声音、口播、字幕、剧情作用。
4. 全部字段默认都要有具体成品内容，绝对不能出现 {}、{产品}、{动作}、“待确认”、“待补充”、“可选”这类占位符或待办字样。
   看不到/没有的内容按约定写：面部不可见就写“面部不可见，无可见眉眼、嘴唇或头部表情变化”；没有口播就写“口播：无”；没有字幕就写“字幕：无”；没有道具就写“无”；没有转场就写“结束定格，无后续转场”。
   “口播”用本次 ASR 里的原话，不改写、不编造；若句子跨镜，放在实际说出的镜头里。
5. 内容必须来自本次视频的转写和画面。不得照搬参考示例中的“喜雅熊鞋垫”、镜头、动作、对白或任何商品细节；示例只用来学习格式、字段顺序与细化程度。
6. 动作要写成从起态到终态的连续“先…随后…接着…最后…”观察链，尽量具体；但只能写画面或口播能支持的细节，不能凭空编造看不到的动作。
7. 不得再返回可套用的带占位符模板，不要把 seedance_prompt 写成写作建议，直接写最终成品提示词。
8. 只输出 JSON，不输出解释、Markdown 代码围栏或额外文字。

参考格式节选（只学结构、字段和粒度，绝不照抄内容）：

""" + _REFERENCE_EXCERPT


_SHOT_FIELDS = ("场景：", "构图：", "主体：", "微表情：", "动作：", "道具：",
                "光线：", "背景动态：", "镜头：", "转场：", "声音：", "口播：",
                "字幕：", "剧情作用：")

_CHUNK_SYSTEM = """你是电商短视频分镜师。只写用户给出的一个时间窗口，窗口外内容不写。

输出 JSON：{"shots":[{"end":该镜的绝对结束秒,"text":"场景：...\\n构图：..."}]}。
硬性规则：
1. 本窗口拆 2–4 个镜头，合并同一场景的连续小动作；每镜的 end 必须递增、不能超过窗口结束秒。
   第一镜从窗口开始秒起，最后一镜的结束秒由程序补到窗口结束，不必自己硬凑。
2. 每镜 text 必须严格按顺序写全这 14 个字段，字段名不能改：
   场景、构图、主体、微表情、动作、道具、光线、背景动态、镜头、转场、声音、口播、字幕、剧情作用。
3. 全部字段都要写具体内容，绝对不能出现 {}、{产品}、“待确认”、“待补充”、“可选”。
   面部不可见写“面部不可见，无可见眉眼、嘴唇或头部表情变化”；没有口播/字幕/道具就写“无”。
4. 口播取本次转写原话。动作写“先…随后…接着…最后…”连续观察链，但只写画面和口播支持的内容。
5. text 不要写【镜头…】标题；标题和全局控制由程序加。不要返回模板、占位符或解释。
6. 按这个格式节选学字段和粒度，绝对不要照抄其中的商品、镜头、动作、对白：

""" + _REFERENCE_EXCERPT


def _fmt_sec(v) -> str:
    return f"{float(v):.2f}".rstrip("0").rstrip(".")


def _validate_chunk(obj: dict, start: float, end: float) -> str | None:
    shots = obj.get("shots")
    if not isinstance(shots, list) or not shots:
        return "shots 必须是非空数组"
    if len(shots) > 5:
        return "这个窗口最多写 4 个镜头，请合并相邻连续动作"
    prev = float(start)
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict):
            return f"第 {i + 1} 个镜头不是对象"
        try:
            finish = float(shot.get("end"))
        except (TypeError, ValueError):
            return f"第 {i + 1} 个镜头 end 必须是数字"
        if finish <= prev - 0.01:
            return f"第 {i + 1} 个镜头 end 必须大于上一镜结束时间 {prev}"
        if finish > float(end) + 0.3:
            return f"第 {i + 1} 个镜头 end 超出本窗口 {end}"
        text = str(shot.get("text") or "").strip()
        if not text:
            return f"第 {i + 1} 个镜头缺少 text"
        if "{" in text or "}" in text:
            return f"第 {i + 1} 个镜头还有 {{}} 占位符，请写本次视频的具体内容"
        missing = [k for k in _SHOT_FIELDS if k not in text]
        if missing:
            return f"第 {i + 1} 个镜头缺字段：{'、'.join(missing)}"
        prev = finish
    return None


def _chat_transient(messages: list[dict], validator, *, max_tokens: int):
    """小请求的瞬时 502 自动重试；校验/截断仍交给 chat_json。"""
    last = None
    for attempt in range(2):
        try:
            return chat_json(messages, validator=validator, max_tokens=max_tokens,
                             cap=max(max_tokens * 2, 16000), timeout=300)
        except LLMError as e:
            last = e
            msg = str(e)
            if not any(f"HTTP {code}" in msg for code in (502, 503, 504)) or attempt == 1:
                raise
            time.sleep(3)
    raise last


def _chunked_framework(transcript: dict, frames: list[dict], meta: dict,
                       base_fw: dict | None = None) -> dict:
    """长视频的单次请求会超上游 150s，改为 30 秒窗口逐段生成再拼回整稿。"""
    from .compose import GLOBAL, parse_storyboard

    segs = transcript.get("segments") or []
    dur = float(meta.get("duration_s") or 0)
    if not dur:
        dur = max([float(s.get("end") or 0) for s in segs]
                  + [float(f.get("t") or 0) for f in frames] + [0.1])
    dur = round(dur, 2)
    window = 30.0
    windows = []
    t = 0.0
    while t < dur - 0.01:
        e = round(min(t + window, dur), 2)
        windows.append((round(t, 2), e))
        t = e
    # 90.77s 这类只多出 0.77s 的尾巴不单独做一次模型调用，并入最后一个 30s 窗。
    if len(windows) > 1 and windows[-1][1] - windows[-1][0] < 8:
        _s, _e = windows[-2]
        windows[-2] = (_s, windows[-1][1])
        windows.pop()

    pieces: list[tuple[float, float, str]] = []
    for wi, (ws, we) in enumerate(windows, 1):
        tlines = [f"[{s['start']:.1f}-{s['end']:.1f}s] {s['text']}"
                  for s in segs
                  if float(s.get("end") or 0) > ws + 0.01
                  and float(s.get("start") or 0) < we - 0.01]
        ff = [f for f in frames if ws - 0.6 <= float(f.get("t") or 0) <= we + 0.6]
        if not ff and frames:
            closest = sorted(frames, key=lambda f: abs(float(f.get("t") or 0) - (ws + we) / 2))
            ff = closest[:2]
        stamp = "；".join(f"第 {i} 张 = {float(f.get('t') or 0):.1f}秒"
                           for i, f in enumerate(ff, 1))
        content = [{
            "type": "text",
            "text": (f"本次只写时间窗口 {ws:.2f}–{we:.2f} 秒（视频总时长 {dur:.2f} 秒）。\n"
                     f"转写节选：\n" + ("\n".join(tlines) or "（本窗口没有口播）")
                     + f"\n画面时间：{stamp or '（没有本轮帧）'}\n"
                     + "请按绝对秒数写这个窗口的逐镜字段。"),
        }]
        for f in ff:
            content.append({"type": "image_url", "image_url": {"url": f["b64"]}})
        obj = _chat_transient(
            [{"role": "system", "content": _CHUNK_SYSTEM},
             {"role": "user", "content": content}],
            lambda o, a=ws, b=we: _validate_chunk(o, a, b), max_tokens=12000)
        chunk = sorted(obj.get("shots") or [], key=lambda x: float(x.get("end") or 0))
        prev = ws
        for j, shot in enumerate(chunk):
            finish = we if j == len(chunk) - 1 else min(we, max(prev + 0.2, float(shot["end"])))
            text = str(shot.get("text") or "").strip()
            text = re.sub(r"^【镜头[^\n]*】\s*\n?", "", text).strip()
            # 允许模型在 text 里重复全局控制，先去掉，最后由程序统一加一次。
            text = text.replace(f"【Seedance全局控制】{GLOBAL}", "").replace(GLOBAL, "").strip()
            pieces.append((prev, round(finish, 2), text))
            prev = round(finish, 2)
            if j < len(chunk) - 1:
                prev = max(prev, ws)
    # 重新写连续镜头号，保证每条时间首尾相接。
    blocks, parsed_shots = [], []
    prev = 0.0
    for i, (_old_s, e, text) in enumerate(pieces, 1):
        s = 0.0 if i == 1 else prev
        if e <= s:
            continue
        head = f"【镜头 {i}｜{_fmt_sec(s)}-{_fmt_sec(e)}秒】"
        blocks.append(head + "\n" + text)
        parsed_shots.append({"index": i, "start": s, "end": e})
        prev = e
    # 上面用连续拼接处理，确保没留空档；若末镜没有覆盖到结尾，把末镜延到结尾。
    if pieces and parsed_shots and parsed_shots[-1]["end"] < dur - 0.01:
        e = dur
        s = parsed_shots[-1]["start"]
        text = pieces[min(len(pieces), len(parsed_shots)) - 1][2]
        blocks[-1] = f"【镜头 {len(blocks)}｜{_fmt_sec(s)}-{_fmt_sec(e)}秒】\n" + text
        parsed_shots[-1]["end"] = e
        prev = e
    seedance_prompt = f"【Seedance全局控制】{GLOBAL}\n\n" + "\n\n".join(blocks)
    parsed = parse_storyboard(seedance_prompt)

    # 保留旧框架里的分析字段（如果存在），但删掉旧模板字段；否则做一个保守概览。
    keep = ("hook", "structure", "rhythm", "copywriting", "trust_building",
            "price_anchor", "cta", "bgm")
    fw = {k: base_fw.get(k) for k in keep if k in (base_fw or {})}
    if base_fw:
        fw["structure"] = [{k: v for k, v in (s or {}).items()
                            if k not in ("template", "reusable_template")}
                           for s in (base_fw.get("structure") or [])]
    if not fw.get("structure"):
        st = []
        for s in parsed["shots"]:
            m = re.search(r"^场景[：:](.+)$", s["prompt"], re.MULTILINE)
            p = re.search(r"^剧情作用[：:](.+)$", s["prompt"], re.MULTILINE)
            st.append({"segment": (m.group(1).strip()[:20] if m else f"镜头 {s['index']}"),
                       "start": s["start"], "end": s["end"],
                       "purpose": (p.group(1).strip()[:80] if p else "按逐镜稿呈现")})
        fw["structure"] = st
    if not fw.get("hook"):
        text0 = str((segs[0] if segs else {}).get("text") or "")
        fw["hook"] = {"type": "内容拆解", "transcript": text0[:220],
                      "visual": "见 seedance_prompt", "why_it_works": "由视频转写与关键帧拆解"}
    fw["rhythm"] = {
        "shot_count": parsed["count"],
        "avg_shot_seconds": round(dur / max(parsed["count"], 1), 2),
        "transitions": ["硬切"], "pace": "中",
    }
    text_all = str(transcript.get("text") or "")
    fw["copywriting"] = {
        "total_chars": len(text_all),
        "chars_per_second": round(len(text_all) / max(dur, 1), 2),
        "sentence_style": "参照原文口播",
    }
    fw.setdefault("trust_building", [])
    fw.setdefault("price_anchor", None)
    fw.setdefault("cta", None)
    fw.setdefault("bgm", None)
    fw["seedance_prompt"] = seedance_prompt
    fw["_analysis_mode"] = "chunked"
    return fw


def _validate_fw(obj: dict) -> str | None:
    if not isinstance(obj.get("hook"), dict):
        return "缺少 hook 对象"
    st = obj.get("structure")
    if not isinstance(st, list) or not st:
        return "structure 必须是非空数组"
    for i, seg in enumerate(st):
        if not isinstance(seg, dict):
            return f"structure 第 {i + 1} 项不是对象"
        for key in ("start", "end"):
            v = seg.get(key)
            if not isinstance(v, (int, float)):
                return (f"structure 第 {i + 1} 项的 {key} 必须是数字（秒）。"
                        f"请参考给出的「第 N 帧 = 第 X 秒」换算，不要留空。")
        if seg["end"] <= seg["start"]:
            return f"structure 第 {i + 1} 项 end 必须大于 start"
    prompt = obj.get("seedance_prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return "缺少 seedance_prompt（必须是完整的成品逐镜提示词）"
    if "{" in prompt or "}" in prompt:
        return "seedance_prompt 里还有 {} 占位符，请换成按本次视频生成的具体内容"
    from .compose import parse_storyboard

    try:
        parsed = parse_storyboard(prompt)
    except ValueError as e:
        return f"seedance_prompt 格式不对：{e}"
    if parsed["count"] < 1:
        return "seedance_prompt 至少需要一个镜头"
    return None


def analyze_framework(transcript: dict, frames: list[dict], meta: dict,
                      base_fw: dict | None = None) -> dict:
    """把转写文本 + 带时间戳的关键帧交给多模态模型，产出框架。

    超过 30 秒的长视频按 30 秒窗口分批拆，再按时间拼回，避免单次长请求
    撞上游 150 秒超时。短于等于 30 秒时仍优先一次性拆。
    frames: [{"b64": data_url, "t": 12.0}, ...]
    """
    dur = float(meta.get("duration_s") or 0)
    if dur > 30:
        return _chunked_framework(transcript, frames, meta, base_fw=base_fw)

    lines = "\n".join(
        f"[{s['start']:.1f}-{s['end']:.1f}s] {s['text']}" for s in transcript["segments"])
    stamp = "\n".join(f"第 {i + 1} 张图 = 第 {f['t']:.1f} 秒" for i, f in enumerate(frames))

    content: list[dict] = [{
        "type": "text",
        "text": (f"视频总时长 {meta.get('duration_s')} 秒，共送 {len(frames)} 帧。\n\n"
                 f"逐句转写：\n{lines or '（没有识别到语音）'}\n\n"
                 f"帧与时间的对应关系：\n{stamp}\n\n"
                 f"请严格按这些秒数标注每一段的 start / end，不要留空。"),
    }]
    for f in frames:
        content.append({"type": "image_url", "image_url": {"url": f["b64"]}})

    try:
        return chat_json(
            [{"role": "system", "content": FW_SYSTEM},
             {"role": "user", "content": content}],
            validator=_validate_fw,
            max_tokens=30000,
            cap=60000,
            timeout=600,
        )
    except LLMError:
        # 任何模型/网关错误都退回短窗口重做，不再让用户只看到一次 502。
        return _chunked_framework(transcript, frames, meta, base_fw=base_fw)


def fake_shots(script: dict) -> list[dict]:
    """占位：等 Seedance 接入后由脚本分镜生成。"""
    gen = get_video_generator()
    shots = script.get("shots") or []
    jobs = []
    for sh in shots[:3]:
        req = ShotRequest(shot_id=sh.get("id", "s1"), prompt=sh.get("prompt", ""),
                          duration_s=int(sh.get("duration_s", 3)))
        jobs.append({"shot_id": req.shot_id, "job": gen.submit_shot(req)})
    return jobs


# =====================================================================
# 逐镜提示词（不需要 Seedance 就能产出）
# =====================================================================

SLOT_LABEL = {
    "avatar": "数字人", "product": "商品图", "scene": "场景图",
    "model": "模特图", "top": "上衣", "bottom": "裤子/裙装", "accessory": "饰品",
}
SLOT_ORDER = {
    "with_model": ["avatar", "product", "scene"],
    "no_model": ["product", "scene"],
}

SB_SYSTEM = """你是电商短视频分镜师，产出可以直接投喂 Seedance 2.5「参考生视频」的逐镜提示词。

硬性规则：
1. 2–6 个镜头，每镜 2–6 秒，总时长 15–30 秒（**给了框架时按第 7 条来**）。
2. 每条提示词必须用 @Image N 引用素材，并在开头说明每张图是什么、只负责什么。
3. 如果有参考视频：明确写「参考视频只提供运镜与节奏，不要复制其中的人物和服装」。
4. 必须写出要保留的细节（领口形状、袖长、裤型、印花位置、主色），用「保持……与 @Image N 一致」的句式。
5. 每个镜头给一条 negative，列出不要出现的元素（原视频服装、多余配饰、虚假 logo、编造文字）。
6. 运镜幅度小、动作简单；先锁住商品/人物，再让它动。
7. 如果给了「爆款框架」：
   - 给了**逐镜稿**（含【镜头 N｜a-b秒】）：镜头数、顺序、时长、字段写法全部照它来，
     只把人物换成数字人、商品换成我们的商品，其余结构、动作设计、运镜意图保持。
   - 给了**分段结构**（`N. 段名 | 起-止s | 作用 | 模板`）：把分段按作用合并成镜头
     （相邻且目的相同的可以合并），镜头数可以超过 6 个，每镜标注对应第几段。
   - 两种情况都要：总时长可以超过 30 秒，成片靠逐镜生成后拼接。

有人出镜时额外要求：
- 人物身份以「数字人」那些图为准：所有镜头必须同一张脸、同一体型、同一发型，不许换人。
- 若给了多张数字人素材（例如半身 + 全身），它们在提示词里要当成**同一个人**的不同景别，
  写成「@Image 1 与 @Image 2 是同一个人，只负责锁定脸、体型与发型」，不要当成两个人。
- 服装以商品图为准，越具体的细节越要写进「保持」句（领口、袖长、腰线、裙长、印花位置、主色）。
- 不要用文字重复描述已经在图里的脸和衣服，只用文字约束动作、运镜、场景。

输出 JSON：
{"shots":[{"name":"镜头1 · 这一段的作用","duration_s":3,"prompt":"按下面的固定格式书写的整段提示词","negative":"...","refs":["@Image 1"]}],
 "notes":"素材还缺什么、哪里可能出问题"}

每镜 prompt 的写法是固定的，**不许增删字段、不许改字段名、不许加标题或解释**：

【镜头 N｜起-止秒】
场景：在哪、什么环境、背景有什么
构图：主体在画面什么位置、景别、朝向
主体：画面里的人和物，产品细节尽量写（颜色/材质/结构/标识）
微表情：能看清脸就写表情；看不到就写：面部不可见，无可见眉眼、嘴唇或头部表情变化
动作：只写主体和起止状态，不要写连续动作链
道具：画面里出现的所有道具，顿号分隔
光线：光从哪来、什么色温、照亮了什么
背景动态：背景里有没有独立运动的东西；没有就写：保持静止
镜头：景别 + 机位 + 运动（固定/推/拉/摇/跟）
转场：到下一镜怎么切
声音：口播 + 环境音/动作音
口播：该镜头里实际说出来的话；没有就写：无
字幕：无
剧情作用：这一镜在整条片子里起什么作用"""


def _validate_storyboard(obj: dict) -> str | None:
    shots = obj.get("shots")
    if not isinstance(shots, list) or not shots:
        return "shots 必须是非空数组"
    for i, s in enumerate(shots):
        if not isinstance(s, dict) or not (s.get("prompt") or "").strip():
            return f"第 {i + 1} 个镜头缺少 prompt"
        if not isinstance(s.get("refs", []), list):
            s["refs"] = []
        if not isinstance(s.get("duration_s"), (int, float)):
            s["duration_s"] = 3
    return None


def make_storyboard(payload: dict, registry: dict) -> dict:
    """把素材清单 + 要求交给多模态模型，产出逐镜提示词。

    registry: upload_id -> {path, name, slot}
    framework: 可选，爆款框架 dict，给了就要求镜头结构对齐它。
    """
    mode = payload.get("mode") if payload.get("mode") in SLOT_ORDER else "no_model"
    assets = payload.get("assets") or {}
    requirements = (payload.get("requirements") or "").strip()
    ref_video = payload.get("ref_video")
    framework = payload.get("framework") or None
    framework_text = (payload.get("framework_text") or "").strip()

    # 按固定顺序展开，编号与提示词里的 @Image N 对齐
    ordered: list[tuple[str, str, dict]] = []
    for slot in SLOT_ORDER[mode]:
        for aid in assets.get(slot) or []:
            meta = registry.get(aid)
            if meta:
                ordered.append((slot, aid, meta))

    if not ordered:
        raise ValueError("没有任何可用素材")

    lines = []
    for i, (slot, _aid, meta) in enumerate(ordered, start=1):
        lines.append(f"@Image {i} = {SLOT_LABEL.get(slot, slot)}（{meta['name']}）")

    brief = [
        f"模式：{'有人出镜' if mode == 'with_model' else '无人出镜'}",
        "素材清单：",
        *lines,
        "",
        f"参考视频：{ref_video}" if ref_video else "参考视频：无",
        "",
        "创作要求：",
        requirements or "（未填写，按品类常规爆款结构处理）",
    ]

    if framework_text:
        brief += ["", "爆款框架（按这个写法逐镜输出，字段和顺序不要改）：",
                  framework_text]
    elif framework:
        import json as _json

        slim = {k: framework.get(k) for k in
                ("hook", "structure", "rhythm", "cta", "reusable_template")
                if framework.get(k)}
        brief += [
            "",
            "爆款框架（镜头数 / 顺序 / 每镜时长必须对齐 structure，不要自己发明）：",
            _json.dumps(slim, ensure_ascii=False, indent=1),
        ]

    content: list[dict] = [{"type": "text", "text": "\n".join(brief)}]
    for _slot, _aid, meta in ordered[:8]:
        b64 = _b64_image(meta["path"])
        if b64:
            content.append({"type": "image_url", "image_url": {"url": b64}})

    obj = chat_json(
        [{"role": "system", "content": SB_SYSTEM},
         {"role": "user", "content": content}],
        validator=_validate_storyboard,
        max_tokens=3000,
        timeout=300,
    )
    return obj


def _b64_image(path: str) -> str:
    import base64
    import mimetypes
    from pathlib import Path

    p = Path(path)
    if not p.is_file() or p.stat().st_size > 6 * 1024 * 1024:
        return ""
    mime = mimetypes.guess_type(str(p))[0] or "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode()
