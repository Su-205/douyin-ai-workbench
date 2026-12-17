"""外部能力提供方。

每个外部依赖都先定接口，再给两套实现：
    fake  —— 今天就能跑，产出可用的假数据 / 真文件
    live  —— 等你提供凭据后填进来，上层代码一行不改

切哪个由环境变量决定：
    DOUYIN_PROVIDER = fake | live
    VIDEO_PROVIDER  = fake | seedance
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .config import CFG

# =====================================================================
# 数据结构
# =====================================================================


@dataclass
class Product:
    product_id: str
    title: str
    price: float
    sales_30d: int
    commission_rate: float      # 百分比，如 15.0
    shop: str
    category: str
    detail_url: str
    main_image: str = ""
    sales_is_range: bool = False
    gmv_estimated: float = 0.0
    metric_missing: bool = False

    def as_dict(self) -> dict:
        return {
            "product_id": self.product_id,
            "title": self.title,
            "price": self.price,
            "sales_30d": self.sales_30d,
            "commission_rate": self.commission_rate,
            "shop": self.shop,
            "category": self.category,
            "detail_url": self.detail_url,
            "main_image": self.main_image,
            "sales_is_range": self.sales_is_range,
            "gmv_estimated": round(self.price * self.sales_30d, 2),
            "metric_missing": self.metric_missing,
        }


@dataclass
class VideoRef:
    video_id: str
    product_id: str
    author: str
    duration_s: float
    play_count: int
    like_count: int
    play_url: str = ""
    local_path: str = ""

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class ShotRequest:
    shot_id: str
    prompt: str
    duration_s: int = 3
    resolution: str = "720p"
    aspect: str = "9:16"          # 9:16 竖屏 / 16:9 横屏 / 1:1 方图 / adaptive
    # 参考素材：str（URL / data:base64 / asset://素材 ID）或 {"url":…, "role":…}
    ref_images: list[str] = field(default_factory=list)


@dataclass
class ShotResult:
    shot_id: str
    status: str                 # queued | running | ready | failed
    path: str = ""
    error_code: str = ""
    message: str = ""


# =====================================================================
# 抖店数据源
# =====================================================================


class DouyinSource(Protocol):
    def search_products(self, keyword: str, sort_by: str = "sales",
                        limit: int = 20) -> list[dict]: ...

    def get_product_detail(self, product_id: str) -> dict: ...

    def get_product_videos(self, product_id: str,
                           limit: int = 3) -> list[dict]: ...


class FakeDouyin:
    """确定性假数据。同一个关键词永远给同一批商品，方便回归对比。"""

    name = "fake"
    CATS = ["家居日用", "厨房用具", "户外运动", "母婴用品"]
    BRANDS = ["轻氧", "拾光", "山野", "初见", "小满", "远山"]

    def _seed(self, s: str) -> int:
        return int(hashlib.md5(s.encode()).hexdigest()[:8], 16)

    def search_products(self, keyword: str, sort_by: str = "sales",
                        limit: int = 20) -> list[dict]:
        base = self._seed(keyword)
        items = []
        for i in range(limit):
            r = (base + i * 7919) % 100000
            price = round(29 + (r % 2600) / 10, 2)
            sales = 500 + (r % 48000)
            items.append(Product(
                product_id=f"P{base % 10000:04d}{i:03d}",
                title=f"{self.BRANDS[i % len(self.BRANDS)]}{keyword} 第{i+1}款",
                price=price,
                sales_30d=sales,
                commission_rate=round(5 + (r % 250) / 10, 1),
                shop=f"{self.BRANDS[(i + 2) % len(self.BRANDS)]}旗舰店",
                category=self.CATS[i % len(self.CATS)],
                detail_url=f"https://example.invalid/detail/{base % 10000:04d}{i:03d}",
                main_image=f"https://example.invalid/img/{base % 10000:04d}{i:03d}.jpg",
            ).as_dict())
        key = {"sales": "sales_30d", "commission": "commission_rate", "price": "price"}[sort_by]
        items.sort(key=lambda x: x[key], reverse=(sort_by != "price"))
        return items

    def get_product_detail(self, product_id: str) -> dict:
        base = self._seed(product_id)
        return {
            "product_id": product_id,
            "description": f"商品 {product_id} 的详情（仿真数据）",
            "stock": 100 + base % 900,
            "video_count": 1 + base % 4,
            "detail_url": f"https://example.invalid/detail/{product_id}",
            "source": "fake",
        }

    def get_product_videos(self, product_id: str, limit: int = 3) -> list[dict]:
        base = self._seed(product_id)
        out = []
        for i in range(min(limit, 1 + base % 3)):
            out.append(VideoRef(
                video_id=f"V{base % 100000:05d}{i}",
                product_id=product_id,
                author=f"达人{(base + i) % 900}",
                duration_s=round(18 + (base + i) % 40, 1),
                play_count=10000 + (base * (i + 3)) % 900000,
                like_count=300 + (base * (i + 2)) % 20000,
                play_url=f"https://example.invalid/v/{base % 100000:05d}{i}.mp4",
            ).as_dict())
        return out


class LiveDouyin:
    """真实抖店采集。等你给 URL + HAR 之后填这里。"""

    name = "live"

    def __init__(self) -> None:
        raise NotImplementedError(
            "LiveDouyin 尚未实现。需要三样东西：\n"
            "  1. 抖店商品搜索页 URL\n"
            "  2. 一次真实搜索的 HAR 或 cURL（用来定位接口和必需 header）\n"
            "  3. 可用的小号登录态（tools/login.py 负责扫码并保存）\n"
            "实现要点见 docs/流程图.html 的「搜索 · 拦截 XHR」节点。"
        )

    def search_products(self, keyword, sort_by="sales", limit=20):  # pragma: no cover
        raise NotImplementedError

    def get_product_detail(self, product_id):  # pragma: no cover
        raise NotImplementedError

    def get_product_videos(self, product_id, limit=3):  # pragma: no cover
        raise NotImplementedError


# =====================================================================
# 视频生成
# =====================================================================


class VideoGenerator(Protocol):
    name: str

    def submit_shot(self, req: ShotRequest) -> str: ...

    def poll_shot(self, job_id: str) -> ShotResult: ...


class FakeVideo:
    """本地占位出片：用 ffmpeg 生成带镜头号的纯色片段，**不联网、不花钱**。

    产出的是真 mp4（真时长、真分辨率、真音轨缺失），能完整走完下游的
    轮询 → 下载 → 拼接 → 预览，用来验证流程和排练参数。
    """

    name = "fake"
    FAKE_DIR = CFG.assets_dir / "fake_shots"

    COLORS = ["0x2E5A88", "0x8A5A00", "0x1E6B45", "0x7A3B5E", "0x3C4350"]
    SIDE = {"480p": 480, "720p": 720, "1080p": 1080}

    def __init__(self) -> None:
        self.FAKE_DIR.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, ShotResult] = {}
        self._ffmpeg = shutil.which("ffmpeg")

    @classmethod
    def _size(cls, resolution: str, aspect: str) -> tuple[int, int]:
        side = cls.SIDE.get(resolution, 720)
        if aspect == "16:9":
            w, h = int(side * 16 / 9), side
        elif aspect == "1:1":
            w, h = side, side
        else:                       # 9:16 竖屏（默认）
            w, h = side, int(side * 16 / 9)
        return w // 2 * 2, h // 2 * 2   # 宽高必须是偶数，否则 yuv420p 报错

    def _draw(self, out: Path, color: str, w: int, h: int, dur: int,
              label: str) -> subprocess.CompletedProcess:
        base = [self._ffmpeg, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", f"color=c={color}:s={w}x{h}:d={dur}:r=24"]
        # ffmpeg 的滤镜参数里 ':' 是分隔符，盘符后面那个冒号必须写成 \:
        font = r"C\:/Windows/Fonts/msyh.ttc"
        if not Path("C:/Windows/Fonts/msyh.ttc").is_file():
            font = r"C\:/Windows/Fonts/arial.ttf"
        fs1 = max(16, min(w, h) // 14)
        fs2 = max(12, fs1 // 2)
        vf = ",".join([
            f"drawtext=fontfile='{font}':text='{label}':fontcolor=white@0.92:"
            f"fontsize={fs1}:x=(w-text_w)/2:y=(h/2)-{int(fs1 * 1.4)}:"
            f"box=1:boxcolor=black@0.4:boxborderw={fs1 // 2}",
            f"drawtext=fontfile='{font}':text='占位片 · 未调用模型':"
            f"fontcolor=white@0.7:fontsize={fs2}:x=(w-text_w)/2:y=(h/2)+{fs2}:"
            f"box=1:boxcolor=black@0.4:boxborderw={fs2 // 2}",
        ])
        cmd = base + ["-vf", vf, "-pix_fmt", "yuv420p", "-r", "24", str(out)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:      # 没有字体重就跑纯色，别让占位片挡流程
            cmd = base + ["-pix_fmt", "yuv420p", "-r", "24", str(out)]
            proc = subprocess.run(cmd, capture_output=True, text=True)
        return proc

    def submit_shot(self, req: ShotRequest) -> str:
        job_id = f"fake-{req.shot_id}"
        out = self.FAKE_DIR / f"{job_id}.mp4"
        if not self._ffmpeg:
            self._jobs[job_id] = ShotResult(
                req.shot_id, "failed", error_code="NO_FFMPEG",
                message="找不到 ffmpeg，无法生成占位片段")
            return job_id
        color = self.COLORS[abs(hash(req.shot_id)) % len(self.COLORS)]
        w, h = self._size(req.resolution, req.aspect)
        label = f"{req.shot_id} · {req.duration_s}s"
        proc = self._draw(out, color, w, h, max(1, int(req.duration_s)), label)
        if proc.returncode != 0:
            self._jobs[job_id] = ShotResult(
                req.shot_id, "failed", error_code="FFMPEG_FAILED",
                message=proc.stderr[-300:])
        else:
            self._jobs[job_id] = ShotResult(req.shot_id, "ready", path=str(out))
        return job_id

    def poll_shot(self, job_id: str) -> ShotResult:
        return self._jobs.get(
            job_id, ShotResult("?", "failed", error_code="NOT_FOUND"))


class SeedanceClient:
    """火山方舟 Seedance 视频生成（真接口）。

    接口（实测确认）：
        POST {ARK_BASE}/contents/generations/tasks   -> {"id": task_id}
        GET  {ARK_BASE}/contents/generations/tasks/{id}
             -> {"status": "queued|running|succeeded|failed",
                 "content": {"video_url": "..."}}

    注意：
      - 账号必须先在该模型上「开通」，否则一律报 ModelNotOpen
      - 出片地址是临时的，当次下载落盘
      - 参数用文本指令追加：--resolution 720p --duration 5 --ratio adaptive
    """

    name = "seedance"
    SHOT_DIR = CFG.assets_dir / "shots"

    STATUS_MAP = {
        "queued": "queued", "running": "running",
        "succeeded": "ready", "failed": "failed", "cancelled": "failed",
    }

    def __init__(self) -> None:
        if not CFG.ark_key:
            raise RuntimeError("ARK_API_KEY 未配置，无法使用 Seedance")
        self.SHOT_DIR.mkdir(parents=True, exist_ok=True)
        self._pending: dict[str, ShotRequest] = {}

    # ---------------- HTTP ----------------
    def _call(self, path: str, method: str = "GET", payload: dict | None = None,
              timeout: int = 90) -> dict:
        import urllib.error
        import urllib.request

        url = CFG.ark_base.rstrip("/") + path
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + CFG.ark_key)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                err = json.loads(raw).get("error") or {}
            except Exception:  # noqa: BLE001
                err = {}
            code = err.get("code") or f"HTTP{e.code}"
            msg = err.get("message") or raw[:300]
            if code == "ModelNotOpen":
                raise RuntimeError(
                    f"模型未开通：{CFG.ark_model}。请到火山方舟控制台 → 开通管理 里激活该模型。"
                ) from e
            raise RuntimeError(f"{code}: {msg}") from e
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"请求失败：{e!r}") from e

    # ---------------- 契约 ----------------
    def submit_shot(self, req: ShotRequest) -> str:
        content: list[dict] = []
        for img in (req.ref_images or [])[:6]:
            # 参考图必须显式标 role，否则会被当成「首帧」，还会因 ratio 不合法被拒：
            #   first_frame  → ratio 只能是 adaptive
            #   reference_image → ratio/duration 无额外限制
            item = img if isinstance(img, dict) else {"url": img}
            content.append({"type": "image_url",
                            "image_url": {"url": item["url"]},
                            "role": item.get("role") or "reference_image"})

        # 参数用文本指令追加。ratio 必须是有名字的比例（9:16 / 16:9 / 1:1 / adaptive），
        # 传 "1280:720" 这种像素值会报 InvalidParameter。
        text = (f"{req.prompt}\n--resolution {req.resolution} "
                f"--duration {max(2, min(15, int(req.duration_s)))} "
                f"--ratio {req.aspect} --watermark false")
        content.append({"type": "text", "text": text})

        js = self._call("/contents/generations/tasks", "POST",
                        {"model": CFG.ark_model, "content": content})
        task_id = js.get("id")
        if not task_id:
            raise RuntimeError(f"没拿到 task_id：{json.dumps(js, ensure_ascii=False)[:300]}")
        self._pending[task_id] = req
        return task_id

    def poll_shot(self, job_id: str) -> ShotResult:
        js = self._call(f"/contents/generations/tasks/{job_id}")
        status = self.STATUS_MAP.get(js.get("status", ""), "running")
        shot_id = getattr(self._pending.get(job_id), "shot_id", job_id)

        if status == "ready":
            url = (js.get("content") or {}).get("video_url")
            if not url:
                return ShotResult(shot_id, "failed", error_code="NO_URL",
                                  message="任务成功但没有 video_url")
            out = self.SHOT_DIR / f"{job_id}.mp4"
            try:
                import urllib.request
                with urllib.request.urlopen(url, timeout=300) as r:
                    out.write_bytes(r.read())
            except Exception as e:  # noqa: BLE001
                return ShotResult(shot_id, "failed", error_code="DOWNLOAD_FAILED",
                                  message=str(e)[:200])
            return ShotResult(shot_id, "ready", path=str(out))

        if status == "failed":
            err = (js.get("error") or {})
            return ShotResult(shot_id, "failed",
                              error_code=err.get("code", "FAILED"),
                              message=(err.get("message") or "")[:300])
        return ShotResult(shot_id, status)


# =====================================================================
# 工厂
# =====================================================================


def get_douyin() -> DouyinSource:
    if CFG.douyin_provider == "live":
        return LiveDouyin()
    return FakeDouyin()


def get_video_generator() -> VideoGenerator:
    if CFG.video_provider == "seedance":
        return SeedanceClient()
    return FakeVideo()


def ensure_dir(p: str | Path) -> Path:
    path = Path(p)
    path.mkdir(parents=True, exist_ok=True)
    return path
