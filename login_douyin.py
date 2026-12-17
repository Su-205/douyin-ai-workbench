"""打开抖音页面等扫码登录，成功后保存登录态。

    .venv\\Scripts\\python.exe login_douyin.py

判定方式：页面上的登录弹窗消失（比查 cookie 可靠——游客也会带 sid_guard）。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / ".browser-profile"
STATE = PROFILE / "storage_state.json"
TARGET = "https://www.douyin.com/video/7708840069049699634"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")

MODAL_MARKS = ("登录后免费畅享", "扫码登录", "验证码登录", "密码登录")


def log(m: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def modal_shown(pg) -> bool:
    """页面上还挂着登录弹窗吗。"""
    try:
        txt = pg.inner_text("body")
    except Exception:  # noqa: BLE001
        return True
    return any(k in txt for k in MODAL_MARKS)


def logged_markers(pg) -> str:
    """登录后才有的一些标志，用来双向确认。"""
    try:
        txt = pg.inner_text("body")
    except Exception:  # noqa: BLE001
        return ""
    hits = []
    for k in ("我的", "发布视频", "消息", "退出登录", "个人主页"):
        if k in txt:
            hits.append(k)
    return ",".join(hits)


with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        str(PROFILE), channel="chrome", headless=False, user_agent=UA,
        viewport=None,
        args=["--disable-blink-features=AutomationControlled", "--start-maximized"])
    pg = ctx.pages[0] if ctx.pages else ctx.new_page()
    pg.set_default_timeout(30000)

    try:
        pg.goto(TARGET, wait_until="domcontentloaded", timeout=60000)
    except Exception as e:  # noqa: BLE001
        log(f"打开页面出错：{e!r}")

    pg.wait_for_timeout(5000)
    log("=== 浏览器已打开，请扫码登录 ===")
    log("    如果没看到二维码，点窗口右上角「登录」")
    log(f"    当前弹窗状态：{'有登录弹窗' if modal_shown(pg) else '无弹窗（可能已登录）'}")

    deadline = time.time() + 600
    last = 0.0
    ok = False
    while time.time() < deadline:
        pg.wait_for_timeout(2000)
        if not modal_shown(pg):
            # 再等两秒确认不是渲染中
            pg.wait_for_timeout(2000)
            if not modal_shown(pg):
                ok = True
                break
        now = time.time()
        if now - last > 30:
            last = now
            log(f"等待扫码… 剩余 {int(deadline - now)}s")

    if not ok:
        log("超时未检测到登录。窗口保留，你可以继续操作。")
        sys.exit(1)

    log(f"登录弹窗已消失，页面标志：{logged_markers(pg) or '(无)'}")

    try:
        ctx.storage_state(path=str(STATE))
        log(f"登录态已保存：{STATE}")
    except Exception as e:  # noqa: BLE001
        log(f"保存失败：{e!r}")

    # 验证：刷新后弹窗是否还回来
    try:
        pg.reload(wait_until="domcontentloaded", timeout=60000)
        pg.wait_for_timeout(6000)
        again = modal_shown(pg)
        log(f"刷新后登录弹窗：{'又出现了（登录态没生效）' if again else '没有再出现（登录成功）'}")
    except Exception as e:  # noqa: BLE001
        log(f"刷新验证失败：{e!r}")

    log("=== 窗口保持打开。要关掉就杀掉这个任务。===")
    while True:
        time.sleep(30)
