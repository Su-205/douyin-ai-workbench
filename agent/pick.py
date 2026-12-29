"""智能选品：一句话 → 搜索 → 榜单 → 竞品详情 → 视频链接 → 框架去重。

流程（对应需求 R1–R8）：
  1. 一句话抽槽位，拿到商品名关键字
  2. 有关键字 → 在短视频榜里搜索；没有 → 不搜索，直接读榜
  3. 抓第一页商品（名称 + 竞品详情链接）
  4. 逐个打开竞品详情 → 视频分析 tab → 10 条视频链接
  5. 下载并拆解，得到框架
  6. 两两比对相似度，重复的进待审核队列

两个硬约束：
  · 竞品详情每个账号每天只能看 10 个商品
  · 单条视频拆解 4–8 分钟
所以必须分批、可中断、可续跑。
"""
from __future__ import annotations

import json
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

from . import compass, dedup, flow, tasks, videos
from .config import CFG

DETAIL = ("https://compass.jinritemai.com/shop/chance/rank-product/detail"
          "?product_id={pid}&date_type=21&date_value={dts}"
          "&from_page=%2Fshop%2Fchance%2Fmerchandise-product-rank")

_QUOTA_MARK = "今日查看个数已达上限"
PICK_LAST = CFG.data_dir / "pick_last.json"
_pick_lock = threading.Lock()


def _normalize_pick_result(res: dict) -> dict:
    d = json.loads(json.dumps(res, ensure_ascii=False))
    for p in d.get("products") or []:
        p["product_id"] = str(p.get("product_id") or "")
        for link in p.get("video_links") or []:
            link["video_id"] = str(link.get("video_id") or "")
            link.setdefault("status", "pending")
    d["saved_at"] = datetime.now().isoformat(timespec="seconds")
    return d


def save_last_pick(res: dict) -> dict:
    """保存最新一轮选品，刷新/切页后还能回来“入库”或“丢弃”。"""
    d = _normalize_pick_result(res)
    with _pick_lock:
        PICK_LAST.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                             encoding="utf-8")
    return d


def last_pick() -> dict | None:
    if not PICK_LAST.is_file():
        return None
    try:
        return json.loads(PICK_LAST.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def decide_pick(task_id: str, video_ids: list[str], action: str) -> dict:
    """把选品链接逐条入库或丢弃；未选中的链接保持 pending。"""
    if action not in ("import", "discard"):
        raise ValueError("action 只能是 import 或 discard")
    wanted = {str(x) for x in (video_ids or []) if str(x)}
    with _pick_lock:
        d = last_pick()
        if not d:
            raise ValueError("没有可处理的选品结果")
        if task_id and d.get("task_id") != task_id:
            raise ValueError("选品结果已过期，请重新运行选品")
        all_ids = {str(l.get("video_id") or "")
                   for p in d.get("products") or []
                   for l in p.get("video_links") or []}
        wanted = wanted or all_ids
        changed = 0
        added = 0
        for p in d.get("products") or []:
            links = [l for l in (p.get("video_links") or [])
                     if str(l.get("video_id") or "") in wanted
                     and (l.get("status") or "pending") == "pending"]
            if not links:
                continue
            if action == "import":
                vp = videos.upsert_product(
                    p.get("name") or "",
                    rank=p.get("rank"),
                    price_band=p.get("price_band") or "",
                    detail_url=p.get("detail_url") or "",
                    compass_detail_url=p.get("compass_detail_url") or "",
                    cover=p.get("image") or "",
                    product_id=str(p.get("product_id") or ""),
                )
                before = {str(v.get("video_id") or "")
                          for v in (videos.get_product(vp["id"]) or {}).get("videos") or []}
                for link in links:
                    vid = str(link.get("video_id") or "")
                    videos.add_video(vp["id"], vid, link.get("url") or "",
                                     title=link.get("title") or "")
                    if vid not in before:
                        added += 1
                    link["status"] = "imported"
                    link["decided_at"] = datetime.now().isoformat(timespec="seconds")
                    changed += 1
            else:
                for link in links:
                    link["status"] = "discarded"
                    link["decided_at"] = datetime.now().isoformat(timespec="seconds")
                    changed += 1
        d["saved_at"] = datetime.now().isoformat(timespec="seconds")
        PICK_LAST.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                             encoding="utf-8")
        return {"ok": True, "changed": changed, "added": added,
                "result": d, "video_stats": videos.stats()}


def _log(task_id: str, msg: str, **kw) -> None:
    print(f"[pick:{task_id}] {msg}", flush=True)
    tasks.update(task_id, progress=msg, **kw)


def pick(q: str, max_products: int = 1, max_videos_per_product: int = 3,
         task_id: str | None = None) -> dict:
    """跑一轮选品。max_products 受每日 10 个详情限制。"""
    tid = task_id or tasks.create("pick", q, {"q": q})["id"]
    t0 = time.time()
    try:
        # ---- 1. 意图 ----
        _log(tid, "解析意图…")
        raw_slots = flow.extract_slots(q)
        # extract_slots 返回 {"slots": {...}, "ms": ...}，这里拆一层
        slots = raw_slots.get("slots") if isinstance(raw_slots, dict) and "slots" in raw_slots else raw_slots
        slots = slots or {}
        kw = (slots.get("keyword") or "").strip()
        _log(tid, f"关键字：{kw or '（未识别，将不搜索）'}", slots=slots)

        # ---- 2. 榜单 / 搜索 ----
        note = ""
        with compass.CompassSession() as s:
            items: list[dict] = []
            if kw:
                # 整句可能搜不到（比如「狗哥 足弓鞋垫」），逐级回退到更短的词
                tries = [kw] + [w for w in kw.split() if w and w != kw]
                for t in tries:
                    _log(tid, f"在短视频榜搜索「{t}」…")
                    res = s.search(t)
                    if res["items"]:
                        items = res["items"]
                        note = f"搜索「{t}」命中 {len(items)} 条"
                        break
                    note = f"搜索「{t}」无结果"
                if not items:
                    _log(tid, "关键字都没搜到，回退到全榜第一页")
                    res = s.fetch_video_rank_pages(pages=1)
                    items = res["items"]
                    note += "，已回退到全榜"
            else:
                _log(tid, "没有商品名关键字，直接读第一页")
                res = s.fetch_video_rank_pages(pages=1)
                items = res["items"]
                note = f"榜单第一页 {len(items)} 条"

            dts = s.page_date_value() or "1795276800,1795795200"
            _log(tid, note, items=len(items))

            products = [{
                "rank": it["rank"],
                "product_id": it["product_id"],
                "name": it["name"],
                "price_band": it["price_band"],
                "detail_url": it["detail_url"],
                "compass_detail_url": it["compass_detail_url"],
                "videos": [v["ref"] for v in (it.get("videos") or [])][:10],
            } for it in items]
            _log(tid, "商品与竞品详情链接已就绪", products=products[:10])

            # ---- 3. 逐个商品取视频链接 ----
            picked = []
            quota_hit = False
            for p in products[:max_products]:
                if quota_hit:
                    break
                _log(tid, f"打开竞品详情：{p['name'][:18]}")
                got = s.detail_video_links(p["product_id"], dts)
                if got.get("quota_hit"):
                    quota_hit = True
                    _log(tid, "今日竞品详情查看已达上限（10 个/天），停止")
                    p["error"] = "daily_quota"
                    picked.append(p)
                    break
                p["video_links"] = got.get("links") or []
                _log(tid, f"  {p['name'][:16]} 拿到 {len(p['video_links'])} 条视频链接")
                picked.append(p)

        links_n = sum(len(p.get("video_links") or []) for p in picked)
        summary = f"{len(picked)} 个商品 · {links_n} 条视频链接"
        if quota_hit:
            summary += " · 已达每日竞品详情上限"
        # 进度里的 products 是刚搜索到的候选；收尾时换成真正带 video_links 的结果。
        tasks.update(tid, products=picked, items=len(items), note=note)
        result = {
            "task_id": tid, "ok": True, "q": q, "slots": slots,
            "keyword": kw, "products": picked, "note": note,
            "quota_hit": quota_hit,
            "elapsed": round(time.time() - t0, 1),
        }
        # 结果先落到本地，切页/刷新后还可在“智能选品”的最近结果里入库或丢弃。
        save_last_pick(result)
        tasks.finish(tid, "ok", summary, round((time.time() - t0) * 1000, 1))
        return result
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        tasks.finish(tid, "error", str(e), round((time.time() - t0) * 1000, 1))
        return {"task_id": tid, "ok": False, "error": str(e)}
