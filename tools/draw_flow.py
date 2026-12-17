"""Render the end-to-end agent flow as a PNG flowchart."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REG = r"C:\Windows\Fonts\msyh.ttc"
BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
S = 2  # supersample factor

W, H = 1520, 1950

INK = "#1F2328"
MUTED = "#6B7280"
ARROW = "#5F6B7A"
BLUE = "#4A6FA5"
AMBER, AMBER_F, AMBER_T = "#D29922", "#FFF8E6", "#8A5A00"
ORANGE, ORANGE_F, ORANGE_T = "#C8702F", "#FDEEE4", "#9A4A16"
GREEN, GREEN_F, GREEN_T = "#2E8B57", "#E9F5EE", "#1E6B45"
GRAY, GRAY_F = "#9AA0A6", "#F5F6F7"


def px(v):
    return int(round(v * S))


img = Image.new("RGB", (W * S, H * S), "white")
dr = ImageDraw.Draw(img)


def F(size, bold=False):
    return ImageFont.truetype(BOLD if bold else REG, int(size * S))


def tlen(text, fnt):
    return dr.textlength(text, font=fnt) / S


def wrapped(text, fnt, maxw):
    lines, cur = [], ""
    for ch in text:
        if not cur and ch == " ":
            continue
        if tlen(cur + ch, fnt) <= maxw:
            cur += ch
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def poly(pts, fill, outline=None, width=2):
    dr.polygon([(px(a), px(b)) for a, b in pts], fill=fill,
               outline=outline, width=px(width) if outline else 0)


def dashed(p1, p2, color, dash=9, gap=7, width=2):
    x1, y1 = p1
    x2, y2 = p2
    dist = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
    if dist == 0:
        return
    ux, uy = (x2 - x1) / dist, (y2 - y1) / dist
    t = 0.0
    while t < dist:
        a = t
        b = min(t + dash, dist)
        dr.line([px(x1 + ux * a), px(y1 + uy * a), px(x1 + ux * b), px(y1 + uy * b)],
                fill=color, width=px(width))
        t += dash + gap


def head(p, d, color, L=12, Wd=5.5):
    ux, uy = d
    ex, ey = p
    bx, by = ex - ux * L, ey - uy * L
    nx, ny = -uy, ux
    poly([(ex, ey), (bx + nx * Wd, by + ny * Wd), (bx - nx * Wd, by - ny * Wd)], color)


def path(points, color=ARROW, dash=False, arrow=True, width=2):
    for i in range(len(points) - 1):
        if dash:
            dashed(points[i], points[i + 1], color, width=width)
        else:
            dr.line([px(points[i][0]), px(points[i][1]),
                     px(points[i + 1][0]), px(points[i + 1][1])],
                    fill=color, width=px(width))
    if arrow and len(points) >= 2:
        (x1, y1), (x2, y2) = points[-2], points[-1]
        dx, dy = x2 - x1, y2 - y1
        dist = (dx * dx + dy * dy) ** 0.5
        head((x2, y2), (dx / dist, dy / dist), color)


def rect_node(cx, cy, w, h, text, fill, stroke, tcolor, size=20, bold=False):
    dr.rounded_rectangle([px(cx - w / 2), px(cy - h / 2), px(cx + w / 2), px(cy + h / 2)],
                         radius=px(10), fill=fill, outline=stroke, width=px(2))
    fnt = F(size, bold)
    lines = wrapped(text, fnt, w - 34)
    lh = size * 1.32
    y = cy - lh * len(lines) / 2 + lh / 2
    for ln in lines:
        dr.text((px(cx), px(y)), ln, font=fnt, fill=tcolor, anchor="mm")
        y += lh


def diamond(cx, cy, w, h, text, size=19):
    poly([(cx, cy - h / 2), (cx + w / 2, cy), (cx, cy + h / 2), (cx - w / 2, cy)],
         AMBER_F, AMBER, 2)
    fnt = F(size, True)
    dr.text((px(cx), px(cy)), text, font=fnt, fill=AMBER_T, anchor="mm")


# ---------------------------------------------------------------- layout
CX = 400          # spine centre
NW = 620          # node width
NW_D = 380        # diamond width
NH, NH_D = 60, 88
PITCH = 92
Y0 = 172
SX = 1130         # side-branch centre
SW = 470
SH = 62

NODES = [
    ("start", "一句话输入（自然语言）"),
    ("auto", "意图解析 · 抽取槽位（关键词 / 排序维度 / TopN / 佣金率）"),
    ("decision", "槽位确认？"),
    ("manual", "登录态检查 + 人工过滑块"),
    ("auto", "搜索 · 拦截 XHR 获取商品列表"),
    ("decision", "列表接口成功？"),
    ("auto", "详情队列采集（限速 · 断点续爬）"),
    ("auto", "按指标排序 · 取前 N 个商品"),
    ("auto", "抓取关联视频（三级降级）"),
    ("auto", "ASR 转写 + 关键帧抽取"),
    ("auto", "多模态理解 → 爆款框架 JSON"),
    ("auto", "框架库入库（已存在则复用）"),
    ("auto", "自有商品图 + 商品信息 + 创作要求"),
    ("auto", "生成脚本 / 分镜 / 逐镜提示词"),
    ("auto", "Seedance 生成样片（draft）"),
    ("decision", "审片通过？"),
    ("auto", "Seedance 生成正式片"),
    ("manual", "后期合成 + 人工核对（字幕 / 价格 / 贴片 / AI 标识）"),
    ("end", "成片投放"),
]

STYLE = {
    "auto": (lambda: ("white", BLUE, INK)),
    "node": (lambda: ("white", BLUE, INK)),
    "manual": (lambda: (ORANGE_F, ORANGE, ORANGE_T)),
    "start": (lambda: (GREEN_F, GREEN, GREEN_T)),
    "end": (lambda: (GREEN_F, GREEN, GREEN_T)),
}

ys = [Y0 + i * PITCH for i in range(len(NODES))]

# ---------------------------------------------------------------- header
dr.text((px(90), px(56)), "抖音选品智能体 · 端到端流程", font=F(33, True), fill=INK, anchor="lm")
dr.text((px(92), px(98)), "一句话 → 选品 → 拆爆款 → 换商品 → 出成片", font=F(18), fill=MUTED, anchor="lm")

# ---------------------------------------------------------------- legend
lx, ly = 962, 46
dr.rounded_rectangle([px(lx - 14), px(ly - 16), px(lx + 470), px(ly + 116)],
                     radius=px(8), fill="white", outline="#E3E6EA", width=px(1))
dr.text((px(lx), px(ly - 2)), "图例", font=F(15, True), fill=MUTED, anchor="lm")
legend = [
    ("white", BLUE, "自动执行", False),
    (AMBER_F, AMBER, "判断分支", False),
    (ORANGE_F, ORANGE, "需要人工", False),
    (GRAY_F, GRAY, "降级 / 回退", True),
]
for i, (fill, stroke, label, dash) in enumerate(legend):
    yy = ly + 26 + i * 26
    if dash:
        dashed((lx + 2, yy), (lx + 34, yy), stroke, width=2)
    else:
        dr.rounded_rectangle([px(lx), px(yy - 8), px(lx + 36), px(yy + 8)],
                             radius=px(4), fill=fill, outline=stroke, width=px(2))
    dr.text((px(lx + 48), px(yy)), label, font=F(16), fill="#3C4350", anchor="lm")

# ---------------------------------------------------------------- group dividers
def divider(y, label):
    fnt = F(16, True)
    dashed((90, y), (710, y), "#CFD4DB", dash=6, gap=6, width=1.5)
    # label sits left of the spine so the flow arrow passes through the boundary
    lx = 196
    bb = dr.textbbox((px(lx), px(y)), label, font=fnt, anchor="mm")
    dr.rounded_rectangle([bb[0] - px(12), bb[1] - px(3), bb[2] + px(12), bb[3] + px(3)],
                         radius=px(9), fill="white")
    dr.text((px(lx), px(y)), label, font=fnt, fill="#8A9099", anchor="mm")


DIV1 = (ys[8] + ys[9]) / 2
DIV2 = (ys[11] + ys[12]) / 2
divider(DIV1, "② 理解：视频 → 框架")
divider(DIV2, "③ 生成：框架 → 成片")

# ---------------------------------------------------------------- nodes
for i, (kind, text) in enumerate(NODES):
    cy = ys[i]
    if kind == "decision":
        diamond(CX, cy, NW_D, NH_D, text)
    else:
        fill, stroke, tcolor = STYLE[kind]()
        rect_node(CX, cy, NW, NH, text, fill, stroke, tcolor,
                  size=20, bold=(kind in ("start", "end")))

# ---------------------------------------------------------------- spine arrows
for i in range(len(NODES) - 1):
    y_from = ys[i] + (NH_D / 2 if NODES[i][0] == "decision" else NH / 2)
    y_to = ys[i + 1] - (NH_D / 2 if NODES[i + 1][0] == "decision" else NH / 2)
    path([(CX, y_from + 1), (CX, y_to - 1)])
    if NODES[i][0] == "decision":
        dr.text((px(CX + 18), px((y_from + y_to) / 2)), "是", font=F(15, True),
                fill=AMBER_T, anchor="lm")

# ---------------------------------------------------------------- side branches
SIDES = [
    dict(idx=2, text="回退修改指令", back=1),
    dict(idx=5, text="DOM 兜底 → 人工导出 CSV", back=6),
    dict(idx=15, text="改提示词 / 换素材，重试 ≤ 3 次", back=14),
]

for item in SIDES:
    i = item["idx"]
    cy = ys[i]
    rect_node(SX, cy, SW, SH, item["text"], GRAY_F, GRAY, "#4B5563", size=18)
    # decision -> side
    path([(CX + NW_D / 2, cy), (SX - SW / 2 - 2, cy)], dash=True)
    dr.text((px(CX + NW_D / 2 + 30), px(cy - 18)), "否", font=F(15, True), fill=AMBER_T, anchor="lm")
    # side -> back target
    tx = SX - SW / 2
    back_y = ys[item["back"]]
    path([(tx, cy), (800, cy), (800, back_y), (CX + NW / 2 + 2, back_y)], dash=True)

# ---------------------------------------------------------------- footer
dr.text((px(90), px(H - 34)),
        "实线＝自动链路　虚线＝降级或回退　橙色＝必须由人完成的节点",
        font=F(15), fill="#8A9099", anchor="lm")

img = img.resize((W, H), Image.LANCZOS)
_out = Path(__file__).resolve().parent.parent / "docs" / "流程图.png"
_out.parent.mkdir(parents=True, exist_ok=True)
img.save(str(_out))
print("WROTE", img.size)
