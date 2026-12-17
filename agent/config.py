"""集中配置。所有外部依赖通过 provider 开关切换，不改上层代码。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def _load_dotenv() -> None:
    """把项目根目录的 .env 读进 os.environ。

    已存在的环境变量优先，.env 只补空缺 —— 这样机器上配的 Key 不会被文件覆盖。
    """
    p = ROOT / ".env"
    if not p.is_file():
        return
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _flag(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Config:
    # ---- 模型 ----
    llm_base: str
    llm_key: str
    llm_model: str

    # ---- provider 开关 ----
    douyin_provider: str          # fake | live
    video_provider: str           # fake | seedance
    analyze_mode: str             # fixture | live
    asr_mode: str                 # fixture | live

    # ---- ASR ----
    whisper_model: str            # tiny | base | small | medium | large-v3
    whisper_device: str           # cpu | cuda
    whisper_compute: str          # int8 | float16

    # ---- 百炼出图 ----
    dashscope_base: str
    dashscope_key: str
    model_img2img: str
    model_txt2img: str
    dashscope_llm: str

    # ---- 火山方舟视频生成 ----
    ark_base: str
    ark_key: str
    ark_model: str

    # ---- 运行控制 ----
    auto_approve: bool            # True 时跳过所有人工卡点，用于仿真跑通
    top_n_default: int

    # ---- 路径 ----
    data_dir: Path
    runs_dir: Path
    db_path: Path
    assets_dir: Path
    models_dir: Path

    extra: dict = field(default_factory=dict)


def load() -> Config:
    _load_dotenv()
    runs = DATA / "runs"
    assets = DATA / "assets"
    for p in (DATA, runs, assets, DATA / "db"):
        p.mkdir(parents=True, exist_ok=True)

    cfgs = dict(
        llm_base=_env("LLM_BASE", "http://127.0.0.1:7864/v1"),
        llm_key=_env("LLM_KEY"),
        llm_model=_env("LLM_MODEL", "deepseek-v4.1-flash").lower(),
        douyin_provider=_env("DOUYIN_PROVIDER", "fake").lower(),
        video_provider=_env("VIDEO_PROVIDER", "fake").lower(),
        analyze_mode=_env("ANALYZE_MODE", "fixture").lower(),
        asr_mode=_env("ASR_MODE", "live").lower(),
        whisper_model=_env("WHISPER_MODEL", "small"),
        whisper_device=_env("WHISPER_DEVICE", "cpu"),
        whisper_compute=_env("WHISPER_COMPUTE", "int8"),
        dashscope_base=_env("DASHSCOPE_BASE", "https://dashscope.aliyuncs.com"),
        dashscope_key=_env("DASHSCOPE_API_KEY"),
        model_img2img=_env("MODEL_IMG2IMG", "qwen-image-2.1-pro"),
        model_txt2img=_env("MODEL_TXT2IMG", "wanx2.1-t2i-turbo"),
        dashscope_llm=_env("DASHSCOPE_LLM", "qwen-plus"),
        ark_base=_env("ARK_BASE", "https://ark.cn-beijing.volces.com/api/v3"),
        ark_key=_env("ARK_API_KEY"),
        ark_model=_env("ARK_MODEL", "doubao-seedance-2-5-flash-261115"),
        auto_approve=_flag("AUTO_APPROVE", True),
        top_n_default=int(_env("TOP_N_DEFAULT", "10")),
        data_dir=DATA,
        runs_dir=runs,
        assets_dir=assets,
        models_dir=ROOT / "models",
        db_path=DATA / "db" / "checkpoint.sqlite",
    )
    cfg = Config(**cfgs)
    if cfg.llm_key and cfg.llm_key != cfg.llm_key.strip():
        raise ValueError("LLM_KEY 含首尾空白")
    return cfg


CFG = load()
