"""脚本生成：拿框架产出可拍的脚本 / 模板 / 换商品版本。

三种模式（前端一个开关切换）：
  template  默认 · 只拆模板     —— 不填商品，产出带 {占位符} 的分镜，自己拿去填
  swap      个性化 · 换商品     —— 保留原片结构话术，把主体商品换成我的（视觉替换）
  rewrite   个性化 · 改文案     —— 画面结构沿用原片，只重写口播文字（文字替换）

两种个性化模式用两套不同的提示词，这是它们唯一的区别，也是关键区别。
产出统一带 Seedance 提示词，可直接传给成片合成。
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from .compose import GLOBAL
from .llm import chat_json

# ---------------------------------------------------------------------
# 三套提示词
# ---------------------------------------------------------------------
_COMMON = """输出 JSON：
{
  "title": "一句话定位",
  "total_seconds": 数字,
  "hook": "开头第一句",
  "shots": [
    {"index": 1, "seconds": 数字,
     "visual": "画面怎么拍，具体到场景/构图/动作/光线",
     "narration": "这一镜的口播原话",
     "sound": "环境音或音效"}
  ],
  "cta": "结尾怎么引导",
  "reuse_note": "这条借了框架里的哪几招"
}

硬性要求：
1. 镜头数、顺序、每镜时长要跟原框架对得上，不要自己发明结构。
2. 口播必须能直接念出来，中文短句，不要书面语。
3. 画面描述要能落地拍，禁止「炫酷转场」「高级感」这种没法执行的话。
"""

SYSTEM_TEMPLATE = """你是电商短视频的分镜师。给你一份爆款框架，把它整理成一份**空白模板**。

模板的意思：每镜的画面和口播都保留原片的写法，但把具体商品信息抽成占位符，
方便换任何商品都能直接套。

占位符用大括号，例如：{产品名} {材质} {卖点1} {痛点} {人群} {场景} {价格}

""" + _COMMON + """4. narration 里凡是跟具体商品相关的地方，全部换成占位符，不要留原片商品的名字。
5. visual 里凡是具体商品的外观细节，也换成占位符。
"""

SYSTEM_SWAP = """你是电商短视频的编导。给你一份爆款框架和我的商品，写一条能直接拍的新脚本。

这条片子的做法是「**换商品**」：原片的结构、镜头顺序、话术套路、对比手法全部照搬，
但画面里的主体商品整体换成我的商品。

""" + _COMMON + """4. **画面描述必须按我的商品重写**：外形、材质、颜色、结构、标识都按我给的来，
   禁止出现原片商品的任何特征（颜色/材质/形状/品牌）。
5. 口播保留原片的句式和节奏，但内容必须换成我的卖点，禁止照抄原片句子。
6. 我给了商品图就按图写，图和文字冲突时以图为准。
"""

SYSTEM_REWRITE = """你是电商短视频的文案。给你一份爆款框架和我的商品，重写这条片子的文字。

这条片子的做法是「**改文案**」：**画面结构完全沿用原片**（场景、构图、机位、动作都不改），
只把口播和文字内容重写，换成为我的商品写的卖点。

""" + _COMMON + """4. **visual 必须照抄原片的画面描述**，不要改场景、构图、动作，只保留原样。
5. narration 全部重写：沿用原片的钩子类型和话术节奏，但每句都要换成我的商品的说法。
6. 原片口播里提到的材质、功能、效果，替换成我的商品对应的真实卖点，不要瞎编。
"""

MODES = {
    "original": {"system": None, "need_product": False,
                 "label": "默认 · 完整框架"},
    "template": {"system": SYSTEM_TEMPLATE, "need_product": False,
                 "label": "默认 · 只拆模板"},
    "swap": {"system": SYSTEM_SWAP, "need_product": True,
             "label": "个性化 · 换商品"},
    "rewrite": {"system": SYSTEM_REWRITE, "need_product": True,
                "label": "个性化 · 改文案"},
}


def _from_framework(framework: dict) -> dict:
    """不调模型，直接把原框架摊成逐镜。

    新框架的完整内容在 seedance_prompt 里，必须按它的镜头边界逐镜展开；
    旧框架没有这个字段时，再回退到原来的 structure + template 结构。
    """
    seedance_prompt = str(framework.get("seedance_prompt") or "").strip()
    if seedance_prompt:
        from .compose import parse_storyboard

        parsed = parse_storyboard(seedance_prompt)

        def field(body: str, name: str) -> str:
            m = re.search(rf"^{name}[：:]\s*(.*)$", body, re.MULTILINE)
            return m.group(1).strip() if m else ""

        shots = []
        for s in parsed["shots"]:
            body = s["prompt"]
            visual = "；".join(v for v in (
                field(body, "场景"), field(body, "构图"), field(body, "主体"),
                field(body, "动作"), field(body, "道具"), field(body, "光线"),
                field(body, "镜头"),
            ) if v)
            narration = field(body, "口播")
            if narration in ("无", "（无口播）"):
                narration = ""
            sound = field(body, "声音")
            if sound == "无":
                sound = ""
            shots.append({
                "index": s["index"],
                "seconds": round(float(s["end"]) - float(s["start"]), 1),
                "visual": visual,
                "narration": narration,
                "sound": sound,
                "prompt": body,       # 原文完整提示词，不再二次拼接全局控制
            })
        return {
            "title": (framework.get("hook") or {}).get("type") or "原始框架",
            "total_seconds": round(sum(x["seconds"] for x in shots), 1),
            "hook": (framework.get("hook") or {}).get("transcript") or "",
            "shots": shots,
            "cta": ((framework.get("cta") or {}).get("script") or ""),
            "reuse_note": "原文逐镜稿原样展开，未做任何改写",
            "mode": "original",
            "mode_label": MODES["original"]["label"],
        }

    shots = []
    for i, s in enumerate((framework.get("structure") or []), 1):
        start = float(s.get("start") or 0)
        end = float(s.get("end") or start + 3)
        shots.append(_with_prompt({
            "index": i,
            "seconds": round(max(1.0, end - start), 1),
            "visual": f"{s.get('segment') or ''}：{s.get('purpose') or ''}",
            "narration": s.get("template") or "",
            "sound": "",
        }))
    return {
        "title": (framework.get("hook") or {}).get("type") or "原始框架",
        "total_seconds": round(sum(x["seconds"] for x in shots), 1),
        "hook": (framework.get("hook") or {}).get("transcript") or "",
        "shots": shots,
        "cta": ((framework.get("cta") or {}).get("script") or ""),
        "reuse_note": "原样输出，未做任何改写",
        "mode": "original",
        "mode_label": MODES["original"]["label"],
    }


def _b64(path: str | Path) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(Path(path).read_bytes()).decode()


def _with_prompt(shot: dict) -> dict:
    """给每镜补一条 Seedance 提示词，成片合成可以直接用。"""
    visual = str(shot.get("visual") or "").strip()
    shot["prompt"] = (visual.rstrip("。") + "。" + GLOBAL) if visual else GLOBAL
    return shot


def generate(framework: dict, mode: str = "swap", product: dict | None = None,
             images: list[str] | None = None, requirements: str = "",
             max_tokens: int = 3500) -> dict:
    cfg = MODES.get(mode) or MODES["swap"]
    product = product or {}

    if mode == "original":
        return _from_framework(framework)

    brief = {
        "框架": {
            "钩子类型": (framework.get("hook") or {}).get("type"),
            "钩子原话": (framework.get("hook") or {}).get("transcript"),
            "为什么有效": (framework.get("hook") or {}).get("why_it_works"),
            "结构": [{k: s.get(k) for k in ("segment", "start", "end", "purpose", "template")}
                     for s in (framework.get("structure") or [])],
            "可套用模板": framework.get("reusable_template"),
            "信任背书": framework.get("trust_building"),
            "节奏": framework.get("rhythm"),
        },
        "我的商品": product if cfg["need_product"] else "（本次不需要，只做模板）",
        "额外要求": requirements or "无",
    }

    content: list[dict] = [
        {"type": "text", "text": "框架和商品信息：\n" + json.dumps(brief, ensure_ascii=False)}
    ]
    if cfg["need_product"]:
        for p in (images or [])[:4]:
            try:
                content.append({"type": "image_url", "image_url": {"url": _b64(p)}})
            except Exception:  # noqa: BLE001
                continue
        if len(content) > 1:
            content.append({"type": "text", "text": "以上是我的商品实拍图。"})

    obj = chat_json(
        [{"role": "system", "content": cfg["system"]},
         {"role": "user", "content": content}],
        max_tokens=max_tokens, timeout=600)

    obj.setdefault("shots", [])
    for i, s in enumerate(obj["shots"], 1):
        s.setdefault("index", i)
        s.setdefault("seconds", 3)
        s.setdefault("visual", "")
        s.setdefault("narration", "")
        s.setdefault("sound", "")
        _with_prompt(s)
    obj.setdefault("total_seconds",
                   sum(float(s.get("seconds") or 0) for s in obj["shots"]) or 0)
    obj["mode"] = mode
    obj["mode_label"] = cfg["label"]
    return obj


def to_text(script: dict, with_prompt: bool = False) -> str:
    L = [f"# {script.get('title') or '脚本'}", ""]
    L.append(f"- 模式：{script.get('mode_label') or script.get('mode') or '—'}")
    L.append(f"- 总时长：{script.get('total_seconds')} 秒 · "
             f"{len(script.get('shots') or [])} 个镜头")
    if script.get("hook"):
        L.append(f"- 开头钩子：{script['hook']}")
    L.append("")
    for s in script.get("shots") or []:
        L.append(f"**SHOT {s.get('index')}｜{s.get('seconds')}s**")
        L.append(f"- 画面：{s.get('visual')}")
        L.append(f"- 口播：{s.get('narration')}")
        if s.get("sound"):
            L.append(f"- 声音：{s['sound']}")
        if with_prompt:
            L.append(f"- 提示词：`{s.get('prompt')}`")
        L.append("")
    if script.get("cta"):
        L.append(f"**结尾引导**：{script['cta']}")
    if script.get("reuse_note"):
        L.append("")
        L.append(f"**借了什么**：{script['reuse_note']}")
    return "\n".join(L)
