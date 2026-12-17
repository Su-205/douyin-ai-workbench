"""用已保存的登录态打开罗盘商品榜单页，窗口留在桌面上。

    .venv\\Scripts\\python.exe open_rank.py

不给登录检测，直接打开。如果登录态失效会打印提示。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / ".browser-profile"
TARGET = ("https://compass.jinritemai.com/shop/chance/merchandise-product-rank"
          "?rank_type=3&from_page=%2Fshop%2Fmerchandise-traffic")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")


def log(m: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        str(PROFILE), channel="chrome", headless=False, user_agent=UA,
        viewport=None,
        args=["--disable-blink-features=AutomationControlled",
              "--start-maximized"],
    )
    pg = ctx.pages[0] if ctx.pages else ctx.new_page()
    pg.set_default_timeout(30000)

    pg.goto(TARGET, wait_until="domcontentloaded", timeout=60000)
    time.sleep(4)

    log(f"地址：{pg.url[:110]}")
    if "/login" in pg.url:
        log(">>> 登录态已失效，需要重新扫码")
    else:
        for _ in range(15):
            try:
                n = pg.locator("table tbody tr").count()
            except Exception:  # noqa: BLE001
                n = 0
            if n > 0:
                break
            time.sleep(1.5)
        n = pg.locator("table tbody tr").count()
        log(f"表格行数：{n}")
        try:
            log("页面标题：" + pg.title())
        except Exception:  # noqa: BLE001
            pass
        if n:
            try:
                heads = pg.eval_on_selector_all(
                    "table thead th", "els => els.map(e => e.innerText.trim()).filter(Boolean)")
                log("表头：" + " / ".join(heads[:10]))
            except Exception:  # noqa: BLE001
                pass

    # 可选：点开某个榜单 tab
    import sys as _sys
    if len(_sys.argv) > 1:
        tab = _sys.argv[1]
        try:
            pg.get_by_text(tab, exact=True).first.click()
            pg.wait_for_timeout(5000)
            log(f"已切到「{tab}」")
            rows = pg.eval_on_selector_all("table tbody tr", """els => els.map(tr => {
                const tds=[...tr.querySelectorAll('td')];
                if (tds.length < 8) return null;
                const lines = tds[1].innerText.split('\\n').map(s=>s.trim()).filter(Boolean);
                return lines[0] || '';
            }).filter(Boolean)""")
            rows = [r for r in rows if r not in ("商品信息", "商品", "排名")]
            for i, n in enumerate(rows[:10], 1):
                log(f"  {i:>2}. {n[:46]}")
        except Exception as e:  # noqa: BLE001
            log(f"切 tab 失败：{e!r}")

    log("=== 窗口已打开，保持不动。要关掉就杀掉这个任务。===")
    try:
        while True:
            time.sleep(30)
    except KeyboardInterrupt:
        sys.exit(0)
