"""抖音视频 → 下载 → 转写 → 抽帧 → 拆框架。

    .venv\\Scripts\\python.exe tools\\analyze_douyin.py <视频URL或aweme_id>
"""
from __future__ import annotations

import base64
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from agent import flow  # noqa: E402
from agent.config import CFG  # noqa: E402
from agent.media import extract_audio, extract_frames, grab_frame, probe, transcribe  # noqa: E402

PROFILE = ROOT / ".browser-profile"
OUT = CFG.data_dir / "assets" / "douyin"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")


def log(m: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def fetch_video(url: str) -> tuple[Path, dict]:
    """打开抖音视频页，从 aweme/detail 拿播放地址并下载。"""
    OUT.mkdir(parents=True, exist_ok=True)
    aweme = {"d": None}

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=True, user_agent=UA,
            viewport={"width": 1440, "height": 900},
            args=["--disable-blink-features=AutomationControlled"])
        pg = ctx.pages[0] if ctx.pages else ctx.new_page()

        def on_resp(r):
            if "aweme/detail" in r.url and aweme["d"] is None:
                try:
                    aweme["d"] = r.json()
                except Exception:  # noqa: BLE001
                    pass

        pg.on("response", on_resp)
        pg.goto(url, wait_until="domcontentloaded", timeout=60000)
        pg.wait_for_timeout(8000)

        d = aweme.get("d")
        if not d:
            raise RuntimeError("没拿到 aweme/detail，可能被风控或需要登录")
        w = d.get("aweme_detail") or d
        aid = w.get("aweme_id")
        v = w.get("video") or {}
        urls = (v.get("play_addr") or {}).get("url_list") or []
        if not urls:
            raise RuntimeError("没有 play_addr")
        meta = {
            "aweme_id": aid,
            "title": w.get("desc") or "",
            "author": (w.get("author") or {}).get("nickname") or "",
            "duration_ms": v.get("duration"),
            "stats": w.get("statistics") or {},
        }
        cover = ""
        try:
            cv = (v.get("cover") or {}).get("url_list") or []
            cover = cv[0] if cv else ""
        except Exception:
            cover = ""
        meta["cover"] = cover
        dest = OUT / f"{aid}.mp4"
        if dest.is_file() and dest.stat().st_size > 100_000:
            log(f"已存在，跳过下载：{dest.name} ({dest.stat().st_size/1048576:.1f} MB)")
        else:
            log("下载中…")
            r = ctx.request.get(urls[0], headers={"Referer": url}, timeout=180000)
            dest.write_bytes(r.body())
            log(f"已下载 {dest.name}  {dest.stat().st_size/1048576:.1f} MB")
        ctx.close()
    return dest, meta


def main() -> None:
    arg = sys.argv[1] if len(sys.argv) > 1 else "https://www.douyin.com/video/7708840069049699634"
    url = arg if arg.startswith("http") else f"https://www.douyin.com/video/{arg}"
    t_all = time.time()

    mp4, meta = fetch_video(url)
    log(f"标题：{meta['title'][:60]}")
    log(f"作者：{meta['author']}")

    work = mp4.with_suffix("")
    work.mkdir(exist_ok=True)
    (work / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    # 本地截首帧当封面：不依赖外链，也不会被防盗链挡住
    try:
        grab_frame(mp4, 0.5, work / "cover.jpg", width=360)
        log("封面已截取 cover.jpg")
    except Exception as e:
        log(f"封面截取失败：{e!r}")

    info = probe(mp4)
    log(f"时长 {info['duration_s']}s  分辨率 {info['width']}x{info['height']}  有音轨 {info['has_audio']}")

    log("抽音轨…")
    wav = extract_audio(mp4, work / "audio.wav")

    log("语音转写…")
    t0 = time.time()
    tr = transcribe(wav, mode=CFG.asr_mode)
    log(f"  转写完成 {time.time()-t0:.1f}s，{len(tr['segments'])} 句")
    for s in tr["segments"]:
        print(f"    [{s['start']:6.1f}-{s['end']:6.1f}] {s['text']}", flush=True)

    log("抽帧…")
    dur = float(info["duration_s"] or 1)
    every = max(1.0, dur / 16)
    frames = extract_frames(mp4, work / "frames", every_sec=every, max_frames=16, width=640)
    log(f"  {len(frames)} 帧，每 {every:.1f}s")

    payload = []
    for f in frames:
        payload.append({"t": f["t"],
                        "b64": "data:image/jpeg;base64," +
                               base64.b64encode(Path(f["path"]).read_bytes()).decode()})

    log("多模态拆解…")
    t0 = time.time()
    fw = flow.analyze_framework(tr, payload, info)
    log(f"  完成 {time.time()-t0:.1f}s")

    (work / "framework.json").write_text(
        json.dumps(fw, ensure_ascii=False, indent=2), encoding="utf-8")
    (work / "transcript.json").write_text(
        json.dumps(tr, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 60)
    print("框架 JSON")
    print("=" * 60)
    print(json.dumps(fw, ensure_ascii=False, indent=2))
    log(f"总耗时 {time.time()-t_all:.1f}s  产物目录 {work}")


if __name__ == "__main__":
    main()
