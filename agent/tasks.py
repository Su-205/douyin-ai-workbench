"""任务列表：记录每个人做了什么，可统计、可按日期折叠。

和审计日志的分工：
  审计日志 = 不可变事实（只追加，带哈希链）
  任务表   = 可变的投影（有生命周期，状态会变）

任务标题由各模块在创建时传入，必须是「动词 + 对象 + 关键限定」，
让人一眼看出在干什么，不要事后猜。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

from .config import CFG

TASK_DIR = CFG.data_dir / "tasks"
TASK_DIR.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()

STATUS_LABEL = {"running": "执行中", "ok": "成功", "error": "失败"}


def _file(day: str) -> Path:
    return TASK_DIR / f"{day}.json"


def _read(day: str) -> list[dict]:
    p = _file(day)
    if not p.is_file():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []


def _write(day: str, rows: list[dict]) -> None:
    _file(day).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


def create(module: str, title: str, params: dict | None = None,
           actor: dict | None = None, audit_id: str | None = None) -> dict:
    with _lock:
        now = datetime.now()
        day = now.strftime("%Y-%m-%d")
        rows = _read(day)
        seq = len(rows) + 1
        task = {
            "id": f"T{now.strftime('%Y%m%d')}-{seq:04d}",
            "module": module,
            "title": title.strip()[:80],
            "params": params or {},
            "status": "running",
            "created_at": now.isoformat(timespec="seconds"),
            "finished_at": None,
            "duration_ms": None,
            "result_summary": "",
            "actor": actor or {"user_id": "local", "name": "本机", "dept": "-"},
            "audit_id": audit_id,
        }
        rows.append(task)
        _write(day, rows)
        return task


def finish(task_id: str, status: str = "ok", summary: str = "",
           duration_ms: float | None = None, extra: dict | None = None) -> dict | None:
    with _lock:
        day = task_id[1:9]
        day = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
        rows = _read(day)
        for t in rows:
            if t["id"] == task_id:
                t["status"] = status
                t["finished_at"] = datetime.now().isoformat(timespec="seconds")
                t["duration_ms"] = round(duration_ms, 1) if duration_ms is not None else None
                t["result_summary"] = summary[:200]
                if extra:
                    t["result"] = extra
                _write(day, rows)
                return t
    return None


def update(task_id: str, **fields) -> dict | None:
    """就地更新任务（进度、临时结果）。只允许改白名单字段。"""
    allow = {"progress", "step", "slots", "items", "products", "note",
             "current", "total", "result_summary"}
    with _lock:
        day = task_id[1:9]
        day = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
        rows = _read(day)
        for t in rows:
            if t["id"] == task_id:
                for k, v in fields.items():
                    if k in allow:
                        t[k] = v
                _write(day, rows)
                return t
    return None


def query(date_from: str | None = None, date_to: str | None = None,
          module: str | None = None, status: str | None = None,
          keyword: str | None = None) -> list[dict]:
    days = sorted({p.stem for p in TASK_DIR.glob("*.json")}, reverse=True)
    if date_from:
        days = [d for d in days if d >= date_from]
    if date_to:
        days = [d for d in days if d <= date_to]

    rows: list[dict] = []
    for d in days:
        for t in _read(d):
            if module and t.get("module") != module:
                continue
            if status and t.get("status") != status:
                continue
            if keyword:
                blob = (t.get("title", "") + json.dumps(t.get("params", {}),
                        ensure_ascii=False)).lower()
                if keyword.lower() not in blob:
                    continue
            rows.append({**t, "date": d})
    rows.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return rows


def grouped(date_from: str | None = None, date_to: str | None = None,
            module: str | None = None, status: str | None = None,
            keyword: str | None = None) -> list[dict]:
    """按日期分组，前端直接渲染折叠面板。"""
    rows = query(date_from, date_to, module, status, keyword)
    buckets: dict[str, list[dict]] = {}
    for t in rows:
        buckets.setdefault(t["date"], []).append(t)
    out = []
    for d in sorted(buckets, reverse=True):
        items = buckets[d]
        ok = sum(1 for x in items if x["status"] == "ok")
        err = sum(1 for x in items if x["status"] == "error")
        run = sum(1 for x in items if x["status"] == "running")
        out.append({"date": d, "count": len(items), "ok": ok, "error": err,
                    "running": run, "tasks": items})
    return out


def stats(date_from: str | None = None, date_to: str | None = None) -> dict:
    rows = query(date_from, date_to)
    by_module: dict[str, int] = {}
    by_status: dict[str, int] = {}
    durs = []
    for t in rows:
        by_module[t["module"]] = by_module.get(t["module"], 0) + 1
        by_status[t["status"]] = by_status.get(t["status"], 0) + 1
        if t.get("duration_ms"):
            durs.append(t["duration_ms"])
    return {
        "total": len(rows),
        "by_module": by_module,
        "by_status": by_status,
        "avg_ms": round(sum(durs) / len(durs), 1) if durs else 0,
    }
