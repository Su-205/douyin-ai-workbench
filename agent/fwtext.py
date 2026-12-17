"""框架文本的解析与格式化。

成片合成页的「框架」是一个可编辑文本框，里面可能是两种东西：

1. 逐镜分镜稿（推荐，和拆解产物同一种写法）
   【镜头 1｜0-2.83秒】
   场景：…
   构图：…
   …

2. 分段结构（从框架库带过来的 JSON 转成的人读文本）
   1. 结果钩子 | 0-2.9s | 用露腿利益留住人 | {目标人群}这个东西你{动作}得越早…

这里只做解析和统计，不做校验拦截——解析不出来就当普通文本用。
"""
from __future__ import annotations

import re

SHOT_RE = re.compile(r"【镜头\s*(\d+)\s*[｜|]\s*([0-9.]+)\s*[-–—~]\s*([0-9.]+)\s*秒】")
SEG_RE = re.compile(
    r"^\s*(\d+)\s*[.、]\s*(.+?)\s*[|｜]\s*([0-9.]+)\s*[-–—~]\s*([0-9.]+)\s*s?\s*[|｜]\s*(.*)$",
    re.M)
GLOBAL_RE = re.compile(r"^【Seedance全局控制】(.+)$", re.M)

FIELDS = ("场景", "构图", "主体", "微表情", "动作", "道具", "光线",
          "背景动态", "镜头", "转场", "声音", "口播", "字幕", "剧情作用")


def split_shots(text: str) -> list[dict]:
    """按【镜头 N｜a-b秒】切段，返回 [{index,start,end,body}]。"""
    text = text or ""
    marks = list(SHOT_RE.finditer(text))
    out = []
    for i, m in enumerate(marks):
        start_pos = m.end()
        end_pos = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out.append({
            "index": int(m.group(1)),
            "start": float(m.group(2)),
            "end": float(m.group(3)),
            "body": text[start_pos:end_pos].strip(),
        })
    return out


def split_segments(text: str) -> list[dict]:
    """按 `N. 段名 | 起-止s | 作用 | 模板` 切段。"""
    out = []
    for m in SEG_RE.finditer(text or ""):
        out.append({
            "index": int(m.group(1)), "segment": m.group(2).strip(),
            "start": float(m.group(3)), "end": float(m.group(4)),
            "rest": m.group(5).strip(),
        })
    return out


def describe(text: str) -> dict:
    """给前端用的摘要：这段文本到底是逐镜稿、分段结构，还是普通文本。"""
    text = text or ""
    shots = split_shots(text)
    segs = split_segments(text)
    g = GLOBAL_RE.search(text)
    if shots:
        kind = "shots"
        total = max(s["end"] for s in shots)
        head = f"逐镜稿 · {len(shots)} 镜 · {total:.1f}s"
    elif segs:
        kind = "segments"
        total = max(s["end"] for s in segs)
        head = f"分段结构 · {len(segs)} 段 · {total:.1f}s"
    elif text.strip():
        kind = "text"
        head = f"自由文本 · {len(text.strip())} 字"
    else:
        kind = "empty"
        head = "未填写"
    return {"kind": kind, "head": head,
            "shots": len(shots), "segments": len(segs),
            "global_control": g.group(1).strip() if g else ""}


def from_framework(fw: dict, fid: str = "", title: str = "") -> str:
    """把框架库里的 JSON 框架转成可编辑的分段结构文本。"""
    fw = fw or {}
    hook = fw.get("hook") or {}
    lines: list[str] = []
    head = " · ".join(x for x in (
        fid, title, (f"钩子：{hook.get('type')}" if hook.get("type") else "")) if x)
    if head:
        lines += [f"# {head}", ""]
    if hook.get("transcript"):
        lines.append(f"钩子话术：{hook['transcript']}")
    st = fw.get("structure") or []
    if st:
        lines.append("")
        for i, s in enumerate(st, 1):
            lines.append("%d. %s | %s-%ss | %s | %s" % (
                i, s.get("segment") or "", s.get("start") or 0, s.get("end") or 0,
                s.get("purpose") or "", s.get("template") or ""))
    tmpl = fw.get("reusable_template")
    if tmpl:
        lines += ["", "可套用模板：" + str(tmpl)]
    return "\n".join(lines).strip()
