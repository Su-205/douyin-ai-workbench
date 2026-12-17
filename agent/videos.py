"""视频网址库：商品 → 视频链接，两级结构。

状态（只针对视频链接）：
  draft    待使用 —— 还没拆
  confirm  待确认 —— 框架已生成，等用户拍板
  used     已使用 —— 用户确认了，框架留下
  failed   失败   —— 拆挂了，可重试
  archived 已删除 —— 逻辑删除，任何列表都不显示

和框架库的分工：
  视频库管「原料」——一条视频拆一次就结束，不值得收藏
  框架库管「配方」——可反复复用，分待用/已用/优质
确认时框架留在框架库的待用池，视频链接转 used。两边状态独立。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

from .config import CFG

DB = CFG.data_dir / "videos.json"
_lock = threading.Lock()

STATUS = {
    "draft": "待使用",
    "confirm": "待确认",
    "used": "已使用",
    "failed": "失败",
    "archived": "已删除",
}
VISIBLE = ("draft", "confirm", "used", "failed")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load() -> dict:
    if not DB.is_file():
        return {"products": []}
    try:
        d = json.loads(DB.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"products": []}
    d.setdefault("products", [])
    return d


def _save(d: dict) -> None:
    DB.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def _find_product(d: dict, pid: str) -> dict | None:
    for p in d["products"]:
        if p.get("id") == pid:
            return p
    return None


def _find_video(d: dict, vid: str) -> tuple[dict | None, dict | None]:
    for p in d["products"]:
        for v in p.get("videos") or []:
            if v.get("video_id") == vid:
                return p, v
    return None, None


# ---------------------------------------------------------------------
# 写入
# ---------------------------------------------------------------------
def upsert_product(name: str, *, rank: int | None = None, price_band: str = "",
                   detail_url: str = "", compass_detail_url: str = "",
                   cover: str = "", product_id: str = "") -> dict:
    with _lock:
        d = _load()
        pid = product_id or ("p-" + str(abs(hash(name)) % 10**12))
        p = _find_product(d, pid)
        if not p:
            p = {"id": pid, "name": name, "videos": [], "created_at": _now()}
            d["products"].append(p)
        p.update({"name": name, "rank": rank, "price_band": price_band,
                  "detail_url": detail_url, "compass_detail_url": compass_detail_url,
                  "cover": cover, "updated_at": _now()})
        p.setdefault("videos", [])
        _save(d)
        return p


def add_video(product_id: str, video_id: str, url: str, title: str = "",
              cover: str = "", ref: str = "") -> dict | None:
    with _lock:
        d = _load()
        p = _find_product(d, product_id)
        if not p:
            return None
        for v in p["videos"]:
            if v.get("video_id") == video_id:
                if cover and not v.get("cover"):
                    v["cover"] = cover
                if title and not v.get("title"):
                    v["title"] = title
                _save(d)
                return v
        v = {"video_id": video_id, "url": url, "title": title, "cover": cover,
             "ref": ref, "status": "draft", "framework_id": "", "error": "",
             "created_at": _now(), "updated_at": _now()}
        p["videos"].append(v)
        _save(d)
        return v


def set_status(video_id: str, status: str, **fields) -> dict | None:
    with _lock:
        d = _load()
        _, v = _find_video(d, video_id)
        if not v:
            return None
        v["status"] = status
        v["updated_at"] = _now()
        for k, val in fields.items():
            if k in ("framework_id", "error", "title", "cover"):
                v[k] = val
        _save(d)
        return v


def confirm(video_id: str) -> dict | None:
    """用户拍板：框架留下，链接转已使用。"""
    return set_status(video_id, "used")


def discard(video_id: str) -> dict | None:
    """丢弃框架，链接退回待使用（可以换个法子重拆）。"""
    d = _load()
    _, v = _find_video(d, video_id)
    if not v:
        return None
    return set_status(video_id, "draft", framework_id="")


def delete_video(video_id: str) -> bool:
    with _lock:
        d = _load()
        for p in d["products"]:
            vids = p.get("videos") or []
            for i, v in enumerate(vids):
                if v.get("video_id") == video_id:
                    vids.pop(i)
                    p["updated_at"] = _now()
                    _save(d)
                    return True
    return False


def delete_product(product_id: str) -> int:
    """商品连同它下面的视频一起删。返回删掉的视频数。"""
    with _lock:
        d = _load()
        for i, p in enumerate(d["products"]):
            if p.get("id") == product_id:
                n = len(p.get("videos") or [])
                d["products"].pop(i)
                _save(d)
                return n
    return 0


# ---------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------
def list_products(status: str | None = None, q: str | None = None) -> list[dict]:
    d = _load()
    out = []
    for p in d["products"]:
        vids = [v for v in (p.get("videos") or [])
                if (v.get("status") or "draft") in VISIBLE]
        if status and status != "all":
            vids = [v for v in vids if v.get("status") == status]
        if q:
            blob = (p.get("name") or "") + " " + " ".join(
                (v.get("title") or "") for v in vids)
            if q.lower() not in blob.lower():
                continue
        if not vids:
            continue
        counts = {}
        for v in p.get("videos") or []:
            s = v.get("status") or "draft"
            if s in VISIBLE:
                counts[s] = counts.get(s, 0) + 1
        out.append({
            "id": p["id"], "name": p.get("name"), "rank": p.get("rank"),
            "price_band": p.get("price_band"), "cover": p.get("cover"),
            "detail_url": p.get("detail_url"),
            "compass_detail_url": p.get("compass_detail_url"),
            "counts": counts, "total": sum(counts.values()),
            "videos": vids,
        })
    out.sort(key=lambda x: (x.get("rank") or 99, x.get("name") or ""))
    return out


def get_product(product_id: str) -> dict | None:
    d = _load()
    p = _find_product(d, product_id)
    if not p:
        return None
    return p


def get_video(video_id: str) -> dict | None:
    d = _load()
    _, v = _find_video(d, video_id)
    return v


def stats() -> dict:
    d = _load()
    out = {k: 0 for k in STATUS}
    for p in d["products"]:
        for v in p.get("videos") or []:
            s = v.get("status") or "draft"
            out[s] = out.get(s, 0) + 1
    out["products"] = len([p for p in d["products"] if p.get("videos")])
    out["videos"] = sum(out.get(k, 0) for k in VISIBLE)
    return out


def import_links(path: Path | None = None) -> dict:
    """把 tools/fetch_video_links.py 的产物导入视频库（幂等）。"""
    src = path or (CFG.data_dir / "video_links.json")
    if not src.is_file():
        return {"ok": False, "error": f"找不到 {src}"}
    d = json.loads(src.read_text(encoding="utf-8"))
    added = 0
    for it in d.get("items") or []:
        if not it.get("links"):
            continue
        p = upsert_product(it.get("name") or "", rank=it.get("rank"),
                           price_band=it.get("price_band") or "",
                           detail_url=it.get("detail_url") or "",
                           compass_detail_url=it.get("compass_detail_url") or "",
                           cover=it.get("image") or "",
                           product_id=("p-" + str(it["product_id"]))
                           if it.get("product_id") else "")
        for k in it["links"]:
            if add_video(p["id"], k.get("video_id") or "", k.get("url") or "",
                         k.get("title") or ""):
                added += 1
    return {"ok": True, "added": added, "stats": stats()}
