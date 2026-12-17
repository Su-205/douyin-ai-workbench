"""把 Avatar_Library 下的 md 导入数字人库。

用法：
    python tools/import_avatars.py                     # 默认 Avatar_Library/数字人信息.md
    python tools/import_avatars.py 路径.md --overwrite  # 覆盖同名角色
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent import avatars  # noqa: E402


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    md = Path(args[0]) if args else ROOT / "Avatar_Library" / "数字人信息.md"
    if not md.is_absolute():
        md = (ROOT / md).resolve()
    if not md.is_file():
        print(f"找不到 {md}")
        return 1

    rep = avatars.import_md(md, overwrite="--overwrite" in sys.argv)
    print(f"文档：{md}")
    print(f"新建 {len(rep['created'])} 个：{', '.join(rep['created']) or '—'}")
    print(f"更新 {len(rep['updated'])} 个：{', '.join(rep['updated']) or '—'}")
    print(f"跳过 {len(rep['skipped'])} 个（同名已存在，加 --overwrite 覆盖）")

    if rep["errors"]:
        print("\n错误（整段没导入）：")
        for e in rep["errors"]:
            print("  ✗", e)

    if rep["issues"]:
        print("\n待处理：")
        for name, items in rep["issues"].items():
            for it in items:
                print(f"  · {name}：{it}")

    print("\n当前库存：" + json.dumps(avatars.stats(), ensure_ascii=False))
    return 0 if not rep["errors"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
