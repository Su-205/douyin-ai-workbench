"""抖店罗盘 · 商品榜单采集。

思路：不用点「查看详情」（那是纯 JS 按钮，没有 href），
直接调它背后的接口 `product_card_hot_v2`，
接口里 `product_info.product_detail_h5_url` 就是详情页地址。

鉴权靠浏览器 profile 里的登录态，接口请求用 `context.request` 复用 cookie。

    python -m agent.compass            # 跑一次，导出前 10 名
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from .config import CFG

PROFILE = CFG.data_dir.parent / ".browser-profile"
RANK_PAGE = ("https://compass.jinritemai.com/shop/chance/merchandise-product-rank"
             "?rank_type=3&from_page=%2Fshop%2Fmerchandise-traffic")
API_KEY = "product_card_hot_v2"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")

# 榜单类型 -> 页面上那个 tab 的 rank_type
RANK_TYPES = {
    "total": 1,     # 总榜
    "search": 2,    # 搜索榜
    "product_card": 3,  # 商品卡榜
    "live": 4,      # 直播榜
    "short_video": 5,   # 短视频榜
}


@dataclass
class Range:
    """接口给的是区间值，不是精确数。"""
    low: float | None = None
    high: float | None = None
    unit: str = ""

    @classmethod
    def parse(cls, obj: dict) -> "Range":
        if not isinstance(obj, dict):
            return cls()
        vr = obj.get("value_range") or []
        if len(vr) >= 2:
            return cls(float(vr[0]["value"]), float(vr[1]["value"]), vr[0].get("unit", ""))
        v = obj.get("value")
        if isinstance(v, (int, float)):
            return cls(float(v), float(v), obj.get("unit", ""))
        return cls()

    def money(self) -> str:
        if self.low is None:
            return ""
        lo, hi = self.low / 100, (self.high or self.low) / 100
        f = lambda x: f"{x/10000:.1f}万" if x >= 10000 else f"{x:,.0f}"
        return f"¥{f(lo)}" if lo == hi else f"¥{f(lo)}-{f(hi)}"

    def ratio(self) -> str:
        if self.low is None:
            return ""
        lo, hi = self.low * 100, (self.high or self.low) * 100
        return f"{lo:.1f}%" if lo == hi else f"{lo:.0f}%-{hi:.0f}%"

    def number(self) -> str:
        if self.low is None:
            return ""
        lo, hi = self.low, self.high or self.low
        f = lambda x: f"{x:,.0f}"
        return f if lo == hi else f"{f(lo)}-{f(hi)}"


def _date_value(begin: str | None, end: str | None) -> str:
    """把 '2026/11/22 00:00:00' 转成罗盘详情页要的秒级时间戳对。"""
    from datetime import datetime

    def ts(s: str) -> int:
        return int(datetime.strptime(s.split(" ")[0].replace("/", "-"), "%Y-%m-%d").timestamp())

    if not begin or not end:
        return ""
    try:
        return f"{ts(begin)},{ts(end)}"
    except Exception:  # noqa: BLE001
        return ""


def normalize(item: dict) -> dict:
    pi = item.get("product_info") or {}
    si = item.get("shop_info") or {}
    return {
        "rank": item.get("rank"),
        "product_id": pi.get("id"),
        "name": pi.get("name"),
        "price_band": pi.get("price_bin"),
        "image": pi.get("image"),
        "detail_url": pi.get("product_detail_h5_url"),
        "shop": si.get("name") or si.get("shop_name") or si.get("nickname") or "",
        "pay_amt": Range.parse(item.get("pay_amt")),
        "clicks": Range.parse(item.get("product_click_cnt")),
        "pay_rate": Range.parse(item.get("click_pay_rate")),
        "pay_cnt": Range.parse(item.get("pay_combo_cnt")),
        "raw": item,
    }


class CompassSession:
    """一次会话：打开榜单页拿到带签名的接口地址，然后直接请求。"""

    def __init__(self, headless: bool = True):
        self.headless = headless
        self._pw = None
        self.ctx = None
        self.page = None
        self._api_url: str | None = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.ctx = self._pw.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=self.headless, user_agent=UA,
            viewport={"width": 1680, "height": 1050},
            args=["--disable-blink-features=AutomationControlled"])
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        return self

    def __exit__(self, *exc):
        try:
            if self.ctx:
                self.ctx.close()
        finally:
            if self._pw:
                self._pw.stop()

    # ---------------- 搜索 ----------------
    SEARCH_PH = "可搜索所选条件下的商品名，按回车键搜索"

    def search(self, keyword: str, tab: str = "短视频榜") -> dict:
        """在短视频榜里按商品名搜索，返回第一页结果。

        搜索是这个页面自己的能力：输入框 + 回车，接口会带 search_info 参数。
        我们不去改 URL——a_bogus 签名锁死了参数，只能让页面自己发请求。
        """
        bodies: list[dict] = []

        def on_resp(r):
            if "video_bring_good" in r.url:
                try:
                    bodies.append({"url": r.url, "js": r.json()})
                except Exception:  # noqa: BLE001
                    pass

        self.page.on("response", on_resp)
        self.page.goto(RANK_PAGE, wait_until="domcontentloaded", timeout=60000)
        for _ in range(30):
            self.page.wait_for_timeout(500)
            if self.page.locator("table tbody tr").count() > 2:
                break

        try:
            self.page.get_by_text(tab, exact=True).first.click()
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"点不到「{tab}」：{e!r}") from e

        deadline = time.time() + 25
        while time.time() < deadline and not bodies:
            self.page.wait_for_timeout(400)
        if not bodies:
            raise RuntimeError("切到短视频榜后没收到 video_bring_good 响应")
        # 响应先到、页面榜单状态后切换完成。等 UI 稳定再输入，否则搜索
        # 可能仍用上一个商品卡榜的接口，video_bring_good 不会出现新响应。
        self.page.wait_for_timeout(1500)

        before = len(bodies)
        box = self.page.get_by_placeholder(self.SEARCH_PH).first
        box.click()
        box.fill(keyword)
        self.page.wait_for_timeout(300)
        box.press("Enter")

        deadline = time.time() + 45
        again = False
        while time.time() < deadline and len(bodies) <= before:
            self.page.wait_for_timeout(400)
            # 18 秒仍没结果时再提交一次，抵消页面偶发的首次输入未生效。
            if not again and time.time() > deadline - 27:
                again = True
                box.click()
                box.fill(keyword)
                box.press("Enter")
        if len(bodies) <= before:
            raise RuntimeError("搜索没触发新请求，可能关键字没生效")

        target = bodies[-1]
        q = {k: v[0] for k, v in parse_qs(urlparse(target["url"]).query).items()}
        sent = q.get("search_info") or ""
        if sent and keyword not in sent and sent not in keyword:
            raise RuntimeError(f"接口里的关键字不对：{sent!r} ≠ {keyword!r}")

        dts = self.page_date_value() or "1795276800,1795795200"
        data = target["js"].get("data") or {}
        items = [normalize_video(x, dts) for x in (data.get("data_result") or [])]
        return {"keyword": keyword, "items": items,
                "page": data.get("page_result") or {}, "api": target["url"]}

    # ---------------- 竞品详情 → 视频链接 ----------------
    DETAIL_PAGE = ("https://compass.jinritemai.com/shop/chance/rank-product/detail"
                   "?product_id={pid}&date_type=21&date_value={dts}"
                   "&from_page=%2Fshop%2Fchance%2Fmerchandise-product-rank")
    QUOTA_MARK = "今日查看个数已达上限"

    def detail_video_links(self, product_id: str, dts: str) -> dict:
        """打开竞品详情 → 视频分析 tab → 解析 10 条视频的抖音链接。

        返回 {quota_hit, links:[{video_id,url,title}], error?}
        """
        url = self.DETAIL_PAGE.format(pid=product_id, dts=dts)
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

        self.page.on("response", on_resp)
        self.page.on("request", on_req)
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
            self.page.wait_for_timeout(4500)

            try:
                body = self.page.inner_text("body")
            except Exception:  # noqa: BLE001
                body = ""
            if self.QUOTA_MARK in body:
                return {"quota_hit": True, "links": []}

            try:
                self.page.get_by_text("视频分析", exact=True).first.click(timeout=8000)
            except Exception:  # noqa: BLE001
                pass

            deadline = time.time() + 20
            while time.time() < deadline and "flow" not in cap:
                self.page.wait_for_timeout(500)
            if "flow" not in cap:
                return {"quota_hit": False, "links": [],
                        "error": "视频分析没加载出来"}

            vids = []
            for it in cap["flow"].get("data") or []:
                vbi = (it.get("base_info") or {}).get("video_base_info") or {}
                if vbi.get("video_ref"):
                    vids.append({"ref": vbi["video_ref"],
                                 "title": vbi.get("video_title") or ""})

            # 点第一个缩略图拿一次签名，之后复用给其它 ref
            if vids and "ref_url" not in cap:
                try:
                    self.page.locator("table tbody tr").nth(1).locator(
                        "div[style*='cursor: pointer']").first.click(timeout=8000)
                    t0 = time.time()
                    while time.time() - t0 < 8 and "ref_url" not in cap:
                        self.page.wait_for_timeout(400)
                except Exception:  # noqa: BLE001
                    pass

            ref_url, body_tpl = cap.get("ref_url"), cap.get("ref_body")
            if not ref_url or not body_tpl:
                return {"quota_hit": False, "links": [],
                        "error": "没拿到 entity_by_ref 签名"}

            links = []
            for v in vids:
                try:
                    b = json.loads(body_tpl)
                    b["ref"] = v["ref"]
                    r = self.ctx.request.post(
                        ref_url, data=json.dumps(b),
                        headers={"Content-Type": "application/json", "Referer": url})
                    js = r.json()
                except Exception:  # noqa: BLE001
                    continue
                if js.get("remaining_cnt") == 0:
                    return {"quota_hit": True, "links": links}
                if js.get("st") != 0:
                    continue
                vv = ((js.get("entity") or {}).get("video") or {})
                vid = vv.get("video_id")
                if vid:
                    links.append({"video_id": vid,
                                  "url": f"https://www.douyin.com/video/{vid}",
                                  "title": v["title"]})
            return {"quota_hit": False, "links": links}
        finally:
            self.page.remove_listener("response", on_resp)
            self.page.remove_listener("request", on_req)

    # ---------------- 拿接口模板 ----------------
    def _open_tab(self, tab_label: str | None, api_key: str,
                  timeout: float = 45) -> str:
        """打开榜单页，可选点某个 tab，等 api_key 出现在某个响应里。"""
        holder = {"u": None}

        def on_resp(r):
            if api_key in r.url and not holder["u"]:
                holder["u"] = r.url

        self.page.on("response", on_resp)
        self.page.goto(RANK_PAGE, wait_until="domcontentloaded", timeout=60000)
        for _ in range(30):
            self.page.wait_for_timeout(500)
            if self.page.locator("table tbody tr").count() > 2:
                break

        if tab_label:
            try:
                self.page.get_by_text(tab_label, exact=True).first.click()
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"点不到「{tab_label}」tab：{e!r}") from e

        deadline = time.time() + timeout
        while time.time() < deadline and not holder["u"]:
            self.page.wait_for_timeout(500)
        if not holder["u"]:
            raise RuntimeError(
                f"没拿到 {api_key} 接口。多半是登录态失效：跑一次 login.py 重新扫码。")
        return holder["u"]

    def page_date_value(self) -> str:
        """从页面文字里抠出当前日期区间，换算成详情页要的时间戳对。"""
        import re

        try:
            txt = self.page.inner_text("body")
        except Exception:  # noqa: BLE001
            return ""
        found = re.findall(r"(\d{4})/(\d{1,2})/(\d{1,2})", txt)
        if len(found) >= 2:
            a = "/".join(found[0])
            b = "/".join(found[1])
            return _date_value(a, b)
        return ""

    def open_rank_page(self, timeout: float = 45) -> str:
        if self._api_url:
            return self._api_url
        self._api_url = self._open_tab(None, API_KEY, timeout)
        return self._api_url

    # ---------------- 查榜 ----------------
    def fetch_rank(self, page_no: int = 1, page_size: int = 10,
                   rank_type: int | None = None,
                   cate_id: str | None = None) -> dict:
        tpl = self.open_rank_page()
        u = urlparse(tpl)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        q["page_no"] = str(page_no)
        q["page_size"] = str(page_size)
        if cate_id:
            q["category_id"] = cate_id
        url = f"{u.scheme}://{u.netloc}{u.path}?{urlencode(q)}"

        r = self.ctx.request.get(url, headers={"Referer": RANK_PAGE})
        if r.status != 200:
            raise RuntimeError(f"接口返回 {r.status}: {r.text()[:200]}")
        js = r.json()
        if js.get("st") not in (0, None) and js.get("msg"):
            raise RuntimeError(f"业务失败: {js.get('msg')}")
        data = js.get("data") or {}
        items = [normalize(x) for x in (data.get("card_list") or [])]

        # 罗盘内部「竞品详情」页需要 product_id + date_type + date_value(时间戳)
        dts = _date_value(q.get("begin_date"), q.get("end_date"))
        for it in items:
            it["compass_detail_url"] = (
                "https://compass.jinritemai.com/shop/chance/rank-product/detail"
                f"?product_id={it['product_id']}"
                f"&date_type={q.get('date_type', '')}"
                f"&date_value={dts}"
                "&from_page=%2Fshop%2Fchance%2Fmerchandise-product-rank"
            )

        return {
            "items": items,
            "page": data.get("page_result") or {},
            "heads": data.get("data_head") or [],
            "api": url,
        }


    # ---------------- 短视频榜（支持翻页） ----------------
    def fetch_video_rank_pages(self, pages: int = 2) -> dict:
        """短视频榜：点「下一页」翻页收集，最多 pages 页。

        为什么不用改 URL 翻页：`a_bogus` 签名覆盖全部参数，改 page_no 会验签失败
        （11001 当前网络不稳定）。所以只能让页面自己点下一页。
        """
        bodies: list[dict] = []

        def on_resp(r):
            if "video_bring_good" in r.url:
                try:
                    bodies.append({"url": r.url, "js": r.json()})
                except Exception:  # noqa: BLE001
                    pass

        self.page.on("response", on_resp)
        self.page.goto(RANK_PAGE, wait_until="domcontentloaded", timeout=60000)
        for _ in range(30):
            self.page.wait_for_timeout(500)
            if self.page.locator("table tbody tr").count() > 2:
                break

        try:
            self.page.get_by_text("短视频榜", exact=True).first.click()
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"点不到「短视频榜」：{e!r}") from e

        def wait_for(n: int, timeout: float = 25) -> bool:
            deadline = time.time() + timeout
            while time.time() < deadline:
                self.page.wait_for_timeout(400)
                if len(bodies) >= n:
                    return True
            return False

        if not wait_for(1):
            raise RuntimeError("没抓到第 1 页数据，多半是登录态失效")

        for i in range(pages - 1):
            try:
                nxt = self.page.locator("li.aurora-pagination-next")
                if nxt.count() == 0:
                    break
                cls = nxt.first.get_attribute("class") or ""
                if "disabled" in cls:
                    break
                nxt.first.locator("button").first.click()
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"点「下一页」失败：{e!r}") from e
            if not wait_for(i + 2):
                break

        dts = self.page_date_value() or "1795276800,1795795200"
        items: list[dict] = []
        for page_no, b in enumerate(bodies[:pages], start=1):
            data = b["js"].get("data") or {}
            for x in data.get("data_result") or []:
                it = normalize_video(x, dts)
                # 接口的 rank 可能是页内序号，按页补齐成全局名次
                if isinstance(it.get("rank"), int) and it["rank"] <= 10 and page_no > 1:
                    it["rank"] += (page_no - 1) * 10
                items.append(it)

        items.sort(key=lambda x: (x.get("rank") or 0))
        return {
            "items": items,
            "pages_fetched": len(bodies[:pages]),
            "api": bodies[0]["url"] if bodies else "",
        }

    # ---------------- 短视频榜（单页，兼容旧调用） ----------------
    def fetch_video_rank(self, page_no: int = 1, page_size: int = 10) -> dict:
        tpl = self._open_tab("短视频榜", "video_bring_good")
        dts = self.page_date_value() or "1795276800,1795795200"
        r = self.ctx.request.get(tpl, headers={"Referer": RANK_PAGE})
        if r.status != 200:
            raise RuntimeError(f"接口返回 {r.status}: {r.text()[:200]}")
        js = r.json()
        if js.get("st") not in (0, None):
            raise RuntimeError(f"接口业务失败 {js.get('st')}: {js.get('msg')}")
        data = js.get("data") or {}
        if isinstance(data, list):
            data = {}
        items = [normalize_video(x, dts) for x in (data.get("data_result") or [])]
        return {"items": items, "page": data.get("page_result") or {}, "api": tpl}


def normalize_video(item: dict, date_value: str) -> dict:
    pi = item.get("product_info") or {}
    shops = pi.get("shop_list") or []
    shop = ""
    if shops:
        shop = ((shops[0].get("author_info") or {}).get("author_nick_name")) or ""
    videos = []
    for v in item.get("video_list") or []:
        videos.append({
            "author": v.get("author_name") or "",
            "title": v.get("video_name") or "",
            "cover": v.get("video_img") or "",
            "ref": v.get("video_ref") or "",
            "publish_ts": v.get("publish_ts"),
        })
    return {
        "rank": pi.get("rank") or item.get("rank"),
        "product_id": pi.get("id"),
        "name": pi.get("name"),
        "price_band": pi.get("price_bin"),
        "image": pi.get("image_url") or pi.get("image"),
        "detail_url": pi.get("product_detail_h5_url"),
        "shop": shop,
        "pay_amt": Range.parse(item.get("pay_amt")),
        "clicks": Range.parse(item.get("product_click_cnt")),
        "pay_cnt": Range.parse(item.get("pay_combo_cnt")),
        "video_cnt": Range.parse(item.get("video_cnt")),
        "videos": videos,
        "compass_detail_url": (
            "https://compass.jinritemai.com/shop/chance/rank-product/detail"
            f"?product_id={pi.get('id')}&date_type=21&date_value={date_value}"
            "&from_page=%2Fshop%2Fchance%2Fmerchandise-product-rank"),
        "raw": item,
    }


def top(n: int = 10, **kw) -> list[dict]:
    with CompassSession() as s:
        res = s.fetch_rank(page_no=1, page_size=n, **kw)
        return res["items"]


if __name__ == "__main__":
    import sys

    n = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    with CompassSession() as s:
        res = s.fetch_rank(page_no=1, page_size=n)
    items = res["items"]
    print(f"共 {len(items)} 条  page={json.dumps(res['page'], ensure_ascii=False)}\n")
    for it in items:
        print(f"{it['rank']:>3}. {it['name'][:38]}")
        print(f"     {it['price_band']}  |  {it['shop']}  |  支付 {it['pay_amt'].money()}  "
              f"点击 {it['clicks'].number()}  转化 {it['pay_rate'].ratio()}")
        print(f"     {it['detail_url']}")
    out = CFG.data_dir / "compass_top.json"
    out.write_text(json.dumps(
        [{k: v for k, v in it.items() if k != "raw"} for it in items],
        ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\n已存 {out}")
