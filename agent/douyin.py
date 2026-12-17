"""抖音视频：取元数据 + 下载 mp4。

play_addr 从页面自己的 aweme/detail 接口拿，不破解、不改参数。
"""
from __future__ import annotations

import time
from pathlib import Path

from .config import CFG

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")
PROFILE = CFG.data_dir.parent / ".browser-profile"
OUT = CFG.data_dir / "assets" / "douyin"


def download(url: str) -> tuple[Path, dict]:
    """打开视频页、拿播放地址、下载到 data/assets/douyin/<aweme_id>.mp4。"""
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    holder: dict = {}

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=True, user_agent=UA,
            viewport={"width": 1440, "height": 900},
            args=["--disable-blink-features=AutomationControlled"])
        pg = ctx.pages[0] if ctx.pages else ctx.new_page()

        def on_resp(r):
            if "aweme/detail" in r.url and "d" not in holder:
                try:
                    holder["d"] = r.json()
                except Exception:  # noqa: BLE001
                    pass

        pg.on("response", on_resp)
        pg.goto(url, wait_until="domcontentloaded", timeout=60000)
        pg.wait_for_timeout(8000)

        d = holder.get("d")
        if not d:
            ctx.close()
            raise RuntimeError("没拿到 aweme/detail，可能被风控")
        w = d.get("aweme_detail") or d
        aid = w.get("aweme_id")
        v = w.get("video") or {}
        urls = (v.get("play_addr") or {}).get("url_list") or []
        if not urls:
            ctx.close()
            raise RuntimeError("没有 play_addr")

        meta = {
            "aweme_id": aid,
            "title": w.get("desc") or "",
            "author": (w.get("author") or {}).get("nickname") or "",
            "duration_ms": v.get("duration"),
            "stats": w.get("statistics") or {},
        }
        dest = OUT / f"{aid}.mp4"
        if dest.is_file() and dest.stat().st_size > 100_000:
            ctx.close()
            return dest, meta

        r = ctx.request.get(urls[0], headers={"Referer": url}, timeout=180000)
        dest.write_bytes(r.body())
        ctx.close()
        return dest, meta


def cover(mp4: Path, work: Path) -> str:
    """截首帧当封面。"""
    from .media import grab_frame

    cv = work / "cover.jpg"
    if not cv.is_file():
        grab_frame(mp4, 0.5, cv, width=360)
    return str(cv)
