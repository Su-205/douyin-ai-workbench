"""打开抖店罗盘，等人扫码登录，保存登录态并抓一次榜单接口。

    .venv\\Scripts\\python.exe login.py

判定「登录成功」的条件（缺一不可，避免 SPA 还在跳转时误判）：
    1. 曾经出现过 /login
    2. 现在地址里没有 /login
    3. 页面上真的渲染出了表格行

登录成功后自动：保存 storage_state、抓榜单接口、保持窗口开着。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / ".browser-profile"
STATE = PROFILE / "storage_state.json"
CAPTURE = ROOT / "data" / "compass_capture.json"
TARGET = ("https://compass.jinritemai.com/shop/chance/merchandise-product-rank"
          "?rank_type=3&from_page=%2Fshop%2Fmerchandise-traffic")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")

GRABBED: list[dict] = []


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main() -> int:
    PROFILE.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=False, user_agent=UA,
            viewport=None,
            args=["--disable-blink-features=AutomationControlled",
                  "--start-maximized",
                  "--disable-features=IsolateOrigins,site-per-process"],
        )
        pg = ctx.pages[0] if ctx.pages else ctx.new_page()
        pg.set_default_timeout(20000)

        def on_resp(r):
            try:
                ct = (r.headers or {}).get("content-type", "").lower()
                if "json" not in ct or "compass.jinritemai.com" not in r.url:
                    return
                body = r.text()
                if len(body) < 300:
                    return
                GRABBED.append({"status": r.status, "url": r.url[:300],
                                "bytes": len(body), "body": body[:400000]})
            except Exception:  # noqa: BLE001
                pass

        pg.on("response", on_resp)

        try:
            pg.goto(TARGET, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:  # noqa: BLE001
            log(f"打开页面失败：{e!r}")

        log("=== 浏览器已打开。请在窗口里扫码登录 ===")
        log("    登录成功后我会自动保存登录态并抓榜单接口")

        deadline = time.time() + 900
        saw_login = False
        rows = 0
        last_note = 0.0

        while time.time() < deadline:
            time.sleep(2)
            try:
                url = pg.url
            except Exception:  # noqa: BLE001
                log("窗口已关闭，退出")
                return 1

            if "/login" in url:
                saw_login = True
            try:
                rows = pg.locator("table tbody tr").count()
            except Exception:  # noqa: BLE001
                rows = 0

            if saw_login and "/login" not in url and rows > 0:
                log(f"登录成功，表格已渲染 {rows} 行")
                break

            now = time.time()
            if now - last_note > 20:
                last_note = now
                left = int(deadline - now)
                log(f"等待中… 地址={'登录页' if '/login' in url else url[:60]}"
                    f" 表格行={rows} 已抓JSON={len(GRABBED)} 剩余{left}s")
        else:
            log("超时。窗口保留，你可以继续手动操作。")
            return 1

        # ---------------- 登录成功 ----------------
        try:
            ctx.storage_state(path=str(STATE))
            log(f"登录态已保存：{STATE}")
        except Exception as e:  # noqa: BLE001
            log(f"保存登录态失败：{e!r}")

        # 抓到的 JSON 里挑最像榜单的
        GRABBED.sort(key=lambda x: x["bytes"], reverse=True)
        CAPTURE.parent.mkdir(parents=True, exist_ok=True)
        CAPTURE.write_text(json.dumps(GRABBED[:8], ensure_ascii=False, indent=1),
                           encoding="utf-8")
        log(f"共抓 {len(GRABBED)} 个 JSON，前 6 个：")
        for g in GRABBED[:6]:
            top = ""
            try:
                js = json.loads(g["body"])
                if isinstance(js, dict):
                    top = ",".join(list(js.keys())[:8])
                    data = js.get("data")
                    if isinstance(data, dict):
                        top += " | data:" + ",".join(list(data.keys())[:8])
            except Exception:  # noqa: BLE001
                top = "(非 JSON 对象)"
            log(f"  {g['status']} {g['bytes']:>9}B  {g['url'][:100]}")
            log(f"       {top[:180]}")
        log(f"明细已存：{CAPTURE}")

        # 页面上看得见的东西
        try:
            log(f"页面表格行数：{pg.locator('table tbody tr').count()}")
            head = pg.inner_text("body")[:400].replace("\n", " | ")
            log(f"页面文字：{head}")
        except Exception:  # noqa: BLE001
            pass

        log("=== 窗口保持打开，可以继续查看。要结束就杀掉这个任务。===")
        while True:
            time.sleep(30)


if __name__ == "__main__":
    sys.exit(main())
