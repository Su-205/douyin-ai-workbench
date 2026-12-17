"""Seedance 自检：验证 .env 里的 ARK_API_KEY 能不能真正跑通出片。

用法：
    .venv\\Scripts\\python.exe tools\\test_seedance.py          # 只探测鉴权，不花钱
    .venv\\Scripts\\python.exe tools\\test_seedance.py --run    # 真提交一条短片，轮询并下载

--run 会真实消耗额度（一条 5 秒 720p 短片，费用很低），只在需要验收时用。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.config import CFG                      # noqa: E402
from agent.providers import SeedanceClient, ShotRequest  # noqa: E402


def mask(s: str) -> str:
    return (s[:8] + "…" + s[-4:]) if len(s) > 14 else ("已配置" if s else "未配置")


def probe_auth() -> tuple[bool, str]:
    """用一个不存在的任务 id 探活：401/403 说明 Key 不对，其余说明鉴权通过。"""
    import urllib.error
    import urllib.request

    url = CFG.ark_base.rstrip("/") + "/contents/generations/tasks/probe-not-exist"
    req = urllib.request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer " + CFG.ark_key)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return True, f"HTTP {r.status}（鉴权通过）"
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:200]
        if e.code in (401, 403):
            return False, f"HTTP {e.code} 鉴权失败：{body}"
        return True, f"HTTP {e.code}（鉴权通过，任务不存在属正常）：{body}"
    except Exception as e:  # noqa: BLE001
        return False, f"网络异常：{e!r}"


def run_one() -> int:
    cli = SeedanceClient()
    req = ShotRequest(
        shot_id="selftest",
        prompt="竖屏特写：一只手把白色陶瓷杯放在木桌上，晨光从左侧打进来，"
               "镜头缓慢推进，背景虚化，真实质感",
        duration_s=5,
        resolution="720p",
        aspect="9:16",
    )
    print("提交任务…")
    t0 = time.time()
    job_id = cli.submit_shot(req)
    print(f"  task_id = {job_id}")

    last = ""
    while time.time() - t0 < 600:
        res = cli.poll_shot(job_id)
        line = f"  [{int(time.time() - t0):3d}s] {res.status}"
        if res.message:
            line += f" {res.error_code}: {res.message}"
        if line != last:
            print(line, flush=True)
            last = line
        if res.status in ("ready", "failed"):
            if res.status == "ready":
                p = Path(res.path)
                print(f"成功：{p}（{p.stat().st_size / 1024:.0f} KB）")
                return 0
            print(f"失败：{res.error_code} {res.message}")
            return 1
        time.sleep(8)
    print("超时：10 分钟内没出片")
    return 2


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true", help="真提交一条 5 秒短片（会产生费用）")
    args = ap.parse_args()

    print(f"ARK_BASE  = {CFG.ark_base}")
    print(f"ARK_MODEL = {CFG.ark_model}")
    print(f"ARK_KEY   = {mask(CFG.ark_key)}")
    ok, msg = probe_auth()
    print(f"鉴权探测  = {'OK' if ok else 'FAIL'} —— {msg}")
    if not ok or not args.run:
        return 0 if ok else 1
    return run_one()


if __name__ == "__main__":
    raise SystemExit(main())
