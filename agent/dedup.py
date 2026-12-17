"""框架相似度与去重。

用途：同一个商品下往往有 10 条带货视频，其中可能有重复搬运的（同一条内容传了多次）。
逐条拆完框架后做两两比对，相似度超过阈值就进「待审核队列」，由人决定保留哪一份。

相似度算法：字符 3-gram 的 Jaccard。
选它而不是 embedding 的理由：
  - 不用额外模型，零依赖、可解释
  - 同一条视频搬运多次，口播和结构几乎逐字相同，3-gram 能到 0.95+
  - 不同视频即使同品类，用词和句子结构差异也很大，一般 < 0.5
分界很清楚，不需要语义模型。
"""
from __future__ import annotations

import re
from pathlib import Path

DEFAULT_THRESHOLD = 0.85

_PUNCT = re.compile(r"[\s，。、！？；：""''（）()\[\]【】,.!?;:\"']+")


def fingerprint(fw: dict, transcript: dict | None = None) -> str:
    """抽取用来比对的内容：口播 > 钩子话术 > 结构模板/可套用模板。"""
    parts: list[str] = []
    if transcript and transcript.get("text"):
        parts.append(transcript["text"])
    hook = (fw or {}).get("hook") or {}
    if hook.get("transcript"):
        parts.append(hook["transcript"])
    for s in (fw or {}).get("structure") or []:
        if s.get("template"):
            parts.append(s["template"])
        if s.get("segment"):
            parts.append(s["segment"])
    if (fw or {}).get("reusable_template"):
        parts.append(fw["reusable_template"])
    return _PUNCT.sub("", "".join(parts))


def grams(text: str, n: int = 3) -> set[str]:
    if len(text) <= n:
        return {text} if text else set()
    return {text[i:i + n] for i in range(len(text) - n + 1)}


def similarity(a: str, b: str, n: int = 3) -> float:
    """字符 n-gram Jaccard，0–1。"""
    ga, gb = grams(a, n), grams(b, n)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    union = len(ga | gb)
    return round(inter / union, 4) if union else 0.0


def build_pairs(items: list[dict],
                threshold: float = DEFAULT_THRESHOLD) -> tuple[list[dict], list[dict]]:
    """把条目两两配对。

    items: [{video_id, title, cover, framework, transcript?}, ...]
    返回 (待审核配对, 全部比对结果)。

    配对策略：贪心取相似度最高的一对，配过的就不再参与，
    保证一个人只需看「两两一行」，不会出现三角关系。
    """
    fps = [fingerprint(it.get("framework") or {}, it.get("transcript")) for it in items]
    n = len(items)
    sims: list[dict] = []
    for i in range(n):
        for j in range(i + 1, n):
            s = similarity(fps[i], fps[j])
            sims.append({"i": i, "j": j, "similarity": s})
    sims.sort(key=lambda x: x["similarity"], reverse=True)

    used: set[int] = set()
    pairs: list[dict] = []
    for row in sims:
        if row["similarity"] < threshold:
            break
        if row["i"] in used or row["j"] in used:
            continue
        used.update((row["i"], row["j"]))
        pairs.append({
            "id": f"pair-{len(pairs) + 1}",
            "similarity": row["similarity"],
            "left": _brief(items[row["i"]]),
            "right": _brief(items[row["j"]]),
            "default_keep": "left",
        })
    return pairs, sims


def _brief(it: dict) -> dict:
    return {
        "video_id": it.get("video_id"),
        "title": (it.get("title") or "")[:60],
        "cover": it.get("cover") or "",
        "hook_type": ((it.get("framework") or {}).get("hook") or {}).get("type") or "",
        "segments": len((it.get("framework") or {}).get("structure") or []),
    }
