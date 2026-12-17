"""素材库：模特图 / 商品图 / 场景图 / AI 生成图。

一张素材 = 一个图片文件 + 一个同名 json 元数据。
元数据里必须有「描述」和「提示词」，因为这是复用时的核心资产：
光有图没法再生成，有提示词才能复制出同一类风格。
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path

from .config import CFG

LIB_DIR = CFG.data_dir / "library"
LIB_DIR.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()

KINDS = {
    "product": "商品",
    "scene": "场景",
    "generated": "AI 生成",
}
# 模特照片不再进素材库 —— 出片用官方数字人（见 avatars.py）。
# 老数据里 kind=model 的记录留在磁盘上，但列表里不再显示。
LEGACY_HIDDEN = ("model",)
EXT_BY_CTYPE = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg",
    "image/webp": ".webp", "image/gif": ".gif",
}


def _next_id() -> str:
    day = datetime.now().strftime("%Y%m%d")
    existing = {p.stem.split("_")[0] for p in LIB_DIR.glob("A" + day + "-*.json")}
    n = len(existing) + 1
    while f"A{day}-{n:04d}" in existing:
        n += 1
    return f"A{day}-{n:04d}"


def _meta_path(aid: str) -> Path:
    return LIB_DIR / f"{aid}.json"


def _find_file(aid: str) -> Path | None:
    for p in LIB_DIR.glob(f"{aid}.*"):
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            return p
    return None


def add(image_bytes: bytes, content_type: str, *,
        title: str, description: str = "", prompt: str = "",
        negative: str = "", kind: str = "product", tags: list[str] | None = None,
        uploader: dict | None = None, source: str = "upload",
        model: str = "", ref_ids: list[str] | None = None,
        width: int = 0, height: int = 0) -> dict:
    if kind not in KINDS:
        kind = "product"
    with _lock:
        aid = _next_id()
        ext = EXT_BY_CTYPE.get((content_type or "").split(";")[0].strip(), ".png")
        img = LIB_DIR / f"{aid}{ext}"
        img.write_bytes(image_bytes)

        if not width or not height:
            try:
                import io

                from PIL import Image

                with Image.open(io.BytesIO(image_bytes)) as im:
                    width, height = im.size
            except Exception:  # noqa: BLE001
                width = height = 0

        meta = {
            "id": aid,
            "kind": kind,
            "kind_cn": KINDS[kind],
            "title": (title or "未命名").strip()[:80],
            "description": (description or "").strip()[:600],
            "prompt": (prompt or "").strip()[:2000],
            "negative": (negative or "").strip()[:300],
            "tags": [t.strip() for t in (tags or []) if t and t.strip()][:12],
            "file": img.name,
            "bytes": len(image_bytes),
            "width": width,
            "height": height,
            "uploader": uploader or {"user_id": "local", "name": "本机", "dept": "-"},
            "source": source,              # upload | ai | demo
            "model": model,
            "ref_ids": ref_ids or [],
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        _meta_path(aid).write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
        return meta


def get(aid: str) -> dict | None:
    p = _meta_path(aid)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def image_path(aid: str) -> Path | None:
    m = get(aid)
    if not m:
        return None
    p = LIB_DIR / m["file"]
    return p if p.is_file() else None


def delete(aid: str) -> bool:
    """删一条素材：元数据 + 图片文件一起删，不可恢复。"""
    with _lock:
        meta = get(aid)
        if not meta:
            return False
        p = LIB_DIR / (meta.get("file") or "")
        if p.is_file():
            p.unlink(missing_ok=True)
        _meta_path(aid).unlink(missing_ok=True)
        return True


def list_assets(kind: str | None = None, q: str | None = None,
                limit: int = 200) -> list[dict]:
    rows = []
    for p in LIB_DIR.glob("*.json"):
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if kind and m.get("kind") != kind:
            continue
        if not kind and m.get("kind") in LEGACY_HIDDEN:
            continue
        if q:
            blob = " ".join([m.get("title", ""), m.get("description", ""),
                             m.get("prompt", ""), " ".join(m.get("tags") or [])]).lower()
            if q.lower() not in blob:
                continue
        rows.append(m)
    rows.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return rows[:limit]


def stats() -> dict:
    rows = list_assets(limit=100000)
    by = {}
    for m in rows:
        by[m.get("kind_cn") or m.get("kind")] = by.get(m.get("kind_cn") or m.get("kind"), 0) + 1
    return {"total": len(rows), "by_kind": by}


def pick_mix(n_model: int = 2, n_prod: int = 4,
             exclude: list[str] | None = None) -> dict:
    """随机抽一批商品图（模特改由数字人库提供，见 server.build_ref_pick）。"""
    import random

    ex = set(exclude or [])
    prods = [m for m in list_assets(limit=100000)
             if m["id"] not in ex and m.get("kind") in ("product", "generated")]
    random.shuffle(prods)
    picked = prods[:n_prod]
    return {
        "items": picked,
        "want": {"model": 0, "product": n_prod},
        "got": {"model": 0, "product": len(picked)},
        "short": len(picked) < n_prod,
    }


def slug(s: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fa5-]+", "_", s)[:40]
