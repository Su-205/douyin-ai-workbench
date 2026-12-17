"""媒体处理：抽音轨、抽帧、拼接、探测。全部走本机 ffmpeg。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


class MediaError(RuntimeError):
    pass


def _run(cmd: list[str]) -> str:
    if not cmd or cmd[0] is None:
        raise MediaError("找不到 ffmpeg，请确认已安装并在 PATH 中")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise MediaError(proc.stderr.strip()[-400:] or "ffmpeg 执行失败")
    return proc.stdout


def probe(path: str | Path) -> dict:
    """返回时长、分辨率等基本信息。"""
    out = _run([FFPROBE, "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", str(path)])
    js = json.loads(out)
    duration = float(js.get("format", {}).get("duration") or 0)
    video = next((s for s in js.get("streams", []) if s.get("codec_type") == "video"), {})
    return {
        "duration_s": round(duration, 2),
        "width": video.get("width"),
        "height": video.get("height"),
        "has_audio": any(s.get("codec_type") == "audio" for s in js.get("streams", [])),
    }


def extract_audio(video: str | Path, out_wav: str | Path) -> str:
    """16kHz 单声道 PCM，直接喂 ASR。"""
    Path(out_wav).parent.mkdir(parents=True, exist_ok=True)
    _run([FFMPEG, "-y", "-loglevel", "error", "-i", str(video),
          "-vn", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le", str(out_wav)])
    return str(out_wav)


def extract_frames(video: str | Path, out_dir: str | Path,
                   every_sec: float = 2.0, max_frames: int = 40,
                   width: int = 640) -> list[dict]:
    """定时抽帧，返回带时间戳的帧列表，超上限按比例抽稀。"""
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob("frame_*.jpg"):
        old.unlink()
    fps = 1.0 / max(every_sec, 0.2)
    vf = f"fps={fps}" + (f",scale={width}:-2" if width else "")
    _run([FFMPEG, "-y", "-loglevel", "error", "-i", str(video),
          "-vf", vf, "-q:v", "4", str(d / "frame_%03d.jpg")])
    files = sorted(d.glob("frame_*.jpg"))
    items = [{"path": str(f), "t": round(i * every_sec, 2)}
             for i, f in enumerate(files)]
    if len(items) > max_frames:
        step = len(items) / max_frames
        items = [items[int(i * step)] for i in range(max_frames)]
        for f in files:
            if str(f) not in {x["path"] for x in items}:
                f.unlink(missing_ok=True)
    return items


def concat(parts: list[str | Path], out_path: str | Path) -> str:
    """等尺寸片段顺序拼接。"""
    if not parts:
        raise MediaError("没有可拼接的片段")
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    listing = out.with_suffix(".txt")
    listing.write_text(
        "\n".join(f"file '{Path(p).as_posix()}'" for p in parts),
        encoding="utf-8")
    _run([FFMPEG, "-y", "-loglevel", "error", "-f", "concat",
          "-safe", "0", "-i", str(listing), "-c", "copy", str(out)])
    listing.unlink(missing_ok=True)
    return str(out)


def detect_scenes(video: str | Path, threshold: float = 0.28,
                  min_shot_s: float = 0.5, max_shots: int = 36) -> list[tuple[float, float]]:
    """场景切分，返回 [(start, end), ...] 秒。

    用 ffmpeg 的 scene 分数检测转场。宁可多切不可少切——
    一个镜头里塞进两个不同画面，逐镜分析就没意义了。
    """
    import re

    info = probe(video)
    duration = float(info.get("duration_s") or 0)
    if duration <= 0:
        return [(0.0, 0.0)]

    proc = subprocess.run(
        [FFMPEG, "-i", str(video), "-filter_complex",
         f"select='gt(scene,{threshold})',showinfo", "-an", "-f", "null", "-"],
        capture_output=True, text=True)
    raw = sorted({round(float(x), 2)
                  for x in re.findall(r"pts_time:([0-9.]+)", proc.stderr or "")})

    # 去掉挨得太近的重复切点
    cuts: list[float] = []
    for c in raw:
        if not (0.2 < c < duration - 0.2):
            continue
        if cuts and c - cuts[-1] < 0.12:
            continue
        cuts.append(c)

    bounds = [0.0] + cuts + [duration]
    shots = [[bounds[i], bounds[i + 1]] for i in range(len(bounds) - 1)]

    # 合并过短的（< min_shot_s）
    merged: list[list[float]] = []
    for s, e in shots:
        if merged and (e - s) < min_shot_s:
            merged[-1][1] = e
        else:
            merged.append([s, e])

    # 极端情况才合并到上限
    while len(merged) > max_shots:
        i = min(range(len(merged)), key=lambda k: merged[k][1] - merged[k][0])
        if i == len(merged) - 1:
            merged[i - 1][1] = merged[i][1]
            merged.pop(i)
        else:
            merged[i][1] = merged[i + 1][1]
            merged.pop(i + 1)

    return [(round(s, 2), round(e, 2)) for s, e in merged]


def grab_frame(video: str | Path, t: float, out_path: str | Path,
               width: int = 1024) -> str:
    """截取指定时间点的一帧。"""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    _run([FFMPEG, "-y", "-loglevel", "error", "-ss", f"{max(0, t):.2f}",
          "-i", str(video), "-frames:v", "1",
          "-vf", f"scale={width}:-2" if width else "null", "-q:v", "3", str(out)])
    return str(out)


def split_video(video: str | Path, out_dir: str | Path,
                chunk_s: float = 30.0) -> list[dict]:
    """按时长切成若干段，每段 ≤ chunk_s 秒。返回 [{index,path,start,end}]。"""
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    total = float(probe(video).get("duration_s") or 0)
    if total <= 0:
        return []

    chunks: list[dict] = []
    start, idx = 0.0, 1
    while start < total - 0.05:
        dur = min(chunk_s, total - start)
        out = d / f"chunk{idx:02d}.mp4"
        _run([FFMPEG, "-y", "-loglevel", "error", "-i", str(video),
              "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
              "-c:a", "aac", "-b:a", "128k", str(out)])
        chunks.append({"index": idx, "path": str(out),
                       "start": round(start, 2),
                       "end": round(start + dur, 2),
                       "duration": round(dur, 2)})
        start += chunk_s
        idx += 1
        if idx > 20:
            break
    return chunks


# ---------------------------------------------------------------------
# ASR
# ---------------------------------------------------------------------

_FIXTURE_LINES = [
    (0.0, 3.0, "你是不是也遇到过这样的问题？"),
    (3.0, 8.0, "买回来的东西用两次就坏了。"),
    (8.0, 14.0, "今天这个，我自己用了三个月。"),
    (14.0, 20.0, "你看这个细节，做工是真的扎实。"),
    (20.0, 26.0, "原价一百九十九，今天到手七十九。"),
    (26.0, 30.0, "下方小黄车，点进去看看。"),
]

_whisper = None


def _get_whisper():
    """懒加载并缓存。模型文件在项目内 models/whisper。"""
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel

        from .config import CFG

        root = CFG.models_dir / "whisper"
        root.mkdir(parents=True, exist_ok=True)
        _whisper = WhisperModel(
            CFG.whisper_model, device=CFG.whisper_device,
            compute_type=CFG.whisper_compute, download_root=str(root))
    return _whisper


def _load_wav_16k(path: str | Path):
    """直接读 PCM 成 numpy。

    绕开 PyAV：faster-whisper 1.2 的 decode_audio 与 PyAV 19 不兼容
    （av.open 不认 metadata_errors），我们本来就是 16k 单声道，自己解更稳。
    """
    import wave

    import numpy as np

    with wave.open(str(path), "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1:
            raise MediaError(
                f"需要 16kHz 单声道 wav，实际 {w.getframerate()}Hz/{w.getnchannels()}ch")
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(wav_path: str | Path, mode: str = "live") -> dict:
    """mode=live 走 faster-whisper；fixture 返回定格转写，用于离线跑通。"""
    if mode != "live":
        return {
            "source": "fixture",
            "language": "zh",
            "segments": [{"start": s, "end": e, "text": t} for s, e, t in _FIXTURE_LINES],
            "text": "".join(t for _, _, t in _FIXTURE_LINES),
        }

    audio = _load_wav_16k(wav_path)
    model = _get_whisper()
    segments, info = model.transcribe(
        audio,
        language="zh",
        beam_size=5,
        vad_filter=True,
        # 不加这句 whisper 会输出繁体中文
        initial_prompt="以下是普通话的句子，请用简体中文转写。",
    )
    segs = [{"start": round(s.start, 2), "end": round(s.end, 2),
             "text": s.text.strip()} for s in segments if s.text.strip()]
    return {
        "source": "faster-whisper",
        "language": info.language,
        "segments": segs,
        "text": "".join(s["text"] for s in segs),
    }
