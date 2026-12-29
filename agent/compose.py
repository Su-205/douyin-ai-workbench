"""成片合成：分镜 → Seedance 逐镜出片 → 下载 → 拼接。

dry_run=True 时**不调用模型**，只生成可执行的计划：
每镜的提示词、时长、画面比例、预期的调用次数和耗时，以及拼接命令。
这样流程能先跑通、参数能先校验，等真要出片时把开关一拨就行。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .config import CFG

GLOBAL = ("纯净画面，无字幕、花字、水印、标识及任何可读文字；"
          "全部台词只生成声音。")

# 完整逐镜稿：直接解析，不再经过模型改写或占位符替换。
_SHOT_HEADING_RE = re.compile(
    r"^【镜头\s*(\d+)\s*[｜|]\s*([0-9]+(?:\.[0-9]+)?)\s*[-–—]\s*"
    r"([0-9]+(?:\.[0-9]+)?)\s*秒】\s*$",
    re.MULTILINE,
)


def parse_storyboard(text: str) -> dict:
    """解析用户给出的完整逐镜稿；原样保留镜头正文，不做补写或替换。

    Seedance 每次只吃一个镜头的 prompt，所以把全局控制复制到每镜开头；
    镜头标题里的时间是分镜时间，build_plan 仍会按 Seedance 的最小单镜时长校验。
    """
    raw = (text or "").strip()
    if not raw:
        raise ValueError("分镜稿为空")
    heads = list(_SHOT_HEADING_RE.finditer(raw))
    if not heads:
        raise ValueError("没有找到【镜头 N｜起-止秒】格式的完整逐镜稿")
    leftover = re.findall(r"\{[^{}\n]+\}", raw)
    if leftover:
        raise ValueError("分镜稿里还有未替换的占位符：" + "、".join(leftover[:3])
                         + "；请换成具体内容后再生成")

    prefix = raw[:heads[0].start()].strip()
    if prefix.startswith("【Seedance全局控制】"):
        prefix = prefix[len("【Seedance全局控制】"):].strip()
    global_control = prefix or GLOBAL

    shots = []
    for i, h in enumerate(heads):
        body_end = heads[i + 1].start() if i + 1 < len(heads) else len(raw)
        body = raw[h.end():body_end].strip()
        if not body:
            raise ValueError(f"镜头 {h.group(1)} 没有正文")
        idx, start, end = int(h.group(1)), float(h.group(2)), float(h.group(3))
        if end <= start:
            raise ValueError(f"镜头 {idx} 的结束时间必须晚于开始时间")
        # 保留用户的镜头标题和正文，只在需要时把全局控制放到该镜开头
        #（每镜独立调用 Seedance）。
        heading = raw[h.start():h.end()].strip()
        prompt = f"{heading}\n{body}" if global_control in body else (
            f"【Seedance全局控制】{global_control}\n\n{heading}\n{body}")
        scene = ""
        m = re.search(r"^场景[：:]\s*(.+)$", body, re.MULTILINE)
        if m:
            scene = m.group(1).strip()[:28]
        shots.append({
            "index": idx,
            "start": start,
            "end": end,
            "seconds": round(end - start, 2),
            "duration_s": round(end - start, 2),
            "name": (f"镜头 {idx}" + (f" · {scene}" if scene else "")),
            "prompt": prompt,
            "global_control": global_control,
        })
    shots.sort(key=lambda s: s["start"])
    return {
        "global_control": global_control,
        "shots": shots,
        "count": len(shots),
        "total_seconds": round(sum(s["seconds"] for s in shots), 2),
        "notes": f"已直接采用原文 {len(shots)} 镜；未调用模型改写，未替换占位符。",
    }

# 单镜实测 40–120 秒出片，必须轮询到终态；只查一次会误判成失败。
POLL_INTERVAL = 5          # 秒
POLL_TIMEOUT = 900         # 秒，可用 COMPOSE_POLL_TIMEOUT 覆盖

# doubao-seedance-2-5-flash 实测**不支持 2–3 秒**（InvalidParameter: duration not
# supported），最短 4 秒、最长 15 秒。可用 COMPOSE_MIN_SECONDS 改。
MIN_SECONDS = float(os.environ.get("COMPOSE_MIN_SECONDS", 4))
MAX_SECONDS = float(os.environ.get("COMPOSE_MAX_SECONDS", 15))


def _wait(cli, job_id: str, *, timeout: float | None = None,
          on_progress=None):
    """轮询任务直到 succeeded / failed，返回最后一次 ShotResult。"""
    from .providers import ShotResult

    limit = float(timeout or os.environ.get("COMPOSE_POLL_TIMEOUT", POLL_TIMEOUT))
    t0 = time.time()
    last = ""
    pending = getattr(cli, "_pending", None) or {}   # 只有 Seedance 才有这个表
    shot_id = getattr(pending.get(job_id), "shot_id", job_id)
    while True:
        res = cli.poll_shot(job_id)
        if res.status in ("ready", "failed"):
            return res
        if on_progress and res.status != last:
            on_progress(f"    {job_id} {res.status}（{int(time.time() - t0)}s）")
            last = res.status
        if time.time() - t0 > limit:
            return ShotResult(shot_id, "failed", error_code="TIMEOUT",
                              message=f"等待 {int(limit)}s 仍未出片")
        time.sleep(POLL_INTERVAL)


def _shot_prompt(shot: dict, style: str = "") -> str:
    """把一镜的描述拼成 Seedance 能吃的提示词。"""
    if shot.get("prompt"):
        base = str(shot["prompt"]).strip()
    else:
        parts = []
        for k in ("场景", "构图", "主体", "动作", "道具", "光线", "镜头"):
            v = shot.get(k)
            if v:
                parts.append(f"{k}：{v}")
        base = "；".join(parts) or str(shot.get("text") or "").strip()
    bits = [base]
    if style:
        bits.append(style)
    control = str(shot.get("global_control") or GLOBAL).strip()
    if control and control not in base:
        bits.append(control)
    return "。".join(b.rstrip("。") for b in bits if b)


def build_plan(shots: list[dict], *, style: str = "",
               aspect: str = "9:16", resolution: str = "720p",
               default_seconds: float = 5.0,
               max_shot_seconds: float | None = None,
               min_shot_seconds: float | None = None,
               seconds_override: float | None = None) -> dict:
    """校验并生成执行计划。不碰网络。

    单镜时长受 Seedance 限制（默认 4–15 秒，2–3 秒会被接口拒）；总片长靠拼接，
    可以超过 30 秒。seconds_override 给定时，覆盖每一镜各自的时长。
    """
    min_sec = float(min_shot_seconds if min_shot_seconds is not None else MIN_SECONDS)
    max_sec = float(max_shot_seconds if max_shot_seconds is not None else MAX_SECONDS)
    plan_shots = []
    warnings = []
    for i, s in enumerate(shots or [], 1):
        prompt = _shot_prompt(s, style)
        if len(prompt) < 12:
            warnings.append(f"镜头 {i} 提示词过短，生成结果可能不可控")
        if seconds_override:
            sec = float(seconds_override)
        else:
            sec = float(s.get("seconds") or (s.get("end", 0) - s.get("start", 0)) or default_seconds)
        raw_sec = sec
        sec = max(min_sec, min(max_sec, sec))
        if abs(raw_sec - sec) > 0.05:
            warnings.append(
                f"镜头 {i} 的 {raw_sec:.1f}s 被调整到 {sec:.1f}s（单镜限 "
                f"{min_sec:.0f}–{max_sec:.0f}s）")
        plan_shots.append({
            "index": i,
            "prompt": prompt,
            "seconds": round(sec, 1),
            "aspect": aspect,
            "resolution": resolution,
            "source_text": str(s.get("text") or s.get("主体") or "")[:80],
        })

    total = sum(x["seconds"] for x in plan_shots)
    if total > 30:
        warnings.append(f"总时长 {total:.1f}s 超过 30s，可按段生成后拼接")

    return {
        "shots": plan_shots,
        "count": len(plan_shots),
        "total_seconds": round(total, 1),
        "aspect": aspect,
        "resolution": resolution,
        "limits": {"min_seconds": min_sec,
                   "max_seconds": max_sec},
        "warnings": warnings,
        "model": CFG.ark_model,
    }


def run(plan: dict, dry_run: bool = True, on_progress=None,
        refs: list | None = None) -> dict:
    """执行计划。dry_run 只落盘计划，不发任何请求。

    refs：参考素材（商品图 base64 / 数字人 asset:// 等），每镜都会带上，
          与提示词里的 @Image 1..N 顺序一致。
    """
    refs = list(refs or [])
    stamp = time.strftime("%Y%m%d%H%M%S")
    work = CFG.data_dir / "compose" / stamp
    work.mkdir(parents=True, exist_ok=True)

    manifest = {
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "dry_run": dry_run,
        "model": plan.get("model"),
        "aspect": plan.get("aspect"),
        "resolution": plan.get("resolution"),
        "count": plan.get("count"),
        "total_seconds": plan.get("total_seconds"),
        "refs": len(refs),
        "shots": plan.get("shots"),
    }
    (work / "plan.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    clips: list[dict] = []
    if dry_run:
        for s in plan["shots"]:
            clips.append({"index": s["index"], "status": "planned",
                          "seconds": s["seconds"], "path": None})
        est = plan["count"] * 75   # 实测单镜约 70–80 秒
        return {
            "status": "dry_run", "work_dir": str(work),
            "clips": clips, "plan": plan, "refs": len(refs),
            "est_seconds": est,
            "note": "预演模式：未调用 Seedance。计划已落盘到 plan.json",
            "concat_cmd": _concat_cmd(work, plan["count"]),
        }

    # ---- 真实出片 ----
    # 走工厂：VIDEO_PROVIDER=fake 时是本地 ffmpeg 占位片（不联网、不花钱），
    # =seedance 时才真的调火山方舟。上层调用方式完全一样。
    from .providers import ShotRequest, get_video_generator

    cli = get_video_generator()
    if on_progress:
        on_progress(f"出片引擎：{cli.name}")
    paths: list[Path] = []
    for s in plan["shots"]:
        if on_progress:
            on_progress(f"出片 {s['index']}/{plan['count']}…")
        req = ShotRequest(shot_id=f"s{s['index']:02d}", prompt=s["prompt"],
                          duration_s=max(int(MIN_SECONDS),
                                         min(int(MAX_SECONDS), int(round(s["seconds"])))),
                          resolution=s.get("resolution") or "720p",
                          aspect=s["aspect"],
                          ref_images=refs)
        # 单镜失败不拖垮整条：记下原因继续下一镜，最后把成功的拼起来。
        try:
            job_id = cli.submit_shot(req)
        except Exception as e:  # noqa: BLE001
            clips.append({"index": s["index"], "status": "failed",
                          "error": "SUBMIT_FAILED", "message": str(e)[:300]})
            if on_progress:
                on_progress(f"    镜头 {s['index']} 提交失败：{str(e)[:120]}")
            continue
        clips.append({"index": s["index"], "status": "submitted", "task_id": job_id})
        done = _wait(cli, job_id, on_progress=on_progress)
        p = Path(getattr(done, "path", "") or "")
        if done.status == "ready" and p.is_file():
            paths.append(p)
            clips[-1].update(status="ready", path=str(p))
        else:
            clips[-1].update(status="failed", error=done.error_code,
                             message=done.message)

    out = work / "composed.mp4"
    if len(paths) >= 2:
        from .media import concat

        concat(paths, out)
    elif paths:
        out.write_bytes(paths[0].read_bytes())

    (work / "manifest.json").write_text(
        json.dumps({**manifest, "provider": cli.name, "clips": clips},
                   ensure_ascii=False, indent=1),
        encoding="utf-8")
    return {"status": "done", "work_dir": str(work), "clips": clips,
            "refs": len(refs), "provider": cli.name,
            "output": str(out) if out.is_file() else None, "plan": plan}


def _concat_cmd(work: Path, count: int) -> str:
    """Windows 可用的拼接方式：先写清单，再让 ffmpeg 读清单。"""
    lines = "\n".join(f"file 'shot{i:02d}.mp4'" for i in range(1, count + 1))
    return (f"# 在 {work} 下保存为 list.txt：\n{lines}\n\n"
            f"ffmpeg -f concat -safe 0 -i list.txt -c copy composed.mp4")
