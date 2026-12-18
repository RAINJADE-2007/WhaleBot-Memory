"""T2 seven-day replay demo: Day 1 cold start vs Day 7 "越用越懂你".

Run from the repository root (Python 3.13):

    python -B -X utf8 demo_t2.py --backend sim
    python -B -X utf8 demo_t2.py --backend auto          # memorax if MEMORAX_API_KEY else sim
    python -B -X utf8 demo_t2.py --backend memorax       # real MemoraX; needs a key
    python -B -X utf8 demo_t2.py --developer             # also print profile slots/trace

The demo is honest by construction: the offline sim backend is labelled as a
simulation (never MemoraX), the seven days are declared preloaded synthetic
history, and Day-7 replies are deterministic context previews (not LLM output).
The same context is emitted for an LLM to consume in production.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from t2_memory import (  # noqa: E402
    CATEGORIES,
    EmptyBackend,
    FakeClock,
    LocalSimBackend,
    T2Memory,
    T2PermissionError,
    create_backend,
    iso,
    utc_now,
)

REPORT_SCHEMA = "t2-report/1.0"
SCENARIO_ID = "t2-aduo-7day-20261216"
SCENARIO_TITLE = "大肥鱼 T2 七日重放：第 1 天冷启动 vs 第 7 天越用越懂你"
USER_ID = "t2:aduo"
USER_LABEL = "阿朵"
OTHER_USER_ID = "t2:lizi"
DAY1_QUESTION = "今天学什么"
DAY7_QUESTION = "今天学什么"

DECLARED_PRELOAD = (
    "预置虚构历史（2026-12-11 至 2026-12-16，共 7 条输入）：全部人物/事件/日期为合成数据，"
    "非真实用户或聊天记录；用于模拟 T2 手册建议的 7 天预置历史。"
)
DECLARED_LIVE = (
    "现场执行：第 1 天冷启动询问、7 条输入写入、第 7 天同问、旧值替换与原消息重放、"
    "用户更正、用户撤回、跨身份隔离、重开数据库、空实现对照。"
)

EVENTS: list[dict[str, Any]] = [
    {
        "source_id": "day-1",
        "at": "2026-12-11T20:00:00Z",
        "text": "我叫阿朵，12 月 16 日考高数，重点是定积分，想集中冲刺一下。",
        "profile": [
            {"category": "称呼", "slot": "称呼", "value": "阿朵", "importance": 5},
            {"category": "目标", "slot": "高数考试", "value": "12 月 16 日（周三）考高数，重点是定积分", "importance": 5},
        ],
        "details": [],
    },
    {
        "source_id": "day-2",
        "at": "2026-12-12T20:00:00Z",
        "text": "小满是我室友，我们约好周三一起去图书馆复习。",
        "profile": [
            {"category": "牵挂", "slot": "小满", "value": "小满（室友/学习搭子）", "importance": 5},
        ],
        "details": [
            {"category": "牵挂", "slot": "小满周三图书馆", "value": "周三和小满去图书馆复习",
             "text": "小满是我室友，我们约好周三一起去图书馆复习。", "importance": 4},
        ],
    },
    {
        "source_id": "day-3",
        "at": "2026-12-13T20:00:00Z",
        "text": "定积分换元法我总忘换上下限，已经错两次了。",
        "profile": [
            {"category": "进展", "slot": "定积分薄弱点", "value": "定积分换元法连续错两次，总忘换上下限", "importance": 4},
        ],
        "details": [
            {"category": "进展", "slot": "换元法错题", "value": "定积分换元法连续错两次，换元后忘换上下限",
             "text": "定积分换元法我总忘换上下限，已经错两次了。", "importance": 4},
        ],
    },
    {
        "source_id": "day-4",
        "at": "2026-12-14T20:00:00Z",
        "text": "讲题时先给我提示，别直接给答案。",
        "profile": [
            {"category": "偏好", "slot": "讲题方式", "value": "先给提示，再逐步讲解", "importance": 5},
        ],
        "details": [],
    },
    {
        "source_id": "day-5",
        "at": "2026-12-15T10:00:00Z",
        "text": "我晚上 7 点后学习效率最高，先记 7 点吧。",
        "profile": [
            {"category": "偏好", "slot": "学习时段", "value": "晚上 7 点后学习效率最高", "importance": 4},
        ],
        "details": [],
    },
    {
        "source_id": "day-6",
        "at": "2026-12-15T21:00:00Z",
        "text": "对了，以后改成晚上 8 点后学，每次 40 分钟。",
        "profile": [
            {"category": "偏好", "slot": "学习时段", "value": "晚上 8 点后，每次 40 分钟", "importance": 5},
        ],
        "details": [],
    },
    {
        "source_id": "day-7",
        "at": "2026-12-16T08:00:00Z",
        "text": "晚上 11 点后别发消息打扰我，也别催我进度；考前想再刷一套定积分。",
        "profile": [
            {"category": "边界", "slot": "夜间与沟通边界", "value": "23:00 后不打扰；不催促进度", "importance": 5},
            {"category": "进展", "slot": "考前计划", "value": "考前想再刷一套定积分", "importance": 4},
        ],
        "details": [
            {"category": "进展", "slot": "考前刷题计划", "value": "考前再刷一套定积分",
             "text": "下周三考试前想再刷一套定积分。", "importance": 4},
        ],
    },
]

CORRECTION_VALUE = "22:30 后不打扰；不催促进度；周末可晚一点"
CORRECTION_TEXT = "阿朵补充：以后 22:30 后不打扰，周末可以晚一点。"
MARKERS = ("小满", "定积分", "先给提示")


def _resolve_backend(name: str | None) -> str:
    value = (name or os.getenv("T2_MEMORY_BACKEND") or "auto").strip().lower()
    if value == "auto":
        return "memorax" if os.getenv("MEMORAX_API_KEY") else "sim"
    return value


def _make_backend(name: str, *, sim_path: Path, memorax_client: Any | None = None):
    return create_backend(name, sim_path=sim_path, memorax_client=memorax_client)


def _bundle_summary(bundle: Any) -> dict[str, Any]:
    return {
        "question": bundle.question,
        "intent": bundle.intent,
        "empty": bundle.empty,
        "answer_preview": bundle.answer_preview,
        "context_text": bundle.context_text,
        "profile_count": len(bundle.profile),
        "detail_count": len(bundle.details),
        "citation_count": len(bundle.citations),
        "profile_coverage": bundle.profile_coverage,
        "citations": bundle.citations,
        "profile": bundle.profile,
        "details": bundle.details,
        "trace": bundle.trace,
        "markers": {marker: (marker in bundle.answer_preview) for marker in MARKERS},
        "used_ids": bundle.used_ids,
        "backend": bundle.backend,
        "backend_is_simulated": bundle.backend_is_simulated,
        "note": bundle.note,
    }


def _missing_profile(results: Sequence[Any]) -> dict[str, int]:
    return {result.source_id: len(result.added) for result in results}


def _control_columns(conn_path: Path) -> dict[str, list[str]]:
    import sqlite3

    conn = sqlite3.connect(str(conn_path))
    try:
        out: dict[str, list[str]] = {}
        for table in ("records", "sources"):
            out[table] = [row[1] for row in conn.execute("PRAGMA table_info(" + table + ")")]
        return out
    finally:
        conn.close()


def run_t2_demo(
    *,
    out_dir: str | Path | None = None,
    backend_name: str | None = "sim",
    memorax_client: Any | None = None,
    write_artifacts: bool = True,
    run_empty: bool = True,
    run_restart: bool = True,
) -> dict[str, Any]:
    """Run the T2 7-day story and return the serialisable report."""
    out = Path(out_dir) if out_dir else (ROOT / "artifacts" / "t2_demo")
    out = out.resolve()
    run_dir = out / "run"
    if run_dir.exists():
        shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(parents=True, exist_ok=True)
    control_path = run_dir / "control_plane.db"
    sim_path = run_dir / "sim_memory.db"
    resolved = _resolve_backend(backend_name)
    clock = FakeClock("2026-12-10T20:00:00Z")

    backend = _make_backend(resolved, sim_path=sim_path, memorax_client=memorax_client)
    mem = T2Memory(control_path, user_id=USER_ID, backend=backend, clock=clock)

    # ------------------------------------------------------------ Day 1: cold start
    clock.set("2026-12-10T20:00:00Z")
    day1_bundle = mem.ask(DAY1_QUESTION)
    day1 = _bundle_summary(day1_bundle)

    # ------------------------------------------------------------ 7 preloaded inputs
    ingest_results = []
    for event in EVENTS:
        clock.set(event["at"])
        result = mem.ingest(
            event["source_id"], event["text"], observed_at=clock(),
            profile_items=event["profile"], detail_items=event["details"],
        )
        ingest_results.append(result)
    # note the old-value replacement created by day-6
    superseded_schedule = list(ingest_results[5].superseded)

    # ------------------------------------------------------------ Day 7: same question
    clock.set("2026-12-16T08:05:00Z")
    day7_bundle = mem.ask(DAY7_QUESTION)
    day7 = _bundle_summary(day7_bundle)
    profile_day7 = mem.profile_view()

    # ------------------------------------------------------------ correction
    boundary_hits = [hit for hit in mem.recall_profile() if hit.category == "边界"]
    if not boundary_hits:
        raise AssertionError("demo expected a boundary profile slot before correction")
    boundary_old = boundary_hits[0]
    clock.set("2026-12-16T08:10:00Z")
    corrected = mem.correct(
        boundary_old.local_id, value=CORRECTION_VALUE, text=CORRECTION_TEXT,
        source_id="correction-boundary", source_text=CORRECTION_TEXT, observed_at=clock(),
    )
    clock.set("2026-12-16T08:11:00Z")
    after_correction_bundle = mem.ask(DAY7_QUESTION)
    after_correction = _bundle_summary(after_correction_bundle)
    profile_after_correction = mem.profile_view()
    correction = {
        "old_record": boundary_old.public(),
        "new_record": {
            "id": corrected.id, "citation": "[" + corrected.id + "]",
            "value": CORRECTION_VALUE, "slot": corrected.slot, "category": corrected.category,
            "source_id": corrected.source_id,
        },
        "old_status_after": mem._get_meta(boundary_old.local_id).status,
        "new_status_after": mem._get_meta(corrected.id).status,
        "answer_before": day7["answer_preview"],
        "answer_after": after_correction["answer_preview"],
        "old_value_present_in_active": any(hit.value == boundary_old.value for hit in mem.recall_profile()),
        "new_value_present_in_answer": CORRECTION_VALUE in after_correction["answer_preview"],
        "old_value_present_in_answer": boundary_old.value in after_correction["answer_preview"],
        "profile_after": profile_after_correction,
    }

    # ------------------------------------------------------------ replay / old value replacement
    clock.set("2026-12-16T08:12:00Z")
    replay_dup = mem.ingest(
        "day-5", EVENTS[4]["text"], observed_at="2026-12-15T10:00:00Z",
        profile_items=[{"category": "偏好", "slot": "学习时段", "value": "晚上 7 点后学习效率最高"}],
    )
    replay_late = mem.ingest(
        "day-5-late", "我晚上 7 点后学习效率最高。", observed_at="2026-12-15T10:00:00Z",
        profile_items=[{"category": "偏好", "slot": "学习时段", "value": "晚上 7 点后学习效率最高"}],
    )
    schedule_hits = [hit for hit in mem.recall_profile() if hit.category == "偏好" and hit.slot == "学习时段"]
    schedule_answer = mem.ask("我晚上几点学习")
    replay = {
        "duplicate_source": replay_dup.duplicate_source,
        "duplicate_reason": replay_dup.reason,
        "late_old_event_skipped": replay_late.skipped,
        "late_old_event_added": replay_late.added,
        "superseded_ids_from_day6": superseded_schedule,
        "active_schedule_values": [hit.value for hit in schedule_hits],
        "old_value_active": any(hit.value == "晚上 7 点后学习效率最高" for hit in schedule_hits),
        "new_value_active": any(hit.value == "晚上 8 点后，每次 40 分钟" for hit in schedule_hits),
        "schedule_answer": schedule_answer.answer_preview,
        "answer_uses_8pm": "晚上 8 点后" in schedule_answer.answer_preview,
        "answer_has_old_7pm": "晚上 7 点" in schedule_answer.answer_preview,
    }

    # ------------------------------------------------------------ withdrawal (小满 source)
    clock.set("2026-12-16T08:14:00Z")
    before_forget_bundle = mem.ask(DAY7_QUESTION)
    profile_before_forget = mem.profile_view()
    clock.set("2026-12-16T08:15:00Z")
    forget_result = mem.forget_source("day-2", reason="阿朵要求撤回小满相关的记忆")
    clock.set("2026-12-16T08:16:00Z")
    after_forget_bundle = mem.ask(DAY7_QUESTION)
    profile_after_forget = mem.profile_view()
    replay_after_forget = mem.ingest(
        "day-2", EVENTS[1]["text"], observed_at=EVENTS[1]["at"],
        profile_items=EVENTS[1]["profile"], detail_items=EVENTS[1]["details"],
    )
    schedule_after_forget = mem.ask("我晚上几点学习")
    forget_records = []
    for item in forget_result["results"]:
        meta = item.get("meta") or {}
        forget_records.append({
            "record_id": item["record_id"],
            "status": meta.get("status", "forgotten"),
            "category": meta.get("category", ""),
            "slot": meta.get("slot", ""),
            "backend_delete": item.get("backend_delete", {}),
        })
    deleted_all = all(r["backend_delete"].get("deleted") for r in forget_records)
    pending_any = any(r["backend_delete"].get("pending") for r in forget_records)
    withdrawal = {
        "source_id": "day-2",
        "forgotten_count": forget_result["forgotten_count"],
        "record_ids": forget_result["record_ids"],
        "records": forget_records,
        "before_answer": before_forget_bundle.answer_preview,
        "after_answer": after_forget_bundle.answer_preview,
        "before_has_xiaoman": "小满" in before_forget_bundle.answer_preview,
        "after_has_xiaoman": "小满" in after_forget_bundle.answer_preview,
        "other_markers_kept": all(marker in after_forget_bundle.answer_preview for marker in ("定积分", "先给提示")),
        "before_profile_count": len(profile_before_forget["categories"].get("牵挂", [])),
        "after_profile_count": len(profile_after_forget["categories"].get("牵挂", [])),
        "before_total_profile_count": sum(len(rows) for rows in profile_before_forget["categories"].values()),
        "after_total_profile_count": sum(len(rows) for rows in profile_after_forget["categories"].values()),
        "replay_after_forget": {
            "duplicate_source": replay_after_forget.duplicate_source,
            "added": replay_after_forget.added,
            "reason": replay_after_forget.reason,
        },
        "sources_status": mem.source_status(),
        "schedule_answer_after_forget": schedule_after_forget.answer_preview,
        "backend_delete": {
            "backend": resolved,
            "deleted_all": deleted_all,
            "pending_any": pending_any,
            "results": [r["backend_delete"] for r in forget_records],
        },
        "honesty_note": (
            "sim 后端：目标记录已从本地模拟数据面删除（deleted=true）。"
            "真实 MemoraX v0.1.0 无公开 delete 接口：只能本地标记 forgotten 并停止召回，"
            "云端删除标 pending，不能宣称云端已删。"
        ),
    }

    # ------------------------------------------------------------ identity isolation
    clock.set("2026-12-16T08:18:00Z")
    if resolved == "memorax" and memorax_client is None:
        # Reuse the live backend's client for the other user's isolated search.
        other_backend = type(mem.backend)(client=mem.backend.client)
    elif resolved == "memorax":
        other_backend = _make_backend("memorax", sim_path=sim_path, memorax_client=memorax_client)
    else:
        other_backend = _make_backend(resolved, sim_path=sim_path)
    other = T2Memory(control_path, user_id=OTHER_USER_ID, backend=other_backend, clock=clock)
    other_bundle = other.ask(DAY7_QUESTION)
    other.close()
    viewer_denied = False
    try:
        mem.ask(DAY7_QUESTION, viewer=OTHER_USER_ID)
    except T2PermissionError:
        viewer_denied = True
    isolation = {
        "other_user": OTHER_USER_ID,
        "other_user_empty": other_bundle.empty,
        "other_user_has_markers": any(marker in other_bundle.answer_preview for marker in MARKERS),
        "other_user_profile_count": len(other_bundle.profile),
        "viewer_denied": viewer_denied,
        "note": "记忆按可信主体 user_id 隔离；跨主体 viewer 直接抛 T2PermissionError；另一用户查询得到冷启动。",
    }

    # ------------------------------------------------------------ restart
    clock.set("2026-12-16T08:20:00Z")
    before_restart_answer = after_forget_bundle.answer_preview
    events = mem.events()
    final_counts = mem.counts()
    sources = mem.source_status()
    stats = mem.stats()
    columns = _control_columns(control_path)
    mem.close()
    restart_result: dict[str, Any] = {"executed": False}
    if run_restart:
        clock.set("2026-12-16T08:21:00Z")
        backend2 = _make_backend(resolved, sim_path=sim_path, memorax_client=memorax_client)
        reopened = T2Memory(control_path, user_id=USER_ID, backend=backend2, clock=clock)
        restart_bundle = reopened.ask(DAY7_QUESTION)
        restart_profile = reopened.profile_view()
        restart_result = {
            "executed": True,
            "same_answer": restart_bundle.answer_preview == before_restart_answer,
            "citation_count": len(restart_bundle.citations),
            "profile_count": restart_profile["profile_count"],
            "detail_count": restart_profile["detail_count"],
            "first_answer": restart_bundle.answer_preview,
            "note": "仅重开控制面+模拟数据面；真实 MemoraX 的跨进程召回需真实 Key 验证。" if resolved == "sim" else "重开控制面并重新连接 MemoraX；需真实 Key 验证。",
        }
        events = reopened.events()
        final_counts = reopened.counts()
        sources = reopened.source_status()
        stats = reopened.stats()
        # --- empty implementation: same control plane, only data plane replaced
        empty_result: dict[str, Any] = {"executed": False}
        if run_empty:
            reopened.close()
            clock.set("2026-12-16T08:22:00Z")
            empty_mem = T2Memory(control_path, user_id=USER_ID, backend=EmptyBackend(), clock=clock)
            empty_bundle = empty_mem.ask(DAY7_QUESTION)
            empty_profile = empty_mem.profile_view()
            empty_counts = empty_mem.counts()
            empty_result = {
                "executed": True,
                "backend": "empty",
                "empty": empty_bundle.empty,
                "answer": empty_bundle.answer_preview,
                "context_text": empty_bundle.context_text,
                "profile_count": len(empty_bundle.profile),
                "detail_count": len(empty_bundle.details),
                "citation_count": len(empty_bundle.citations),
                "markers": {marker: (marker in empty_bundle.answer_preview) for marker in MARKERS},
                "profile": empty_profile,
                "control_plane_counts": empty_counts,
                "control_plane_still_has_metadata": any(
                    count for status_map in empty_counts.values() for count in status_map.values()
                ),
                "full_profile_count": day7["profile_count"],
                "full_detail_count": day7["detail_count"],
                "full_citation_count": day7["citation_count"],
                "full_markers": day7["markers"],
                "product_still_works": False,
                "conclusion": (
                    "同一控制面/历史、仅把数据面换成空后端后：画像 0 槽、细节 0 条、引用 0 条；"
                    "第 7 天回答退化为冷启动，无法再体现「小满、定积分、先给提示」，"
                    "产品核心链路不成立 -> 记忆是承重墙。"
                ),
            }
            empty_mem.close()
        else:
            reopened.close()
    else:
        empty_result = {"executed": False}
        if run_empty:
            clock.set("2026-12-16T08:22:00Z")
            empty_mem = T2Memory(control_path, user_id=USER_ID, backend=EmptyBackend(), clock=clock)
            empty_bundle = empty_mem.ask(DAY7_QUESTION)
            empty_counts = empty_mem.counts()
            empty_result = {
                "executed": True, "backend": "empty", "empty": empty_bundle.empty,
                "answer": empty_bundle.answer_preview, "context_text": empty_bundle.context_text,
                "profile_count": len(empty_bundle.profile), "detail_count": len(empty_bundle.details),
                "citation_count": len(empty_bundle.citations),
                "markers": {marker: (marker in empty_bundle.answer_preview) for marker in MARKERS},
                "profile": empty_mem.profile_view(), "control_plane_counts": empty_counts,
                "control_plane_still_has_metadata": any(count for m in empty_counts.values() for count in m.values()),
                "full_profile_count": day7["profile_count"], "full_detail_count": day7["detail_count"],
                "full_citation_count": day7["citation_count"], "full_markers": day7["markers"],
                "product_still_works": False,
                "conclusion": "同一控制面/历史、仅把数据面换成空后端后，第 7 天回答退化为冷启动，产品不成立。",
            }
            empty_mem.close()

    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA,
        "report_id": SCENARIO_ID,
        "generated_at": iso(utc_now()),
        "scenario": {
            "id": SCENARIO_ID,
            "title": SCENARIO_TITLE,
            "user": USER_LABEL,
            "user_id": USER_ID,
            "declared_preload": DECLARED_PRELOAD,
            "declared_live": DECLARED_LIVE,
            "clock_start": "2026-12-10T20:00:00Z",
            "clock_end": "2026-12-16T08:22:00Z",
            "backend": resolved,
            "is_simulated": resolved == "sim",
            "is_live_memorax": resolved == "memorax",
            "note": (
                "本报告由离线模拟后端 sim 生成，用于验证 T2 七日重放、采源/更正/撤回与空实现对照；不是真实 MemoraX 实测。"
                if resolved == "sim" else "本报告由真实 MemoraX 后端运行生成；请核对平台侧 task_id 与记录。"
            ),
        },
        "day1_cold_start": day1,
        "seven_day_inputs": [
            {"source_id": event["source_id"], "at": event["at"], "text": event["text"],
             "profile": event["profile"], "details": event["details"]}
            for event in EVENTS
        ],
        "ingest": [result.to_dict() for result in ingest_results],
        "day7": day7,
        "profile": profile_day7,
        "comparison": {
            "day1_empty": day1["empty"],
            "day7_empty": day7["empty"],
            "day1_profile_count": day1["profile_count"],
            "day7_profile_count": day7["profile_count"],
            "day1_detail_count": day1["detail_count"],
            "day7_detail_count": day7["detail_count"],
            "day1_citation_count": day1["citation_count"],
            "day7_citation_count": day7["citation_count"],
            "day1_markers": day1["markers"],
            "day7_markers": day7["markers"],
            "answer_changed": day1["answer_preview"] != day7["answer_preview"],
            "day1_uses_history": not day1["empty"],
            "day7_uses_history": not day7["empty"],
            "improvement": "同一问题「今天学什么」：第 1 天无历史依据；第 7 天命中六类画像+细节，给出含小满、定积分、先给提示的个性化建议。",
        },
        "correction": correction,
        "replay": replay,
        "withdrawal": withdrawal,
        "isolation": isolation,
        "restart": restart_result,
        "empty_implementation": empty_result,
        "control_plane": {
            "tables": columns,
            "has_content_columns": any(
                column in columns.get("records", []) for column in ("value", "text", "source_text")
            ) or any(column in columns.get("sources", []) for column in ("value", "text", "source_text")),
            "metadata_counts": final_counts,
            "sources": sources,
            "records_are_metadata_only": (
                not any(column in columns.get("records", []) for column in ("value", "text", "source_text"))
                and not any(column in columns.get("sources", []) for column in ("value", "text", "source_text"))
            ),
            "note": "控制面只存 ID/槽位/值指纹/来源/状态/时间；正文在数据面；空实现下本地无正文可回退。",
        },
        "timeline": events,
        "stats": {
            **stats,
            "event_count": len(events),
            "categories": list(CATEGORIES),
        },
        "verification": {
            "cold_start_executed": True,
            "old_value_replacement_executed": True,
            "replay_executed": True,
            "correction_executed": True,
            "withdrawal_executed": True,
            "isolation_executed": True,
            "restart_executed": bool(run_restart),
            "empty_test_executed": bool(run_empty),
            "live_memorax_verified": resolved == "memorax",
            "live_memorax_note": (
                "未运行：本会话没有 MEMORAX_API_KEY；真实接口调用待有 Key 后用 tools/check_memorax.py 与 demo_t2.py --backend memorax 验证。"
                if resolved == "sim" else "已在真实后端运行；仍需人工核对平台侧记录与删除能力。"
            ),
            "limitations": [
                "最终自然语言回复由 LLM 生成：本原型只验证提供给模型的上下文与确定性预览，不是最终回复质量评测。",
                "sim 后端是词法检索模拟，不代表 MemoraX 的语义召回质量；不得把 sim 结果当作真实服务指标。",
                "MemoraX v0.1.0 公开文档未提供 delete/update/list/get；真实模式撤回只能本地标记并停止召回，云端删除标 pending。",
                "七条输入与第 1/7 天问答为预置虚构剧本（已声明）；不是真实用户长期数据。",
                "抽取在本原型中是显式结构化输入（与线上 LLM 抽取同一契约）；未接 LLM 抽取器。",
            ],
        },
        "artifacts": {
            "run_dir": "run",
            "report_json": "t2_report.json",
            "transcript_md": "t2_transcript.md",
            "profile_json": "t2_profile.json",
            "day7_context_txt": "t2_day7_context.txt",
        },
    }

    if write_artifacts:
        out.mkdir(parents=True, exist_ok=True)
        (out / "t2_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (out / "t2_transcript.md").write_text(render_transcript(report), encoding="utf-8")
        profile_bundle = {
            "day7": profile_day7,
            "after_correction": profile_after_correction,
            "after_withdrawal": profile_after_forget,
            "note": "开发者视图：六类画像槽位 + 细节记忆 + 来源；正文来自数据面（sim 模拟或 MemoraX）。",
        }
        (out / "t2_profile.json").write_text(json.dumps(profile_bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        (out / "t2_day7_context.txt").write_text(day7["context_text"], encoding="utf-8")
    return report


def render_transcript(report: dict[str, Any]) -> str:
    scenario = report["scenario"]
    day1 = report["day1_cold_start"]
    day7 = report["day7"]
    comparison = report["comparison"]
    profile = report["profile"]
    lines: list[str] = []
    lines.append("# " + scenario["title"])
    lines.append("")
    lines.append("- 报告生成：" + report["generated_at"])
    lines.append("- 赛道：T2「越用越懂你」（借鉴 T5 的纠错/遗忘）；原题不变。")
    lines.append("- 数据声明：" + scenario["declared_preload"])
    lines.append("- 现场执行：" + scenario["declared_live"])
    lines.append("- 记忆后端：**" + scenario["backend"] + "**" +
                 ("（离线模拟，不是 MemoraX；结果不能当作真实服务实测）" if scenario["is_simulated"] else "（真实 MemoraX）"))
    lines.append("- 人物/事件/日期全部虚构；预置历史与模拟后端均已声明。")
    lines.append("")
    lines.append("## 1. 第 1 天：冷启动（没有任何历史）")
    lines.append("- 问题：" + day1["question"])
    lines.append("- 画像槽位 " + str(day1["profile_count"]) + " 个、细节 " + str(day1["detail_count"]) + " 条、引用 " + str(day1["citation_count"]) + " 条")
    lines.append("- 回答（确定性预览）：" + day1["answer_preview"])
    lines.append("- 说明：没有历史依据，明确说不知道，不假装了解用户。")
    lines.append("")
    lines.append("## 2. 预置 7 条输入（已声明为预置、虚构）")
    for event in report["seven_day_inputs"]:
        kinds = []
        for item in event["profile"]:
            kinds.append("画像·" + item["category"] + "/" + item["slot"] + "=" + item["value"])
        for item in event["details"]:
            kinds.append("细节·" + item["category"] + "/" + item["slot"] + "=" + item["value"])
        lines.append("- " + event["source_id"] + "（" + event["at"] + "）" + event["text"] + "  →  " + "；".join(kinds))
    lines.append("")
    lines.append("## 3. 第 7 天：同一问题，回答明显不同")
    lines.append("- 问题：" + day7["question"])
    lines.append("- 命中：画像 " + str(day7["profile_count"]) + " 槽（覆盖 " + "、".join(day7["profile_coverage"]) + "）、细节 " +
                 str(day7["detail_count"]) + " 条、引用 " + str(day7["citation_count"]) + " 条")
    lines.append("- **第 7 天回答（确定性上下文预览，非 LLM 最终回复）**：")
    lines.append("  " + day7["answer_preview"])
    lines.append("- 标记检查：小满=" + str(day7["markers"]["小满"]) + "；定积分=" + str(day7["markers"]["定积分"]) + "；先给提示=" + str(day7["markers"]["先给提示"]))
    lines.append("- 对比：画像 " + str(comparison["day1_profile_count"]) + "→" + str(comparison["day7_profile_count"]) +
                 "；细节 " + str(comparison["day1_detail_count"]) + "→" + str(comparison["day7_detail_count"]) +
                 "；引用 " + str(comparison["day1_citation_count"]) + "→" + str(comparison["day7_citation_count"]) + "；" + comparison["improvement"])
    lines.append("")
    lines.append("## 4. 开发者视图：六类画像 + 细节 + 来源")
    for category in CATEGORIES:
        rows = profile["categories"].get(category, [])
        vals = "；".join((item["value"] + " " + item["citation"] + "（来源 " + item["source_id"] + "）") for item in rows) or "（暂无）"
        lines.append("- " + category + "：" + vals)
    lines.append("- 细节记忆（按问题检索，不塞进画像）：")
    for item in profile.get("details", []):
        lines.append("  - [" + item["category"] + "/" + item["slot"] + "] " + item["value"] + " " + item["citation"] +
                     "（来源 " + item["source_id"] + "，" + item["source_at"] + "）")
    lines.append("- 画像上限 " + str(report["stats"].get("profile_max", "?")) + " 槽；当前 " + str(profile["profile_count"]) +
                 " 槽——少而准；细节不进入画像，按问题检索。")
    lines.append("")
    lines.append("## 5. 旧值替换与原消息重放")
    replay = report["replay"]
    lines.append("- Day 5 记「晚上 7 点后学习效率最高」；Day 6 改为「晚上 8 点后，每次 40 分钟」→ 旧槽位被替代：" + str(replay["superseded_ids_from_day6"]))
    lines.append("- 重放同一 source（day-5）：duplicate_source=" + str(replay["duplicate_source"]) + "（" + replay["duplicate_reason"] + "）")
    lines.append("- 旧事件换新 source 迟到写入：added=" + str(replay["late_old_event_added"]) + "；skipped=" + str(replay["late_old_event_skipped"]))
    lines.append("- 当前活跃学习时段：" + "；".join(replay["active_schedule_values"]) + "；旧 7 点仍活跃=" + str(replay["old_value_active"]))
    lines.append("- 问「我晚上几点学习」：" + replay["schedule_answer"])
    lines.append("")
    lines.append("## 6. 用户更正（T5 借鉴）")
    co = report["correction"]
    lines.append("- 更正前边界：" + co["old_record"]["value"] + " " + co["old_record"]["citation"])
    lines.append("- 更正后边界：" + co["new_record"]["value"] + " " + co["new_record"]["citation"])
    lines.append("- 旧记录状态=" + co["old_status_after"] + "；新记录状态=" + co["new_status_after"] +
                 "；旧值仍在活跃画像=" + str(co["old_value_present_in_active"]))
    lines.append("- 更正后回答：" + co["answer_after"])
    lines.append("- 检查：新值出现在回答=" + str(co["new_value_present_in_answer"]) + "；旧值仍出现在回答=" + str(co["old_value_present_in_answer"]))
    lines.append("")
    lines.append("## 7. 用户撤回（T5 借鉴）：不谎称云端已删")
    wd = report["withdrawal"]
    lines.append("- 撤回来源 day-2（小满/周三图书馆）：共 " + str(wd["forgotten_count"]) + " 条；记录 " + "、".join(wd["record_ids"]))
    lines.append("- 撤回前回答含小满=" + str(wd["before_has_xiaoman"]) + "；撤回后回答含小满=" + str(wd["after_has_xiaoman"]) +
                 "；其余关键结论保留=" + str(wd["other_markers_kept"]))
    lines.append("- 撤回后回答：" + wd["after_answer"])
    lines.append("- 重放被撤回的原消息（day-2）：duplicate_source=" + str(wd["replay_after_forget"]["duplicate_source"]) +
                 "，added=" + str(wd["replay_after_forget"]["added"]) + "（不复活）")
    lines.append("- 来源状态：total=" + str(wd["sources_status"]["total"]) + "，withdrawn=" + str(wd["sources_status"]["withdrawn"]))
    bd = wd["backend_delete"]
    lines.append("- 删除状态（" + bd["backend"] + "）：deleted_all=" + str(bd["deleted_all"]) + "，pending_any=" + str(bd["pending_any"]))
    lines.append("- 诚实说明：" + wd["honesty_note"])
    lines.append("")
    lines.append("## 8. 身份隔离")
    iso = report["isolation"]
    lines.append("- 另一主体 " + iso["other_user"] + " 问同一问题：empty=" + str(iso["other_user_empty"]) +
                 "，含标记=" + str(iso["other_user_has_markers"]) + "，画像数=" + str(iso["other_user_profile_count"]))
    lines.append("- 跨主体 viewer 直接访问：" + ("被拒绝" if iso["viewer_denied"] else "未拒绝（异常）"))
    lines.append("")
    lines.append("## 9. 进程重启")
    rs = report["restart"]
    if rs.get("executed"):
        lines.append("- 重开控制面+数据面后：回答一致=" + str(rs["same_answer"]) + "，引用 " + str(rs["citation_count"]) +
                     " 条，画像 " + str(rs["profile_count"]) + " 槽；" + rs["note"])
    else:
        lines.append("- 本次未执行重启验证。")
    lines.append("")
    lines.append("## 10. 空实现对照（同一控制面/历史，仅替换为空后端）")
    em = report["empty_implementation"]
    if em.get("executed"):
        lines.append("- 完整后端：画像 " + str(em["full_profile_count"]) + " 槽、细节 " + str(em["full_detail_count"]) +
                     " 条、引用 " + str(em["full_citation_count"]) + " 条；标记 " + str(em["full_markers"]))
        lines.append("- 空后端：画像 " + str(em["profile_count"]) + " 槽、细节 " + str(em["detail_count"]) +
                     " 条、引用 " + str(em["citation_count"]) + " 条；控制面仍有元数据=" + str(em["control_plane_still_has_metadata"]))
        lines.append("- 空后端回答：" + em["answer"])
        lines.append("- 结论：" + em["conclusion"])
    else:
        lines.append("- 本次未执行空实现对照。")
    lines.append("")
    lines.append("## 11. 诚实边界与未验证项")
    for item in report["verification"]["limitations"]:
        lines.append("- " + item)
    lines.append("- 真实 MemoraX：" + report["verification"]["live_memorax_note"])
    lines.append("")
    return chr(10).join(lines)


def evaluate_t2(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Acceptance checks for the T2 7-day replay, correction, withdrawal and empty test."""
    checks: list[dict[str, Any]] = []

    def add(ident: str, title: str, ok: bool, detail: str = "") -> None:
        checks.append({"id": ident, "title": title, "ok": bool(ok), "detail": detail})

    scenario = report["scenario"]
    day1 = report["day1_cold_start"]
    day7 = report["day7"]
    profile = report["profile"]
    cmp_ = report["comparison"]
    add("T2-01", "第 1 天冷启动：无历史依据、不假装了解用户",
        day1["empty"] is True and day1["profile_count"] == 0 and day1["detail_count"] == 0
        and "没有关于你的记忆" in day1["answer_preview"]
        and not any(day1["markers"].values()),
        "empty=" + str(day1["empty"]) + " profile=" + str(day1["profile_count"]) + " markers=" + str(day1["markers"]))
    add("T2-02", "六类显式画像：称呼/目标/偏好/牵挂/进展/边界齐全且少而准",
        profile["profile_coverage"] == list(CATEGORIES)
        and 6 <= profile["profile_count"] <= 16
        and all(profile["categories"].get(category) for category in CATEGORIES)
        and all(item.get("citation") and item.get("source_id") and item.get("source_at")
                for rows in profile["categories"].values() for item in rows),
        "coverage=" + str(profile["profile_coverage"]) + " profile_count=" + str(profile["profile_count"]))
    add("T2-03", "第 7 天越用越懂你：同问命中 小满/定积分/先给提示 且引用可查",
        day7["empty"] is False and all(day7["markers"].values())
        and day7["profile_count"] >= 6 and day7["detail_count"] >= 2
        and day7["citation_count"] >= 6
        and cmp_["answer_changed"] is True
        and cmp_["day1_profile_count"] == 0 and cmp_["day7_profile_count"] >= 6
        and day7["answer_preview"] != day1["answer_preview"],
        "markers=" + str(day7["markers"]) + " profile=" + str(day7["profile_count"]) +
        " details=" + str(day7["detail_count"]) + " citations=" + str(day7["citation_count"]))
    ids = set(day7["used_ids"])
    cite_ids = {cite["id"] for cite in day7["citations"]}
    add("T2-04", "来源与证据链：画像/细节/回答引用可回溯到 ID、来源与绝对时间",
        bool(ids) and ids == cite_ids and cite_ids <= set(day7["used_ids"])
        and all(cite.get("source_id") and cite.get("source_at") for cite in day7["citations"])
        and all(cite.get("source_id", "").startswith("day-") or cite.get("source_id", "").startswith("correction")
                for cite in day7["citations"]),
        "used=" + str(len(ids)) + " cites=" + str(len(cite_ids)))
    rep = report["replay"]
    add("T2-05", "旧值替换与原消息重放：7 点被 8 点替代，重放/迟到旧事件不覆盖新值",
        rep["old_value_active"] is False and rep["new_value_active"] is True
        and rep["duplicate_source"] is True and rep["late_old_event_added"] == []
        and bool(rep["late_old_event_skipped"]) and rep["answer_uses_8pm"] is True
        and rep["answer_has_old_7pm"] is False,
        "active=" + str(rep["active_schedule_values"]) + " dup=" + str(rep["duplicate_source"]) +
        " late_skipped=" + str(bool(rep["late_old_event_skipped"])))
    co = report["correction"]
    add("T2-06", "用户更正：旧记录 superseded、新记录 active，回答改用新值",
        co["old_status_after"] == "superseded" and co["new_status_after"] == "active"
        and co["old_value_present_in_active"] is False
        and co["new_value_present_in_answer"] is True and co["old_value_present_in_answer"] is False,
        "old=" + co["old_record"]["value"] + " -> new=" + co["new_record"]["value"])
    wd = report["withdrawal"]
    bd = wd["backend_delete"]
    sim = bool(scenario["is_simulated"])
    add("T2-07", "用户撤回：小满相关画像+细节失效、不复活、其余仍可用、云端删除如实",
        wd["forgotten_count"] >= 2 and wd["before_has_xiaoman"] is True and wd["after_has_xiaoman"] is False
        and wd["other_markers_kept"] is True and wd["replay_after_forget"]["duplicate_source"] is True
        and wd["replay_after_forget"]["added"] == []
        and wd["after_profile_count"] == 0
        and (not sim or (bd["deleted_all"] is True and bd["pending_any"] is False))
        and (sim or bd["pending_any"] is True),
        "forgotten=" + str(wd["forgotten_count"]) + " xiaoman before/after=" +
        str(wd["before_has_xiaoman"]) + "/" + str(wd["after_has_xiaoman"]) +
        " backend=" + bd["backend"] + " deleted_all=" + str(bd["deleted_all"]) + " pending=" + str(bd["pending_any"]))
    iso = report["isolation"]
    add("T2-08", "身份隔离：另一主体冷启动、无标记；跨主体 viewer 被拒绝",
        iso["other_user_empty"] is True and iso["other_user_has_markers"] is False
        and iso["other_user_profile_count"] == 0 and iso["viewer_denied"] is True,
        "other_empty=" + str(iso["other_user_empty"]) + " viewer_denied=" + str(iso["viewer_denied"]))
    rs = report["restart"]
    add("T2-09", "重启恢复：重开控制面/数据面后回答、画像与引用一致",
        rs.get("executed") is True and rs.get("same_answer") is True
        and rs.get("profile_count") == wd["after_total_profile_count"]
        and rs.get("citation_count", 0) >= 1,
        "executed=" + str(rs.get("executed")) + " same_answer=" + str(rs.get("same_answer")) +
        " citations=" + str(rs.get("citation_count")) + " profile=" + str(rs.get("profile_count")) +
        " expected_profile=" + str(wd["after_total_profile_count"]))
    em = report["empty_implementation"]
    add("T2-10", "空实现对照：同历史/同控制面仅换空后端 → 第 7 天退化为冷启动、产品不成立",
        em.get("executed") is True and em.get("empty") is True
        and em.get("profile_count") == 0 and em.get("detail_count") == 0 and em.get("citation_count") == 0
        and not any(em.get("markers", {}).values())
        and "没有关于你的记忆" in em.get("answer", "")
        and em.get("control_plane_still_has_metadata") is True
        and em.get("full_markers", {}).get("小满") is True
        and em.get("full_profile_count", 0) >= 6
        and em.get("product_still_works") is False
        and report["control_plane"]["records_are_metadata_only"] is True,
        "full=" + str(em.get("full_profile_count")) + "/" + str(em.get("full_detail_count")) +
        " empty=" + str(em.get("profile_count")) + "/" + str(em.get("detail_count")) +
        " metadata_only=" + str(report["control_plane"]["records_are_metadata_only"]))
    honest = (
        bool(scenario["declared_preload"]) and bool(scenario["declared_live"])
        and len(report["verification"]["limitations"]) >= 4
        and (not sim or report["verification"]["live_memorax_verified"] is False)
        and (not sim or "不是真实 MemoraX 实测" in scenario["note"])
        and report["verification"]["empty_test_executed"] is True
        and report["control_plane"]["has_content_columns"] is False
    )
    add("T2-11", "诚实声明：预置/现场、sim/真实、无 Key 未验证、确定性预览均已标注",
        honest,
        "backend=" + scenario["backend"] + " simulated=" + str(sim) +
        " live_verified=" + str(report["verification"]["live_memorax_verified"]))
    trace_events = [event["kind"] for event in report["timeline"]]
    add("T2-12", "审计时间线：ingest/supersede/correct/forget 事件可追溯（不记录正文）",
        "ingest" in trace_events and "supersede" in trace_events and "correct" in trace_events
        and "forget" in trace_events and "forget_source" in trace_events
        and all("小满" not in event["text"] for event in report["timeline"]),
        "events=" + str(len(report["timeline"])) + " kinds=" + str(sorted(set(trace_events))))
    return checks


def _print_summary(report: dict[str, Any], out_dir: Path, developer: bool = False) -> None:
    scenario = report["scenario"]
    day1 = report["day1_cold_start"]
    day7 = report["day7"]
    print("=" * 72)
    print("WhaleBot-Memory · T2 七日重放（越用越懂你）")
    print("=" * 72)
    if scenario["is_simulated"]:
        print("后端：sim（离线模拟，不是真实 MemoraX）—— 结果只用于验证 T2 协议与空实现对照")
    else:
        print("后端：" + scenario["backend"] + "（真实 MemoraX）—— 请核对平台侧 task_id / 记录")
    print("场景：" + scenario["title"])
    print("报告：" + str(out_dir / "t2_report.json"))
    print("剧本：" + str(out_dir / "t2_transcript.md"))
    print("画像：" + str(out_dir / "t2_profile.json"))
    print("上下文：" + str(out_dir / "t2_day7_context.txt"))
    print("-" * 72)
    print("[第 1 天] empty=" + str(day1["empty"]) + " 画像=" + str(day1["profile_count"]) + " 回答：" + day1["answer_preview"])
    print("[第 7 天] empty=" + str(day7["empty"]) + " 画像=" + str(day7["profile_count"]) +
          " 细节=" + str(day7["detail_count"]) + " 引用=" + str(day7["citation_count"]))
    print("          回答：" + day7["answer_preview"])
    co = report["correction"]
    print("[更正] " + co["old_record"]["value"] + " -> " + co["new_record"]["value"] +
          "；旧=" + co["old_status_after"] + " 新=" + co["new_status_after"])
    wd = report["withdrawal"]
    print("[撤回] 来源 " + wd["source_id"] + " 清 " + str(wd["forgotten_count"]) + " 条；小满 before/after=" +
          str(wd["before_has_xiaoman"]) + "/" + str(wd["after_has_xiaoman"]) +
          "；重放复活=" + str(bool(wd["replay_after_forget"]["added"])) +
          "；sim deleted=" + str(wd["backend_delete"]["deleted_all"]) + " pending=" + str(wd["backend_delete"]["pending_any"]))
    iso = report["isolation"]
    print("[隔离] 另一主体 empty=" + str(iso["other_user_empty"]) + "；viewer 拒绝=" + str(iso["viewer_denied"]))
    rs = report["restart"]
    print("[重启] same_answer=" + str(rs.get("same_answer")) + "；" + str(rs.get("note", "")))
    em = report["empty_implementation"]
    if em.get("executed"):
        print("[空实现] 完整画像/细节/引用=" + str(em["full_profile_count"]) + "/" + str(em["full_detail_count"]) + "/" +
              str(em["full_citation_count"]) + " -> 空实现 " + str(em["profile_count"]) + "/" + str(em["detail_count"]) + "/" +
              str(em["citation_count"]) + "；产品仍成立=" + str(em["product_still_works"]))
        print("         空实现回答：" + em["answer"])
    print("-" * 72)
    print("诚实标注：七条输入为预置虚构历史；sim 为模拟后端；真实 MemoraX 待 Key；回答为确定性上下文预览非 LLM 最终回复。")
    if developer:
        print("开发者视图（截取）：")
        for category in CATEGORIES:
            rows = report["profile"]["categories"].get(category, [])
            print("  " + category + "：" + "；".join(item["value"] + " " + item["citation"] for item in rows) if rows else "  " + category + "：（暂无）")
        print("  细节：" + "；".join(item["value"] + " " + item["citation"] for item in report["profile"].get("details", [])))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backend", choices=["auto", "sim", "memorax", "empty"], default="auto",
                        help="memory data-plane backend (default: auto = memorax if MEMORAX_API_KEY else sim)")
    parser.add_argument("--out", type=Path, default=ROOT / "artifacts" / "t2_demo",
                        help="output directory (default: artifacts/t2_demo)")
    parser.add_argument("--no-empty", action="store_true", help="skip the empty-implementation comparison")
    parser.add_argument("--no-restart", action="store_true", help="skip the restart check")
    parser.add_argument("--developer", action="store_true", help="print profile slots and trace")
    parser.add_argument("--json", action="store_true", help="print the full report JSON instead of the summary")
    args = parser.parse_args(argv)
    try:
        report = run_t2_demo(
            out_dir=args.out, backend_name=args.backend, write_artifacts=True,
            run_empty=not args.no_empty, run_restart=not args.no_restart,
        )
    except Exception as exc:
        print("演示运行失败：" + type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        print("若使用 --backend memorax，请先配置 MEMORAX_API_KEY 并运行 tools/check_memorax.py；离线演示用 --backend sim。", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_summary(report, args.out.resolve(), developer=args.developer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
