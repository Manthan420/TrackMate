from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_student
from app.models import Student
from app.services.ai_schedule_service import (
    generate_openai_week_schedule,
    get_ai_schedule_dashboard,
    get_whole_week_plan,
    mark_schedule_task_missed,
    submit_today_schedule,
    toggle_schedule_task,
)

router = APIRouter(prefix="/schedule", tags=["AI Schedule"])


@router.get("/dashboard")
def schedule_dashboard(
    db: Session = Depends(get_db),
    current_student: Student = Depends(get_current_student),
):
    return get_ai_schedule_dashboard(db=db, student=current_student)


@router.post("/generate-ai-week")
def generate_ai_week_plan(
    start_date: Optional[date] = Query(default=None),
    db: Session = Depends(get_db),
    current_student: Student = Depends(get_current_student),
):
    return generate_openai_week_schedule(
        db=db,
        student=current_student,
        start_date=start_date,
        reason="manual_generate_ai_week",
    )


# Backward-compatible endpoint if old frontend still calls /generate-smart.
@router.post("/generate-smart")
def generate_smart_plan(
    db: Session = Depends(get_db),
    current_student: Student = Depends(get_current_student),
):
    result = generate_openai_week_schedule(
        db=db,
        student=current_student,
        start_date=None,
        reason="generate_smart_endpoint",
    )

    return {
        "message": result.get("message"),
        "ai_used": result.get("ai_used"),
        "result": result,
        "dashboard": get_ai_schedule_dashboard(db=db, student=current_student),
    }


@router.get("/whole-plan")
def whole_week_plan(
    db: Session = Depends(get_db),
    current_student: Student = Depends(get_current_student),
):
    return get_whole_week_plan(db=db, student=current_student)


@router.patch("/task/{task_id}/toggle")
def toggle_task(
    task_id: int,
    db: Session = Depends(get_db),
    current_student: Student = Depends(get_current_student),
):
    result = toggle_schedule_task(db=db, student=current_student, task_id=task_id)

    if not result.get("updated"):
        raise HTTPException(status_code=400, detail=result.get("message", "Task update failed."))

    return result


@router.patch("/schedule/task/{task_id}/toggle")
def toggle_task_legacy_path(
    task_id: int,
    db: Session = Depends(get_db),
    current_student: Student = Depends(get_current_student),
):
    result = toggle_schedule_task(db=db, student=current_student, task_id=task_id)

    if not result.get("updated"):
        raise HTTPException(status_code=400, detail=result.get("message", "Task update failed."))

    return result


@router.patch("/task/{task_id}/missed")
def mark_task_missed(
    task_id: int,
    db: Session = Depends(get_db),
    current_student: Student = Depends(get_current_student),
):
    result = mark_schedule_task_missed(db=db, student=current_student, task_id=task_id)

    if not result.get("updated"):
        raise HTTPException(status_code=400, detail=result.get("message", "Task update failed."))

    return result


@router.patch("/schedule/task/{task_id}/missed")
def mark_task_missed_legacy_path(
    task_id: int,
    db: Session = Depends(get_db),
    current_student: Student = Depends(get_current_student),
):
    result = mark_schedule_task_missed(db=db, student=current_student, task_id=task_id)

    if not result.get("updated"):
        raise HTTPException(status_code=400, detail=result.get("message", "Task update failed."))

    return result


@router.post("/submit-today")
def submit_today(
    db: Session = Depends(get_db),
    current_student: Student = Depends(get_current_student),
):
    return submit_today_schedule(db=db, student=current_student)
