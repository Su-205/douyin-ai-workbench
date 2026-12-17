"""图的状态定义。所有节点只读写这个结构，不碰外部全局。"""
from __future__ import annotations

from typing import Any, TypedDict


class State(TypedDict, total=False):
    # 任务标识
    task_id: str
    thread_id: str

    # ① 采集
    raw_input: str
    slots: dict[str, Any]
    slot_confirmed: bool
    session_ok: bool
    list_ok: bool
    list_source: str            # xhr | dom | csv
    products: list[dict]        # 列表原始结果
    details: list[dict]         # 详情补全结果
    topn: list[dict]            # 排好序的榜单

    # ② 理解
    videos: list[dict]
    transcripts: list[dict]
    frames: dict[str, list[str]]   # video_id -> 帧路径
    frameworks: list[dict]

    # ③ 生成
    product_ctx: dict[str, Any]
    script: dict[str, Any]
    shots: list[dict]
    jobs: list[dict]               # 视频生成任务
    review_passed: bool
    compose_result: dict[str, Any]
    published: dict[str, Any]

    # 运行控制
    retry: dict[str, int]
    errors: list[dict]
    trace: list[str]
