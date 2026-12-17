"""业务流程编排。

选品链路用 LangGraph 的 StateGraph（节点边界已经很清楚，后面加节点是加法）。
视频拆解暂时是顺序函数——它还没分支，等接上 Seedance 再改成图。
"""
from __future__ import annotations

import time
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from .llm import chat, chat_json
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

FW_SYSTEM = """你是短视频投放分析师，不是影评人。只拆结构，不评价好坏。
根据给出的逐句转写和关键帧，输出这个视频的爆款框架，JSON 字段固定：
{
  "hook":{"type":"痛点提问|反常识|价格锚点|视觉冲击|结果前置","transcript":"原文","visual":"画面","why_it_works":"为什么能留住人"},
  "structure":[{"segment":"分段名","start":秒,"end":秒,"purpose":"这段的目的","template":"可套用的话术模板，含{占位符}"}],
  "rhythm":{"shot_count":整数,"avg_shot_seconds":数字,"transitions":["硬切"],"pace":"快|中|慢"},
  "copywriting":{"total_chars":整数,"chars_per_second":数字,"sentence_style":"句式描述"},
  "trust_building":["真人出镜"],
  "price_anchor":{"original":"原价","final":"到手价","technique":"锚定手法"},
  "cta":{"position":"位置","script":"话术"},
  "bgm":{"mood":"情绪","beat_sync":"卡点描述"},
  "reusable_template":"含占位符的完整可套用模板"
}
看不到的信息填 null，禁止编造。只输出 JSON。"""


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
    return None


def analyze_framework(transcript: dict, frames: list[dict], meta: dict) -> dict:
    """把转写文本 + 带时间戳的关键帧交给多模态模型，产出框架。

    frames: [{"b64": data_url, "t": 12.0}, ...]
    """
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

    return chat_json(
        [{"role": "system", "content": FW_SYSTEM},
         {"role": "user", "content": content}],
        validator=_validate_fw,
        max_tokens=5000,
        timeout=600,
    )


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
