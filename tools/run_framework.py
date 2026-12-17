"""拿一份拆解好的框架 md，直接用商品图出一整条片子。

用法：
    .venv\\Scripts\\python.exe tools\\run_framework.py data\\frameworks\\F20261204-shoe-insole.md ^
        --image data\\uploads\\shoe01_20261204_shoe.png --res 480p --aspect 9:16 --dry
    去掉 --dry 才真出片（会产生费用）。

框架 md 的格式就是分镜稿：每个镜头以「【镜头 N｜起-止秒】」开头，段内是
场景/构图/主体/动作/…/口播 这些字段。脚本按这个切段，逐镜提交 Seedance，
最后拼成一条 composed.mp4。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent import compose  # noqa: E402
from agent.flow import _b64_image  # noqa: E402

SHOT_RE = re.compile(r"【镜头\s*(\d+)\s*[｜|]\s*([\d.]+)\s*[-–~]\s*([\d.]+)\s*秒】")


def parse_framework(md: str) -> list[dict]:
    """把分镜稿切成 [{index, prompt, seconds}]。"""
    text = md.replace("\r\n", "\n").strip()
    hits = list(SHOT_RE.finditer(text))
    shots = []
    for i, m in enumerate(hits):
        start, end = m.end(), (hits[i + 1].start() if i + 1 < len(hits) else len(text))
        body = text[start:end].strip().strip("-").strip()
        seconds = float(m.group(3)) - float(m.group(2))
        shots.append({"index": int(m.group(1)), "prompt": body, "seconds": seconds})
    return shots


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("framework", help="框架 md 路径")
    ap.add_argument("--image", action="append", default=[], help="参考图，可重复")
    ap.add_argument("--res", default="480p", choices=["480p", "720p", "1080p"])
    ap.add_argument("--aspect", default="9:16")
    ap.add_argument("--dry", action="store_true", help="只出计划，不调用模型")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 镜（试水用）")
    args = ap.parse_args()

    md = Path(args.framework).read_text(encoding="utf-8")
    shots = parse_framework(md)
    if args.limit:
        shots = shots[:args.limit]
    if not shots:
        print("没从框架里切出镜头，检查「【镜头 N｜起-止秒】」格式")
        return 2

    refs = [b for b in (_b64_image(p) for p in args.image) if b]
    if args.image and not refs:
        print("参考图读不出来（>6MB 或不是图片）")
        return 2

    plan = compose.build_plan(shots, aspect=args.aspect, resolution=args.res)
    print(f"镜头 {plan['count']} 个 · 合计 {plan['total_seconds']}s · "
          f"{plan['resolution']} · {plan['aspect']} · 参考图 {len(refs)} 张")
    print("每镜秒数:", [s["seconds"] for s in plan["shots"]])
    for w in plan["warnings"]:
        print("  !", w)

    res = compose.run(plan, dry_run=args.dry, refs=refs,
                      on_progress=lambda m: print(m, flush=True))
    print(json.dumps({k: res.get(k) for k in ("status", "output", "refs", "work_dir")},
                     ensure_ascii=False, indent=1))
    for c in res["clips"]:
        print("clip", c.get("index"), c.get("status"), c.get("task_id") or "",
              (c.get("message") or "")[:80])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
