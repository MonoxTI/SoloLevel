from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.models import Business, BusinessTask, User

router = APIRouter(prefix="/businesses", tags=["businesses"])

SAST = timezone(timedelta(hours=2))  # South Africa has no daylight saving


def current_month() -> str:
    return datetime.now(SAST).strftime("%Y-%m")


class BusinessIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    details: str = Field(default="", max_length=2000)
    monthly_amount: float = Field(ge=0, lt=1_000_000_000, allow_inf_nan=False)
    employee: str = Field(default="", max_length=120)
    tasks: list[str] = Field(default_factory=list, max_length=50)


class TaskDone(BaseModel):
    done: bool


def serialize(b: Business) -> dict:
    month = current_month()
    return {
        "id": b.id,
        "name": b.name,
        "details": b.details,
        "monthly_amount": float(b.monthly_amount),
        "employee": b.employee,
        "tasks": [
            {"id": t.id, "title": t.title, "done": t.done_month == month}
            for t in b.tasks
        ],
    }


def apply(business: Business, body: BusinessIn) -> None:
    business.name = body.name
    business.details = body.details
    business.monthly_amount = body.monthly_amount
    business.employee = body.employee

    # Reuse existing tasks by title so editing a business keeps this month's ticks
    existing: dict[str, list[BusinessTask]] = {}
    for task in business.tasks:
        existing.setdefault(task.title, []).append(task)

    tasks = []
    for title in (t.strip() for t in body.tasks):
        if not title:
            continue
        matches = existing.get(title)
        task = matches.pop(0) if matches else BusinessTask(title=title)
        task.position = len(tasks)
        tasks.append(task)
    business.tasks = tasks


async def get_owned(business_id: str, user_id: str, db: AsyncSession) -> Business:
    result = await db.execute(
        select(Business).where(Business.id == business_id, Business.user_id == user_id)
    )
    business = result.scalar_one_or_none()
    if not business:
        raise HTTPException(status_code=404, detail="Business not found")
    return business


@router.get("/")
async def list_businesses(user_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Business).where(Business.user_id == user_id).order_by(Business.created_at)
    )
    return [serialize(b) for b in result.scalars().all()]


@router.post("/", status_code=201)
async def create_business(user_id: str, body: BusinessIn, db: AsyncSession = Depends(get_db)):
    if not await db.get(User, user_id):
        raise HTTPException(status_code=404, detail="User not found")
    business = Business(user_id=user_id, tasks=[])
    apply(business, body)
    db.add(business)
    await db.commit()
    return serialize(business)


@router.put("/{business_id}")
async def update_business(business_id: str, user_id: str, body: BusinessIn, db: AsyncSession = Depends(get_db)):
    business = await get_owned(business_id, user_id, db)
    apply(business, body)
    await db.commit()
    return serialize(business)


@router.patch("/{business_id}/tasks/{task_id}")
async def set_task_done(
    business_id: str, task_id: str, user_id: str, body: TaskDone, db: AsyncSession = Depends(get_db)
):
    business = await get_owned(business_id, user_id, db)
    task = next((t for t in business.tasks if t.id == task_id), None)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    task.done_month = current_month() if body.done else None
    await db.commit()
    return serialize(business)


@router.delete("/{business_id}", status_code=204)
async def delete_business(business_id: str, user_id: str, db: AsyncSession = Depends(get_db)):
    await db.delete(await get_owned(business_id, user_id, db))
    await db.commit()