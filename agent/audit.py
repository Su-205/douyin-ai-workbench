"""审计日志：只追加，不可修改。

"不允许改"如果只靠口头约定等于没有，所以这里做三件事：
  1. 存储用按天分文件的 JSONL，只有 append 接口，没有 update / delete
  2. 每条记录带 prev_hash + hash，形成哈希链，改了任何一条后面的都会对不上
  3. HTTP 层只暴露 GET，不提供任何写接口

信封统一，内容自由：谁 / 何时 / 哪个模块 / 什么动作 / 结果 / 耗时 / 详情。
detail 由各模块自定结构，新增功能不用改这里。
"""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import date as _date
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import CFG

AUDIT_DIR = CFG.data_dir / "audit"
AUDIT_DIR.mkdir(parents=True, exist_ok=True)
HEAD_FILE = AUDIT_DIR / "head.json"

_lock = threading.Lock()
_head: str | None = None


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _digest(prev: str, payload: dict) -> str:
    return hashlib.sha256((prev + "|" + _canon(payload)).encode("utf-8")).hexdigest()


def _load_head() -> str:
    global _head
    if _head is not None:
        return _head
    if HEAD_FILE.is_file():
        try:
            _head = json.loads(HEAD_FILE.read_text(encoding="utf-8")).get("hash") or ""
        except Exception:  # noqa: BLE001
            _head = ""
    else:
        _head = ""
    return _head


def _day_file(d: str) -> Path:
    return AUDIT_DIR / f"{d}.jsonl"


def log(action: str, module: str, summary: str, *,
        target: dict | None = None,
        detail: dict | None = None,
        result: str = "ok",
        duration_ms: float | None = None,
        actor: dict | None = None) -> dict:
    """写一条审计记录。这是唯一的写入口。"""
    with _lock:
        now = datetime.now()
        day = now.strftime("%Y-%m-%d")
        prev = _load_head()

        payload = {
            "ts": now.isoformat(timespec="milliseconds"),
            "action": action,
            "module": module,
            "summary": summary,
            "target": target or {},
            "detail": detail or {},
            "result": result,
            "duration_ms": round(duration_ms, 1) if duration_ms is not None else None,
            "actor": actor or {"user_id": "local", "name": "本机", "dept": "-"},
        }
        h = _digest(prev, payload)
        record = {"id": uuid.uuid4().hex[:12], **payload, "prev_hash": prev, "hash": h}

        with _day_file(day).open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

        global _head
        _head = h
        HEAD_FILE.write_text(json.dumps({"hash": h, "ts": record["ts"]}), encoding="utf-8")
        return record


def _read_day(d: str) -> list[dict]:
    p = _day_file(d)
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def query(date_from: str | None = None, date_to: str | None = None,
          module: str | None = None, action: str | None = None,
          result: str | None = None, keyword: str | None = None,
          limit: int = 300) -> list[dict]:
    """按时间倒序返回。日期格式 YYYY-MM-DD。"""
    days = sorted({p.stem for p in AUDIT_DIR.glob("*.jsonl")}, reverse=True)
    if date_from:
        days = [d for d in days if d >= date_from]
    if date_to:
        days = [d for d in days if d <= date_to]

    rows: list[dict] = []
    for d in days:
        for r in _read_day(d):
            if module and r.get("module") != module:
                continue
            if action and r.get("action") != action:
                continue
            if result and r.get("result") != result:
                continue
            if keyword:
                blob = (r.get("summary", "") + _canon(r.get("detail", {}))).lower()
                if keyword.lower() not in blob:
                    continue
            rows.append(r)
        if len(rows) >= limit:
            break
    rows.sort(key=lambda x: x.get("ts", ""), reverse=True)
    return rows[:limit]


def verify(days: int = 7) -> dict:
    """校验最近 N 天的哈希链是否连续。

    两类问题都要报：
      1. 记录被改 —— 哈希对不上
      2. 记录被删或写坏 —— 整行解析不出来
    之前只报第 1 类，等于「删掉比改掉更隐蔽」，这里补上。
    """
    files = sorted(AUDIT_DIR.glob("*.jsonl"), reverse=True)[:days]
    total = 0
    prev = ""
    bad: list[dict] = []
    unreadable = 0

    for p in reversed(files):
        for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                unreadable += 1
                bad.append({"file": p.stem, "line": lineno,
                            "reason": "整行无法解析（被写坏或截断）"})
                continue

            total += 1
            payload = {k: v for k, v in r.items()
                       if k not in ("id", "prev_hash", "hash")}
            expect = _digest(prev, payload)
            if r.get("prev_hash") != prev:
                bad.append({"file": p.stem, "line": lineno, "id": r.get("id"),
                            "ts": r.get("ts"), "reason": "前序哈希不连续（中间有记录被删）"})
            elif r.get("hash") != expect:
                bad.append({"file": p.stem, "line": lineno, "id": r.get("id"),
                            "ts": r.get("ts"), "reason": "内容被改（哈希不匹配）"})
            prev = r.get("hash", "")

    # 尾部校验：删掉最后几条不会破坏前面的链，只能拿 head 记录对
    if HEAD_FILE.is_file() and files:
        try:
            head_info = json.loads(HEAD_FILE.read_text(encoding="utf-8"))
            head_day = (head_info.get("ts") or "")[:10]
            checked_days = {p.stem for p in files}
            if head_day and head_day in checked_days and head_info.get("hash") != prev:
                bad.append({"file": head_day, "line": None,
                            "reason": "尾部记录被删除或截断（与 head 不一致）"})
        except Exception:  # noqa: BLE001
            bad.append({"file": "-", "line": None, "reason": "head 文件不可读，无法校验尾部"})

    return {"checked": total, "unreadable": unreadable,
            "days": [p.stem for p in files], "broken": bad,
            "ok": not bad, "head": prev}


def stats(date_from: str | None = None, date_to: str | None = None) -> dict:
    rows = query(date_from, date_to, limit=100000)
    by_module: dict[str, int] = {}
    by_action: dict[str, int] = {}
    by_result: dict[str, int] = {}
    for r in rows:
        by_module[r.get("module", "?")] = by_module.get(r.get("module", "?"), 0) + 1
        by_action[r.get("action", "?")] = by_action.get(r.get("action", "?"), 0) + 1
        by_result[r.get("result", "?")] = by_result.get(r.get("result", "?"), 0) + 1
    return {"total": len(rows), "by_module": by_module,
            "by_action": by_action, "by_result": by_result}


def today() -> str:
    return _date.today().isoformat()
