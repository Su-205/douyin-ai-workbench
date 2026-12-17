"""数字人库：官方虚拟人像（asset://）的本地档案。

一个角色（AV-xxxx）= 一组「素材」，每个素材是一份具体妆造/景别的 asset。
图片只给人看，出片只认 asset_uri —— 两者不要混。

数据来源：Avatar_Library/*.md（人手写）+ 图片，由 tools/import_avatars.py 导入。
"""
from __future__ import annotations

import json
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path

from .config import CFG

AV_DIR = CFG.data_dir / "avatars"
AV_DIR.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()

ASSET_RE = re.compile(r"^asset-\d{14}-[a-z0-9]+$")
GROUP_RE = re.compile(r"^group-\d{14}-[a-z0-9]+$")
PHOTO_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")

# md 里允许出现的字段名 → 内部字段名
FIELD_ALIASES = {
    "asset_id": "asset_id", "asset_uri": "asset_uri", "group_id": "group_id",
    "人物标签": "tags", "标签": "tags",
    "人物小传": "persona", "小传": "persona", "人设": "persona",
    "妆造": "costume", "服装": "costume",
    "性别": "gender", "年龄段": "age_range", "年龄": "age_range",
    "身材": "body", "备注": "note", "来源": "source",
}


# ---------------------------------------------------------------------
# 读写
# ---------------------------------------------------------------------
def _next_id() -> str:
    day = datetime.now().strftime("%Y%m%d")
    existing = {p.stem for p in AV_DIR.glob(f"AV{day}-*.json")}
    n = len(existing) + 1
    while f"AV{day}-{n:04d}" in existing:
        n += 1
    return f"AV{day}-{n:04d}"


def _path(aid: str) -> Path:
    return AV_DIR / f"{aid}.json"


def save(rec: dict) -> dict:
    with _lock:
        rec.setdefault("id", _next_id())
        rec.setdefault("created_at", datetime.now().isoformat(timespec="seconds"))
        _path(rec["id"]).write_text(
            json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        return rec


def get(aid: str) -> dict | None:
    p = _path(aid)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def list_avatars(q: str | None = None) -> list[dict]:
    rows = []
    for p in AV_DIR.glob("*.json"):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if q:
            blob = " ".join([rec.get("name", ""), rec.get("persona", ""),
                             rec.get("costume", ""),
                             " ".join(rec.get("tags") or []),
                             " ".join(a.get("asset_id", "") for a in rec.get("assets") or [])
                             ]).lower()
            if q.lower() not in blob:
                continue
        rows.append(rec)
    rows.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return rows


def image_path(rec: dict, asset: dict) -> Path | None:
    name = asset.get("photo") or ""
    if not name:
        return None
    p = AV_DIR / name
    return p if p.is_file() else None


def stats() -> dict:
    rows = list_avatars()
    return {
        "characters": len(rows),
        "assets": sum(len(r.get("assets") or []) for r in rows),
        "with_image": sum(1 for r in rows for a in (r.get("assets") or [])
                          if a.get("photo")),
    }


# ---------------------------------------------------------------------
# md 解析
# ---------------------------------------------------------------------
def _split_asset_line(line: str) -> list[str]:
    return [x.strip() for x in re.split(r"[|｜]", line) if x.strip()]


def parse_md(md_path: Path) -> tuple[list[dict], list[str]]:
    """把 md 解析成角色列表。返回 (rows, errors)。

    rows[i] = {name, tags, persona, costume, group_id, assets:[{asset_id, photo_raw, shot}]}
    """
    md_path = Path(md_path)
    text = md_path.read_text(encoding="utf-8")
    errors: list[str] = []
    rows: list[dict] = []
    cur: dict | None = None
    mode = "fields"

    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("# ") and not s.startswith("## "):
            continue
        if s.startswith("## "):
            cur = {"name": s[3:].strip(), "tags": [], "assets": [],
                   "photo_raws": [], "line": 0}
            rows.append(cur)
            mode = "fields"
            continue
        if cur is None:
            continue
        if s.rstrip("：:") == "素材":
            mode = "assets"
            continue
        if not (s.startswith("- ") or s.startswith("* ")):
            continue
        body = s[2:].strip()

        if mode == "assets":
            parts = _split_asset_line(body)
            if not parts:
                continue
            cur["assets"].append({
                "asset_id": parts[0],
                "photo_raw": parts[1] if len(parts) > 1 else "",
                "shot": parts[2] if len(parts) > 2 else "",
            })
            continue

        m = re.match(r"^([^:：]{1,12})[:：]\s*(.*)$", body)
        if not m:
            continue
        key, val = m.group(1).strip(), m.group(2).strip()
        if key in ("图片", "照片"):
            cur["photo_raws"] += [x.strip() for x in val.split(",") if x.strip()]
            continue
        field = FIELD_ALIASES.get(key)
        if not field:
            if val and not key.startswith("下一个"):
                errors.append(f"「{cur['name']}」有未知字段「{key}」，已忽略")
            continue
        if field == "tags":
            cur["tags"] = [x.strip() for x in re.split(r"[,，、]", val) if x.strip()]
        else:
            cur[field] = val

    # ---- 老格式兼容：只有一个 asset_id + 多张图 ----
    for r in rows:
        if not r["assets"] and r.get("asset_id"):
            r["assets"].append({"asset_id": r.pop("asset_id"),
                                "photo_raw": "", "shot": ""})
            r.pop("asset_id", None)
        if r["assets"] and r.get("photo_raws"):
            if len(r["photo_raws"]) == len(r["assets"]):
                for a, p in zip(r["assets"], r["photo_raws"]):
                    a["photo_raw"] = p
            elif len(r["assets"]) == 1:
                r["assets"][0]["photo_raw"] = r["photo_raws"][0]
            else:
                errors.append(
                    f"「{r['name']}」有 {len(r['assets'])} 个 asset 但 {len(r['photo_raws'])} 张图，"
                    f"对不上；请改用「素材：」逐行写 `asset ID | 图片 | 景别`")
    return rows, errors


def import_md(md_path: Path, *, overwrite: bool = False) -> dict:
    """解析 md → 复制图片 → 写 data/avatars/*.json。返回报告。"""
    md_path = Path(md_path)
    rows, errors = parse_md(md_path)
    base = md_path.parent
    existing = {r.get("name"): r for r in list_avatars()}
    created, updated, skipped = [], [], []

    for r in rows:
        name = r["name"]
        if not name or name.startswith("下一个"):
            continue
        issues: list[str] = []
        if name in existing and not overwrite:
            skipped.append(name)
            continue

        assets = []
        for i, a in enumerate(r["assets"], start=1):
            aid = (a.get("asset_id") or "").strip()
            if not ASSET_RE.match(aid):
                issues.append(f"asset ID 格式不对：{aid or '（空）'}")
            assets.append({
                "asset_id": aid,
                "asset_uri": f"asset://{aid}" if ASSET_RE.match(aid) else "",
                "shot": (a.get("shot") or "").strip(),
                "photo": "",
                "photo_source": (a.get("photo_raw") or "").strip(),
                "width": 0, "height": 0,
            })

        if not assets:
            errors.append(f"「{name}」没有任何素材，跳过")
            continue

        gid = (r.get("group_id") or "").strip()
        if gid and not GROUP_RE.match(gid):
            issues.append(f"group ID 格式不对：{gid}")

        rec = {
            "id": existing[name]["id"] if name in existing else _next_id(),
            "name": name,
            "tags": r.get("tags") or [],            "persona": r.get("persona") or "",
            "costume": r.get("costume") or "",
            "gender": r.get("gender") or "",
            "age_range": r.get("age_range") or "",
            "body": r.get("body") or "",
            "note": r.get("note") or "",
            "group_id": gid,
            "source": r.get("source") or "官方预置库",
            "assets": assets,
            "status": "active",
            "last_verified_at": None,
            "issues": issues,
        }

        # 覆盖导入时保留原始建档时间，否则每次重跑都会把排序打乱
        if name in existing and existing[name].get("created_at"):
            rec["created_at"] = existing[name]["created_at"]

        # 复制图片
        for i, a in enumerate(rec["assets"], start=1):
            src_raw = a.pop("photo_source", "")
            if not src_raw:
                issues.append(f"{a['asset_id'] or '素材'} 没有图片")
                continue
            src = Path(src_raw)
            if not src.is_absolute():
                src = (base / src_raw).resolve()
            if not src.is_file():
                issues.append(f"图片不存在：{src}")
                continue
            # 按真实编码决定扩展名：截图常被存成 xxx.png 但内容其实是 JPEG
            fmt, size = "", (0, 0)
            try:
                from PIL import Image
                with Image.open(src) as im:
                    fmt = (im.format or "").lower()
                    size = im.size
            except Exception:  # noqa: BLE001
                pass
            ext = {"jpeg": ".jpg", "png": ".png", "webp": ".webp",
                   "gif": ".gif"}.get(fmt) or (
                src.suffix.lower() if src.suffix.lower() in PHOTO_EXT else ".png")
            for old in AV_DIR.glob(f"{rec['id']}-{i}.*"):
                old.unlink(missing_ok=True)
            dst = AV_DIR / f"{rec['id']}-{i}{ext}"
            shutil.copyfile(src, dst)
            a["photo"] = dst.name
            a["width"], a["height"] = size

        rec["issues"] = issues
        save(rec)
        (updated if name in existing else created).append(name)

    return {
        "ok": not errors,
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "issues": {r["name"]: r["issues"] for r in list_avatars() if r.get("issues")},
    }
