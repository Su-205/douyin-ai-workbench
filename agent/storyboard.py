"""把参考视频拆成「逐镜生成提示词」（Seedance 分镜格式）。

做法：
  1. ffmpeg 场景切分 → 真实镜头边界（不靠模型猜）
  2. 每镜头抽 3 帧（首/中/尾），宽 1024
  3. 按时间重叠把 ASR 句子分配给各镜头
  4. 每镜头单独调一次模型，只看该镜头的 3 帧 + 该镜头口播
  5. 拼成完整分镜

注意：动作栏只写「主体 + 起止状态」，标注需人工补——抽 3 帧推不出连续动作序列。
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

from .llm import chat, chat_json
from .media import grab_frame

# 用户给的样板，抽 1 个镜头当示例（控制 token，同时把风格定死）
EXAMPLE = """【镜头 5｜7.43-9.2秒】
场景：灰色长毛垫上摆放一双棕色加绒短靴，镜头俯拍鞋口
构图：两只短靴位于画面中上部，右侧鞋口为操作主体，手从前景伸入
主体：右侧短靴鞋口为画面操作中心；鞋内有一只米白色鞋垫，鞋垫白色包边和金色绣线在鞋口内可见
微表情：面部不可见，无可见眉眼、嘴唇或头部表情变化
动作：手将鞋垫从鞋口内向前推入，松开后在毛绒鞋腔内被整理平整（起止状态，具体过程需人工补）
道具：棕色加绒短靴一双、米白色鞋垫、灰色长毛垫
光线：柔和室内顶光照进鞋口，靴内浅色鞋垫和棕色毛绒内衬对比清楚
背景动态：灰色长毛垫和左侧另一只短靴保持静止
镜头：固定俯拍近景，操作集中在鞋口
转场：硬切到双手持握鞋垫镜头
声音：连续女性口播，鞋垫与靴内毛绒轻轻摩擦，环境声不明显
口播：放上它的时候就很暖和
字幕：无
剧情作用：呈现鞋垫在加绒短靴鞋腔内被推送铺开和压整后的平整状态"""

SYSTEM = """你是电商短视频的分镜师。看几帧画面 + 该镜头的口播，写出这一个镜头的分镜。

输出 JSON，字段固定（中文键），一个都不能少：
{
  "场景": "在哪、什么环境、背景有什么",
  "构图": "主体在画面什么位置、景别、朝向",
  "主体": "画面里的人和物，产品细节尽量写（颜色/材质/结构/标识）",
  "微表情": "能看清脸就写表情；看不到就写：面部不可见，无可见眉眼、嘴唇或头部表情变化",
  "动作": "只写主体和起止状态，不要写连续动作链",
  "道具": "画面里出现的所有道具，顿号分隔",
  "光线": "光从哪来、什么色温、照亮了什么",
  "背景动态": "背景里有没有独立运动的东西；没有就写：保持静止",
  "镜头": "景别 + 机位 + 运动（固定/推/拉/摇/跟）",
  "转场": "到下一镜怎么切",
  "声音": "口播 + 环境音/动作音",
  "口播": "该镜头里实际说出来的话；没有就写：无",
  "剧情作用": "这一镜在整条片子里起什么作用"
}

硬性规则：
1. 只写你在画面里真看到的，没看到就写「不可见」或「无」，禁止编造。
2. 动作栏只写起止状态，不要写「随后…随后…」的连续动作链——那是逐帧级信息，你只有 3 帧，写不出来就会瞎编。
3. 字幕一律写「无」。
4. 产品上的文字标识，能看清就写，看不清就写「有字体标识但内容不可辨」。
5. 语气、句式、详略程度照下面这个示例来。

示例（只学格式和语气，不要抄内容）：
""" + EXAMPLE


def _b64(path: str) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(Path(path).read_bytes()).decode()


def build_storyboard(video: Path, shots: list[tuple[float, float]],
                     transcript: dict, work: Path,
                     max_tokens: int = 1600) -> dict:
    segs = transcript.get("segments") or []
    out_shots = []

    for i, (s, e) in enumerate(shots, 1):
        # 该镜头的口播：时间有重叠的句子
        lines = [x["text"] for x in segs if x["end"] > s + 0.05 and x["start"] < e - 0.05]
        speech = "".join(lines).strip()

        # 抽 2 帧：开头 + 中间（3 帧太贵，33 个镜头跑不动）
        dur = e - s
        ts = [s + min(0.12, dur * 0.12), s + dur * 0.55]
        frames = []
        for k, t in enumerate(ts):
            fp = work / f"shot{i:02d}_{k}.jpg"
            try:
                grab_frame(video, t, fp, width=768)
                frames.append(_b64(str(fp)))
            except Exception:  # noqa: BLE001
                pass

        content: list[dict] = [{
            "type": "text",
            "text": (f"这是第 {i} 个镜头，时间 {s:.2f}–{e:.2f} 秒（共 {dur:.2f} 秒）。\n"
                     f"该镜头里的口播：{speech if speech else '（无口播）'}\n"
                     f"下面按时间顺序给你 {len(frames)} 帧：开头、中段。"),
        }]
        for f in frames:
            content.append({"type": "image_url", "image_url": {"url": f}})

        try:
            obj = chat_json(
                [{"role": "system", "content": SYSTEM},
                 {"role": "user", "content": content}],
                max_tokens=max_tokens, timeout=300)
        except Exception as e:  # noqa: BLE001
            obj = {k: f"（生成失败：{e}）" for k in
                   ("场景", "构图", "主体", "微表情", "动作", "道具",
                    "光线", "背景动态", "镜头", "转场", "声音", "剧情作用")}
            obj["口播"] = speech or "无"

        obj["index"] = i
        obj["start"] = s
        obj["end"] = e
        obj["口播"] = obj.get("口播") or (speech or "无")
        out_shots.append(obj)

    return {
        "shots": out_shots,
        "global_control": ("纯净画面，无字幕、花字、水印、标识及任何可读文字；"
                           "全部台词只生成声音。"),
    }


def to_text(sb: dict) -> str:
    L = [f"【Seedance全局控制】{sb['global_control']}", ""]
    for s in sb["shots"]:
        L.append(f"【镜头 {s['index']}｜{s['start']}-{s['end']}秒】")
        for k in ("场景", "构图", "主体", "微表情", "动作", "道具",
                  "光线", "背景动态", "镜头", "转场", "声音", "口播"):
            L.append(f"{k}：{str(s.get(k) or '无').strip()}")
        L.append("字幕：无")
        L.append(f"剧情作用：{str(s.get('剧情作用') or '').strip()}")
        L.append("")
    return "\n".join(L)
