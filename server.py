"""本地服务：静态页面 + 四个接口。

    GET  /api/health   服务与模型连通性
    POST /api/parse    一句话 -> 槽位（真实模型）
    POST /api/run      槽位 -> TopN 榜单（LangGraph + 数据源 provider）
    POST /api/analyze  视频文件 -> 爆款框架（ffmpeg + 多模态模型）

启动：
    .venv\\Scripts\\python.exe server.py
"""
from __future__ import annotations

import base64
import json
import mimetypes
import random
import threading
import time
import traceback
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from agent import (audit, avatars, compose, dedup, douyin, flow, frameworks,
                   imagegen, library, pick, scriptgen, tasks, videos)
from agent.config import CFG
from agent.media import extract_audio, extract_frames, probe, transcribe

# 后台作业：id -> {status, progress, result, error}
JOBS: dict[str, dict] = {}

MODE_DONE = {
    "template": "整理成模板…",
    "swap": "按框架换商品…",
    "rewrite": "按框架改文案…",
}

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
UPLOADS = CFG.data_dir / "uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)

# 上传登记表：upload_id -> {path, name, slot}。本地单用户，进程内即可。
UPLOAD_REG: dict[str, dict] = {}

_health_cache: dict = {"at": 0.0, "value": None}


def _ref_path(ref: str):
    """统一解析素材引用 → 本地图片路径。

    支持四种写法：
      上传 id（uuid）         UPLOAD_REG
      lib:<素材库 id>         素材库
      素材库 id              素材库（AI 生图前端直接传 id）
      av:<角色 id>:<序号>     数字人库第 n 个素材（1 起）
    """
    ref = (ref or "").strip()
    if not ref:
        return None
    if ref.startswith("av:"):
        try:
            _, rid, idx = ref.split(":", 2)
            rec = avatars.get(rid)
            if not rec:
                return None
            assets = rec.get("assets") or []
            i = int(idx) - 1
            if 0 <= i < len(assets):
                return avatars.image_path(rec, assets[i])
        except Exception:  # noqa: BLE001
            return None
        return None
    if ref.startswith("lib:"):
        return library.image_path(ref[4:])
    # AI 生图的选择项直接使用素材库 id（A2026…）；不兼容裸 id 时，这类
    # 参考图会被静默丢弃，整次请求退化成文生图。
    p = library.image_path(ref)
    if p:
        return p
    reg = UPLOAD_REG.get(ref)
    if reg:
        p = Path(reg["path"])
        return p if p.is_file() else None
    # 上传登记表在内存里，服务重启后就空了；磁盘上按 "<uid>_<原名>" 兜底
    for p in sorted(UPLOADS.glob(ref + "_*")):
        if p.is_file():
            return p
    p = Path(ref)
    return p if p.is_file() else None


def _ref_item_lib(m: dict) -> dict:
    return {"id": m["id"], "ref": "lib:" + m["id"],
            "title": m.get("title") or m["id"],
            "kind": m.get("kind") or "", "kind_cn": m.get("kind_cn") or "素材",
            "url": "/lib/" + m["id"]}


def _ref_item_avatar(rec: dict, i: int, a: dict) -> dict:
    shot = (a.get("shot") or "").strip()
    return {"id": f"av:{rec['id']}:{i + 1}", "ref": f"av:{rec['id']}:{i + 1}",
            "title": f"{rec['name']}{(' · ' + shot) if shot else ''}",
            "kind": "avatar", "kind_cn": "数字人",
            "url": f"/avimg/{rec['id']}/{i + 1}",
            "asset_uri": a.get("asset_uri") or ""}


def _pick_avatar_group(n: int, exclude: set) -> list[dict]:
    """从**同一个角色**里取 n 个素材（半身优先、其次全身）。

    两张模特图必须是同一个人，否则一张是 A 的脸、一张是 B 的身材，出图会精神分裂。
    """
    groups = []
    for rec in avatars.list_avatars():
        items = [_ref_item_avatar(rec, i, a)
                 for i, a in enumerate(rec.get("assets") or []) if a.get("photo")]
        items = [it for it in items if it["id"] not in exclude]
        if items:
            groups.append(items)
    random.shuffle(groups)
    for items in groups:
        def rank(it):
            t = it["title"]
            return 0 if "半身" in t else (1 if "全身" in t else 2)
        picked = sorted(items, key=rank)[:n]
        if picked:
            return picked
    return []


def build_ref_pick(n_avatar: int = 2, n_prod: int = 4,
                   exclude: list[str] | None = None) -> dict:
    """AI 生图默认选材：同一数字人的 2 张（半身+全身）+ n_prod 张商品图。"""
    ex = set(exclude or [])
    avs = _pick_avatar_group(n_avatar, ex)
    prods = []
    for m in library.list_assets(limit=100000):
        if m.get("kind") in ("product", "generated") and m["id"] not in ex:
            prods.append(_ref_item_lib(m))
    random.shuffle(prods)
    prods = prods[:n_prod]
    picked = avs + prods
    return {
        "items": picked,
        "want": {"avatar": n_avatar, "product": n_prod},
        "got": {"avatar": len(avs), "product": len(prods)},
        "short": len(picked) < n_avatar + n_prod,
    }


def build_asset_registry(payload: dict) -> dict:
    """把 payload 里的素材引用展开成 flow.make_storyboard 要的 registry。"""
    reg = dict(UPLOAD_REG)
    for slot, ids in (payload.get("assets") or {}).items():
        for ref in ids or []:
            if ref in reg:
                continue
            p = _ref_path(ref)
            if p:
                reg[ref] = {"path": str(p), "name": Path(p).name, "slot": slot}
    return reg


def _avatar_asset_uri(ref: str) -> str:
    """av:<角色 id>:<序号> → 方舟虚拟人像库的 asset:// 素材 ID。

    Seedance 2.x 不收含真人人脸的图片（InputImageSensitiveContentDetected），
    数字人只能走 asset:// —— 前提是账号已开通 Asset Service。
    """
    try:
        _, rid, idx = (ref or "").split(":", 2)
        rec = avatars.get(rid) or {}
        a = (rec.get("assets") or [])[int(idx) - 1]
        return a.get("asset_uri") or ""
    except Exception:  # noqa: BLE001
        return ""


def compose_refs(payload: dict) -> tuple[list[str], list[str]]:
    """按 @Image 1..N 的顺序把素材解析成 Seedance 能吃的引用。

    - 商品图 / 场景图 / 模特图 → base64 data URI（role=reference_image）
    - 数字人              → asset:// 素材 ID（不能传人脸图片）
    返回 (refs, notes)：notes 是没解析成功的原因，用来在前端提示。
    """
    mode = payload.get("mode") if payload.get("mode") in flow.SLOT_ORDER else "with_model"
    assets = payload.get("assets") or {}
    out: list[str] = []
    notes: list[str] = []
    for slot in flow.SLOT_ORDER[mode]:
        for ref in assets.get(slot) or []:
            ref = (ref or "").strip()
            if not ref:
                continue
            if ref.startswith("av:"):
                uri = _avatar_asset_uri(ref)
                if uri:
                    out.append(uri)
                else:
                    notes.append(f"数字人素材 {ref} 没有 asset:// 素材 ID，已跳过"
                                 "（需要开通方舟 Asset Service 的虚拟人像库）")
                continue
            p = _ref_path(ref)
            if not p:
                notes.append(f"素材 {ref} 找不到本地文件，已跳过")
                continue
            b64 = flow._b64_image(str(p))
            if not b64:
                notes.append(f"素材 {Path(p).name} 过大或不是图片，已跳过")
                continue
            out.append(b64)
    if len(out) > 6:
        notes.append(f"参考素材超过 6 个，只取前 6 个（Seedance 上限）")
    return out[:6], notes


def llm_reachable() -> bool:
    now = time.time()
    if now - _health_cache["at"] < 30 and _health_cache["value"] is not None:
        return _health_cache["value"]
    ok = False
    try:
        req = urllib.request.Request(
            CFG.llm_base.rstrip("/") + "/models",
            headers={"Authorization": "Bearer " + CFG.llm_key} if CFG.llm_key else {})
        with urllib.request.urlopen(req, timeout=3) as r:
            ok = r.status == 200
    except Exception:  # noqa: BLE001
        ok = False
    _health_cache.update(at=now, value=ok)
    return ok


SORT_LABEL = {"sales": "按销量", "commission": "按佣金",
              "price": "按价格", "video_plays": "按播放"}

DEDUP_DIR = CFG.data_dir / "dedup"
DEDUP_DIR.mkdir(parents=True, exist_ok=True)


def _video_index() -> dict:
    """video_id -> {rank, name}，来源是 tools/fetch_video_links.py 的产物。"""
    p = CFG.data_dir / "video_links.json"
    out: dict = {}
    if not p.is_file():
        return out
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return out
    for it in d.get("items") or []:
        for k in it.get("links") or []:
            out[k.get("video_id")] = {"rank": it.get("rank"), "name": it.get("name")}
    return out


def _analyzed() -> list[dict]:
    """扫描已拆过框架的视频。"""
    base = CFG.data_dir / "assets" / "douyin"
    idx = _video_index()
    rows = []
    if not base.is_dir():
        return rows
    for d in base.iterdir():
        fw = d / "framework.json"
        if not fw.is_file():
            continue
        try:
            f = json.loads(fw.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        tr = d / "transcript.json"
        t = json.loads(tr.read_text(encoding="utf-8")) if tr.is_file() else None
        meta = idx.get(d.name) or {}
        cover = ""
        cv = d / "cover.jpg"
        if cv.is_file():
            # 本地首帧，自己出图，不依赖外链
            cover = f"/cover/{d.name}"
        else:
            try:
                rows_meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
                cover = rows_meta.get("cover") or ""
            except Exception:  # noqa: BLE001
                pass
        rows.append({
            "video_id": d.name,
            "framework": f,
            "transcript": t,
            "title": ((idx.get(d.name) or {}).get("name") or "") or
                     (f.get("hook") or {}).get("transcript", "")[:40],
            "cover": cover,
            "rank": meta.get("rank"),
            "product": meta.get("name"),
        })
    return rows


def build_dedup() -> dict:
    """按商品分组，各自做两两比对。"""
    rows = _analyzed()
    by_product: dict = {}
    for r in rows:
        key = r.get("product") or "（未归属商品）"
        by_product.setdefault(key, []).append(r)

    out = []
    for name, items in by_product.items():
        pairs, sims = dedup.build_pairs(items, dedup.DEFAULT_THRESHOLD)
        saved = _load_decision(name)
        for it in items:
            it["decision"] = saved.get(it["video_id"], "pending")
        top = sorted(sims, key=lambda x: x["similarity"], reverse=True)[:6]
        out.append({
            "product": name,
            "rank": items[0].get("rank"),
            "videos": [{k: it[k] for k in ("video_id", "title", "cover", "decision")}
                       | {"hook_type": ((it["framework"] or {}).get("hook") or {}).get("type", ""),
                          "segments": len((it["framework"] or {}).get("structure") or [])}
                       for it in items],
            "pairs": pairs,
            "top_sims": [{"a": items[x["i"]]["video_id"], "b": items[x["j"]]["video_id"],
                          "similarity": x["similarity"]} for x in top],
        })
    out.sort(key=lambda x: (x.get("rank") or 99))
    return {"threshold": dedup.DEFAULT_THRESHOLD, "products": out,
            "analyzed": len(rows)}


def _decision_path(product: str) -> Path:
    safe = "".join(c for c in product if c.isalnum() or c in "一二三四五六七八九十" )[:40] or "default"
    return DEDUP_DIR / f"{safe}.json"


def _load_decision(product: str) -> dict:
    p = _decision_path(product)
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("map") or {}
    except Exception:  # noqa: BLE001
        return {}


def save_decision(product: str, keep: list[str], drop: list[str]) -> dict:
    cur = _load_decision(product)
    for v in keep:
        cur[v] = "keep"
    for v in drop:
        cur[v] = "drop"
    _decision_path(product).write_text(
        json.dumps({"map": cur, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    return cur


class Handler(BaseHTTPRequestHandler):
    server_version = "XuanpinWorkbench/0.1"

    # ---------------- 基础响应 ----------------
    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, msg: str, code: int = 400) -> None:
        self._json({"error": msg}, code)

    def log_message(self, fmt, *args):  # 静音默认访问日志
        return

    # ---------------- GET ----------------
    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)

        def one(k, d=None):
            return (q.get(k) or [d])[0]

        if u.path == "/api/health":
            return self._json({
                "ok": True,
                "llm": llm_reachable(),
                "model": CFG.llm_model,
                "douyin": CFG.douyin_provider,
                "video": CFG.video_provider,
                "asr": CFG.asr_mode,
            })
        if u.path == "/api/tasks":
            return self._json({
                "groups": tasks.grouped(
                    one("from"), one("to"), one("module"), one("status"), one("q")),
                "stats": tasks.stats(one("from"), one("to")),
            })
        if u.path == "/api/audit":
            return self._json({
                "rows": audit.query(
                    one("from"), one("to"), one("module"), one("action"),
                    one("result"), one("q"), int(one("limit", "300"))),
                "stats": audit.stats(one("from"), one("to")),
            })
        if u.path == "/api/audit/verify":
            return self._json(audit.verify(int(one("days", "7"))))

        if u.path == "/api/library":
            return self._json({
                "items": library.list_assets(one("kind"), one("q")),
                "stats": library.stats(),
                "kinds": library.KINDS,
            })
        if u.path == "/api/library/pick":
            ex = [x for x in (one("exclude") or "").split(",") if x]
            return self._json(build_ref_pick(
                int(one("avatars", one("models", "2"))),
                int(one("products", "4")), ex))
        if u.path.startswith("/api/library/"):
            aid = u.path.rsplit("/", 1)[-1]
            meta = library.get(aid)
            if not meta:
                return self._error("素材不存在", 404)
            return self._json(meta)

        if u.path == "/api/avatars":
            return self._json({
                "items": avatars.list_avatars(one("q")),
                "stats": avatars.stats(),
            })
        if u.path.startswith("/api/avatars/"):
            aid = u.path[len("/api/avatars/"):].strip("/")
            rec = avatars.get(aid)
            if not rec:
                return self._error("数字人不存在", 404)
            return self._json(rec)

        if u.path == "/api/frameworks":
            rows = frameworks.list_frameworks(one("q"), one("status"),
                                              one("sort") or "new")
            for r in rows:
                r["text"] = frameworks.to_template_text(r)
                r.pop("framework_raw", None)
            return self._json({"items": rows, "stats": frameworks.stats()})

        if u.path == "/api/videos":
            return self._json({
                "products": videos.list_products(one("status"), one("q")),
                "stats": videos.stats(),
            })
        if u.path == "/api/pick/latest":
            return self._json({"ok": True, "result": pick.last_pick()})
        if u.path.startswith("/api/videos/"):
            pid = u.path[len("/api/videos/"):].strip("/")
            rec = videos.get_product(pid)
            if not rec:
                return self._error("商品不存在", 404)
            return self._json(rec)

        if u.path.startswith("/api/frameworks/"):
            fid = u.path[len("/api/frameworks/"):].strip("/")
            rec = frameworks.get(fid)
            if not rec:
                return self._error("框架不存在", 404)
            rec["text"] = frameworks.to_template_text(rec)
            return self._json(rec)

        if u.path == "/api/dedup":
            return self._json(build_dedup())

        if u.path == "/api/job":
            jid = one("id") or ""
            j = JOBS.get(jid)
            if not j:
                return self._error("作业不存在", 404)
            prog = ""
            try:
                for t in tasks.query()[:40]:
                    if t.get("id") == j.get("task_id"):
                        prog = t.get("progress") or ""
                        break
            except Exception:  # noqa: BLE001
                pass
            return self._json({**j, "progress": prog or j.get("progress") or ""})

        if u.path.startswith("/lib/"):
            return self._serve_library(u.path[len("/lib/"):])

        if u.path.startswith("/avimg/"):
            return self._serve_avatar(u.path[len("/avimg/"):])

        if u.path.startswith("/cover/"):
            vid = u.path[len("/cover/"):].strip("/")
            p = CFG.data_dir / "assets" / "douyin" / vid / "cover.jpg"
            if not p.is_file():
                return self._error("封面不存在", 404)
            data = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return

        if u.path == "/api/imagegen/probe":
            return self._json(imagegen.probe())

        return self._static(u.path)

    def _serve_library(self, aid: str):
        p = library.image_path(aid)
        if not p:
            return self._error("图片不存在", 404)
        data = p.read_bytes()
        ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        self.wfile.write(data)

    def _serve_avatar(self, tail: str):
        """/avimg/<角色ID>/<第几个素材，1 起>"""
        parts = tail.strip("/").split("/")
        if len(parts) != 2:
            return self._error("路径不对：/avimg/<id>/<n>", 400)
        rec = avatars.get(parts[0])
        if not rec:
            return self._error("数字人不存在", 404)
        try:
            idx = int(parts[1])
        except ValueError:
            return self._error("素材序号必须是数字", 400)
        assets = rec.get("assets") or []
        if not 1 <= idx <= len(assets):
            return self._error("素材不存在", 404)
        p = avatars.image_path(rec, assets[idx - 1])
        if not p:
            return self._error("图片不存在", 404)
        data = p.read_bytes()
        ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        self.wfile.write(data)

    def _static(self, path: str):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (WEB / rel).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            return self._error("not found", 404)
        data = target.read_bytes()
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # ---------------- POST ----------------
    def do_POST(self):
        u = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""

            if u.path == "/api/parse":
                return self.api_parse(raw)
            if u.path == "/api/run":
                return self.api_run(raw)
            if u.path == "/api/upload":
                return self.api_upload(raw, parse_qs(u.query))
            if u.path == "/api/library/upload":
                return self.api_library_upload(raw, parse_qs(u.query))
            if u.path.startswith("/api/library/") and u.path.endswith("/delete"):
                return self.api_library_delete(u.path)
            if u.path == "/api/library/batch-delete":
                return self.api_library_batch_delete(raw)
            if u.path == "/api/image/generate":
                return self.api_image_generate(raw)
            if u.path == "/api/storyboard/parse":
                return self.api_storyboard_parse(raw)
            if u.path == "/api/storyboard":
                return self.api_storyboard(raw)
            if u.path == "/api/dedup/confirm":
                return self.api_dedup_confirm(raw)
            if u.path == "/api/pick/run":
                return self.api_pick_run(raw)
            if u.path == "/api/pick/decide":
                return self.api_pick_decide(raw)
            if u.path == "/api/script/upload":
                return self.api_script_upload(raw, parse_qs(u.query))
            if u.path == "/api/script/run":
                return self.api_script_run(raw)
            if u.path == "/api/compose/run":
                return self.api_compose_run(raw)
            if u.path == "/api/frameworks/save":
                return self.api_framework_save(raw)
            if u.path.startswith("/api/videos/"):
                return self.api_videos_action(raw, u.path)
            if u.path == "/api/analyze/url":
                return self.api_analyze_url(raw)
            if u.path.startswith("/api/frameworks/") and u.path.endswith("/status"):
                return self.api_framework_status(raw, u.path)
            if u.path.startswith("/api/frameworks/") and u.path.endswith("/use"):
                return self.api_framework_use(raw, u.path)
            if u.path.startswith("/api/frameworks/") and u.path.endswith("/archive"):
                return self.api_framework_archive(u.path)
            if u.path == "/api/analyze":
                return self.api_analyze(raw, parse_qs(u.query))
            return self._error("not found", 404)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._error(f"{type(e).__name__}: {e}", 500)

    def api_parse(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        text = (payload.get("text") or "").strip()
        if not text:
            return self._error("text 不能为空")
        try:
            out = flow.extract_slots(text)
        except Exception as e:
            audit.log("intent.parse", "agent", f"解析意图失败：{text[:40]}",
                      detail={"text": text, "error": str(e)[:300]}, result="error")
            raise
        audit.log("intent.parse", "agent",
                  f"解析意图「{out['slots'].get('keyword', '')}」",
                  detail={"text": text, "slots": out["slots"], "ms": out["ms"]},
                  duration_ms=out["ms"])
        self._json({**out, "model": CFG.llm_model})

    def api_run(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        slots = payload.get("slots") or {}
        if not slots.get("keyword"):
            return self._error("slots.keyword 缺失")

        title = (f"选品「{slots['keyword']}」"
                 f"{SORT_LABEL.get(slots.get('sort_by'), '')} Top{slots.get('top_n') or 10}")
        task = tasks.create("agent", title, params={"slots": slots})
        t0 = time.perf_counter()
        try:
            out = flow.run_select(slots)
        except Exception as e:
            dur = (time.perf_counter() - t0) * 1000
            tasks.finish(task["id"], "error", f"{type(e).__name__}: {e}"[:200], dur)
            audit.log("task.run", "agent", title,
                      target={"type": "task", "id": task["id"]},
                      detail={"slots": slots, "error": str(e)[:300]},
                      result="error", duration_ms=dur)
            raise

        dur = (time.perf_counter() - t0) * 1000
        rows = len(out.get("rows") or [])
        tasks.finish(task["id"], "ok", f"{rows} 条 · 数据源 {out.get('source')}", dur)
        audit.log("task.run", "agent", title,
                  target={"type": "task", "id": task["id"]},
                  detail={"slots": slots, "rows": rows, "source": out.get("source"),
                          "steps": len(out.get("steps") or [])},
                  duration_ms=dur)
        self._json({**out, "task_id": task["id"], "title": title})

    def api_upload(self, raw: bytes, query: dict):
        slot = (query.get("slot") or [""])[0]
        name = (query.get("name") or ["image"])[0]
        if not raw:
            return self._error("文件为空")
        if len(raw) > 6 * 1024 * 1024:
            return self._error("单张图片不超过 6MB")
        uid = uuid.uuid4().hex[:12]
        target = UPLOADS / f"{uid}_{Path(name).name}"
        target.write_bytes(raw)
        UPLOAD_REG[uid] = {"path": str(target), "name": name, "slot": slot}
        audit.log("asset.upload", "render", f"上传素材 {name} → {slot}",
                  target={"type": "asset", "id": uid},
                  detail={"slot": slot, "name": name, "bytes": len(raw)})
        self._json({"id": uid, "name": name, "size": len(raw), "slot": slot})

    def api_library_upload(self, raw: bytes, query: dict):
        one = lambda k, d=None: (query.get(k) or [d])[0]  # noqa: E731
        if not raw:
            return self._error("图片为空")
        if len(raw) > 20 * 1024 * 1024:
            return self._error("单张图片不超过 20MB")
        ctype = self.headers.get("Content-Type") or "image/png"
        tags = [t for t in (one("tags") or "").split(",") if t.strip()]
        meta = library.add(
            raw, ctype,
            title=one("title") or "未命名素材",
            description=one("description") or "",
            prompt=one("prompt") or "",
            negative=one("negative") or "",
            kind=one("kind") or "product",
            tags=tags, source="upload")
        audit.log("asset.add", "library", f"上传素材「{meta['title']}」",
                  target={"type": "asset", "id": meta["id"]},
                  detail={"kind": meta["kind_cn"], "bytes": meta["bytes"],
                          "has_prompt": bool(meta["prompt"])})
        self._json({"asset": meta, "url": f"/lib/{meta['id']}"})

    def api_library_batch_delete(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        ids = [x for x in (payload.get("ids") or []) if x][:200]
        if not ids:
            return self._error("没有选中素材")
        done, fail = [], []
        for aid in ids:
            if library.get(aid) and library.delete(aid):
                done.append(aid)
            else:
                fail.append(aid)
        audit.log("asset.delete", "library", f"批量删除 {len(done)} 条素材",
                  detail={"ids": done[:50], "failed": fail[:20]})
        self._json({"ok": True, "deleted": len(done), "failed": fail,
                    "stats": library.stats()})

    def api_library_delete(self, path: str):
        aid = path[len("/api/library/"):].rsplit("/delete", 1)[0].strip("/")
        meta = library.get(aid)
        if not meta:
            return self._error("素材不存在", 404)
        if not library.delete(aid):
            return self._error("删除失败，可能文件已被占用")
        audit.log("asset.delete", "library", f"删除素材「{meta.get('title') or aid}」",
                  target={"type": "asset", "id": aid},
                  detail={"kind": meta.get("kind_cn"), "bytes": meta.get("bytes")})
        self._json({"ok": True, "id": aid, "stats": library.stats()})

    def api_image_generate(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        prompt = (payload.get("prompt") or "").strip()
        if not prompt:
            return self._error("提示词不能为空")

        ref_ids = [str(a).strip() for a in (payload.get("ref_ids") or []) if str(a).strip()][:6]
        ref_bytes, used, missing = [], [], []
        for aid in ref_ids:
            p = _ref_path(aid)
            if p:
                ref_bytes.append(p.read_bytes())
                used.append(aid)
            else:
                missing.append(aid)
        if missing:
            # 用户明明选了参考图时，绝不能把解析失败静默降级成文生图。
            return self._error("参考图不存在或已失效：" + "、".join(missing)
                               + "，请重新选择素材后再生成", 400)

        negative = (payload.get("negative") or "文字, 水印, 变形").strip()
        size = payload.get("size") or "1024*1024"
        mode_cn = "图生图" if ref_bytes else "文生图"
        title = (payload.get("title") or prompt[:28]).strip()

        task = tasks.create("imagegen", f"AI 生图 · {mode_cn} · {title}",
                            params={"prompt": prompt[:200], "size": size,
                                    "refs": used})
        t0 = time.perf_counter()
        try:
            out = imagegen.generate(prompt, ref_images=ref_bytes,
                                    negative=negative, size=size)
        except Exception as e:
            dur = (time.perf_counter() - t0) * 1000
            tasks.finish(task["id"], "error", f"{type(e).__name__}: {e}"[:200], dur)
            audit.log("task.imagegen", "imagegen", f"AI 生图失败 · {title}",
                      target={"type": "task", "id": task["id"]},
                      detail={"prompt": prompt[:200], "size": size, "error": str(e)[:300]},
                      result="error", duration_ms=dur)
            raise

        meta = library.add(
            out["image"], out["content_type"],
            title=title,
            description=payload.get("description") or "",
            prompt=prompt, negative=negative, kind="generated",
            tags=["AI生成", out["model"]],
            source="ai", model=out["model"], ref_ids=used)

        dur = (time.perf_counter() - t0) * 1000
        tasks.finish(task["id"], "ok", f"{meta['width']}x{meta['height']} · {out['model']}", dur)
        audit.log("task.imagegen", "imagegen", f"AI 生图 · {mode_cn} · {title}",
                  target={"type": "task", "id": task["id"]},
                  detail={"prompt": prompt[:200], "size": size, "refs": used,
                          "model": out["model"], "asset_id": meta["id"],
                          "bytes": meta["bytes"]},
                  duration_ms=dur)

        self._json({
            "asset": meta,
            "url": f"/lib/{meta['id']}",
            "seconds": out["seconds"],
            "mode": out["mode"],
            "model": out["model"],
            "task_id": task["id"],
        })

    def api_pick_run(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        q = (payload.get("q") or "").strip()
        if not q:
            return self._error("缺少输入")
        max_products = int(payload.get("max_products") or 1)
        max_products = max(1, min(10, max_products))

        jid = uuid.uuid4().hex[:12]
        JOBS[jid] = {"id": jid, "status": "running", "progress": "排队中…",
                     "result": None, "error": None, "kind": "pick"}

        def run():
            try:
                out = pick.pick(q, max_products=max_products)
                JOBS[jid].update(status="ok" if out.get("ok") else "error",
                                 result=out, progress="完成",
                                 task_id=out.get("task_id"),
                                 error=None if out.get("ok") else out.get("error"))
            except Exception as e:  # noqa: BLE001
                JOBS[jid].update(status="error", error=repr(e)[:300], progress="失败")

        threading.Thread(target=run, daemon=True).start()
        audit.log("task.pick", "product", f"智能选品 · {q[:30]}",
                  detail={"max_products": max_products})
        self._json({"ok": True, "id": jid})

    def api_pick_decide(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        action = str(payload.get("action") or "").strip()
        task_id = str(payload.get("task_id") or "").strip()
        video_ids = [str(x) for x in (payload.get("video_ids") or []) if str(x)]
        try:
            out = pick.decide_pick(task_id, video_ids, action)
        except ValueError as e:
            return self._error(str(e), 400)
        audit.log("pick." + action, "product",
                  f"智能选品结果 {action} {out.get('changed', 0)} 条",
                  detail={"task_id": task_id, "ids": video_ids[:20],
                          "changed": out.get("changed"), "added": out.get("added")})
        self._json(out)

    def api_videos_action(self, raw: bytes, path: str):
        rest = path[len("/api/videos/"):].strip("/")
        if rest.startswith("product/") and rest.endswith("/delete"):
            pid = rest[len("product/"):-len("/delete")].strip("/")
            n = videos.delete_product(pid)
            if not n:
                return self._error("商品不存在或已空", 404)
            audit.log("video.product.delete", "video",
                      "删除商品及其 %d 条视频" % n,
                      target={"type": "product", "id": pid})
            return self._json({"ok": True, "removed_videos": n,
                               "stats": videos.stats()})

        for act in ("confirm", "discard", "delete"):
            if rest.endswith("/" + act):
                vid = rest[: -len("/" + act)].strip("/")
                if act == "delete":
                    if not videos.delete_video(vid):
                        return self._error("视频不存在", 404)
                    audit.log("video.delete", "video", "删除视频链接 " + vid)
                    return self._json({"ok": True, "stats": videos.stats()})
                if act == "discard":
                    # 先记下框架 id：丢弃要把框架一起归档，链接退回待使用
                    old_fw = (videos.get_video(vid) or {}).get("framework_id") or ""
                    rec = videos.discard(vid)
                    if old_fw:
                        try:
                            frameworks.archive(old_fw)
                        except Exception:  # noqa: BLE001
                            pass
                else:
                    rec = videos.confirm(vid)
                if not rec:
                    return self._error("视频不存在", 404)
                audit.log("video." + act, "video",
                          ("确认" if act == "confirm" else "丢弃") + "视频框架 " + vid)
                return self._json({"ok": True, "status": rec["status"],
                                   "framework_stats": frameworks.stats(),
                                   "stats": videos.stats()})
        return self._error("未知操作", 404)

    def api_analyze_url(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        url = (payload.get("url") or "").strip()
        if not url:
            return self._error("缺少视频网址")
        vid = url.rstrip("/").split("/")[-1].split("?")[0]

        jid = uuid.uuid4().hex[:12]
        JOBS[jid] = {"id": jid, "status": "running", "progress": "准备中…",
                     "result": None, "error": None, "kind": "analyze_url"}

        def run():
            try:
                work = CFG.data_dir / "assets" / "douyin" / vid
                work.mkdir(parents=True, exist_ok=True)
                fp = work / "framework.json"
                fw = None
                old = None
                reused = False

                if fp.is_file():
                    try:
                        old = json.loads(fp.read_text(encoding="utf-8"))
                    except Exception:  # noqa: BLE001
                        old = None
                    # 只有带新版成品提示词的缓存才可直接复用；旧版带占位符的
                    # framework.json 必须在缓存素材上升级重拆一次。
                    if isinstance(old, dict) and str(old.get("seedance_prompt") or "").strip():
                        JOBS[jid]["progress"] = "已有新版框架，直接复用"
                        fw = old
                        reused = True

                if fw is None:
                    trp = work / "transcript.json"
                    frames = sorted((work / "frames").glob("frame_*.jpg")) if (work / "frames").is_dir() else []
                    if trp.is_file() and frames:
                        JOBS[jid]["progress"] = "旧框架格式升级：复用本地转写与帧…"
                        tr = json.loads(trp.read_text(encoding="utf-8"))
                        meta = json.loads((work / "meta.json").read_text(encoding="utf-8")) if (work / "meta.json").is_file() else {}
                    else:
                        JOBS[jid]["progress"] = "下载视频…"
                        mp4, meta = douyin.download(url)
                        (work / "meta.json").write_text(
                            json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
                        try:
                            douyin.cover(mp4, work)
                        except Exception:  # noqa: BLE001
                            pass
                        JOBS[jid]["progress"] = "转写与抽帧…"
                        tr, frames, meta2 = _analyze_path(mp4)
                        meta = meta2 or meta
                        (work / "transcript.json").write_text(
                            json.dumps(tr, ensure_ascii=False, indent=2), encoding="utf-8")

                    duration = float(meta.get("duration_s") or 0)
                    if not duration and meta.get("duration_ms"):
                        duration = float(meta["duration_ms"]) / 1000
                    meta_norm = dict(meta)
                    if duration:
                        meta_norm["duration_s"] = duration
                    # _analyze_path() 已返回 {t,b64}；缓存目录里读出来的是图片文件。
                    if frames and isinstance(frames[0], dict) and frames[0].get("b64"):
                        payload_frames = frames
                    else:
                        payload_frames = [{
                            "t": round(i * duration / max(len(frames), 1), 2),
                            "b64": "data:image/jpeg;base64," + base64.b64encode(Path(f).read_bytes()).decode(),
                        } for i, f in enumerate(frames)] if frames else []

                    JOBS[jid]["progress"] = "多模态拆解（新版无占位符）…"
                    fw = flow.analyze_framework(tr, payload_frames, meta_norm, base_fw=old)
                    fp.write_text(json.dumps(fw, ensure_ascii=False, indent=2),
                                  encoding="utf-8")

                JOBS[jid]["progress"] = "登记到视频库…"
                v = videos.get_video(vid)
                if v and v.get("framework_id"):
                    fw_id = v["framework_id"]
                    if not reused:
                        frameworks.update_framework(fw_id, fw, model=CFG.llm_model)
                else:
                    # 同一视频已经拆过就复用，不重复建记录
                    rec = frameworks.find_by_source("douyin/" + vid)
                    if not rec:
                        rec = frameworks.save(fw, source_video="douyin/" + vid,
                                              model=CFG.llm_model)
                    elif not reused and not str((rec.get("framework") or {}).get("seedance_prompt") or "").strip():
                        rec = frameworks.update_framework(rec["id"], fw, model=CFG.llm_model)
                    fw_id = rec["id"]
                    if v:
                        videos.set_status(vid, "confirm", framework_id=fw_id)

                JOBS[jid].update(status="ok", progress="完成",
                                 result={"video_id": vid, "framework_id": fw_id,
                                         "framework": fw,
                                         "hook": (fw.get("hook") or {}).get("type")})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                if videos.get_video(vid):
                    videos.set_status(vid, "failed", error=str(e)[:200])
                JOBS[jid].update(status="error", error=repr(e)[:300], progress="失败")

        threading.Thread(target=run, daemon=True).start()
        audit.log("task.analyze_url", "video", "拆解视频网址 " + vid)
        self._json({"ok": True, "id": jid, "video_id": vid})

    def api_framework_status(self, raw: bytes, path: str):
        fid = path[len("/api/frameworks/"):].rsplit("/status", 1)[0].strip("/")
        payload = json.loads(raw or b"{}")
        want = payload.get("status") or ""
        try:
            if want == "remove_premium":
                rec = frameworks.remove_from_premium(fid)
                want = rec["status"] if rec else "?"
            else:
                rec = frameworks.set_status(fid, want)
        except Exception as e:  # noqa: BLE001
            return self._error("状态切换失败：" + str(e))
        if not rec:
            return self._error("框架不存在", 404)
        audit.log("framework.status", "video",
                  "框架状态 %s → %s" % (fid, frameworks.STATUS.get(want, want)),
                  target={"type": "framework", "id": fid})
        self._json({"ok": True, "id": fid, "status": rec["status"],
                    "stats": frameworks.stats()})

    def api_framework_use(self, raw: bytes, path: str):
        fid = path[len("/api/frameworks/"):].rsplit("/use", 1)[0].strip("/")
        payload = json.loads(raw or b"{}")
        rec = frameworks.bump_use(fid, payload.get("product") or "")
        if not rec:
            return self._error("框架不存在", 404)
        self._json({"ok": True, "uses": rec["uses"], "status": rec["status"]})

    def api_framework_archive(self, path: str):
        fid = path[len("/api/frameworks/"):].rsplit("/archive", 1)[0].strip("/")
        rec = frameworks.archive(fid)
        if not rec:
            return self._error("框架不存在", 404)
        audit.log("framework.archive", "video", "框架归档 " + fid,
                  target={"type": "framework", "id": fid})
        self._json({"ok": True, "stats": frameworks.stats()})

    def api_framework_save(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        fw = payload.get("framework") or {}
        if not fw:
            return self._error("没有框架内容")
        try:
            rec = frameworks.save(fw, source_video=payload.get("video") or "",
                                  model=payload.get("model") or CFG.llm_model)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._error("入库失败：" + str(e))
        audit.log("framework.save", "video",
                  "框架入库 · " + str(rec.get("title") or "")[:30],
                  target={"type": "framework", "id": rec.get("id")})
        self._json({"ok": True, "id": rec.get("id"), "title": rec.get("title")})

    def api_compose_run(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        shots = payload.get("shots") or []
        if not shots:
            return self._error("还没有分镜，先生成逐镜提示词")
        dry = bool(payload.get("dry_run", True))
        style = payload.get("style") or ""
        aspect = payload.get("aspect") or "9:16"
        resolution = payload.get("resolution") or "720p"
        sec_override = payload.get("seconds")
        try:
            plan = compose.build_plan(
                shots, style=style, aspect=aspect, resolution=resolution,
                seconds_override=float(sec_override) if sec_override else None)
            refs, ref_notes = compose_refs(payload)
            if ref_notes:
                plan["warnings"] = list(plan.get("warnings") or []) + ref_notes
            out = compose.run(plan, dry_run=dry, refs=refs)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._error("合成失败：" + str(e))
        audit.log("task.compose", "video",
                  "成片合成 · %d 镜 · %s" % (plan["count"], "预演" if dry else "真实出片"),
                  detail={"count": plan["count"],
                          "seconds": plan["total_seconds"],
                          "resolution": resolution,
                          "refs": len(refs),
                          "dry_run": dry})
        self._json(out)

    def api_script_upload(self, raw: bytes, query: dict):
        """本地参考视频落到 uploads/，返回路径给脚本生成用。"""
        name = (query.get("name") or ["clip.mp4"])[0]
        if not raw:
            return self._error("文件为空")
        if len(raw) > 200 * 1024 * 1024:
            return self._error("文件超过 200MB")
        vid = uuid.uuid4().hex[:10]
        work = UPLOADS / vid
        work.mkdir(parents=True, exist_ok=True)
        target = work / (Path(name).name or "clip.mp4")
        target.write_bytes(raw)
        return self._json({"ok": True, "path": str(target),
                           "name": target.name, "mb": round(len(raw) / 1048576, 1)})

    def api_script_run(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        video = (payload.get("video") or "").strip()
        local = (payload.get("local") or "").strip()
        fid_in = (payload.get("framework_id") or "").strip()
        if not video and not local and not fid_in:
            return self._error("需要视频网址、本地视频，或一个框架 id")

        jid = uuid.uuid4().hex[:12]
        JOBS[jid] = {"id": jid, "status": "running", "progress": "排队中…",
                     "result": None, "error": None, "kind": "script"}

        mode = payload.get("mode") or "swap"
        fw_id = (payload.get("framework_id") or "").strip()
        product = {
            "name": payload.get("product_name") or "",
            "price": payload.get("price") or "",
            "selling_points": payload.get("selling_points") or "",
            "audience": payload.get("audience") or "",
        }
        requirements = payload.get("requirements") or ""
        images = [p for p in (payload.get("images") or []) if p]

        def run():
            import base64  # noqa: F401

            try:
                # 1) 拿到框架：本地已有就复用，否则拆一条
                fw = None
                vid = ""
                if fw_id:
                    rec = frameworks.get(fw_id)
                    if not rec:
                        raise RuntimeError("指定的框架不存在：" + fw_id)
                    fw = rec.get("framework") or {}
                    JOBS[jid]["progress"] = "使用框架：" + str(rec.get("title") or "")
                if video and fw is None:
                    vid = video.rstrip("/").split("/")[-1].split("?")[0]
                    fp = CFG.data_dir / "assets" / "douyin" / vid / "framework.json"
                    if fp.is_file():
                        fw = json.loads(fp.read_text(encoding="utf-8"))
                        JOBS[jid]["progress"] = "复用已有框架"
                if fw is None:
                    src = local or video
                    if not src:
                        raise RuntimeError("没有可拆解的视频")
                    JOBS[jid]["progress"] = "拆解参考视频（约 2–4 分钟）…"
                    if local:
                        tr, frames, meta2 = _analyze_path(Path(local))
                    else:
                        mp4, _m = douyin.download(video)
                        tr, frames, meta2 = _analyze_path(mp4)
                    fw = flow.analyze_framework(tr, frames, meta2)
                    if vid:
                        out = CFG.data_dir / "assets" / "douyin" / vid
                        out.mkdir(parents=True, exist_ok=True)
                        (out / "framework.json").write_text(
                            json.dumps(fw, ensure_ascii=False, indent=2), encoding="utf-8")

                JOBS[jid]["progress"] = MODE_DONE.get(mode, "按框架写脚本…")
                script = scriptgen.generate(fw, mode=mode, product=product,
                                            images=images, requirements=requirements)

                # 存档
                sid = f"S{time.strftime('%Y%m%d%H%M%S')}"
                (CFG.data_dir / "scripts").mkdir(parents=True, exist_ok=True)
                (CFG.data_dir / "scripts" / f"{sid}.json").write_text(
                    json.dumps({"id": sid, "video": video, "product": product,
                                "mode": mode, "script": script, "framework": fw},
                               ensure_ascii=False, indent=1), encoding="utf-8")

                if fw_id:
                    try:
                        frameworks.bump_use(fw_id, product.get("name") or "")
                    except Exception:  # noqa: BLE001
                        pass
                JOBS[jid].update(status="ok", progress="完成",
                                 result={"id": sid, "script": script,
                                         "text": scriptgen.to_text(script, with_prompt=True),
                                         "mode": mode,
                                         "framework_id": fw_id,
                                         "mode_label": script.get("mode_label"),
                                         "framework_hook": (fw.get("hook") or {}).get("type")})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                JOBS[jid].update(status="error", error=repr(e)[:300], progress="失败")

        threading.Thread(target=run, daemon=True).start()
        audit.log("task.script", "video", f"脚本生成 · {(video or local)[:40]}",
                  detail={"product": product.get("name")})
        self._json({"ok": True, "id": jid})

    def api_dedup_confirm(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        product = payload.get("product") or "（未归属商品）"
        keep = list(payload.get("keep") or [])
        drop = list(payload.get("drop") or [])
        cur = save_decision(product, keep, drop)
        audit.log("task.dedup", "video", f"框架去重确认 · {product[:24]}",
                  detail={"keep": keep, "drop": drop, "total_decided": len(cur)})
        self._json({"ok": True, "decided": len(cur), "map": cur})

    def api_storyboard_parse(self, raw: bytes):
        """完整逐镜稿直通：只解析原文，不调用模型、不补写占位符。"""
        payload = json.loads(raw or b"{}")
        try:
            out = compose.parse_storyboard(payload.get("text") or "")
        except ValueError as e:
            return self._error(str(e))
        audit.log("storyboard.direct", "render",
                  f"直接采用完整分镜稿 · {out['count']} 镜 · {out['total_seconds']}s",
                  detail={"count": out["count"], "seconds": out["total_seconds"],
                          "model": None})
        return self._json({"ok": True, **out})

    def api_storyboard(self, raw: bytes):
        payload = json.loads(raw or b"{}")
        fid = (payload.get("framework_id") or "").strip()
        if fid:
            rec = frameworks.get(fid)
            if not rec:
                return self._error("框架不存在：" + fid)
            payload["framework"] = rec.get("framework") or {}
            payload["framework_title"] = rec.get("title") or ""
        ftxt = (payload.get("framework_text") or "").strip()
        if ftxt:
            payload["framework_text"] = ftxt[:14000]
        mode = payload.get("mode") or "no_model"
        mode_cn = "有人出镜" if mode == "with_model" else "无人出镜"
        n_assets = sum(len(v) for v in (payload.get("assets") or {}).values())
        title = f"生成分镜 · {mode_cn} · {n_assets} 张素材"

        task = tasks.create("render", title,
                            params={"mode": mode, "assets": payload.get("assets") or {},
                                    "requirements": (payload.get("requirements") or "")[:200]})
        t0 = time.perf_counter()
        try:
            out = flow.make_storyboard(payload, build_asset_registry(payload))
        except Exception as e:
            dur = (time.perf_counter() - t0) * 1000
            tasks.finish(task["id"], "error", f"{type(e).__name__}: {e}"[:200], dur)
            audit.log("task.storyboard", "render", title,
                      target={"type": "task", "id": task["id"]},
                      detail={"mode": mode, "assets": n_assets, "error": str(e)[:300]},
                      result="error", duration_ms=dur)
            raise

        dur = (time.perf_counter() - t0) * 1000
        shots = out.get("shots", [])
        tasks.finish(task["id"], "ok", f"{len(shots)} 个镜头", dur)
        if fid:                        # 用了框架就记一次使用
            try:
                frameworks.bump_use(fid)
            except Exception:  # noqa: BLE001
                pass
        audit.log("task.storyboard", "render", title,
                  target={"type": "task", "id": task["id"]},
                  detail={"mode": mode, "assets": n_assets, "shots": len(shots),
                          "framework_id": fid or None,
                          "ref_video": payload.get("ref_video"),
                          "requirements": (payload.get("requirements") or "")[:200]},
                  duration_ms=dur)
        self._json({
            "shots": shots,
            "notes": out.get("notes", ""),
            "ms": round(dur, 1),
            "model": CFG.llm_model,
            "task_id": task["id"],
            "title": title,
        })

    def api_analyze(self, raw: bytes, query: dict):
        name = (query.get("name") or ["clip.mp4"])[0]
        if not raw:
            return self._error("文件为空")
        if len(raw) > 200 * 1024 * 1024:
            return self._error("文件超过 200MB")

        vid = uuid.uuid4().hex[:10]
        work = UPLOADS / vid
        work.mkdir(parents=True, exist_ok=True)
        src = work / (Path(name).name or "clip.mp4")
        src.write_bytes(raw)

        steps, log = [], []
        t_all = time.perf_counter()

        def step(title, ms, detail):
            steps.append({"title": title, "detail": detail, "ms": round(ms, 1)})
            log.append(f"[{ms:7.1f}ms] {title} - {detail}")

        task = None
        title = f"拆解视频 {src.name}"
        try:
            t = time.perf_counter()
            step("上传文件", (time.perf_counter() - t) * 1000,
                 f"{src.name} · {len(raw)/1048576:.1f}MB")

            t = time.perf_counter()
            meta = probe(src)
            step("解析视频", (time.perf_counter() - t) * 1000,
                 f"{meta['duration_s']}s · {meta['width']}x{meta['height']}")

            title = f"拆解视频 {src.name}（{meta['duration_s']}s）"
            task = tasks.create("video", title, params={
                "file": src.name,
                "size_mb": round(len(raw) / 1048576, 1),
                "duration_s": meta["duration_s"],
                "resolution": f"{meta['width']}x{meta['height']}",
            })

            t = time.perf_counter()
            wav = extract_audio(src, work / "audio.wav")
            step("抽取音轨", (time.perf_counter() - t) * 1000, "16kHz 单声道 PCM")

            t = time.perf_counter()
            tr = transcribe(wav, mode=CFG.asr_mode)
            step("语音转写", (time.perf_counter() - t) * 1000,
                 f"{len(tr['segments'])} 句 · {tr['source']}")

            t = time.perf_counter()
            dur = float(meta.get("duration_s") or 0) or 1.0
            every = max(1.0, dur / 24)
            frames = extract_frames(src, work / "frames", every_sec=every,
                                    max_frames=24, width=640)
            payload_frames = []
            for f in frames:
                b = Path(f["path"]).read_bytes()
                payload_frames.append({
                    "t": f["t"],
                    "b64": "data:image/jpeg;base64," + base64.b64encode(b).decode(),
                })
            step("关键帧抽取", (time.perf_counter() - t) * 1000,
                 f"{len(payload_frames)} 帧 · 每 {every:.1f}s · 640px")

            t = time.perf_counter()
            fw = flow.analyze_framework(tr, payload_frames, meta)
            step("多模态拆解", (time.perf_counter() - t) * 1000, "框架 JSON 已生成")

            (work / "framework.json").write_text(
                json.dumps(fw, ensure_ascii=False, indent=2), encoding="utf-8")
            fw_rec = frameworks.save(fw, source_video=src.name,
                                     task_id=task["id"], model=CFG.llm_model)

            total = round((time.perf_counter() - t_all) * 1000, 1)
            segs = len(fw.get("structure") or [])
            tasks.finish(task["id"], "ok", f"{segs} 段结构 · {len(payload_frames)} 帧", total)
            audit.log("task.analyze", "video", title,
                      target={"type": "task", "id": task["id"]},
                      detail={
                          "file": src.name, "duration_s": meta["duration_s"],
                          "frames": len(payload_frames), "frame_interval_s": round(every, 2),
                          "transcript_source": tr["source"],
                          "transcript_segments": len(tr["segments"]),
                          "structure_segments": segs,
                      },
                      duration_ms=total)

            self._json({
                "framework": fw,
                "meta": {
                    "duration_s": meta["duration_s"],
                    "frames": len(payload_frames),
                    "model": CFG.llm_model,
                    "work_dir": str(work),
                },
                "steps": steps,
                "log": log,
                "total_ms": total,
                "task_id": task["id"],
                "title": title,
                "framework_id": fw_rec["id"],
            })
        except Exception as e:
            dur = (time.perf_counter() - t_all) * 1000
            if task:
                tasks.finish(task["id"], "error", f"{type(e).__name__}: {e}"[:200], dur)
                audit.log("task.analyze", "video", title,
                          target={"type": "task", "id": task["id"]},
                          detail={"file": src.name, "error": str(e)[:300]},
                          result="error", duration_ms=dur)
            raise


def _analyze_path(src: Path):
    """本地视频 → (转写, 帧列表[b64], 元数据)。"""
    work = src.parent
    meta = probe(src)
    wav = extract_audio(src, work / "audio.wav")
    tr = transcribe(wav, mode=CFG.asr_mode)
    dur = float(meta.get("duration_s") or 0) or 1.0
    every = max(1.0, dur / 20)
    frames = extract_frames(src, work / "frames", every_sec=every,
                            max_frames=20, width=720)
    payload = [{"t": f["t"],
                "b64": "data:image/jpeg;base64," +
                       base64.b64encode(Path(f["path"]).read_bytes()).decode()}
               for f in frames]
    return tr, payload, meta


def main(port: int = 7860):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"serving  http://127.0.0.1:{port}")
    print(f"model    {CFG.llm_model}  @ {CFG.llm_base}")
    print(f"douyin   {CFG.douyin_provider}    video {CFG.video_provider}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    import sys
    p = int(sys.argv[1]) if len(sys.argv) > 1 else 7860
    main(p)