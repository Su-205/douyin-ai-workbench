"""把长视频按 ≤30 秒切段，每段独立拆解（分镜 + 框架讲解）。

    .venv\\Scripts\\python.exe tools\\storyboard_split.py [aweme_id] [chunk_s]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent import storyboard  # noqa: E402
from agent.config import CFG  # noqa: E402
from agent.llm import chat  # noqa: E402
from agent.media import detect_scenes, probe, split_video  # noqa: E402

AWA = "7708840069049699634"

EXPLAIN_SYS = """你是电商短视频投放分析师。下面是这条片子（≤30 秒）的逐镜分镜。
写一段 200–320 字的框架讲解，面向要仿拍的人。要讲清：
1. 整体结构怎么搭的（几段、每段干什么）
2. 开头用什么钩子，为什么能留人
3. 卖点怎么铺排（顺序、怎么对比、什么时候升维）
4. 结尾怎么收口
只写这一段话，不要分点，不要复述分镜细节，不要评价好坏。"""


def log(m: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def explain(shots: list[dict]) -> str:
    brief = [{"镜": s["index"], "时长": round(s["end"] - s["start"], 2),
              "场景": str(s.get("场景", ""))[:60],
              "镜头": str(s.get("镜头", ""))[:40],
              "口播": str(s.get("口播", ""))[:60],
              "剧情作用": str(s.get("剧情作用", ""))[:80]} for s in shots]
    try:
        return chat(
            [{"role": "system", "content": EXPLAIN_SYS},
             {"role": "user", "content": json.dumps(brief, ensure_ascii=False)}],
            max_tokens=1200, timeout=180).strip()
    except Exception as e:  # noqa: BLE001
        return f"（讲解生成失败：{e}）"


def main() -> None:
    aid = sys.argv[1] if len(sys.argv) > 1 else AWA
    chunk_s = float(sys.argv[2]) if len(sys.argv) > 2 else 30.0
    work = CFG.data_dir / "assets" / "douyin" / aid
    mp4 = work.parent / f"{aid}.mp4"
    if not mp4.is_file():
        raise SystemExit(f"找不到 {mp4}")

    info = probe(mp4)
    tr = json.loads((work / "transcript.json").read_text(encoding="utf-8"))
    log(f"原片 {info['duration_s']}s，按 {chunk_s:.0f}s 切段")

    chunks = split_video(mp4, work / "chunks", chunk_s)
    log(f"切成 {len(chunks)} 段：")
    for c in chunks:
        log(f"  第{c['index']}段 {c['start']}–{c['end']}s ({c['duration']}s)")

    results = []
    for c in chunks:
        cp = Path(c["path"])
        cinfo = probe(cp)
        # 段内相对时间
        segs = []
        for s in tr["segments"]:
            if s["end"] > c["start"] + 0.05 and s["start"] < c["end"] - 0.05:
                segs.append({
                    "start": round(max(0.0, s["start"] - c["start"]), 2),
                    "end": round(min(c["duration"], s["end"] - c["start"]), 2),
                    "text": s["text"],
                })

        log(f"第{c['index']}段：场景切分…")
        shots = detect_scenes(cp)
        log(f"  切出 {len(shots)} 个镜头，逐镜分析…")
        sb = storyboard.build_storyboard(cp, shots, {"segments": segs},
                                         work / f"chunk{c['index']}")
        log("  生成框架讲解…")
        talk = explain(sb["shots"])
        results.append({"chunk": c, "info": cinfo, "sb": sb, "talk": talk})
        log(f"  完成，{len(sb['shots'])} 镜")

    # ---------------- 写 MD ----------------
    L = []
    A = L.append
    A("# 分段拆解 · 狗哥鲸鱼鞋垫")
    A("")
    A(f"- 视频：https://www.douyin.com/video/{aid}")
    A(f"- 原片 {info['duration_s']}s · {info['width']}×{info['height']} · "
      f"按 **{chunk_s:.0f} 秒**切成 **{len(chunks)} 段**")
    A(f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M')} · 模型 {CFG.llm_model} · "
      f"ASR {CFG.whisper_model}")
    A("")
    A("> 每段都能直接投喂 Seedance（单次 ≤30 秒）。动作栏只写起止状态，"
      "**连续动作需人工补**；背景小字等细节请核对。")
    A("")
    A("---")
    A("")

    for r in results:
        c, sb = r["chunk"], r["sb"]
        A(f"## 第 {c['index']} 段｜{c['start']}–{c['end']}s（{c['duration']}s，"
          f"{len(sb['shots'])} 个镜头）")
        A("")
        A("### 框架讲解")
        A("")
        A(r["talk"])
        A("")
        A("### 分镜")
        A("")
        A("```text")
        A(f"【Seedance全局控制】{sb['global_control']}")
        A("")
        for s in sb["shots"]:
            a = round(s["start"] + c["start"], 2)
            b = round(s["end"] + c["start"], 2)
            A(f"【镜头 {s['index']}｜{a}-{b}秒】（段内 {s['start']}-{s['end']}秒）")
            for k in ("场景", "构图", "主体", "微表情", "动作", "道具",
                      "光线", "背景动态", "镜头", "转场", "声音", "口播"):
                A(f"{k}：{str(s.get(k) or '无').strip()}")
            A("字幕：无")
            A(f"剧情作用：{str(s.get('剧情作用') or '').strip()}")
            A("")
        A("```")
        A("")
        A("---")
        A("")

    out = ROOT / "docs" / "分段拆解-狗哥鲸鱼鞋垫.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")
    log(f"WROTE {out}")
    (work / "split_storyboard.json").write_text(
        json.dumps([{"chunk": r["chunk"], "talk": r["talk"], "sb": r["sb"]}
                    for r in results], ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
