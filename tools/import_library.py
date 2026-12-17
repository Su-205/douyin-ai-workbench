"""把「素材库」目录下的商品资料导入系统素材库。

约定：**一个子文件夹 = 一个商品**，里面放图片 + 一份 md。

   素材库/
   ├─ 1/
   │  ├─ 7f93....png
   │  └─ 商品详情.md
   └─ 2/
      ├─ 主图.png
      └─ 商品详情.md

md 里字段随便写，冒号中英文都行、加不加 ** 都行：

    - **类型**：商品
    - **标题**：长毛绒保暖雪地靴鞋垫
    - **描述**：浅卡其色背景，双手展示毛绒鞋垫……
    - **生成这类图的提示词**：电商产品主图……

支持字段：类型 / 标题 / 图片 / 描述 / 提示词（生成这类图的提示词）/ 负面词 / 标签
- 没写「图片」时，自动用同一文件夹里的图片
- 没写「标题」时，用 ## 标题 或文件夹名
- 图片多于一张时自动拆成 标题-1 / 标题-2 …

用法：
    python tools/import_library.py                       # 扫 素材库/ 下所有 md
    python tools/import_library.py 素材库/3              # 只导入某个文件夹
    python tools/import_library.py --overwrite           # 覆盖同名素材
"""
from __future__ import annotations

import mimetypes
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent import library  # noqa: E402

DEFAULT_ROOT = ROOT / "素材库"

KIND_MAP = {
    "商品": "product", "product": "product",
    "场景": "scene", "scene": "scene",
    "ai生成": "generated", "ai 生成": "generated", "generated": "generated",
}
FIELDS = {
    "类型": "kind", "kind": "kind",
    "标题": "title", "title": "title",
    "描述": "description", "说明": "description", "description": "description",
    "提示词": "prompt", "生成提示词": "prompt", "生成这类图的提示词": "prompt",
    "prompt": "prompt",
    "负面词": "negative", "负向提示词": "negative", "negative": "negative",
    "标签": "tags", "tags": "tags",
}
IMAGE_KEYS = ("图片", "照片", "图", "image")
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")
MAX_IMAGES = 8

LINE_RE = re.compile(r"^[-*]\s*\**\s*([^*:：]{1,16}?)\s*\**\s*[:：]\s*(.*)$")


def _clean(v: str) -> str:
    return v.strip().rstrip("*").strip()


def folder_images(md_path: Path) -> list[Path]:
    return sorted(p for p in md_path.parent.iterdir()
                  if p.is_file() and p.suffix.lower() in IMG_EXT)


def parse_md(md_path: Path) -> tuple[list[dict], list[str]]:
    """一个 md 可能只有一个商品（字段式），也可能有多个 ## 小节。"""
    text = md_path.read_text(encoding="utf-8")
    errors: list[str] = []
    rows: list[dict] = []
    cur: dict | None = {"name": "", "images": [], "tags": []}   # 顶层默认小节

    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("# ") and not s.startswith("## "):
            continue
        if s.startswith("## "):
            if not cur["name"] and not any(k in cur for k in ("title",)):
                pass
            else:
                rows.append(cur)
            cur = {"name": s[3:].strip(), "images": [], "tags": []}
            continue
        m = LINE_RE.match(s)
        if not m:
            continue
        key, val = _clean(m.group(1)), _clean(m.group(2))
        if key in IMAGE_KEYS:
            cur["images"] += [x.strip() for x in val.split(",") if x.strip()]
            continue
        field = FIELDS.get(key) or FIELDS.get(key.lower())
        if not field:
            errors.append(f"{md_path.name}：未知字段「{key}」，已忽略")
            continue
        if field == "tags":
            cur["tags"] = [x.strip() for x in re.split(r"[,，、]", val) if x.strip()]
        else:
            cur[field] = val

    rows.append(cur)
    rows = [r for r in rows if r.get("title") or r["name"] or r["images"]]
    return rows, errors


def import_md(md_path: Path, *, overwrite: bool = False) -> dict:
    rows, errors = parse_md(md_path)
    base = md_path.parent
    imgs_in_dir = folder_images(md_path)
    existing = {m.get("title"): m for m in library.list_assets(limit=100000)}
    created, replaced, skipped, failed = [], [], [], []

    for r in rows:
        title = _clean(r.get("title") or r["name"] or base.name)
        if not title:
            failed.append(f"{md_path.name}：没有标题")
            continue

        imgs: list[Path] = []
        raws = [x for x in r["images"] if x][:MAX_IMAGES]
        if raws:
            for raw in raws:
                p = Path(raw)
                if not p.is_absolute():
                    p = (base / raw).resolve()
                if p.is_file():
                    imgs.append(p)
                else:
                    failed.append(f"「{title}」图片不存在：{p}")
        else:
            imgs = imgs_in_dir[:MAX_IMAGES]      # 没写就吃整个文件夹

        if not imgs:
            failed.append(f"「{title}」{base.name} 里没有图片")
            continue

        kind_raw = (r.get("kind") or "商品").strip().lower().replace(" ", "")
        kind = KIND_MAP.get(kind_raw) or KIND_MAP.get((r.get("kind") or "").strip()) or "product"

        for i, src in enumerate(imgs, 1):
            one_title = title if len(imgs) == 1 else f"{title}-{i}"
            was_replaced = False
            if one_title in existing:
                if not overwrite:
                    skipped.append(one_title)
                    continue
                library.delete(existing[one_title]["id"])
                was_replaced = True

            ctype = mimetypes.guess_type(src.name)[0] or "image/png"
            try:
                meta = library.add(
                    src.read_bytes(), ctype,
                    title=one_title,
                    description=r.get("description") or "",
                    prompt=r.get("prompt") or "",
                    negative=r.get("negative") or "文字, 水印, 变形",
                    kind=kind, tags=r.get("tags") or [], source="upload")
            except Exception as e:  # noqa: BLE001
                failed.append(f"「{one_title}」导入失败：{e}")
                continue
            line = f"{one_title}（{meta['width']}×{meta['height']}）"
            (replaced if was_replaced else created).append(line)

    return {"ok": not failed, "created": created, "replaced": replaced,
            "skipped": skipped, "failed": failed, "errors": errors}


def collect_md(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    return sorted(p for p in target.rglob("*.md") if p.is_file())


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    target = Path(args[0]) if args else DEFAULT_ROOT
    if not target.is_absolute():
        target = (ROOT / target).resolve()
    if not target.exists():
        print(f"找不到 {target}")
        return 1

    mds = collect_md(target)
    if not mds:
        print(f"{target} 下没有 md 文件")
        return 1

    total = {"created": [], "replaced": [], "skipped": [], "failed": [], "errors": []}
    for md in mds:
        rep = import_md(md, overwrite="--overwrite" in sys.argv)
        for k in total:
            total[k] += rep[k]

    print(f"扫描 {target}")
    print(f"  新建 {len(total['created'])} 条：{', '.join(total['created']) or '—'}")
    if total["replaced"]:
        print(f"  覆盖 {len(total['replaced'])} 条：{', '.join(total['replaced'])}")
    if total["skipped"]:
        print(f"  跳过 {len(total['skipped'])} 条（同名已存在，加 --overwrite 覆盖）")
    for e in total["errors"]:
        print("  ! ", e)
    for f in total["failed"]:
        print("  ✗", f)
    print("\n当前素材库：" + str(library.stats()))
    return 0 if not total["failed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
