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
import time
import traceback
from pathlib import Path

from . import compass, dedup, flow, tasks
from .config import CFG

DETAIL = ("https://compass.jinritemai.com/shop/chance/rank-product/detail"
          "?product_id={pid}&date_type=21&date_value={dts}"
          "&from_page=%2Fshop%2Fchance%2Fmerchandise-product-rank")

_QUOTA_MARK = "今日查看个数已达上限"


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

        return {
            "task_id": tid, "ok": True, "slots": slots,
            "keyword": kw, "products": picked, "note": note,
            "quota_hit": quota_hit,
            "elapsed": round(time.time() - t0, 1),
        }
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        tasks.finish(tid, "error", str(e))
        return {"task_id": tid, "ok": False, "error": str(e)}
