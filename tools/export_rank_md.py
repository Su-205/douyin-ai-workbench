"""抓罗盘榜单，导出 markdown 供人工核对。

    .venv\\Scripts\\python.exe tools\\export_rank_md.py [条数] [video|card]

默认抓「短视频榜」（每个商品带关联视频）；card 抓商品卡榜。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.compass import CompassSession  # noqa: E402


def money(r) -> str:
    if r.low is None:
        return "—"
    lo, hi = r.low / 100, r.high / 100
    f = lambda x: f"{x/10000:.1f}万" if x >= 10000 else f"{x:,.0f}"
    return f"¥{f(lo)}" if lo == hi else f"¥{f(lo)} – ¥{f(hi)}"


def ratio(r) -> str:
    if r.low is None:
        return "—"
    lo, hi = r.low * 100, r.high * 100
    return f"{lo:.0f}%" if lo == hi else f"{lo:.0f}% – {hi:.0f}%"


def number(r) -> str:
    if r.low is None:
        return "—"
    lo, hi = r.low, r.high
    return f"{lo:,.0f}" if lo == hi else f"{lo:,.0f} – {hi:,.0f}"


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    mode = (sys.argv[2] if len(sys.argv) > 2 else "video").lower()
    pages = max(1, (n + 9) // 10) if mode != "card" else 1

    with CompassSession() as s:
        if mode == "card":
            res = s.fetch_rank(page_no=1, page_size=n)
            items, total, api = res["items"], res["page"].get("total"), res["api"]
        else:
            res = s.fetch_video_rank_pages(pages=pages)
            items, total, api = res["items"][:n], 200, res["api"]

        cat_label = ""
        try:
            texts = s.page.eval_on_selector_all(
                "[class*=select-selection-item], [class*=select-selection], [title]",
                "els => els.map(e => (e.innerText || e.getAttribute('title') || '').trim())")
            cands = [t for t in texts if "/" in t and 4 < len(t) < 60 and "http" not in t]
            if cands:
                cat_label = max(cands, key=len)
        except Exception:  # noqa: BLE001
            pass

    from urllib.parse import unquote_plus

    q = api.split("?")[1] if "?" in api else ""
    params = {p.split("=", 1)[0]: unquote_plus(p.split("=", 1)[1])
              for p in q.split("&") if "=" in p}

    title = "短视频榜" if mode != "card" else "商品卡榜"
    L: list[str] = []
    A = L.append

    A(f"# 罗盘商品榜单 · {title}")
    A("")
    A(f"- **抓取时间**：{time.strftime('%Y-%m-%d %H:%M:%S')}")
    A(f"- **榜单**：{title}")
    if cat_label:
        A(f"- **行业类目**：{cat_label}")
    A(f"- **category_id**：`{params.get('category_id', '—')}`")
    A(f"- **page_size**：`{params.get('page_size', '—')}`　"
      f"**page_no**：`{params.get('page_no', '—')}`")
    A(f"- **数据总量**：{total} 条；本页导出 {len(items)} 条")
    A(f"- **接口**：`{api.split('?')[0].split('compass_api')[-1]}`")
    A("")
    A("> ⚠️ 所有金额、次数、比率都是**区间值**，不是精确数。排序请用区间下限或中点。")
    A("")
    A("---")
    A("")
    A("## 一、榜单总览")
    A("")

    if mode == "card":
        A("| # | 商品 | 价格带 | 店铺 | 用户支付金额 | 点击次数 | 点击成交转化率 | 商品卡成交件数 |")
        A("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for it in items:
            A(f"| {it['rank']} | {(it['name'] or '').replace('|','／')} | {it['price_band'] or '—'} | "
              f"{(it['shop'] or '—').replace('|','／')} | {money(it['pay_amt'])} | "
              f"{number(it['clicks'])} | {ratio(it['pay_rate'])} | {number(it['pay_cnt'])} |")
    else:
        A("| # | 商品 | 价格带 | 店铺 | 用户支付金额 | 点击次数 | 成交件数 | 关联视频数 |")
        A("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for it in items:
            A(f"| {it['rank']} | {(it['name'] or '').replace('|','／')} | {it['price_band'] or '—'} | "
              f"{(it['shop'] or '—').replace('|','／')} | {money(it['pay_amt'])} | "
              f"{number(it['clicks'])} | {number(it['pay_cnt'])} | {len(it.get('videos') or [])} |")

    A("")
    A("---")
    A("")
    A("## 二、每个商品：详情链接 + 关联视频")
    A("")

    for it in items:
        A(f"### {it['rank']}. {it['name']}")
        A("")
        A(f"- 商品 ID：`{it['product_id']}`")
        A(f"- 价格带：{it['price_band'] or '—'}　店铺：{it['shop'] or '—'}")
        if mode == "card":
            A(f"- 支付金额：{money(it['pay_amt'])}　点击：{number(it['clicks'])}　"
              f"转化率：{ratio(it['pay_rate'])}　成交件数：{number(it['pay_cnt'])}")
        else:
            A(f"- 支付金额：{money(it['pay_amt'])}　点击：{number(it['clicks'])}　"
              f"成交件数：{number(it['pay_cnt'])}　关联视频：{number(it['video_cnt'])}")
        A("- **罗盘竞品详情**（点「查看详情」实际跳转）：  ")
        A(f"  <{it['compass_detail_url']}>")
        A("- **商品消费者页**：  ")
        A(f"  <{it['detail_url']}>")

        vids = it.get("videos") or []
        if vids:
            A("")
            A(f"关联带货视频（{len(vids)} 条，列前 3）：")
            for j, v in enumerate(vids[:3], 1):
                vt = (v.get("title") or "").replace("\n", " ")
                A(f"  {j}. {vt[:70]}　—— {v.get('author','')}")
        A("")

    A("---")
    A("")
    A("## 三、说明")
    A("")
    A("1. 数据来自榜单页背后的接口，不是 DOM 抓取——「查看详情」是纯 JS 按钮，没有 href。")
    A("2. 罗盘竞品详情需要 `product_id` + `date_type` + `date_value`（起止秒级时间戳），"
      "已按页面当前时间区间算好。")
    A("3. 短视频榜每个商品带最多 10 条关联带货视频（标题、作者、封面），"
      "正好可以接「拆解爆款视频」那条链路。")
    A("4. 视频的 `video_jump_url` / `video_play_url` 在该接口里是空的，"
      "要拿播放地址需要另一个接口。")
    A("")

    out = ROOT / "docs" / f"罗盘{title}-{time.strftime('%Y%m%d')}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")
    print(f"WROTE {out}  ({len(items)} 条)")


if __name__ == "__main__":
    main()
