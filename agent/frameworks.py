"""框架库：三态生命周期管理。

状态：
  draft    待使用 —— 刚拆出来，还没拿去生成过
  used     已使用 —— 生成过一次，从待用列表掉出来
  premium  优质库 —— 人工精选，可反复复用
  archived 已归档 —— 逻辑删除，任何列表都不显示，但审计还能追

流转：
  draft  --生成-->  used  --入库-->  premium
    |                 |                |
    +------归档-------+----移除--------+--> used/draft

「移除」不是删除：从优质库移出，用过的回 used、没用过的回 draft。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

from .config import CFG

FW_DIR = CFG.data_dir / "frameworks"
FW_DIR.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()

STATUS = {
    "draft": "待使用",
    "used": "已使用",
    "premium": "优质库",
    "archived": "已归档",
}
VISIBLE = ("draft", "used", "premium")


def _next_id() -> str:
    day = datetime.now().strftime("%Y%m%d")
    n = len(list(FW_DIR.glob(f"F{day}-*.json"))) + 1
    return f"F{day}-{n:04d}"


def _norm(rec: dict) -> dict:
    """兼容老数据：缺 status/uses 的一律当 draft。"""
    rec.setdefault("status", "draft")
    rec.setdefault("uses", 0)
    rec.setdefault("last_used_at", None)
    rec.setdefault("used_for", [])
    if rec["status"] not in STATUS:
        rec["status"] = "draft"
    return rec


def _prompt_shots(fw: dict) -> int:
    """新框架的镜头数以成品逐镜提示词为准，老数据回退 structure。"""
    p = str(fw.get("seedance_prompt") or "").strip()
    if p:
        from .compose import parse_storyboard

        try:
            return int(parse_storyboard(p)["count"])
        except ValueError:
            pass
    return len(fw.get("structure") or [])


def save(framework: dict, *, source_video: str = "", task_id: str = "",
         uploader: dict | None = None, model: str = "",
         status: str = "draft", product: str = "") -> dict:
    with _lock:
        fid = _next_id()
        rec = _norm({
            "id": fid,
            "title": _make_title(framework, source_video),
            "hook_type": (framework.get("hook") or {}).get("type") or "",
            "segments": _prompt_shots(framework),
            "duration_hint": _duration_hint(framework),
            "framework": framework,
            "source_video": source_video,
            "product": product,
            "task_id": task_id,
            "model": model,
            "uploader": uploader or {"user_id": "local", "name": "本机", "dept": "-"},
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "status": status,
        })
        _write(rec)
        return rec


def _write(rec: dict) -> None:
    (FW_DIR / f"{rec['id']}.json").write_text(
        json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")


def _make_title(fw: dict, source_video: str) -> str:
    hook = (fw.get("hook") or {}).get("type") or "视频"
    segs = _prompt_shots(fw)
    name = Path(source_video).stem if source_video else "未命名"
    return f"{hook} · {segs} 段 · {name}"[:80]


def _duration_hint(fw: dict) -> str:
    st = fw.get("structure") or []
    if not st:
        return ""
    try:
        end = max(float(s.get("end") or 0) for s in st)
        return f"{round(end, 1)}s"
    except Exception:  # noqa: BLE001
        return ""


def update_framework(fid: str, framework: dict, *, model: str = "") -> dict | None:
    """旧框架格式升级：保留 id/状态/使用记录，只替换分析内容。"""
    with _lock:
        rec = get(fid)
        if not rec:
            return None
        rec.update({
            "title": _make_title(framework, rec.get("source_video") or ""),
            "hook_type": (framework.get("hook") or {}).get("type") or "",
            "segments": _prompt_shots(framework),
            "duration_hint": _duration_hint(framework),
            "framework": framework,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        })
        if model:
            rec["model"] = model
        _write(rec)
        return rec


def list_frameworks(q: str | None = None, status: str | None = None,
                    sort: str = "new", limit: int = 300) -> list[dict]:
    rows = []
    for p in FW_DIR.glob("*.json"):
        try:
            rec = _norm(json.loads(p.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
        if rec["status"] not in VISIBLE:
            continue
        if status and status != "all" and rec["status"] != status:
            continue
        if q:
            blob = json.dumps(rec, ensure_ascii=False).lower()
            if q.lower() not in blob:
                continue
        rows.append(rec)

    if sort == "uses":
        rows.sort(key=lambda x: (x.get("uses") or 0, x.get("created_at") or ""),
                  reverse=True)
    elif sort == "old":
        rows.sort(key=lambda x: x.get("created_at") or "")
    else:
        rows.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return rows[:limit]


def find_by_source(source_video: str) -> dict | None:
    """按源视频找已有框架（避免同一视频重复拆出多条）。"""
    if not source_video:
        return None
    for p in FW_DIR.glob("*.json"):
        try:
            rec = _norm(json.loads(p.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
        if rec.get("source_video") == source_video and rec["status"] != "archived":
            return rec
    return None


def get(fid: str) -> dict | None:
    p = FW_DIR / f"{fid}.json"
    if not p.is_file():
        return None
    try:
        return _norm(json.loads(p.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        return None


def set_status(fid: str, status: str) -> dict | None:
    if status not in STATUS:
        raise ValueError(f"未知状态：{status}")
    with _lock:
        rec = get(fid)
        if not rec:
            return None
        rec["status"] = status
        rec["status_changed_at"] = datetime.now().isoformat(timespec="seconds")
        _write(rec)
        return rec


def remove_from_premium(fid: str) -> dict | None:
    """优质库「移除」：用过的回已使用，没用过的回待使用。"""
    rec = get(fid)
    if not rec:
        return None
    return set_status(fid, "used" if (rec.get("uses") or 0) > 0 else "draft")


def bump_use(fid: str, product: str = "") -> dict | None:
    """被引用去生成了一次。draft → used。"""
    with _lock:
        rec = get(fid)
        if not rec:
            return None
        rec["uses"] = int(rec.get("uses") or 0) + 1
        rec["last_used_at"] = datetime.now().isoformat(timespec="seconds")
        if product:
            lst = rec.get("used_for") or []
            if product not in lst:
                lst.append(product)
                rec["used_for"] = lst[-20:]
        if rec["status"] == "draft":
            rec["status"] = "used"
        _write(rec)
        return rec


def archive(fid: str) -> dict | None:
    return set_status(fid, "archived")


def stats() -> dict:
    out = {k: 0 for k in STATUS}
    for p in FW_DIR.glob("*.json"):
        try:
            rec = _norm(json.loads(p.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
        out[rec["status"]] = out.get(rec["status"], 0) + 1
    return out


def to_template_text(rec: dict) -> str:
    """纯文本版，方便一键复制到聊天窗口或文档。"""
    fw = rec.get("framework") or {}
    # 新格式直接交付成品 Seedance 逐镜提示词；不再拼“模板/占位符”。
    if str(fw.get("seedance_prompt") or "").strip():
        return str(fw["seedance_prompt"]).strip()
    hook = fw.get("hook") or {}
    lines = [f"# {rec.get('title', '')}", ""]
    if hook:
        lines += [f"钩子类型：{hook.get('type') or '-'}",
                  f"钩子话术：{hook.get('transcript') or '-'}",
                  f"为什么留人：{hook.get('why_it_works') or '-'}", ""]
    st = fw.get("structure") or []
    if st:
        lines.append("## 分段结构")
        for i, s in enumerate(st, 1):
            lines.append(f"{i}. {s.get('segment')}（{s.get('start')}–{s.get('end')}s）"
                         f"｜{s.get('purpose') or ''}")
            if s.get("template"):
                lines.append(f"   模板：{s['template']}")
        lines.append("")
    if fw.get("reusable_template"):
        lines += ["## 可套用模板", fw["reusable_template"]]
    return "\n".join(lines)
