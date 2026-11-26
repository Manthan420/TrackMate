import threading
import logging
from datetime import datetime, timezone
from typing import Dict, List

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import Question, StudentChapterProgress, Test, TestAnswer, TestQuestion
from app.services.retention_service import (
    get_level,
    reminder_needed,
    update_retention_after_chapter_test,
)
from app.services.notification_service import create_or_update_weak_chapter_notification

logger = logging.getLogger(__name__)

DIFFICULTY_WEIGHT = {
    "Easy": 1,
    "Medium": 2,
    "Hard": 3,
}


def normalize_answer(answer: str) -> str:
    return str(answer or "").upper().strip()


def normalize_difficulty(difficulty: str) -> str:
    value = str(difficulty or "Medium").strip().capitalize()

    if value not in ["Easy", "Medium", "Hard"]:
        return "Medium"

    return value


def choose_chapter_difficulty(difficulty_counts: dict) -> str:
    """
    Calculates chapter difficulty from questions used in that chapter.

    Example:
    3 Easy + 2 Hard = Medium/Hard based on average.
    """

    if not difficulty_counts:
        return "Medium"

    total_count = sum(difficulty_counts.values())

    if total_count <= 0:
        return "Medium"

    weighted_sum = 0

    for difficulty, count in difficulty_counts.items():
        normalized = normalize_difficulty(difficulty)
        weighted_sum += DIFFICULTY_WEIGHT.get(normalized, 2) * count

    avg = weighted_sum / total_count

    if avg >= 2.5:
        return "Hard"

    if avg >= 1.5:
        return "Medium"

    return "Easy"


def analyze_wrong_topics_safely(db: Session, student_id: int, test_id: int):
    """
    OpenAI Wrong Answer Topic Detector.

    After test answers are saved, this function sends wrong questions
    to AI topic service. The service detects exact weak topic and saves it
    in question_topic_analysis if confidence is 75% or more.

    Important:
    This function never crashes test submission.
    If OpenAI fails, normal test result still works.
    """

    try:
        from app.services.ai_topic_service import analyze_wrong_questions_for_test

        result = analyze_wrong_questions_for_test(
            db=db,
            student_id=student_id,
            test_id=test_id,
        )

        return {
            "analyzed": bool(result.get("analyzed", False)),
            "wrong_question_count": result.get("wrong_question_count", 0),
            "saved_topic_count": result.get("saved_topic_count", 0),
            "topics": result.get("topics", []),
            "message": result.get("message", "Wrong answers analyzed by OpenAI."),
        }

    except Exception as e:
        return {
            "analyzed": False,
            "wrong_question_count": 0,
            "saved_topic_count": 0,
            "topics": [],
            "message": "Test submitted, but OpenAI topic analysis failed.",
            "reason": str(e),
        }


def _regenerate_schedule_background(student_id: int):
    """
    Runs in a background thread so test submission returns instantly.
    Creates its own DB session since the original session belongs to the
    request thread and will be closed by then.
    """
    try:
        from app.database import SessionLocal
        from app.services.ai_schedule_service import regenerate_schedule_after_test_submit

        db = SessionLocal()
        try:
            result = regenerate_schedule_after_test_submit(
                db=db,
                student_id=student_id,
            )
            logger.info(
                "Background schedule regeneration for student %s: %s",
                student_id, result.get("message", "done"),
            )
        finally:
            db.close()

    except Exception as e:
        logger.error(
            "Background schedule regeneration failed for student %s: %s",
            student_id, e,
        )


def regenerate_ai_schedule_safely(db: Session, student_id: int):
    """
    After test submit:
    1. Retention is already updated.
    2. Priority score is already updated.
    3. Wrong question topics are already analyzed.
    4. Now fires OpenAI schedule regeneration in a BACKGROUND THREAD
       so test submit returns instantly.

    Important:
    This function never crashes test submission.
    """
    try:
        t = threading.Thread(
            target=_regenerate_schedule_background,
            args=(student_id,),
            daemon=True,
        )
        t.start()

        return {
            "ai_schedule_regenerated": True,
            "ai_used": True,
            "message": "Schedule regeneration started in background.",
        }

    except Exception as e:
        return {
            "ai_schedule_regenerated": False,
            "ai_used": False,
            "message": "Test submitted, but AI schedule regeneration failed to start.",
            "reason": str(e),
        }


def submit_test_service(db: Session, test_id: int, answers: list):
    test = db.query(Test).filter(Test.id == test_id).first()

    if not test:
        raise HTTPException(status_code=404, detail="Test not found")

    if test.status == "SUBMITTED":
        raise HTTPException(status_code=400, detail="This test is already submitted")

    test_questions = (
        db.query(TestQuestion)
        .filter(TestQuestion.test_id == test_id)
        .all()
    )

    if not test_questions:
        raise HTTPException(status_code=400, detail="No questions found for this test")

    required_question_ids = {item.question_id for item in test_questions}

    submitted_question_ids = [item.question_id for item in answers]
    submitted_question_id_set = set(submitted_question_ids)

    if len(submitted_question_ids) != len(submitted_question_id_set):
        raise HTTPException(status_code=400, detail="Duplicate question answers found")

    missing_questions = required_question_ids - submitted_question_id_set
    extra_questions = submitted_question_id_set - required_question_ids

    if missing_questions:
        raise HTTPException(
            status_code=400,
            detail=f"Please answer all questions. Missing question IDs: {list(missing_questions)}",
        )

    if extra_questions:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid questions submitted: {list(extra_questions)}",
        )

    answer_map = {
        item.question_id: normalize_answer(item.selected_answer)
        for item in answers
    }

    obtained_marks = 0
    chapter_score_map = {}
    wrong_questions = []

    for test_question in test_questions:
        question = (
            db.query(Question)
            .filter(Question.id == test_question.question_id)
            .first()
        )

        if not question:
            raise HTTPException(
                status_code=404,
                detail=f"Question ID {test_question.question_id} not found",
            )

        selected = answer_map.get(question.id)
        correct = normalize_answer(question.correct_answer)

        if selected not in ["A", "B", "C", "D"]:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid selected answer for question {question.id}. Use A/B/C/D only.",
            )

        is_correct = selected == correct

        if is_correct:
            obtained_marks += 1
        else:
            wrong_questions.append(
                {
                    "question_id": question.id,
                    "chapter_id": question.chapter_id,
                    "topic_id": getattr(question, "topic_id", None),
                    "difficulty": normalize_difficulty(question.difficulty),
                    "selected_answer": selected,
                    "correct_answer": correct,
                    "question_text": getattr(question, "question_text", ""),
                }
            )

        test_answer = TestAnswer(
            test_id=test_id,
            question_id=question.id,
            selected_answer=selected,
            correct_answer=correct,
            is_correct=is_correct,
        )

        db.add(test_answer)

        if question.chapter_id not in chapter_score_map:
            chapter_score_map[question.chapter_id] = {
                "correct": 0,
                "total": 0,
                "difficulty_counts": {},
                "wrong_questions": [],
            }

        chapter_score_map[question.chapter_id]["total"] += 1

        if is_correct:
            chapter_score_map[question.chapter_id]["correct"] += 1
        else:
            chapter_score_map[question.chapter_id]["wrong_questions"].append(question.id)

        difficulty = normalize_difficulty(question.difficulty)

        chapter_score_map[question.chapter_id]["difficulty_counts"][difficulty] = (
            chapter_score_map[question.chapter_id]["difficulty_counts"].get(difficulty, 0) + 1
        )

    total_marks = len(test_questions)

    percentage = (
        round((obtained_marks / total_marks) * 100, 2)
        if total_marks > 0
        else 0.0
    )

    test.obtained_marks = obtained_marks
    test.total_marks = total_marks
    test.percentage = percentage
    test.status = "SUBMITTED"
    test.submitted_at = datetime.now(timezone.utc)

    chapter_results = []
    retention_results = []
    notification_results = []

    for chapter_id, score_data in chapter_score_map.items():
        chapter_obtained = score_data["correct"]
        chapter_total = score_data["total"]

        chapter_percentage = (
            round((chapter_obtained / chapter_total) * 100, 2)
            if chapter_total > 0
            else 0.0
        )

        chapter_difficulty = choose_chapter_difficulty(score_data["difficulty_counts"])

        retention_result = update_retention_after_chapter_test(
            db=db,
            student_id=test.student_id,
            subject_id=test.subject_id,
            chapter_id=chapter_id,
            difficulty=chapter_difficulty,
            obtained_marks=chapter_obtained,
            total_marks=chapter_total,
        )

        progress = (
            db.query(StudentChapterProgress)
            .filter(
                StudentChapterProgress.student_id == test.student_id,
                StudentChapterProgress.subject_id == test.subject_id,
                StudentChapterProgress.chapter_id == chapter_id,
            )
            .first()
        )

        if not progress:
            progress = StudentChapterProgress(
                student_id=test.student_id,
                subject_id=test.subject_id,
                chapter_id=chapter_id,
                last_score=0,
                retention=0,
                memory_loss=100,
                test_count=0,
                status="NOT_STARTED",
            )
            db.add(progress)

        progress.last_score = retention_result["last_score"]
        progress.retention = retention_result["retention"]
        progress.memory_loss = round(100 - retention_result["retention"], 2)
        progress.test_count = (progress.test_count or 0) + 1
        progress.status = get_level(chapter_percentage)

        chapter_results.append(
            {
                "chapter_id": chapter_id,
                "score": chapter_percentage,
                "obtained_marks": chapter_obtained,
                "total_marks": chapter_total,
                "difficulty": chapter_difficulty,
                "status": progress.status,
                "retention": retention_result["retention"],
                "weak_chapter": retention_result["weak_chapter"],
                "priority_score": retention_result["priority_score"],
                "reminder_needed": reminder_needed(retention_result["retention"]),
                "recommended_action": retention_result["recommended_action"],
                "wrong_question_ids": score_data["wrong_questions"],
            }
        )

        retention_results.append(retention_result)

        if (
            retention_result.get("weak_chapter")
            or retention_result.get("last_score", 100) < 50
            or retention_result.get("retention", 100) < 45
        ):
            notification_result = create_or_update_weak_chapter_notification(
                db=db,
                student_id=test.student_id,
                chapter_id=chapter_id,
                test_id=test.id,
                retention=retention_result.get("retention"),
                priority_score=retention_result.get("priority_score"),
            )

            notification_results.append(notification_result)

    # Flush first so TestAnswer rows are available for AI topic analysis query.
    db.flush()

    topic_analysis_result = analyze_wrong_topics_safely(
        db=db,
        student_id=test.student_id,
        test_id=test.id,
    )

    # Commit score, answers, retention, progress and topic analysis.
    db.commit()

    # Regenerate OpenAI schedule after latest topic analysis and priority score are saved.
    ai_schedule_result = regenerate_ai_schedule_safely(
        db=db,
        student_id=test.student_id,
    )

    return {
        "test_id": test.id,
        "student_id": test.student_id,
        "subject_id": test.subject_id,
        "obtained_marks": obtained_marks,
        "total_marks": total_marks,
        "percentage": percentage,
        "result_level": get_level(percentage),
        "chapter_results": chapter_results,
        "retention_results": retention_results,
        "wrong_questions": wrong_questions,
        "topic_analysis_result": topic_analysis_result,
        "ai_schedule_result": ai_schedule_result,
        "next_step": (
            "OpenAI analyzed wrong answers, saved weak topics, "
            "updated retention and regenerated the smart schedule."
        ),
        "notification_results": notification_results,
    }