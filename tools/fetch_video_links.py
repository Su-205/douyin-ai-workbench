"""抓竞品详情「视频分析」里的 10 条爆火短视频链接。

链路：
    video_ref → POST /compass_api/shop/common/market/entity_by_ref
              → {video_id, play_url}
    视频页链接 = https://www.douyin.com/video/{video_id}

配额：每次解析消耗 1 个（响应里的 remaining_cnt）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from agent.compass import RANK_PAGE, CompassSession  # noqa: E402

PROFILE = ROOT / ".browser-profile"
DETAIL = ("https://compass.jinritemai.com/shop/chance/rank-product/detail"
          "?product_id={pid}&date_type=21&date_value={dts}"
          "&from_page=%2Fshop%2Fchance%2Fmerchandise-product-rank")


def log(m: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def grab_product(pg, url: str) -> dict:
    """打开详情页 → 点视频分析 → 返回 10 条 {ref,title} + 一个可复用的签名 URL。"""
    cap: dict = {}

    def on_resp(r):
        if "flow_more" in r.url and "flow" not in cap:
            try:
                cap["flow"] = r.json()
            except Exception:  # noqa: BLE001
                pass
        if "entity_by_ref" in r.url and "ref_url" not in cap:
            cap["ref_url"] = r.url

    def on_req(r):
        if "entity_by_ref" in r.url and "ref_body" not in cap:
            cap["ref_body"] = r.post_data

    pg.on("response", on_resp)
    pg.on("request", on_req)
    try:
        pg.goto(url, wait_until="domcontentloaded", timeout=60000)
        pg.wait_for_timeout(4500)
        try:
            pg.get_by_text("视频分析", exact=True).first.click(timeout=8000)
        except Exception:  # noqa: BLE001
            pass
        deadline = time.time() + 20
        while time.time() < deadline and "flow" not in cap:
            pg.wait_for_timeout(500)

        if "flow" not in cap:
            return {"videos": [], "ref_url": None, "ref_body": None}

        vids = []
        for it in cap["flow"].get("data") or []:
            vbi = (it.get("base_info") or {}).get("video_base_info") or {}
            if vbi.get("video_ref"):
                vids.append({"ref": vbi["video_ref"],
                             "title": vbi.get("video_title") or ""})

        # 点第一个缩略图，拿到带签名的 entity_by_ref 请求
        if vids and "ref_url" not in cap:
            try:
                pg.locator("table tbody tr").nth(1).locator(
                    "div[style*='cursor: pointer']").first.click(timeout=8000)
                t0 = time.time()
                while time.time() - t0 < 8 and "ref_url" not in cap:
                    pg.wait_for_timeout(400)
            except Exception:  # noqa: BLE001
                pass
        return {"videos": vids, "ref_url": cap.get("ref_url"),
                "ref_body": cap.get("ref_body")}
    finally:
        pg.remove_listener("response", on_resp)
        pg.remove_listener("request", on_req)


def main() -> None:
    pages = 1   # 只要第一页 10 个商品
    with CompassSession() as s:
        log("抓短视频榜（拿 20 个商品）…")
        res = s.fetch_video_rank_pages(pages=pages)
        items = res["items"][:20]
        dts = s.page_date_value() or "1795276800,1795795200"
        log(f"拿到 {len(items)} 个商品")

        out = []
        quota = None
        stopped = False
        for idx, it in enumerate(items, 1):
            if stopped:
                out.append({"rank": it["rank"], "name": it["name"], "videos": []})
                continue
            pid = it["product_id"]
            url = DETAIL.format(pid=pid, dts=dts)
            g = grab_product(s.page, url)
            vids = g["videos"]
            links = []
            reused = g.get("ref_url")
            body_tpl = g.get("ref_body")
            for i, v in enumerate(vids, 1):
                vid_id = None
                if reused and body_tpl:
                    try:
                        body = json.loads(body_tpl)
                        body["ref"] = v["ref"]
                        r = s.ctx.request.post(
                            reused, data=json.dumps(body),
                            headers={"Content-Type": "application/json",
                                     "Referer": url})
                        js = r.json()
                        if js.get("remaining_cnt") is not None:
                            quota = js["remaining_cnt"]
                        if js.get("st") == 0:
                            vv = ((js.get("entity") or {}).get("video") or {})
                            vid_id = vv.get("video_id")
                        else:
                            log(f"  ✗ {it['name'][:14]} 第{i}条失败 st={js.get('st')} "
                                f"msg={js.get('msg')}")
                            if js.get("st") not in (0,):
                                stopped = True
                                break
                    except Exception as e:  # noqa: BLE001
                        log(f"  解析异常：{e!r}"[:120])
                        stopped = True
                        break
                if vid_id:
                    links.append({"video_id": vid_id,
                                  "url": f"https://www.douyin.com/video/{vid_id}",
                                  "title": v.get("title") or ""})
            out.append({"rank": it["rank"], "name": it["name"], "links": links})
            log(f"{idx:>2}. {it['name'][:26]}  解析 {len(links)}/10  剩余配额 {quota}")

        (ROOT / "data" / "video_links.json").write_text(
            json.dumps({"quota_left": quota, "items": out},
                       ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"已存 data/video_links.json  剩余配额 {quota}")


if __name__ == "__main__":
    main()
