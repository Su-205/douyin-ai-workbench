"""对一条抖音视频生成逐镜分镜。

    .venv\\Scripts\\python.exe tools\\storyboard_douyin.py <视频URL 或 aweme_id>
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
from agent.media import detect_scenes, probe, transcribe, extract_audio  # noqa: E402

AWA = "7708840069049699634"


def log(m: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def main() -> None:
    arg = sys.argv[1] if len(sys.argv) > 1 else AWA
    aid = arg.rstrip("/").split("/")[-1]
    work = CFG.data_dir / "assets" / "douyin" / aid
    mp4 = work.parent / f"{aid}.mp4"
    if not mp4.is_file():
        raise SystemExit(f"找不到视频文件：{mp4}\n先跑 tools/analyze_douyin.py 下载")

    info = probe(mp4)
    log(f"视频 {info['duration_s']}s  {info['width']}x{info['height']}")

    tr_path = work / "transcript.json"
    if tr_path.is_file():
        tr = json.loads(tr_path.read_text(encoding="utf-8"))
        log(f"复用已有转写：{len(tr['segments'])} 句")
    else:
        log("没有转写，先跑 ASR…")
        wav = extract_audio(mp4, work / "audio.wav")
        tr = transcribe(wav, mode=CFG.asr_mode)
        tr_path.write_text(json.dumps(tr, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"转写 {len(tr['segments'])} 句")

    log("场景切分…")
    shots = detect_scenes(mp4)   # 用 media.py 里的默认：threshold=0.28 min_shot_s=0.5 max_shots=36
    log(f"切出 {len(shots)} 个镜头：")
    for i, (s, e) in enumerate(shots, 1):
        log(f"  镜头{i}: {s:.2f}–{e:.2f}s  ({e-s:.2f}s)")

    log("逐镜分析（每镜 2 帧 + 单独调模型）…")
    t0 = time.time()
    sb = storyboard.build_storyboard(mp4, shots, tr, work)
    log(f"完成，耗时 {time.time()-t0:.1f}s")

    (work / "storyboard.json").write_text(
        json.dumps(sb, ensure_ascii=False, indent=2), encoding="utf-8")
    text = storyboard.to_text(sb)
    (work / "storyboard.txt").write_text(text, encoding="utf-8")

    # ---- 生成 MD ----
    L = []
    A = L.append
    A("# 逐镜分镜 · 狗哥鲸鱼鞋垫")
    A("")
    A("- 视频：https://www.douyin.com/video/" + aid)
    A(f"- 时长 {info['duration_s']}s · {info['width']}×{info['height']} · "
      f"切出 **{len(shots)} 个镜头**")
    A(f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M')}")
    A(f"- 模型：{CFG.llm_model} · ASR：{CFG.whisper_model}")
    A("")
    A("> 机器生成部分请核对；动作栏按方案只写起止状态，**镜头间的连续动作需人工补**。")
    A("")
    A("---")
    A("")
    A("```text")
    A(text)
    A("```")
    A("")
    A("---")
    A("")
    A("## 镜头一览")
    A("")
    A("| # | 时间 | 时长 | 镜头 | 口播 |")
    A("| --- | --- | --- | --- | --- |")
    for s in sb["shots"]:
        A(f"| {s['index']} | {s['start']}–{s['end']}s | {s['end']-s['start']:.2f}s | "
          f"{str(s.get('镜头') or '')[:40]} | {str(s.get('口播') or '')[ :40]} |")
    A("")

    out = ROOT / "docs" / "分镜-狗哥鲸鱼鞋垫.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")
    log(f"WROTE {out}")


if __name__ == "__main__":
    main()
