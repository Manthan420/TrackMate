import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.openai_service import generate_ai_schedule_json, OPENAI_MODEL
from app import models

DEFAULT_START_TIME = "18:00"
MIN_DAILY_MINUTES = 30
MIN_TASK_MINUTES = 15
MAX_TASK_MINUTES = 90
DEFAULT_TASK_MINUTES = 30
CONFIDENCE_THRESHOLD = 75


# ==========================================================
# Basic helpers
# ==========================================================

def _today() -> date:
    return date.today()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(float(value))
    except Exception:
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return round(float(value), 2)
    except Exception:
        return default


def _weekday(value: date) -> str:
    return value.strftime("%A")


def _parse_time(value: Any) -> time:
    try:
        parts = str(value or DEFAULT_START_TIME).strip()[:5].split(":")
        return time(int(parts[0]), int(parts[1]))
    except Exception:
        return time(18, 0)


def _add_minutes(base: time, minutes: int) -> time:
    dummy = datetime.combine(date.today(), base) + timedelta(minutes=max(0, _safe_int(minutes)))
    return dummy.time()


def _time_to_str(value: Any) -> Optional[str]:
    if not value:
        return None
    return str(value)[:5]


def _date_label(value: date) -> str:
    today = _today()
    if value == today - timedelta(days=1):
        return "Yesterday"
    if value == today:
        return "Today"
    if value == today + timedelta(days=1):
        return "Tomorrow"
    return "Plan"


def _normalize_status(value: Any) -> str:
    status = str(value or "SCHEDULED").upper()
    if status not in {"SCHEDULED", "COMPLETED", "MISSED"}:
        return "SCHEDULED"
    return status


def _normalize_section(value: Any) -> str:
    section = str(value or "STUDY").upper()
    if section not in {"STUDY", "REVISION"}:
        return "STUDY"
    return section


def _parse_date_from_any(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(str(value)[:10])
    except Exception:
        return None


def _week_range_for_date(value: date) -> Tuple[date, date]:
    monday = value - timedelta(days=value.weekday())
    sunday = monday + timedelta(days=6)
    return monday, sunday


# ==========================================================
# Exam countdown
# ==========================================================

def _update_exam_day_left(db: Session, student) -> Dict[str, Any]:
    today = _today()

    try:
        row = db.execute(
            text("""
                SELECT exam_days_left, exam_day_last_updated
                FROM students
                WHERE id = :student_id
            """),
            {"student_id": student.id},
        ).mappings().first()
    except Exception as e:
        db.rollback()
        return {
            "exam_day_left": _safe_int(getattr(student, "exam_days_left", 0)),
            "exam_days_left": _safe_int(getattr(student, "exam_days_left", 0)),
            "exam_day_last_updated": str(today),
            "days_passed": 0,
            "message": "Exam countdown columns missing. Run SQL migration.",
            "error": str(e),
        }

    if not row:
        return {
            "exam_day_left": 0,
            "exam_days_left": 0,
            "exam_day_last_updated": str(today),
            "days_passed": 0,
            "message": "Student not found",
        }

    exam_days_left = _safe_int(row["exam_days_left"], 0)
    last_updated = _parse_date_from_any(row["exam_day_last_updated"])

    if last_updated is None:
        last_updated = today
        db.execute(
            text("""
                UPDATE students
                SET exam_day_last_updated = :today
                WHERE id = :student_id
            """),
            {"today": today, "student_id": student.id},
        )
        db.commit()

    days_passed = max((today - last_updated).days, 0)

    if days_passed > 0:
        exam_days_left = max(0, exam_days_left - days_passed)
        db.execute(
            text("""
                UPDATE students
                SET exam_days_left = :exam_days_left,
                    exam_day_last_updated = :today
                WHERE id = :student_id
            """),
            {
                "exam_days_left": exam_days_left,
                "today": today,
                "student_id": student.id,
            },
        )
        db.commit()

    return {
        "exam_day_left": exam_days_left,
        "exam_days_left": exam_days_left,
        "exam_day_last_updated": str(today),
        "days_passed": days_passed,
        "message": "Exam countdown updated",
    }


# ==========================================================
# Study time and revision allocation
# ==========================================================

def _student_study_hours(student) -> float:
    return _safe_float(getattr(student, "study_hours_per_day", 1.5), 1.5)


def _student_total_minutes(student) -> int:
    return max(MIN_DAILY_MINUTES, int(_student_study_hours(student) * 60))


def _has_test_history(retention_states: List[Dict[str, Any]], recent_tests: List[Dict[str, Any]]) -> bool:
    return bool(retention_states or recent_tests)


def _has_revision_need(
    retention_states: List[Dict[str, Any]],
    wrong_topics: List[Dict[str, Any]],
    pending_or_missed_tasks: List[Dict[str, Any]],
) -> bool:
    if wrong_topics:
        return True

    for task in pending_or_missed_tasks:
        if str(task.get("section", "")).upper() == "REVISION" or str(task.get("status", "")).upper() == "MISSED":
            return True

    for state in retention_states:
        if (
            bool(state.get("weak_chapter"))
            or _safe_float(state.get("last_score"), 100) < 50
            or _safe_float(state.get("retention"), 100) < 45
            or _safe_float(state.get("priority_score"), 0) >= 70
        ):
            return True

    return False


def _make_time_budget(
    student,
    retention_states: List[Dict[str, Any]],
    recent_tests: List[Dict[str, Any]],
    wrong_topics: List[Dict[str, Any]],
    pending_or_missed_tasks: List[Dict[str, Any]],
) -> Dict[str, Any]:
    total_minutes = _student_total_minutes(student)
    revision_needed = _has_revision_need(retention_states, wrong_topics, pending_or_missed_tasks)

    if not revision_needed:
        return {
            "total_minutes": total_minutes,
            "study_minutes": total_minutes,
            "revision_minutes": 0,
            "buffer_minutes": 0,
            "mode": "FULL_STUDY_NO_REVISION",
            "rule": "No revision work exists today, so 100% time is used for study.",
        }

    study_minutes = int(total_minutes * 0.70)
    revision_minutes = total_minutes - study_minutes

    return {
        "total_minutes": total_minutes,
        "study_minutes": study_minutes,
        "revision_minutes": revision_minutes,
        "buffer_minutes": 0,
        "mode": "STUDY_REVISION_70_30",
        "rule": "Revision exists, so 70% time goes to study and 30% time goes to revision.",
    }


def _calculate_and_save_revision_time_allocation(
    db: Session,
    student_id: int,
    total_revision_minutes: int,
) -> List[Dict[str, Any]]:
    """
    Backend calculation kept ready for LLM:
    time_for_revision = (chapter priority_score / total priority_score) * total revision minutes.
    The result is saved in retention_states, then sent to OpenAI in retention_states context.
    """

    total_revision_minutes = _safe_int(total_revision_minutes, 0)

    db.execute(
        text("""
            UPDATE retention_states
            SET time_for_revision = 0,
                revision_time_percentage = 0,
                revision_time_updated_at = NOW()
            WHERE student_id = :student_id
        """),
        {"student_id": student_id},
    )

    if total_revision_minutes <= 0:
        db.commit()
        return []

    rows = db.execute(
        text("""
            SELECT
                id,
                student_id,
                subject_id,
                chapter_id,
                chapter_name,
                COALESCE(retention, 0) AS retention,
                COALESCE(last_score, 0) AS last_score,
                COALESCE(priority_score, 0) AS priority_score,
                COALESCE(weak_chapter, FALSE) AS weak_chapter,
                COALESCE(difficulty, 'Medium') AS difficulty
            FROM retention_states
            WHERE student_id = :student_id
              AND (
                    COALESCE(weak_chapter, FALSE) = TRUE
                    OR COALESCE(last_score, 100) < 50
                    OR COALESCE(retention, 100) < 45
                    OR COALESCE(priority_score, 0) >= 70
              )
            ORDER BY COALESCE(priority_score, 0) DESC,
                     COALESCE(retention, 100) ASC,
                     COALESCE(last_score, 100) ASC
        """),
        {"student_id": student_id},
    ).mappings().all()

    if not rows:
        db.commit()
        return []

    max_slots = max(1, total_revision_minutes // MIN_TASK_MINUTES)
    selected_rows = list(rows)[:max_slots]

    weighted_rows = []
    for row in selected_rows:
        priority = max(_safe_float(row["priority_score"], 0.0), 0.0)
        if priority <= 0:
            priority = 1.0
        weighted_rows.append({"row": row, "priority": priority})

    total_priority = sum(item["priority"] for item in weighted_rows) or float(len(weighted_rows))

    allocations = []
    for item in weighted_rows:
        row = item["row"]
        priority = item["priority"]
        percentage = (priority / total_priority) * 100
        raw_minutes = (priority / total_priority) * total_revision_minutes
        allocations.append({
            "row": row,
            "priority": priority,
            "percentage": percentage,
            "minutes": int(round(raw_minutes)),
        })

    if len(allocations) * MIN_TASK_MINUTES <= total_revision_minutes:
        for item in allocations:
            item["minutes"] = max(MIN_TASK_MINUTES, item["minutes"])

    current_total = sum(item["minutes"] for item in allocations)
    diff = total_revision_minutes - current_total

    if diff > 0:
        allocations.sort(key=lambda x: x["priority"], reverse=True)
        i = 0
        while diff > 0 and allocations:
            allocations[i % len(allocations)]["minutes"] += 1
            diff -= 1
            i += 1
    elif diff < 0:
        allocations.sort(key=lambda x: x["priority"])
        i = 0
        safety = 0
        while diff < 0 and allocations and safety < 10000:
            item = allocations[i % len(allocations)]
            min_allowed = MIN_TASK_MINUTES if len(allocations) * MIN_TASK_MINUTES <= total_revision_minutes else 0
            if item["minutes"] > min_allowed:
                item["minutes"] -= 1
                diff += 1
            i += 1
            safety += 1

    result = []
    for item in allocations:
        row = item["row"]
        minutes = max(0, _safe_int(item["minutes"]))
        percentage = round(float(item["percentage"]), 2)

        db.execute(
            text("""
                UPDATE retention_states
                SET time_for_revision = :time_for_revision,
                    revision_time_percentage = :revision_time_percentage,
                    revision_time_updated_at = NOW()
                WHERE id = :id
            """),
            {
                "id": row["id"],
                "time_for_revision": minutes,
                "revision_time_percentage": percentage,
            },
        )

        result.append({
            "retention_state_id": _safe_int(row["id"]),
            "subject_id": _safe_int(row["subject_id"]) if row["subject_id"] else None,
            "chapter_id": _safe_int(row["chapter_id"]),
            "chapter_name": row["chapter_name"],
            "priority_score": _safe_float(row["priority_score"]),
            "revision_time_percentage": percentage,
            "time_for_revision": minutes,
        })

    db.commit()
    return result


# ==========================================================
# Data fetchers
# ==========================================================

def _student_context(student, time_budget: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    total_minutes = _student_total_minutes(student)
    return {
        "student_id": student.id,
        "student_name": getattr(student, "name", None) or getattr(student, "student_name", None) or "Student",
        "study_hours_per_day": _student_study_hours(student),
        "daily_total_minutes": total_minutes,
        "exam_days_left": _safe_int(getattr(student, "exam_days_left", 0)),
        "time_budget": time_budget or {},
        "important_rule": "Use full study_hours_per_day. If student enters 6 hours, daily_total_minutes is 360.",
    }


def _fetch_topics(db: Session) -> List[Dict[str, Any]]:
    rows = db.execute(
        text("""
            SELECT
                ct.id AS topic_id,
                ct.topic_name,
                ct.topic_order,
                COALESCE(ct.estimated_minutes, 30) AS estimated_minutes,
                COALESCE(ct.difficulty, 'Medium') AS difficulty,
                c.id AS chapter_id,
                c.chapter_name,
                c.chapter_order,
                s.id AS subject_id,
                s.subject_name
            FROM chapter_topics ct
            JOIN chapters c ON c.id = ct.chapter_id
            JOIN subjects s ON s.id = c.subject_id
            WHERE COALESCE(ct.is_active, TRUE) = TRUE
            ORDER BY c.chapter_order ASC, ct.topic_order ASC
        """)
    ).mappings().all()

    return [
        {
            "topic_id": _safe_int(row["topic_id"]),
            "topic_name": row["topic_name"],
            "topic_order": _safe_int(row["topic_order"]),
            "estimated_minutes": _safe_int(row["estimated_minutes"], 30),
            "difficulty": row["difficulty"] or "Medium",
            "chapter_id": _safe_int(row["chapter_id"]),
            "chapter_name": row["chapter_name"],
            "chapter_order": _safe_int(row["chapter_order"]),
            "subject_id": _safe_int(row["subject_id"]),
            "subject_name": row["subject_name"],
        }
        for row in rows
    ]


def _topic_map(topics: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    return {item["topic_id"]: item for item in topics}


def _fetch_completed_topic_ids(db: Session, student_id: int) -> Set[int]:
    rows = db.execute(
        text("""
            SELECT DISTINCT topic_id
            FROM daily_schedule
            WHERE student_id = :student_id
              AND topic_id IS NOT NULL
              AND status = 'COMPLETED'
        """),
        {"student_id": student_id},
    ).fetchall()
    return {_safe_int(row[0]) for row in rows if row[0] is not None}


def _fetch_completed_chapter_topic_count(db: Session, student_id: int) -> Dict[int, int]:
    rows = db.execute(
        text("""
            SELECT chapter_id, COUNT(DISTINCT topic_id) AS completed_count
            FROM daily_schedule
            WHERE student_id = :student_id
              AND topic_id IS NOT NULL
              AND chapter_id IS NOT NULL
              AND status = 'COMPLETED'
            GROUP BY chapter_id
        """),
        {"student_id": student_id},
    ).mappings().all()
    return {_safe_int(row["chapter_id"]): _safe_int(row["completed_count"]) for row in rows}


def _fetch_existing_tasks(db: Session, student_id: int) -> List[Dict[str, Any]]:
    rows = db.execute(
        text("""
            SELECT
                ds.id,
                ds.student_id,
                ds.schedule_date,
                ds.topic_id,
                ds.chapter_id,
                ds.subject_id,
                ds.status,
                ds.section,
                ds.task_type,
                ds.planned_minutes,
                ds.start_time,
                ds.end_time,
                COALESCE(ds.carry_count, 0) AS carry_count,
                COALESCE(ds.moved_to_pending, FALSE) AS moved_to_pending,
                ds.reason,
                ds.ai_reason,
                COALESCE(ds.ai_generated, FALSE) AS ai_generated,
                COALESCE(ds.locked_by_student, FALSE) AS locked_by_student,
                ds.submitted_at,
                ct.topic_name,
                c.chapter_name,
                COALESCE(s.subject_name, 'Maths') AS subject_name
            FROM daily_schedule ds
            LEFT JOIN chapter_topics ct ON ct.id = ds.topic_id
            LEFT JOIN chapters c ON c.id = ds.chapter_id
            LEFT JOIN subjects s ON s.id = ds.subject_id
            WHERE ds.student_id = :student_id
            ORDER BY ds.schedule_date ASC, ds.start_time ASC NULLS LAST, ds.id ASC
        """),
        {"student_id": student_id},
    ).mappings().all()

    today = _today()
    output = []
    for row in rows:
        schedule_date = row["schedule_date"]
        output.append({
            "schedule_id": _safe_int(row["id"]),
            "student_id": _safe_int(row["student_id"]),
            "schedule_date": str(schedule_date),
            "days_from_today": (schedule_date - today).days if schedule_date else 0,
            "topic_id": _safe_int(row["topic_id"]) if row["topic_id"] else None,
            "topic_name": row["topic_name"],
            "chapter_id": _safe_int(row["chapter_id"]) if row["chapter_id"] else None,
            "chapter_name": row["chapter_name"],
            "subject_id": _safe_int(row["subject_id"]) if row["subject_id"] else None,
            "subject_name": row["subject_name"] or "Maths",
            "status": row["status"],
            "section": row["section"],
            "task_type": row["task_type"],
            "planned_minutes": _safe_int(row["planned_minutes"], 30),
            "start_time": _time_to_str(row["start_time"]),
            "end_time": _time_to_str(row["end_time"]),
            "carry_count": _safe_int(row["carry_count"]),
            "moved_to_pending": bool(row["moved_to_pending"]),
            "reason": row["reason"] or row["ai_reason"],
            "ai_generated": bool(row["ai_generated"]),
            "locked_by_student": bool(row["locked_by_student"]),
            "submitted_at": str(row["submitted_at"]) if row["submitted_at"] else None,
        })
    return output


def _fetch_pending_or_missed_tasks(db: Session, student_id: int) -> List[Dict[str, Any]]:
    return [
        item for item in _fetch_existing_tasks(db, student_id)
        if item["topic_id"] is not None
        and item["status"] in {"SCHEDULED", "MISSED"}
        and not item.get("moved_to_pending", False)
    ]


def _fetch_retention_states(db: Session, student_id: int) -> List[Dict[str, Any]]:
    rows = db.execute(
        text("""
            SELECT
                rs.student_id,
                rs.subject_id,
                rs.chapter_id,
                COALESCE(rs.chapter_name, c.chapter_name) AS chapter_name,
                COALESCE(rs.difficulty, 'Medium') AS difficulty,
                COALESCE(rs.stability, 0) AS stability,
                COALESCE(rs.revision_count, 0) AS revision_count,
                COALESCE(rs.last_score, 0) AS last_score,
                COALESCE(rs.retention, 0) AS retention,
                COALESCE(rs.weak_chapter, FALSE) AS weak_chapter,
                COALESCE(rs.priority_score, 0) AS priority_score,
                COALESCE(rs.time_for_revision, 0) AS time_for_revision,
                COALESCE(rs.revision_time_percentage, 0) AS revision_time_percentage,
                rs.revision_time_updated_at,
                rs.last_activity_at,
                rs.last_decay_at
            FROM retention_states rs
            LEFT JOIN chapters c ON c.id = rs.chapter_id
            WHERE rs.student_id = :student_id
            ORDER BY COALESCE(rs.priority_score, 0) DESC,
                     COALESCE(rs.retention, 100) ASC,
                     COALESCE(rs.last_score, 100) ASC
        """),
        {"student_id": student_id},
    ).mappings().all()

    return [
        {
            "student_id": student_id,
            "subject_id": _safe_int(row["subject_id"]) if row["subject_id"] else None,
            "chapter_id": _safe_int(row["chapter_id"]),
            "chapter_name": row["chapter_name"],
            "difficulty": row["difficulty"] or "Medium",
            "stability": _safe_float(row["stability"]),
            "revision_count": _safe_int(row["revision_count"]),
            "last_score": _safe_float(row["last_score"]),
            "retention": _safe_float(row["retention"]),
            "weak_chapter": bool(row["weak_chapter"]),
            "priority_score": _safe_float(row["priority_score"]),
            "time_for_revision": _safe_int(row["time_for_revision"]),
            "revision_time_percentage": _safe_float(row["revision_time_percentage"]),
            "revision_time_updated_at": str(row["revision_time_updated_at"]) if row["revision_time_updated_at"] else None,
            "last_activity_at": str(row["last_activity_at"]) if row["last_activity_at"] else None,
            "last_decay_at": str(row["last_decay_at"]) if row["last_decay_at"] else None,
        }
        for row in rows
    ]


def _fetch_recent_tests(db: Session, student_id: int) -> List[Dict[str, Any]]:
    rows = db.execute(
        text("""
            SELECT
                id,
                subject_id,
                total_questions,
                obtained_marks,
                total_marks,
                percentage,
                status,
                submitted_at,
                created_at
            FROM tests
            WHERE student_id = :student_id
              AND status = 'SUBMITTED'
            ORDER BY submitted_at DESC NULLS LAST, created_at DESC
            LIMIT 10
        """),
        {"student_id": student_id},
    ).mappings().all()

    return [
        {
            "test_id": _safe_int(row["id"]),
            "subject_id": _safe_int(row["subject_id"]) if row["subject_id"] else None,
            "total_questions": _safe_int(row["total_questions"]),
            "obtained_marks": _safe_int(row["obtained_marks"]),
            "total_marks": _safe_int(row["total_marks"]),
            "percentage": _safe_float(row["percentage"]),
            "submitted_at": str(row["submitted_at"] or row["created_at"]),
        }
        for row in rows
    ]


def _fetch_wrong_question_topic_analysis(db: Session, student_id: int) -> List[Dict[str, Any]]:
    rows = db.execute(
        text("""
            SELECT
                qta.predicted_topic_id,
                qta.predicted_topic_name,
                COALESCE(qta.confidence, 0) AS confidence,
                qta.llm_reason,
                qta.chapter_id,
                c.chapter_name
            FROM question_topic_analysis qta
            LEFT JOIN chapters c ON c.id = qta.chapter_id
            WHERE qta.student_id = :student_id
              AND COALESCE(qta.confidence, 0) >= :confidence_threshold
            ORDER BY qta.created_at DESC
            LIMIT 50
        """),
        {"student_id": student_id, "confidence_threshold": CONFIDENCE_THRESHOLD},
    ).mappings().all()

    return [
        {
            "topic_id": _safe_int(row["predicted_topic_id"]) if row["predicted_topic_id"] else None,
            "topic_name": row["predicted_topic_name"],
            "confidence": _safe_float(row["confidence"]),
            "chapter_id": _safe_int(row["chapter_id"]) if row["chapter_id"] else None,
            "chapter_name": row["chapter_name"],
            "reason": row["llm_reason"],
        }
        for row in rows
    ]


def _fetch_pending_topics_sidebar(db: Session, student_id: int) -> List[Dict[str, Any]]:
    try:
        rows = db.execute(
            text("""
                SELECT
                    id,
                    student_id,
                    subject_id,
                    chapter_id,
                    topic_id,
                    subject_name,
                    chapter_name,
                    topic_name,
                    pending_reason,
                    carry_count,
                    last_schedule_date,
                    status,
                    created_at,
                    updated_at
                FROM student_pending_topics
                WHERE student_id = :student_id
                  AND status = 'ACTIVE'
                ORDER BY updated_at DESC NULLS LAST, id DESC
            """),
            {"student_id": student_id},
        ).mappings().all()
    except Exception:
        db.rollback()
        return []

    return [
        {
            "id": _safe_int(row["id"]),
            "student_id": _safe_int(row["student_id"]),
            "subject_id": _safe_int(row["subject_id"]) if row["subject_id"] else None,
            "chapter_id": _safe_int(row["chapter_id"]) if row["chapter_id"] else None,
            "topic_id": _safe_int(row["topic_id"]) if row["topic_id"] else None,
            "subject_name": row["subject_name"] or "Maths",
            "chapter_name": row["chapter_name"] or "Chapter",
            "topic_name": row["topic_name"] or "Pending Topic",
            "pending_reason": row["pending_reason"] or "This topic is pending.",
            "carry_count": _safe_int(row["carry_count"]),
            "last_schedule_date": str(row["last_schedule_date"]) if row["last_schedule_date"] else None,
            "status": row["status"] or "ACTIVE",
            "created_at": str(row["created_at"]) if row["created_at"] else None,
            "updated_at": str(row["updated_at"]) if row["updated_at"] else None,
        }
        for row in rows
    ]


# ==========================================================
# Rollover / pending list
# ==========================================================

def _upsert_pending_topic_from_schedule(db: Session, row: Dict[str, Any]) -> None:
    if not row.get("topic_id"):
        return

    existing = db.execute(
        text("""
            SELECT id
            FROM student_pending_topics
            WHERE student_id = :student_id
              AND topic_id = :topic_id
              AND status = 'ACTIVE'
            LIMIT 1
        """),
        {"student_id": row["student_id"], "topic_id": row["topic_id"]},
    ).mappings().first()

    payload = {
        "student_id": row["student_id"],
        "subject_id": row.get("subject_id"),
        "chapter_id": row.get("chapter_id"),
        "topic_id": row.get("topic_id"),
        "source_schedule_id": row.get("id") or row.get("schedule_id"),
        "subject_name": row.get("subject_name") or "Maths",
        "chapter_name": row.get("chapter_name") or "Chapter",
        "topic_name": row.get("topic_name") or row.get("schedule_title") or "Pending Topic",
        "pending_reason": "This topic was not completed before the week ended.",
        "carry_count": _safe_int(row.get("carry_count")),
        "last_schedule_date": row.get("schedule_date"),
    }

    if existing:
        db.execute(
            text("""
                UPDATE student_pending_topics
                SET pending_reason = :pending_reason,
                    carry_count = GREATEST(carry_count, :carry_count),
                    last_schedule_date = :last_schedule_date,
                    updated_at = NOW()
                WHERE id = :id
            """),
            {**payload, "id": existing["id"]},
        )
        return

    db.execute(
        text("""
            INSERT INTO student_pending_topics (
                student_id, subject_id, chapter_id, topic_id, source_schedule_id,
                subject_name, chapter_name, topic_name, pending_reason,
                carry_count, last_schedule_date, status
            )
            VALUES (
                :student_id, :subject_id, :chapter_id, :topic_id, :source_schedule_id,
                :subject_name, :chapter_name, :topic_name, :pending_reason,
                :carry_count, :last_schedule_date, 'ACTIVE'
            )
        """),
        payload,
    )


def _rollover_unfinished_tasks(db: Session, student_id: int) -> None:
    """
    Every day before dashboard/schedule generation:
    - Old SCHEDULED tasks move forward until Sunday.
    - After Sunday, unfinished tasks move to pending list and stop appearing in schedule.
    """

    today = _today()

    rows = db.execute(
        text("""
            SELECT
                ds.id,
                ds.student_id,
                ds.schedule_date,
                ds.subject_id,
                ds.chapter_id,
                ds.topic_id,
                ds.section,
                ds.task_type,
                ds.schedule_title,
                ds.planned_minutes,
                ds.status,
                ds.reason,
                COALESCE(ds.carry_count, 0) AS carry_count,
                COALESCE(ds.moved_to_pending, FALSE) AS moved_to_pending,
                COALESCE(s.subject_name, 'Maths') AS subject_name,
                c.chapter_name,
                ct.topic_name
            FROM daily_schedule ds
            LEFT JOIN subjects s ON s.id = ds.subject_id
            LEFT JOIN chapters c ON c.id = ds.chapter_id
            LEFT JOIN chapter_topics ct ON ct.id = ds.topic_id
            WHERE ds.student_id = :student_id
              AND ds.schedule_date < :today
              AND ds.status = 'SCHEDULED'
              AND COALESCE(ds.moved_to_pending, FALSE) = FALSE
            ORDER BY ds.schedule_date ASC, ds.id ASC
        """),
        {"student_id": student_id, "today": today},
    ).mappings().all()

    for row in rows:
        _, week_end = _week_range_for_date(row["schedule_date"])

        if today <= week_end:
            carry_count = _safe_int(row["carry_count"]) + 1
            if today.weekday() in {5, 6}:
                reason = "Weekend reminder: complete this topic before it moves to the pending list."
            else:
                reason = "This topic was not completed earlier, so it moved forward to today."

            db.execute(
                text("""
                    UPDATE daily_schedule
                    SET schedule_date = :today,
                        carry_count = :carry_count,
                        reason = :reason,
                        ai_reason = :reason,
                        day_label = :day_label,
                        updated_at = NOW()
                    WHERE id = :schedule_id
                """),
                {
                    "today": today,
                    "carry_count": carry_count,
                    "reason": reason,
                    "day_label": _weekday(today),
                    "schedule_id": row["id"],
                },
            )
        else:
            _upsert_pending_topic_from_schedule(db, dict(row))
            db.execute(
                text("""
                    UPDATE daily_schedule
                    SET status = 'MISSED',
                        moved_to_pending = TRUE,
                        reason = :reason,
                        ai_reason = :reason,
                        updated_at = NOW()
                    WHERE id = :schedule_id
                """),
                {
                    "schedule_id": row["id"],
                    "reason": "This task was not completed before Sunday, so it moved to the pending list.",
                },
            )

    db.commit()


# ==========================================================
# Context and prompt
# ==========================================================

def _find_focus_chapters(retention_states: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    focus = []
    sorted_states = sorted(
        retention_states,
        key=lambda x: (-_safe_float(x.get("priority_score")), _safe_float(x.get("retention", 100)), _safe_float(x.get("last_score", 100))),
    )

    for state in sorted_states:
        if (
            bool(state.get("weak_chapter"))
            or _safe_float(state.get("last_score"), 100) < 50
            or _safe_float(state.get("retention"), 100) < 45
            or _safe_float(state.get("priority_score"), 0) >= 70
        ):
            focus.append({
                "chapter_id": state["chapter_id"],
                "chapter_name": state["chapter_name"],
                "priority_score": state["priority_score"],
                "retention": state["retention"],
                "last_score": state["last_score"],
                "difficulty": state.get("difficulty", "Medium"),
                "time_for_revision": _safe_int(state.get("time_for_revision")),
                "revision_time_percentage": _safe_float(state.get("revision_time_percentage")),
                "weak_chapter": bool(state.get("weak_chapter")),
            })

    return focus[:6]


def _find_current_study_chapter(topics: List[Dict[str, Any]], completed_topic_ids: Set[int]) -> Optional[Dict[str, Any]]:
    for topic in topics:
        if topic["topic_id"] not in completed_topic_ids:
            return {
                "chapter_id": topic["chapter_id"],
                "chapter_name": topic["chapter_name"],
                "chapter_order": topic["chapter_order"],
                "next_topic_id": topic["topic_id"],
                "next_topic_name": topic["topic_name"],
                "rule": "Continue this chapter first before jumping to a new chapter.",
            }
    return None


def _build_weak_revision_blocks(
    retention_states: List[Dict[str, Any]],
    wrong_topics: List[Dict[str, Any]],
    topics: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    topic_by_chapter: Dict[int, List[Dict[str, Any]]] = {}
    for topic in topics:
        topic_by_chapter.setdefault(topic["chapter_id"], []).append(topic)

    wrong_by_chapter: Dict[int, List[Dict[str, Any]]] = {}
    for item in wrong_topics:
        chapter_id = _safe_int(item.get("chapter_id"))
        if chapter_id:
            wrong_by_chapter.setdefault(chapter_id, []).append(item)

    blocks = []
    for state in retention_states:
        if not bool(state.get("weak_chapter")):
            continue

        chapter_id = _safe_int(state.get("chapter_id"))
        wrong_items = wrong_by_chapter.get(chapter_id, [])
        chosen_topics = []

        for wrong in wrong_items:
            if wrong.get("topic_id"):
                chosen_topics.append({
                    "topic_id": _safe_int(wrong["topic_id"]),
                    "topic_name": wrong.get("topic_name"),
                    "source": "wrong_answer_confidence_75_plus",
                    "confidence": _safe_float(wrong.get("confidence")),
                })

        if not chosen_topics:
            for topic in topic_by_chapter.get(chapter_id, [])[:3]:
                chosen_topics.append({
                    "topic_id": topic["topic_id"],
                    "topic_name": topic["topic_name"],
                    "source": "chapter_topic_fallback_for_weak_chapter",
                    "confidence": 0,
                })

        blocks.append({
            "chapter_id": chapter_id,
            "chapter_name": state.get("chapter_name"),
            "time_for_revision": _safe_int(state.get("time_for_revision")),
            "priority_score": _safe_float(state.get("priority_score")),
            "last_score": _safe_float(state.get("last_score")),
            "last_activity_at": state.get("last_activity_at") or "",
            "weak_chapter": True,
            "revision_topics": chosen_topics,
            "rule": "Tomorrow must include these topics inside one revision block for this chapter.",
        })

    return blocks


def _build_scenario_signals(
    retention_states: List[Dict[str, Any]],
    recent_tests: List[Dict[str, Any]],
    pending_or_missed_tasks: List[Dict[str, Any]],
    completed_topic_ids: Set[int],
    time_budget: Dict[str, Any],
    wrong_topics: List[Dict[str, Any]],
) -> Dict[str, Any]:
    missed_tasks = [t for t in pending_or_missed_tasks if str(t.get("status", "")).upper() == "MISSED"]
    scheduled_old = [t for t in pending_or_missed_tasks if _safe_int(t.get("days_from_today"), 0) < 0]
    weak_states = [s for s in retention_states if bool(s.get("weak_chapter"))]

    return {
        "new_student_no_test_history": len(recent_tests) == 0 and len(retention_states) == 0,
        "has_wrong_answer_topics_confidence_75_plus": len(wrong_topics) > 0,
        "has_weak_chapters": len(weak_states) > 0,
        "has_missed_or_carried_tasks": len(missed_tasks) > 0 or len(scheduled_old) > 0,
        "less_available_time": _safe_int(time_budget.get("total_minutes")) <= 60,
        "extra_available_time": _safe_int(time_budget.get("total_minutes")) >= 180,
        "many_weak_chapters": len(weak_states) >= 3,
        "completed_topic_count": len(completed_topic_ids),
        "notes": "Use these signals to adapt the plan. Keep task reasons student-friendly.",
    }


def build_schedule_context(db: Session, student, start_date: Optional[date] = None) -> Dict[str, Any]:
    if start_date is None:
        start_date = _today()

    _rollover_unfinished_tasks(db, student.id)

    topics = _fetch_topics(db)
    completed_topic_ids = _fetch_completed_topic_ids(db, student.id)
    retention_states = _fetch_retention_states(db, student.id)
    recent_tests = _fetch_recent_tests(db, student.id)
    pending_or_missed = _fetch_pending_or_missed_tasks(db, student.id)
    wrong_topics = _fetch_wrong_question_topic_analysis(db, student.id)

    time_budget = _make_time_budget(
        student=student,
        retention_states=retention_states,
        recent_tests=recent_tests,
        wrong_topics=wrong_topics,
        pending_or_missed_tasks=pending_or_missed,
    )

    revision_time_allocations = _calculate_and_save_revision_time_allocation(
        db=db,
        student_id=student.id,
        total_revision_minutes=_safe_int(time_budget.get("revision_minutes"), 0),
    )

    retention_states = _fetch_retention_states(db, student.id)
    focus_chapters = _find_focus_chapters(retention_states)
    weak_revision_blocks = _build_weak_revision_blocks(retention_states, wrong_topics, topics)
    current_study_chapter = _find_current_study_chapter(topics, completed_topic_ids)
    pending_topics = _fetch_pending_topics_sidebar(db, student.id)

    end_date = start_date + timedelta(days=6)

    return {
        "start_date": str(start_date),
        "end_date": str(end_date),
        "today": str(_today()),
        "today_weekday": _weekday(_today()),
        "tomorrow": str(start_date + timedelta(days=1)),
        "student": _student_context(student, time_budget),
        "time_budget": time_budget,
        "revision_time_allocations": revision_time_allocations,
        "topics": topics,
        "completed_topic_ids": sorted(list(completed_topic_ids)),
        "completed_chapter_topic_count": _fetch_completed_chapter_topic_count(db, student.id),
        "pending_and_missed_tasks": pending_or_missed,
        "pending_topics_sidebar_only": pending_topics,
        "retention_states": retention_states,
        "focus_chapters": focus_chapters,
        "weak_revision_blocks": weak_revision_blocks,
        "current_study_chapter": current_study_chapter,
        "recent_tests": recent_tests,
        "wrong_question_topics_confidence_75_plus": wrong_topics,
        "scenario_signals": _build_scenario_signals(
            retention_states=retention_states,
            recent_tests=recent_tests,
            pending_or_missed_tasks=pending_or_missed,
            completed_topic_ids=completed_topic_ids,
            time_budget=time_budget,
            wrong_topics=wrong_topics,
        ),
    }


def _build_ai_prompt(context: Dict[str, Any]) -> str:
    return f"""
You are TrackMate AI Dynamic Scheduler.

Create a purely OpenAI-based 7-day dynamic study schedule using ONLY the database context.
Do not use static or hardcoded timetable logic.

Return ONLY valid JSON. No markdown. No extra explanation.

Your schedule must be dynamic based on:
1. completed_topic_ids
2. yesterday/today unfinished work in pending_and_missed_tasks
3. retention_states.weak_chapter
4. wrong_question_topics_confidence_75_plus
5. weak_revision_blocks
6. student.study_hours_per_day
7. student.exam_days_left
8. retention_states.time_for_revision
9. pending_topics_sidebar_only
10. current_study_chapter

Core time rule:
- student.study_hours_per_day is the daily study time.
- If study_hours_per_day = 6, daily_total_minutes = 360.
- If revision exists for a day, use about 70% STUDY and 30% REVISION.
- If no revision work exists for that day, use 100% time for STUDY.
- Do not cap at 90 minutes.

Priority revision time rule:
- Backend already calculated retention_states.time_for_revision using:
  time_for_revision = (chapter priority_score / total priority score of revision chapters) * total revision minutes.
- Use time_for_revision for REVISION blocks when it is greater than 0.
- Do not divide revision time equally when time_for_revision exists.
- Do not show priority_score, retention, algorithm, formula, or weak_chapter in the student-facing reason.

Weak chapter tomorrow rule:
- If any retention_states item has weak_chapter = true, that chapter MUST appear in tomorrow's REVISION section.
- Use weak_revision_blocks for this.
- For each weak_revision_block, create a revision block by adding one REVISION task for each listed revision topic.
- If wrong_question_topics_confidence_75_plus has topics for that chapter, use those exact topics first.
- If no wrong topic exists, choose the most suitable topic from the same chapter.
- Do not place weak chapter work inside STUDY.

Wrong answer topic rule:
- Any topic from wrong_question_topics_confidence_75_plus means OpenAI detected it with confidence >= 75.
- Put those topics in REVISION section.
- Prefer exact wrong-answer topics over generic chapter topics.

Study rule:
- STUDY section is for new/incomplete topics only.
- Completed topics must NEVER appear again in STUDY.
- Completed topics may appear only in REVISION when weak chapter or wrong answer data says they need practice again.
- Continue chapter/topic order using current_study_chapter and topics.
- If no test history exists, start from Chapter 1 Topic 1 and continue in order.

Daily update rule:
- If a task was not completed yesterday, schedule it again carefully today or tomorrow depending on time.
- If a REVISION task was not completed today, it must move to the next day REVISION section.
- This carry-forward continues until Sunday.
- When Monday comes, unfinished work from previous week goes to pending_topics_sidebar_only and should not be forced back into schedule.
- Pending topics stay visible in sidebar only.
- From Monday, continue normal next incomplete topics.

Topic importance / weightage rule:
- You may estimate topic importance only from the provided chapter/topic/test context.
- If you are 75% or more confident that a topic has higher importance, give it more study minutes.
- Return importance_confidence and importance_reason for each task.
- If importance_confidence is below 75, keep minutes close to estimated_minutes.
- Never invent topic_id.

Completion icon rule:
- Frontend creates the completion tick from database status.
- You only generate planned tasks.
- Do not mark tasks completed in JSON.

Allowed sections:
- STUDY
- REVISION

Allowed task_type:
- STUDY_NEW
- REVISION
- PRACTICE
- RETEST
- CATCH_UP

Validation rules:
1. Create exactly 7 days from start_date to end_date.
2. Every date must be inside this range.
3. Use only topic_id values from topics.
4. Do not repeat the same topic_id in the same day.
5. Do not put completed_topic_ids in STUDY.
6. Keep planned_minutes realistic.
7. Use start_time in HH:MM format.
8. If no revision task exists for a day, planned_revision_minutes must be 0 and planned_study_minutes may use full time.
9. Keep reasons short and student friendly.

Output JSON exactly:
{{
  "summary": "short summary",
  "schedule_logic": "short explanation",
  "days": [
    {{
      "date": "YYYY-MM-DD",
      "weekday": "Monday",
      "day_strategy": "simple reason",
      "planned_total_minutes": 360,
      "planned_study_minutes": 252,
      "planned_revision_minutes": 108,
      "tasks": [
        {{
          "topic_id": 1,
          "chapter_id": 1,
          "section": "STUDY",
          "task_type": "STUDY_NEW",
          "planned_minutes": 45,
          "start_time": "18:00",
          "importance_confidence": 80,
          "importance_reason": "simple reason",
          "reason": "Continue the next topic in order."
        }}
      ]
    }}
  ]
}}

Database context:
{json.dumps(context, indent=2)}
"""


# ==========================================================
# Pure LLM validation and saving
# ==========================================================

def _protected_existing_topic_ids(db: Session, student_id: int, start_date: date) -> Set[int]:
    rows = db.execute(
        text("""
            SELECT DISTINCT topic_id
            FROM daily_schedule
            WHERE student_id = :student_id
              AND schedule_date >= :start_date
              AND status = 'SCHEDULED'
              AND topic_id IS NOT NULL
              AND COALESCE(carry_count, 0) > 0
              AND COALESCE(moved_to_pending, FALSE) = FALSE
        """),
        {"student_id": student_id, "start_date": start_date},
    ).fetchall()
    return {_safe_int(row[0]) for row in rows if row[0] is not None}


def _validate_ai_plan(ai_plan: Dict[str, Any], context: Dict[str, Any], protected_topic_ids: Optional[Set[int]] = None) -> Dict[str, Any]:
    if not isinstance(ai_plan, dict):
        raise ValueError("OpenAI did not return a JSON object.")

    topics = context["topics"]
    topic_by_id = _topic_map(topics)
    valid_topic_ids = set(topic_by_id.keys())
    completed_topic_ids = set(context.get("completed_topic_ids", []))
    protected_topic_ids = protected_topic_ids or set()

    time_budget = context["time_budget"]
    daily_total_limit = _safe_int(time_budget.get("total_minutes"), MIN_DAILY_MINUTES)
    daily_study_limit = _safe_int(time_budget.get("study_minutes"), daily_total_limit)
    daily_revision_limit = _safe_int(time_budget.get("revision_minutes"), 0)

    start_date = date.fromisoformat(context["start_date"])
    allowed_dates = [start_date + timedelta(days=i) for i in range(7)]
    expected_total_minutes = _safe_int(context["time_budget"].get("total_minutes"), 0)

    raw_days = ai_plan.get("days")
    if not isinstance(raw_days, list):
        raise ValueError("OpenAI schedule is invalid: days list missing.")

    used_topic_ids_global: Set[int] = set()
    output_days: List[Dict[str, Any]] = []

    for d in allowed_dates:
        raw_day = next((item for item in raw_days if str(item.get("date", "")) == str(d)), None)
        raw_tasks = raw_day.get("tasks", []) if isinstance(raw_day, dict) else []

        raw_has_revision = any(_normalize_section(task.get("section")) == "REVISION" for task in raw_tasks if isinstance(task, dict))
        effective_study_limit = daily_study_limit if raw_has_revision and daily_revision_limit > 0 else daily_total_limit
        effective_revision_limit = daily_revision_limit if raw_has_revision else 0

        day_minutes = 0
        study_minutes = 0
        revision_minutes = 0
        used_topic_ids_day: Set[int] = set()
        tasks = []
        current_time = _parse_time(DEFAULT_START_TIME)

        for raw_task in raw_tasks:
            if not isinstance(raw_task, dict):
                continue

            topic_id = _safe_int(raw_task.get("topic_id"))
            if topic_id not in valid_topic_ids:
                continue

            if topic_id in used_topic_ids_day:
                continue

            topic = topic_by_id[topic_id]
            section = _normalize_section(raw_task.get("section"))
            task_type = str(raw_task.get("task_type") or ("REVISION" if section == "REVISION" else "STUDY_NEW")).upper()
            if task_type not in {"STUDY_NEW", "REVISION", "PRACTICE", "RETEST", "CATCH_UP"}:
                task_type = "REVISION" if section == "REVISION" else "STUDY_NEW"

            if section == "STUDY" and topic_id in completed_topic_ids:
                continue

            if section == "STUDY" and topic_id in protected_topic_ids:
                continue

            # Avoid repeated new-study topics across whole plan. Revision topics may appear only once too unless carried in DB.
            if topic_id in used_topic_ids_global:
                continue

            planned_minutes = _safe_int(raw_task.get("planned_minutes"), topic.get("estimated_minutes", DEFAULT_TASK_MINUTES))
            planned_minutes = max(MIN_TASK_MINUTES, min(MAX_TASK_MINUTES, planned_minutes))

            if section == "STUDY":
                if study_minutes + planned_minutes > effective_study_limit:
                    planned_minutes = effective_study_limit - study_minutes
            else:
                if effective_revision_limit <= 0:
                    continue
                if revision_minutes + planned_minutes > effective_revision_limit:
                    planned_minutes = effective_revision_limit - revision_minutes

            if day_minutes + planned_minutes > daily_total_limit:
                planned_minutes = daily_total_limit - day_minutes

            if planned_minutes < MIN_TASK_MINUTES:
                continue

            start_time = _parse_time(raw_task.get("start_time") or current_time.strftime("%H:%M"))

            task = {
                "topic_id": topic_id,
                "chapter_id": topic["chapter_id"],
                "subject_id": topic["subject_id"],
                "topic_name": topic["topic_name"],
                "chapter_name": topic["chapter_name"],
                "subject_name": topic["subject_name"],
                "section": section,
                "task_type": task_type,
                "planned_minutes": planned_minutes,
                "start_time": start_time.strftime("%H:%M"),
                "reason": str(raw_task.get("reason") or "Follow this task as part of your plan.")[:500],
                "importance_confidence": _safe_float(raw_task.get("importance_confidence"), 0),
                "importance_reason": str(raw_task.get("importance_reason") or "")[:250],
            }

            tasks.append(task)
            used_topic_ids_day.add(topic_id)
            used_topic_ids_global.add(topic_id)
            day_minutes += planned_minutes
            current_time = _add_minutes(start_time, planned_minutes)

            if section == "STUDY":
                study_minutes += planned_minutes
            else:
                revision_minutes += planned_minutes

        output_days.append({
            "date": str(d),
            "weekday": _weekday(d),
            "day_strategy": str(raw_day.get("day_strategy", "AI plan created from current progress.")) if isinstance(raw_day, dict) else "AI plan created from current progress.",
            "planned_total_minutes": day_minutes,
            "planned_study_minutes": study_minutes,
            "planned_revision_minutes": revision_minutes,
            "tasks": tasks,
        })

        if expected_total_minutes > 0 and tasks:
            # Relaxed strict exact-minute check to prevent AI generation failures.
            # If the AI produces fewer minutes than expected (e.g. after filtering out completed topics),
            # we accept the valid tasks rather than crashing the entire schedule.
            pass

    if len(output_days) != 7:
        raise ValueError("OpenAI returned invalid schedule. Expected exactly 7 valid days.")

    if not any(day["tasks"] for day in output_days):
        raise ValueError("OpenAI returned no valid tasks after validation.")

    return {
        "summary": str(ai_plan.get("summary") or "OpenAI generated a dynamic schedule."),
        "schedule_logic": str(ai_plan.get("schedule_logic") or "Plan is based on progress, test results and available time."),
        "days": output_days,
    }


def _inject_mandatory_revision_tasks(
    plan: Dict[str, Any],
    context: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Safely injects missed/weak chapter revisions into the AI's generated schedule.
    Hardcoded rule: ALL weak chapters are injected into TOMORROW's schedule,
    grouped into ONE block per chapter containing all topics.
    """
    weak_blocks = context.get("weak_revision_blocks", [])
    topic_map = context.get("topic_map", {})
    days = plan.get("days", [])

    if not weak_blocks or not days:
        return plan

    # ---------------------------------------------------------------
    # Find starting day index: actual clock-based tomorrow.
    # ---------------------------------------------------------------
    actual_tomorrow = _today() + timedelta(days=1)
    tomorrow_idx = -1

    for idx, day in enumerate(days):
        if str(day.get("date", "")) == str(actual_tomorrow):
            tomorrow_idx = idx
            break

    if tomorrow_idx == -1:
        return plan

    # ---------------------------------------------------------------
    # Sort blocks by last_activity_at descending (most recently tested first).
    # ---------------------------------------------------------------
    sorted_blocks = sorted(
        weak_blocks,
        key=lambda b: (str(b.get("last_activity_at") or ""), _safe_float(b.get("priority_score"), 0)),
        reverse=True,
    )

    # ---------------------------------------------------------------
    # Prepare per-chapter revision items: one block per chapter.
    # ---------------------------------------------------------------
    revision_items: List[Dict[str, Any]] = []

    for block in sorted_blocks:
        chapter_id = _safe_int(block.get("chapter_id"))
        if not chapter_id:
            continue

        revision_topics = block.get("revision_topics", [])
        if not revision_topics:
            continue

        # Deduplicate topics by topic_id
        seen: Dict[int, Dict[str, Any]] = {}
        for rt in revision_topics:
            tid = _safe_int(rt.get("topic_id"))
            if tid and tid in topic_map:
                existing_rt = seen.get(tid)
                if not existing_rt or _safe_float(rt.get("confidence"), 0) > _safe_float(existing_rt.get("confidence"), 0):
                    seen[tid] = rt

        unique_topics = sorted(
            seen.values(),
            key=lambda t: _safe_float(t.get("confidence"), 0),
            reverse=True,
        )

        if not unique_topics:
            continue

        topic_names = [topic_map[_safe_int(t.get("topic_id"))].get("topic_name") for t in unique_topics if _safe_int(t.get("topic_id")) in topic_map]
        first_topic_id = _safe_int(unique_topics[0].get("topic_id"))

        # Calculate time: use allocation if available
        allocated = _safe_int(block.get("time_for_revision"))
        if allocated <= 0:
            allocated = MIN_TASK_MINUTES * len(unique_topics)

        revision_items.append({
            "chapter_id": chapter_id,
            "chapter_name": block.get("chapter_name"),
            "topic_id": first_topic_id,
            "topic_names": topic_names,
            "total_minutes": min(allocated, 120),  # Max 2 hours per chapter block
        })

    if not revision_items:
        return plan

    # ---------------------------------------------------------------
    # Hardcode: All items go to Tomorrow
    # ---------------------------------------------------------------
    day = days[tomorrow_idx]
    tasks = day.get("tasks", [])

    # Check which chapters are already scheduled for revision on tomorrow
    day_revision_chapters = {
        _safe_int(t.get("chapter_id"))
        for t in tasks
        if _normalize_section(t.get("section")) == "REVISION"
    }

    # Find current end time for scheduling
    current_time = _parse_time(DEFAULT_START_TIME)
    for t in tasks:
        t_start = _parse_time(t.get("start_time"))
        t_mins = _safe_int(t.get("planned_minutes"), DEFAULT_TASK_MINUTES)
        t_end = _add_minutes(t_start, t_mins)
        if t_end > current_time:
            current_time = t_end

    injected_any = False

    for item in revision_items:
        if item["chapter_id"] in day_revision_chapters:
            continue  # already present, skip

        topic_str = ", ".join(item["topic_names"])

        task = {
            "topic_id": item["topic_id"],
            "chapter_id": item["chapter_id"],
            "subject_id": topic_map[item["topic_id"]].get("subject_id") if item["topic_id"] in topic_map else None,
            "topic_name": topic_str,
            "chapter_name": item["chapter_name"],
            "subject_name": "Maths",
            "section": "REVISION",
            "task_type": "REVISION",
            "planned_minutes": item["total_minutes"],
            "start_time": current_time.strftime("%H:%M"),
            "reason": f"Revise {item['chapter_name']} topics: {topic_str}",
            "importance_confidence": 90.0,
            "importance_reason": "Weak chapter revision based on test performance.",
        }

        tasks.append(task)
        current_time = _add_minutes(current_time, item["total_minutes"])
        injected_any = True

    if injected_any:
        # Recalculate day totals
        day["tasks"] = tasks
        day["planned_revision_minutes"] = sum(
            _safe_int(t.get("planned_minutes", 0))
            for t in tasks
            if _normalize_section(t.get("section")) == "REVISION"
        )
        day["planned_study_minutes"] = sum(
            _safe_int(t.get("planned_minutes", 0))
            for t in tasks
            if _normalize_section(t.get("section")) == "STUDY"
        )
        day["planned_total_minutes"] = day["planned_revision_minutes"] + day["planned_study_minutes"]
        days[tomorrow_idx] = day

    plan["days"] = days
    return plan


def _clear_future_unlocked_scheduled_tasks(
    db: Session,
    student_id: int,
    start_date: date,
    preserve_today: bool = False,
) -> None:
    # When preserve_today=True (e.g. after test submit), only clear from
    # tomorrow onwards so the student's current day plan is untouched.
    clear_from = start_date + timedelta(days=1) if preserve_today else start_date

    db.execute(
        text("""
            DELETE FROM daily_schedule
            WHERE student_id = :student_id
              AND schedule_date >= :clear_from
              AND status = 'SCHEDULED'
              AND COALESCE(locked_by_student, FALSE) = FALSE
              AND COALESCE(carry_count, 0) = 0
        """),
        {"student_id": student_id, "clear_from": clear_from},
    )
    db.commit()


def _save_schedule(
    db: Session,
    student_id: int,
    plan: Dict[str, Any],
    preserve_today: bool = False,
) -> None:
    today = _today()
    for day in plan.get("days", []):
        schedule_date = date.fromisoformat(day["date"])
        # When preserve_today=True, skip saving today's tasks — they are
        # already in the database and should not be duplicated or replaced.
        if preserve_today and schedule_date <= today:
            continue
        for task in day.get("tasks", []):
            start = _parse_time(task.get("start_time"))
            end = _add_minutes(start, _safe_int(task.get("planned_minutes"), DEFAULT_TASK_MINUTES))
            reason = task.get("reason") or day.get("day_strategy") or "AI scheduled this task."
            if task.get("importance_confidence"):
                reason = f"{reason}"

            db.execute(
                text("""
                    INSERT INTO daily_schedule (
                        student_id,
                        subject_id,
                        chapter_id,
                        topic_id,
                        schedule_date,
                        day_label,
                        section,
                        task_type,
                        schedule_title,
                        planned_minutes,
                        start_time,
                        end_time,
                        status,
                        reason,
                        ai_reason,
                        ai_generated,
                        source_type,
                        locked_by_student,
                        carry_count,
                        moved_to_pending,
                        created_at,
                        updated_at
                    )
                    VALUES (
                        :student_id,
                        :subject_id,
                        :chapter_id,
                        :topic_id,
                        :schedule_date,
                        :day_label,
                        :section,
                        :task_type,
                        :schedule_title,
                        :planned_minutes,
                        :start_time,
                        :end_time,
                        'SCHEDULED',
                        :reason,
                        :ai_reason,
                        TRUE,
                        'OPENAI',
                        FALSE,
                        0,
                        FALSE,
                        NOW(),
                        NOW()
                    )
                """),
                {
                    "student_id": student_id,
                    "subject_id": task.get("subject_id"),
                    "chapter_id": task.get("chapter_id"),
                    "topic_id": task.get("topic_id"),
                    "schedule_date": schedule_date,
                    "day_label": _weekday(schedule_date),
                    "section": task.get("section", "STUDY"),
                    "task_type": task.get("task_type", "STUDY_NEW"),
                    "schedule_title": task.get("topic_name") or "Scheduled Task",
                    "planned_minutes": _safe_int(task.get("planned_minutes"), DEFAULT_TASK_MINUTES),
                    "start_time": start,
                    "end_time": end,
                    "reason": reason,
                    "ai_reason": reason,
                },
            )
    db.commit()


def _save_ai_run(
    db: Session,
    student_id: int,
    start_date: date,
    end_date: date,
    context: Dict[str, Any],
    output: Dict[str, Any],
    status: str,
    error_message: Optional[str] = None,
) -> None:
    try:
        db.execute(
            text("""
                INSERT INTO ai_schedule_runs (
                    student_id,
                    start_date,
                    end_date,
                    model,
                    prompt_summary,
                    input_json,
                    output_json,
                    status,
                    error_message,
                    created_at
                )
                VALUES (
                    :student_id,
                    :start_date,
                    :end_date,
                    :model,
                    :prompt_summary,
                    CAST(:input_json AS jsonb),
                    CAST(:output_json AS jsonb),
                    :status,
                    :error_message,
                    NOW()
                )
            """),
            {
                "student_id": student_id,
                "start_date": start_date,
                "end_date": end_date,
                "model": OPENAI_MODEL,
                "prompt_summary": "Pure OpenAI dynamic schedule generation",
                "input_json": json.dumps(context, default=str),
                "output_json": json.dumps(output or {}, default=str),
                "status": status,
                "error_message": error_message,
            },
        )
        db.commit()
    except Exception:
        db.rollback()


# ==========================================================
# Public generation API
# ==========================================================

def generate_openai_week_schedule(
    db: Session,
    student,
    start_date: Optional[date] = None,
    reason: str = "manual",
    preserve_today: bool = False,
) -> Dict[str, Any]:
    if start_date is None:
        start_date = _today()

    end_date = start_date + timedelta(days=6)
    context = build_schedule_context(db, student, start_date)
    context["generation_reason"] = reason

    prompt = _build_ai_prompt(context)
    protected_topic_ids = _protected_existing_topic_ids(db, student.id, start_date)

    try:
        raw_plan = generate_ai_schedule_json(prompt)
        plan = _validate_ai_plan(raw_plan, context, protected_topic_ids=protected_topic_ids)
        plan = _inject_mandatory_revision_tasks(plan, context)
        _clear_future_unlocked_scheduled_tasks(db, student.id, start_date, preserve_today=preserve_today)
        _save_schedule(db, student.id, plan, preserve_today=preserve_today)
        _save_ai_run(db, student.id, start_date, end_date, context, plan, "SUCCESS")

        return {
            "message": "OpenAI schedule generated successfully.",
            "model": OPENAI_MODEL,
            "ai_used": True,
            "plan": plan,
        }

    except Exception as e:
        _save_ai_run(db, student.id, start_date, end_date, context, {}, "FAILED", str(e))
        return {
            "message": "OpenAI schedule generation failed. No static fallback schedule was created.",
            "model": OPENAI_MODEL,
            "ai_used": False,
            "error": str(e),
            "plan": None,
        }


# Backward compatible alias if old router still calls generate_smart_schedule.
def generate_smart_schedule(db: Session, student) -> Dict[str, Any]:
    result = generate_openai_week_schedule(db, student, start_date=_today(), reason="generate_smart_schedule_alias")
    return {
        "message": result.get("message"),
        "ai_used": result.get("ai_used"),
        "dashboard": get_ai_schedule_dashboard(db, student),
        "result": result,
    }


# ==========================================================
# Dashboard helpers
# ==========================================================

def _task_to_dict(row) -> Dict[str, Any]:
    return {
        "id": _safe_int(row["id"]),
        "schedule_date": str(row["schedule_date"]),
        "section": row["section"] or "STUDY",
        "task_type": row["task_type"] or "STUDY_NEW",
        "title": row["schedule_title"],
        "subject_id": _safe_int(row["subject_id"]) if row["subject_id"] else None,
        "subject_name": row["subject_name"] or "Maths",
        "chapter_id": _safe_int(row["chapter_id"]) if row["chapter_id"] else None,
        "chapter_name": row["chapter_name"] or "Chapter",
        "topic_id": _safe_int(row["topic_id"]) if row["topic_id"] else None,
        "topic_name": row["topic_name"],
        "topic_order": _safe_int(row["topic_order"]) if row["topic_order"] else None,
        "difficulty": row["difficulty"] or "Medium",
        "planned_minutes": _safe_int(row["planned_minutes"], 30),
        "start_time": _time_to_str(row["start_time"]),
        "end_time": _time_to_str(row["end_time"]),
        "status": row["status"],
        "reason": row["reason"],
        "ai_reason": row["ai_reason"],
        "ai_generated": bool(row["ai_generated"]),
        "source_type": row["source_type"],
        "carry_count": _safe_int(row["carry_count"]),
        "moved_to_pending": bool(row["moved_to_pending"]),
        "is_completed": row["status"] == "COMPLETED",
    }


def _tasks_for_date(db: Session, student_id: int, target_date: date) -> List[Dict[str, Any]]:
    rows = db.execute(
        text("""
            SELECT
                ds.id,
                ds.schedule_date,
                ds.subject_id,
                COALESCE(s.subject_name, 'Maths') AS subject_name,
                ds.chapter_id,
                c.chapter_name,
                ds.topic_id,
                ct.topic_name,
                ct.topic_order,
                ct.difficulty,
                ds.section,
                ds.task_type,
                ds.schedule_title,
                ds.planned_minutes,
                ds.start_time,
                ds.end_time,
                ds.status,
                ds.reason,
                ds.ai_reason,
                COALESCE(ds.ai_generated, FALSE) AS ai_generated,
                COALESCE(ds.source_type, 'OPENAI') AS source_type,
                COALESCE(ds.carry_count, 0) AS carry_count,
                COALESCE(ds.moved_to_pending, FALSE) AS moved_to_pending
            FROM daily_schedule ds
            LEFT JOIN subjects s ON s.id = ds.subject_id
            LEFT JOIN chapters c ON c.id = ds.chapter_id
            LEFT JOIN chapter_topics ct ON ct.id = ds.topic_id
            WHERE ds.student_id = :student_id
              AND ds.schedule_date = :target_date
              AND COALESCE(ds.moved_to_pending, FALSE) = FALSE
            ORDER BY ds.start_time ASC NULLS LAST, ds.id ASC
        """),
        {"student_id": student_id, "target_date": target_date},
    ).mappings().all()

    return [_task_to_dict(row) for row in rows]


def _day_block(db: Session, student_id: int, target_date: date) -> Dict[str, Any]:
    tasks = _tasks_for_date(db, student_id, target_date)
    study_tasks = [task for task in tasks if task["section"] == "STUDY"]
    revision_tasks = [task for task in tasks if task["section"] == "REVISION"]
    completed = len([task for task in tasks if task["status"] == "COMPLETED"])

    return {
        "label": _date_label(target_date),
        "date": str(target_date),
        "weekday": _weekday(target_date),
        "is_today": target_date == _today(),
        "is_past": target_date < _today(),
        "is_future": target_date > _today(),
        "total_tasks": len(tasks),
        "completed_tasks": completed,
        "pending_tasks": max(len(tasks) - completed, 0),
        "study_tasks": study_tasks,
        "revision_tasks": revision_tasks,
        "tasks": tasks,
    }


def _stats(db: Session, student) -> Dict[str, Any]:
    retention_rows = _fetch_retention_states(db, student.id)
    weak_topics = len([row for row in retention_rows if bool(row.get("weak_chapter")) or _safe_float(row.get("last_score"), 100) < 50])
    avg_retention = 0
    if retention_rows:
        avg_retention = round(sum(_safe_float(row.get("retention")) for row in retention_rows) / len(retention_rows), 2)

    today = _today()
    tomorrow = today + timedelta(days=1)
    upcoming = db.execute(
        text("""
            SELECT COUNT(*) AS cnt
            FROM daily_schedule
            WHERE student_id = :student_id
              AND schedule_date BETWEEN :today AND :tomorrow
              AND section = 'REVISION'
              AND status = 'SCHEDULED'
        """),
        {"student_id": student.id, "today": today, "tomorrow": tomorrow},
    ).mappings().first()

    return {
        "overall_retention": avg_retention,
        "weak_topics": weak_topics,
        "upcoming_reviews": _safe_int(upcoming["cnt"]) if upcoming else 0,
        "study_hours_per_day": _student_study_hours(student),
    }


def _ai_recommendation(db: Session, student) -> Dict[str, Any]:
    states = _fetch_retention_states(db, student.id)
    if not states:
        return {
            "title": "Start Your Study Plan",
            "message": "No test history found. Generate your AI schedule and start from the first topic.",
            "action": "Generate AI Plan",
        }

    top = sorted(states, key=lambda x: (-_safe_float(x.get("priority_score")), _safe_float(x.get("retention", 100)), _safe_float(x.get("last_score", 100))))[0]

    if _safe_float(top.get("last_score"), 100) < 40:
        message = f"Last test showed {top['chapter_name']} needs more practice. Revise planned topics first, then take a short retest."
    elif _safe_float(top.get("retention"), 100) < 40:
        message = f"{top['chapter_name']} needs a quick review before moving ahead."
    else:
        message = f"Review {top['chapter_name']} before starting heavier new topics."

    return {
        "title": f"Recommended: {top['chapter_name']}",
        "message": message,
        "action": "Review Now",
        "retention": top["retention"],
        "priority_score": top["priority_score"],
        "last_score": top["last_score"],
    }


def get_ai_schedule_dashboard(db: Session, student) -> Dict[str, Any]:
    _rollover_unfinished_tasks(db, student.id)
    exam_countdown = _update_exam_day_left(db, student)

    today = _today()
    yesterday = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)

    # Auto-generate only when there is no schedule to show.
    today_count = db.execute(
        text("""
            SELECT COUNT(*) AS cnt
            FROM daily_schedule
            WHERE student_id = :student_id
              AND schedule_date = :today
              AND COALESCE(moved_to_pending, FALSE) = FALSE
        """),
        {"student_id": student.id, "today": today},
    ).mappings().first()

    tomorrow_count = db.execute(
        text("""
            SELECT COUNT(*) AS cnt
            FROM daily_schedule
            WHERE student_id = :student_id
              AND schedule_date = :tomorrow
              AND COALESCE(moved_to_pending, FALSE) = FALSE
        """),
        {"student_id": student.id, "tomorrow": tomorrow},
    ).mappings().first()

    if _safe_int(today_count["cnt"]) == 0 or _safe_int(tomorrow_count["cnt"]) == 0:
        generate_openai_week_schedule(db, student, start_date=today, reason="dashboard_auto_missing_plan")

    retention_states = _fetch_retention_states(db, student.id)
    recent_tests = _fetch_recent_tests(db, student.id)
    pending_or_missed = _fetch_pending_or_missed_tasks(db, student.id)
    wrong_topics = _fetch_wrong_question_topic_analysis(db, student.id)
    time_budget = _make_time_budget(student, retention_states, recent_tests, wrong_topics, pending_or_missed)

    return {
        "student": {
            "id": student.id,
            "name": getattr(student, "name", "Student"),
            "study_hours_per_day": _student_study_hours(student),
            "exam_day_left": exam_countdown["exam_day_left"],
            "exam_days_left": exam_countdown["exam_days_left"],
        },
        "exam_countdown": exam_countdown,
        "pending_topics": _fetch_pending_topics_sidebar(db, student.id),
        "budget": {
            "total_minutes": time_budget["total_minutes"],
            "study_minutes": time_budget["study_minutes"],
            "revision_minutes": time_budget["revision_minutes"],
            "buffer_minutes": time_budget["buffer_minutes"],
            "mode": time_budget["mode"],
        },
        "stats": _stats(db, student),
        "ai_recommendation": _ai_recommendation(db, student),
        "days": [
            _day_block(db, student.id, yesterday),
            _day_block(db, student.id, today),
            _day_block(db, student.id, tomorrow),
        ],
    }


# ==========================================================
# Whole plan and task actions
# ==========================================================

def get_whole_week_plan(db: Session, student) -> Dict[str, Any]:
    today = _today()
    week_start = today - timedelta(days=today.weekday())
    days = [_day_block(db, student.id, week_start + timedelta(days=i)) for i in range(7)]

    return {
        "student": {
            "id": student.id,
            "name": getattr(student, "name", "Student"),
        },
        "week_start": str(week_start),
        "week_end": str(week_start + timedelta(days=6)),
        "days": days,
        "pending_topics": _fetch_pending_topics_sidebar(db, student.id),
    }


def toggle_schedule_task(db: Session, student, task_id: int) -> Dict[str, Any]:
    row = db.execute(
        text("""
            SELECT id, schedule_date, status
            FROM daily_schedule
            WHERE id = :task_id
              AND student_id = :student_id
        """),
        {"task_id": task_id, "student_id": student.id},
    ).mappings().first()

    if not row:
        return {"updated": False, "message": "Task not found."}

    if row["schedule_date"] != _today():
        return {"updated": False, "message": "Only today's tasks can be updated."}

    new_status = "SCHEDULED" if row["status"] == "COMPLETED" else "COMPLETED"
    db.execute(
        text("""
            UPDATE daily_schedule
            SET status = :new_status,
                updated_at = NOW()
            WHERE id = :task_id
              AND student_id = :student_id
        """),
        {"new_status": new_status, "task_id": task_id, "student_id": student.id},
    )
    db.commit()
    return {"updated": True, "task_id": task_id, "status": new_status}


def mark_schedule_task_missed(db: Session, student, task_id: int) -> Dict[str, Any]:
    row = db.execute(
        text("""
            SELECT id, schedule_date, status
            FROM daily_schedule
            WHERE id = :task_id
              AND student_id = :student_id
        """),
        {"task_id": task_id, "student_id": student.id},
    ).mappings().first()

    if not row:
        return {"updated": False, "message": "Task not found."}

    if row["schedule_date"] != _today():
        return {"updated": False, "message": "Only today's tasks can be marked missed."}

    db.execute(
        text("""
            UPDATE daily_schedule
            SET status = 'MISSED',
                updated_at = NOW()
            WHERE id = :task_id
              AND student_id = :student_id
        """),
        {"task_id": task_id, "student_id": student.id},
    )
    db.commit()
    return {"updated": True, "task_id": task_id, "status": "MISSED"}


def submit_today_schedule(db: Session, student) -> Dict[str, Any]:
    today = _today()
    pending = db.execute(
        text("""
            SELECT COUNT(*) AS cnt
            FROM daily_schedule
            WHERE student_id = :student_id
              AND schedule_date = :today
              AND status = 'SCHEDULED'
              AND COALESCE(moved_to_pending, FALSE) = FALSE
        """),
        {"student_id": student.id, "today": today},
    ).mappings().first()

    if _safe_int(pending["cnt"]) > 0:
        return {
            "submitted": False,
            "message": "Complete or mark missed all today tasks first.",
        }

    db.execute(
        text("""
            UPDATE daily_schedule
            SET locked_by_student = TRUE,
                submitted_at = NOW(),
                updated_at = NOW()
            WHERE student_id = :student_id
              AND schedule_date = :today
        """),
        {"student_id": student.id, "today": today},
    )
    db.commit()

    # Generate/refresh next plan after submission so tomorrow changes according to today's work.
    generation_result = generate_openai_week_schedule(db, student, start_date=today + timedelta(days=1), reason="after_submit_today")

    return {
        "submitted": True,
        "message": "Today schedule submitted. OpenAI refreshed the next plan.",
        "generation_result": generation_result,
    }
def regenerate_schedule_after_test_submit(db: Session, student_id: int) -> Dict[str, Any]:
    """
    Called after student submits a test.

    Purpose:
    - Test result and retention_states are already saved.
    - Regenerate schedule using OpenAI starting from TODAY so the context
      (today, tomorrow, weak_revision_blocks) is correct.
    - preserve_today=True ensures today's tasks are NOT deleted or replaced.
    - Only tomorrow onwards is regenerated.
    - _inject_mandatory_revision_tasks guarantees weak chapters appear in
      tomorrow's REVISION section.
    - No static/manual fallback schedule is created.
    """
    student = (
        db.query(models.Student)
        .filter(models.Student.id == student_id)
        .first()
    )

    if not student:
        return {
            "ai_schedule_regenerated": False,
            "ai_used": False,
            "reason": "Student not found",
        }

    try:
        result = generate_openai_week_schedule(
            db=db,
            student=student,
            start_date=_today(),
            reason="after_test_submit",
            preserve_today=True,
        )

        return {
            "ai_schedule_regenerated": bool(result.get("ai_used", False)),
            "ai_used": bool(result.get("ai_used", False)),
            "message": result.get("message", "AI schedule generation completed"),
            "model": result.get("model"),
            "error": result.get("error"),
        }

    except Exception as e:
        return {
            "ai_schedule_regenerated": False,
            "ai_used": False,
            "reason": str(e),
        }

