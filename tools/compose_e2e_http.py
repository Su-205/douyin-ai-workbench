"""端到端验收：模拟前端那一串点击（上传素材 → 生成分镜 → 成片合成），全部走 HTTP。

用 VIDEO_PROVIDER=fake，所以出片是本地 ffmpeg 占位片，不调用 Seedance、不花钱。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:7860"
IMG = Path("data/uploads/shoe01_20261204_shoe.png")


def post_json(path: str, payload: dict, timeout: int = 600) -> dict:
    req = urllib.request.Request(BASE + path,
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def post_file(path: str, query: dict, raw: bytes, timeout: int = 120) -> dict:
    req = urllib.request.Request(BASE + path + "?" + urllib.parse.urlencode(query),
                                 data=raw, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


print("1) 上传素材")
up = post_file("/api/upload", {"slot": "product", "name": IMG.name}, IMG.read_bytes())
print("   ->", json.dumps(up, ensure_ascii=False)[:200])
uid = up.get("id") or up.get("ref")
assert uid, "上传没拿到素材 id"

print("2) 生成分镜（走文本模型，不碰 Seedance）")
sb = post_json("/api/storyboard", {
    "mode": "no_model",
    "assets": {"product": [uid]},
    "requirements": "突出这双蓝白球鞋的清爽配色与厚底，镜头轻快，竖屏",
})
shots = sb.get("shots") or []
print(f"   -> {len(shots)} 个镜头，用时 {sb.get('ms')}ms")
for s in shots:
    print(f"      · {s.get('duration_s')}s {str(s.get('prompt'))[:44]}…")
assert shots, "没生成出镜头"

print("3) 成片合成（出片引擎 = fake）")
cp = post_json("/api/compose/run", {
    "dry_run": False,
    "aspect": "9:16",
    "resolution": "480p",
    "mode": "no_model",
    "assets": {"product": [uid]},
    "shots": [{"index": i + 1, "prompt": s.get("prompt", ""),
               "seconds": s.get("duration_s") or 4,
               "text": s.get("name", "")} for i, s in enumerate(shots)],
})
print("   -> status =", cp.get("status"), "| provider =", cp.get("provider"),
      "| refs =", cp.get("refs"))
out = cp.get("output")
print("   -> output =", out)
if out and Path(out).is_file():
    p = Path(out)
    print(f"   -> 文件存在：{p.stat().st_size/1024/1024:.2f} MB")
for c in cp.get("clips") or []:
    print("      clip", c.get("index"), c.get("status"), c.get("error") or "")
