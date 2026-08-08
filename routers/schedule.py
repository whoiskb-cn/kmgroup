from __future__ import annotations

import math
import os
import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app_caches import gantt_cache, invalidate_schedule_data
from database import get_db
from models import Order, Product, ProductionLog, ScheduleAssignment

router = APIRouter(prefix="/schedule", tags=["系统排产"])

DEFAULT_WORK_HOURS = 10.0
DEFAULT_START_HOUR = 8
PLAN_QUANTITY_FACTOR = 1.1

# 工厂默认周日休息、周六上班。可通过环境变量追加停工日和调休工作日：
# SCHEDULE_HOLIDAYS=2026-10-01,2026-10-02
# SCHEDULE_WORKDAYS=2026-10-04
DEFAULT_HOLIDAYS = {
    date(2025, 1, 1),
    date(2025, 5, 1),
    date(2025, 5, 2),
    date(2025, 5, 3),
    date(2025, 10, 1),
    date(2025, 10, 2),
    date(2025, 10, 3),
    date(2026, 1, 1),
    date(2026, 5, 1),
    date(2026, 5, 2),
    date(2026, 5, 3),
    date(2026, 10, 1),
    date(2026, 10, 2),
    date(2026, 10, 3),
}


class ScheduleAssignmentPayload(BaseModel):
    drawing_no: str = Field(min_length=1, max_length=100)
    po_no: Optional[str] = Field(default=None, max_length=100)
    seq_no: Optional[str] = Field(default=None, max_length=50)
    process_name: str = Field(min_length=1, max_length=100)
    machine_name: str = Field(min_length=1, max_length=100)
    order_quantity: Optional[int] = Field(default=None, ge=0)
    assigned_quantity: int = Field(gt=0)
    process_time: Optional[float] = Field(default=None, ge=0)
    daily_output: Optional[int] = Field(default=None, gt=0)
    work_hours: float = Field(default=DEFAULT_WORK_HOURS, gt=0, le=24)
    start_date: date
    remark: Optional[str] = Field(default=None, max_length=500)


class ValidatedAssignment(BaseModel):
    drawing_no: str
    po_no: Optional[str]
    seq_no: Optional[str]
    process_name: str
    normalized_process_name: str
    machine_name: str
    order_quantity: int
    assigned_quantity: int
    process_time: Optional[float]
    daily_output: int
    work_hours: float
    start_datetime: datetime
    end_datetime: datetime
    days_needed: float
    remark: Optional[str]


def _parse_date_set(value: str | None) -> set[date]:
    result: set[date] = set()
    if not value:
        return result
    for raw in value.split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            result.add(date.fromisoformat(raw))
        except ValueError:
            continue
    return result


HOLIDAYS = DEFAULT_HOLIDAYS | _parse_date_set(os.getenv("SCHEDULE_HOLIDAYS"))
FORCED_WORKDAYS = _parse_date_set(os.getenv("SCHEDULE_WORKDAYS"))


def _clean_optional(value: object) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _key_text(value: object) -> str:
    return (_clean_optional(value) or "").casefold()


def _normalize_process_name(name: object, process_map: dict[str, str] | None = None) -> str:
    text = (_clean_optional(name) or "").replace(" ", "")
    if not text:
        return ""
    map_key = text.casefold()
    if process_map and map_key in process_map:
        return process_map[map_key]
    match = re.fullmatch(r"工序\s*0*(\d+)", text, flags=re.IGNORECASE)
    if match:
        return f"工序{int(match.group(1))}"
    return text


def _assignment_key(
    drawing_no: object,
    po_no: object,
    seq_no: object,
    process_name: object,
    machine_name: object | None = None,
) -> tuple[str, ...]:
    base = (
        _key_text(drawing_no),
        _key_text(po_no),
        _key_text(seq_no),
        _key_text(process_name),
    )
    if machine_name is None:
        return base
    return (*base, _key_text(machine_name))


def _is_working_day(value: date) -> bool:
    if value in FORCED_WORKDAYS:
        return True
    return value.weekday() != 6 and value not in HOLIDAYS


def _next_working_day(value: date, *, include_current: bool = False) -> date:
    current = value if include_current else value + timedelta(days=1)
    while not _is_working_day(current):
        current += timedelta(days=1)
    return current


def _normalize_start(value: datetime | date) -> datetime:
    day = value.date() if isinstance(value, datetime) else value
    day = _next_working_day(day, include_current=True)
    return datetime.combine(day, time(hour=DEFAULT_START_HOUR))


def _add_working_hours(start: datetime | date, hours: float, work_hours: float) -> datetime:
    current = _normalize_start(start)
    remaining = max(float(hours), 0.0)
    daily_capacity = max(float(work_hours), 0.1)
    if remaining <= 0:
        return current

    while remaining > daily_capacity + 1e-9:
        remaining -= daily_capacity
        current = datetime.combine(_next_working_day(current.date()), time(hour=DEFAULT_START_HOUR))
    return current + timedelta(hours=remaining)


def _calculate_capacity(
    assigned_quantity: int,
    daily_output: Optional[int],
    process_time: Optional[float],
    work_hours: float,
) -> tuple[int, float]:
    output = int(daily_output or 0)
    if output <= 0 and process_time and process_time > 0:
        output = max(1, int((work_hours * 60) / process_time))
    if output <= 0:
        raise HTTPException(status_code=422, detail="日产量必须大于0，或提供大于0的工序时间")
    days_needed = max(float(assigned_quantity) / output, 0.0)
    return output, days_needed


def _schedule_end(start: datetime | date, days_needed: float, work_hours: float) -> datetime:
    return _add_working_hours(start, days_needed * work_hours, work_hours)


def _product_process_map(product: Product) -> tuple[dict[str, str], dict[str, float]]:
    aliases: dict[str, str] = {}
    times: dict[str, float] = {}
    for index in range(1, 9):
        canonical = f"工序{index}"
        aliases[canonical.casefold()] = canonical
        raw_time = getattr(product, f"proc{index}_time", None)
        if raw_time is not None:
            try:
                times[canonical] = float(raw_time)
            except (TypeError, ValueError):
                pass
    return aliases, times


async def _find_product(db: AsyncSession, drawing_no: str) -> Product:
    stmt = select(Product).where(func.lower(func.trim(Product.drawing_no)) == drawing_no.strip().casefold())
    product = (await db.execute(stmt)).scalars().first()
    if not product:
        raise HTTPException(status_code=404, detail=f"图号 {drawing_no} 不存在")
    return product


async def _find_order(
    db: AsyncSession,
    drawing_no: str,
    po_no: Optional[str],
    seq_no: Optional[str],
) -> Order:
    stmt = (
        select(Order)
        .join(Product, Order.product_id == Product.id)
        .where(func.lower(func.trim(Product.drawing_no)) == drawing_no.strip().casefold())
    )
    candidates = (await db.execute(stmt)).scalars().all()
    wanted_po = _key_text(po_no)
    wanted_seq = _key_text(seq_no)
    for order in candidates:
        if _key_text(order.po_no) == wanted_po and _key_text(order.seq_no) == wanted_seq:
            return order
    raise HTTPException(status_code=404, detail="没有找到匹配的图号、PO和序号订单")


async def _load_process_completed_quantity(
    db: AsyncSession,
    drawing_no: str,
    po_no: Optional[str],
    seq_no: Optional[str],
    normalized_process_name: str,
    process_map: dict[str, str],
) -> int:
    stmt = select(ProductionLog).where(
        func.lower(func.trim(ProductionLog.drawing_no)) == drawing_no.strip().casefold()
    )
    logs = (await db.execute(stmt)).scalars().all()
    total = 0
    for log in logs:
        if _key_text(log.po_no) != _key_text(po_no) or _key_text(log.seq_no) != _key_text(seq_no):
            continue
        if _normalize_process_name(log.process_name, process_map) != normalized_process_name:
            continue
        total += max(int(log.quantity or 0), 0)
    return total


async def _validate_assignment(
    db: AsyncSession,
    payload: ScheduleAssignmentPayload,
    *,
    exclude_id: Optional[int] = None,
) -> ValidatedAssignment:
    drawing_no = payload.drawing_no.strip()
    po_no = _clean_optional(payload.po_no)
    seq_no = _clean_optional(payload.seq_no)
    process_name = payload.process_name.strip()
    machine_name = payload.machine_name.strip()
    remark = _clean_optional(payload.remark)

    if not machine_name or machine_name.casefold() in {"m", "未指派", "none", "null"}:
        raise HTTPException(status_code=422, detail="请选择有效机床")

    product = await _find_product(db, drawing_no)
    process_map, process_times = _product_process_map(product)
    normalized_process = _normalize_process_name(process_name, process_map)
    if normalized_process not in set(process_map.values()):
        raise HTTPException(status_code=422, detail=f"工序 {process_name} 不属于图号 {drawing_no}")

    order = await _find_order(db, drawing_no, po_no, seq_no)
    order_quantity = max(int(order.order_quantity or 0), 0)
    plan_target = int(math.ceil(order_quantity * PLAN_QUANTITY_FACTOR))

    process_time = payload.process_time
    if (process_time is None or process_time <= 0) and normalized_process in process_times:
        process_time = process_times[normalized_process]
    daily_output, days_needed = _calculate_capacity(
        payload.assigned_quantity,
        payload.daily_output,
        process_time,
        payload.work_hours,
    )
    start_datetime = _normalize_start(payload.start_date)
    end_datetime = _schedule_end(start_datetime, days_needed, payload.work_hours)

    assignment_stmt = select(ScheduleAssignment)
    assignments = (await db.execute(assignment_stmt)).scalars().all()
    matching_process_assignments: list[ScheduleAssignment] = []
    for item in assignments:
        if exclude_id is not None and item.id == exclude_id:
            continue
        item_process = _normalize_process_name(item.process_name, process_map)
        if _assignment_key(item.drawing_no, item.po_no, item.seq_no, item_process) != _assignment_key(
            drawing_no, po_no, seq_no, normalized_process
        ):
            continue
        matching_process_assignments.append(item)

    # 说明：同一订单同一工序允许在相同机床上分批排产（如 2000 件拆成两批各 1000 件）。
    # 防重复/防冲突由下方两道检查保障：
    #   1) 数量上限检查（committed_quantity + 本次数量 > 计划目标 -> 409）
    #   2) 同机床时间冲突检查（日期重叠 -> 409）

    completed_quantity = await _load_process_completed_quantity(
        db, drawing_no, po_no, seq_no, normalized_process, process_map
    )
    planned_quantity = sum(max(int(item.assigned_quantity or 0), 0) for item in matching_process_assignments)
    committed_quantity = max(completed_quantity, planned_quantity)
    if committed_quantity + payload.assigned_quantity > plan_target:
        available = max(plan_target - committed_quantity, 0)
        raise HTTPException(
            status_code=409,
            detail=f"分配数量超过可排产量，当前最多还可分配 {available} 件（计划目标 {plan_target} 件）",
        )

    machine_stmt = select(ScheduleAssignment).where(
        ScheduleAssignment.is_completed.is_(False),
        func.lower(func.trim(ScheduleAssignment.machine_name)) == machine_name.casefold(),
    )
    machine_assignments = (await db.execute(machine_stmt)).scalars().all()
    for item in machine_assignments:
        if exclude_id is not None and item.id == exclude_id:
            continue
        existing_start = _normalize_start(item.start_date or date.today())
        existing_output, existing_days = _calculate_capacity(
            max(int(item.assigned_quantity or 0), 1),
            item.daily_output,
            item.proc_time_minutes,
            float(item.work_hours or DEFAULT_WORK_HOURS),
        )
        existing_end = item.end_date or _schedule_end(
            existing_start, existing_days, float(item.work_hours or DEFAULT_WORK_HOURS)
        )
        if start_datetime.date() <= existing_end.date() and end_datetime.date() >= existing_start.date():
            raise HTTPException(
                status_code=409,
                detail=(
                    f"机床 {machine_name} 与排产 #{item.id} 时间冲突："
                    f"{existing_start.date().isoformat()} 至 {existing_end.date().isoformat()}"
                ),
            )

    return ValidatedAssignment(
        drawing_no=drawing_no,
        po_no=po_no,
        seq_no=seq_no,
        process_name=process_name,
        normalized_process_name=normalized_process,
        machine_name=machine_name,
        order_quantity=order_quantity,
        assigned_quantity=payload.assigned_quantity,
        process_time=process_time,
        daily_output=daily_output,
        work_hours=payload.work_hours,
        start_datetime=start_datetime,
        end_datetime=end_datetime,
        days_needed=days_needed,
        remark=remark,
    )


def _apply_assignment_values(item: ScheduleAssignment, data: ValidatedAssignment) -> None:
    item.drawing_no = data.drawing_no
    item.po_no = data.po_no
    item.seq_no = data.seq_no
    item.process_name = data.process_name
    item.machine_name = data.machine_name
    item.order_quantity = data.order_quantity
    item.assigned_quantity = data.assigned_quantity
    item.proc_time_minutes = data.process_time
    item.daily_output = data.daily_output
    item.work_hours = data.work_hours
    item.start_date = data.start_datetime
    item.end_date = data.end_datetime
    item.days_needed = data.days_needed
    item.remark = data.remark
    item.is_completed = False
    item.completed_at = None


@router.get("/gantt")
async def get_gantt_data(
    days_ahead: int = Query(default=180, ge=1, le=730),
    db: AsyncSession = Depends(get_db),
):
    cache_key = f"schedule_gantt_v2:{date.today().isoformat()}:{days_ahead}"
    cache_hit, cached_payload = gantt_cache.get(cache_key)
    if cache_hit:
        return cached_payload

    assignments = (
        await db.execute(
            select(ScheduleAssignment)
            .where(ScheduleAssignment.is_completed.is_(False))
            .order_by(ScheduleAssignment.start_date.asc(), ScheduleAssignment.id.asc())
        )
    ).scalars().all()

    if not assignments:
        result = {
            "success": True,
            "start_date": date.today().isoformat(),
            "end_date": (date.today() + timedelta(days=days_ahead)).isoformat(),
            "machines": [],
            "auto_completed": 0,
        }
        gantt_cache.set(cache_key, result)
        return result

    drawing_numbers = sorted({_clean_optional(item.drawing_no) for item in assignments if _clean_optional(item.drawing_no)})
    drawing_keys = [item.casefold() for item in drawing_numbers]
    products = (
        await db.execute(
            select(Product).where(func.lower(func.trim(Product.drawing_no)).in_(drawing_keys))
        )
    ).scalars().all() if drawing_keys else []
    products_by_drawing = {_key_text(product.drawing_no): product for product in products}

    process_maps: dict[str, dict[str, str]] = {}
    process_times: dict[str, dict[str, float]] = {}
    for drawing_key, product in products_by_drawing.items():
        aliases, times = _product_process_map(product)
        process_maps[drawing_key] = aliases
        process_times[drawing_key] = times

    orders = (
        await db.execute(
            select(Order, Product.drawing_no)
            .join(Product, Order.product_id == Product.id)
            .where(func.lower(func.trim(Product.drawing_no)).in_(drawing_keys))
        )
    ).all() if drawing_keys else []
    order_quantity_map: dict[tuple[str, str, str], int] = defaultdict(int)
    for order, drawing_no in orders:
        key = (_key_text(drawing_no), _key_text(order.po_no), _key_text(order.seq_no))
        order_quantity_map[key] += max(int(order.order_quantity or 0), 0)

    logs = (
        await db.execute(
            select(ProductionLog).where(
                func.lower(func.trim(ProductionLog.drawing_no)).in_(drawing_keys)
            )
        )
    ).scalars().all() if drawing_keys else []
    machine_completed: dict[tuple[str, ...], int] = defaultdict(int)
    process_completed: dict[tuple[str, ...], int] = defaultdict(int)
    for log in logs:
        drawing_key = _key_text(log.drawing_no)
        normalized_process = _normalize_process_name(log.process_name, process_maps.get(drawing_key, {}))
        process_key = _assignment_key(log.drawing_no, log.po_no, log.seq_no, normalized_process)
        machine_key = _assignment_key(
            log.drawing_no, log.po_no, log.seq_no, normalized_process, log.machine_name
        )
        quantity = max(int(log.quantity or 0), 0)
        process_completed[process_key] += quantity
        machine_completed[machine_key] += quantity

    assignment_groups: dict[tuple[str, ...], list[ScheduleAssignment]] = defaultdict(list)
    for item in assignments:
        drawing_key = _key_text(item.drawing_no)
        normalized_process = _normalize_process_name(item.process_name, process_maps.get(drawing_key, {}))
        key = _assignment_key(item.drawing_no, item.po_no, item.seq_no, normalized_process, item.machine_name)
        assignment_groups[key].append(item)

    allocated_completed: dict[int, int] = {}
    for key, group in assignment_groups.items():
        remaining_completed = machine_completed.get(key, 0)
        for item in sorted(group, key=lambda row: (row.start_date or datetime.min, row.id or 0)):
            assigned = max(int(item.assigned_quantity or 0), 0)
            allocated = min(assigned, remaining_completed)
            allocated_completed[item.id] = allocated
            remaining_completed = max(remaining_completed - allocated, 0)

    auto_completed = 0
    now = datetime.now()
    active_assignments: list[ScheduleAssignment] = []
    for item in assignments:
        assigned = max(int(item.assigned_quantity or 0), 0)
        if assigned > 0 and allocated_completed.get(item.id, 0) >= assigned:
            item.is_completed = True
            item.completed_at = now
            auto_completed += 1
        else:
            active_assignments.append(item)
    if auto_completed:
        await db.commit()

    machine_rows: dict[str, list[dict]] = defaultdict(list)
    today = date.today()
    horizon = today + timedelta(days=days_ahead)
    for item in active_assignments:
        drawing_key = _key_text(item.drawing_no)
        aliases = process_maps.get(drawing_key, {})
        normalized_process = _normalize_process_name(item.process_name, aliases)
        assigned = max(int(item.assigned_quantity or 0), 0)
        completed = min(allocated_completed.get(item.id, 0), assigned)
        remaining = max(assigned - completed, 0)
        work_hours = float(item.work_hours or DEFAULT_WORK_HOURS)
        proc_time = item.proc_time_minutes
        if (proc_time is None or proc_time <= 0) and normalized_process in process_times.get(drawing_key, {}):
            proc_time = process_times[drawing_key][normalized_process]
        try:
            output, planned_days = _calculate_capacity(assigned, item.daily_output, proc_time, work_hours)
        except HTTPException:
            output, planned_days = 1, float(assigned)
        remaining_days = float(remaining) / output if output > 0 else float(remaining)
        planned_start = _normalize_start(item.start_date or today)
        planned_end = item.end_date or _schedule_end(planned_start, planned_days, work_hours)
        forecast_start = _normalize_start(max(planned_start.date(), today))

        order_key = (_key_text(item.drawing_no), _key_text(item.po_no), _key_text(item.seq_no))
        order_quantity = order_quantity_map.get(order_key, max(int(item.order_quantity or 0), 0))
        process_key = _assignment_key(item.drawing_no, item.po_no, item.seq_no, normalized_process)
        process_total_completed = process_completed.get(process_key, 0)
        machine_name = _clean_optional(item.machine_name) or "未指派"
        machine_rows[machine_name].append(
            {
                "id": item.id,
                "drawing_no": _clean_optional(item.drawing_no) or "",
                "po_no": _clean_optional(item.po_no) or "",
                "seq_no": _clean_optional(item.seq_no) or "",
                "process_name": normalized_process or (_clean_optional(item.process_name) or ""),
                "original_process_name": _clean_optional(item.process_name) or "",
                "machine_name": machine_name,
                "order_quantity": order_quantity,
                "schedule_quantity": assigned,
                "completed_quantity": completed,
                "process_completed_quantity": process_total_completed,
                "remaining_quantity": remaining,
                "progress_percent": round((completed / assigned * 100), 1) if assigned > 0 else 0,
                "daily_output": output,
                "work_hours": work_hours,
                "process_time_minutes": float(proc_time or 0),
                "planned_start": planned_start,
                "planned_end": planned_end,
                "forecast_start": forecast_start,
                "remaining_days": remaining_days,
                "remark": _clean_optional(item.remark),
            }
        )

    machines: list[dict] = []
    for machine_name in sorted(machine_rows, key=lambda value: value.casefold()):
        rows = sorted(
            machine_rows[machine_name],
            key=lambda row: (row["planned_start"], row["planned_end"], row["id"]),
        )
        cursor_end: Optional[datetime] = None
        tasks: list[dict] = []
        for row in rows:
            effective_start = row["forecast_start"]
            conflict_adjusted = False
            if cursor_end and effective_start.date() <= cursor_end.date():
                effective_start = datetime.combine(
                    _next_working_day(cursor_end.date()), time(hour=DEFAULT_START_HOUR)
                )
                conflict_adjusted = True
            forecast_end = _schedule_end(
                effective_start,
                row["remaining_days"],
                row["work_hours"],
            )
            cursor_end = forecast_end
            if effective_start.date() > horizon:
                continue
            tasks.append(
                {
                    "id": row["id"],
                    "drawing_no": row["drawing_no"],
                    "po_no": row["po_no"],
                    "seq_no": row["seq_no"],
                    "process_name": row["process_name"],
                    "original_process_name": row["original_process_name"],
                    "machine_name": row["machine_name"],
                    "order_quantity": row["order_quantity"],
                    "schedule_quantity": row["schedule_quantity"],
                    "completed_quantity": row["completed_quantity"],
                    "process_completed_quantity": row["process_completed_quantity"],
                    "remaining_quantity": row["remaining_quantity"],
                    "progress_percent": row["progress_percent"],
                    "daily_output": row["daily_output"],
                    "work_hours": row["work_hours"],
                    "process_time_minutes": row["process_time_minutes"],
                    "duration_days": round(row["remaining_days"], 2),
                    "start_date": effective_start.isoformat(),
                    "end_date": forecast_end.isoformat(),
                    "planned_start_date": row["planned_start"].isoformat(),
                    "planned_end_date": row["planned_end"].isoformat(),
                    "conflict_adjusted": conflict_adjusted,
                    "remark": row["remark"],
                    "is_completed": False,
                    "source": "assignment",
                }
            )
        if tasks:
            machines.append({"machine_name": machine_name, "tasks": tasks})

    result = {
        "success": True,
        "start_date": today.isoformat(),
        "end_date": horizon.isoformat(),
        "machines": machines,
        "auto_completed": auto_completed,
    }
    if auto_completed:
        invalidate_schedule_data()
    gantt_cache.set(cache_key, result)
    return result


@router.get("/holidays")
async def get_holidays():
    return {
        "holidays": sorted(item.isoformat() for item in HOLIDAYS),
        "forced_workdays": sorted(item.isoformat() for item in FORCED_WORKDAYS),
        "weekly_rest_day": "Sunday",
        "default_work_hours": DEFAULT_WORK_HOURS,
    }


@router.get("/calculate-end-date")
async def calculate_end_date(
    start_date: date,
    assigned_quantity: int = Query(gt=0),
    daily_output: Optional[int] = Query(default=None, gt=0),
    process_time: Optional[float] = Query(default=None, gt=0),
    work_hours: float = Query(default=DEFAULT_WORK_HOURS, gt=0, le=24),
):
    output, days_needed = _calculate_capacity(
        assigned_quantity, daily_output, process_time, work_hours
    )
    normalized_start = _normalize_start(start_date)
    end = _schedule_end(normalized_start, days_needed, work_hours)
    return {
        "success": True,
        "start_date": normalized_start.isoformat(),
        "end_date": end.isoformat(),
        "duration_days": round(days_needed, 2),
        "working_days": round(days_needed, 2),
        "daily_output": output,
        "daily_cap": output,
        "work_hours": work_hours,
    }


@router.get("/machines")
async def get_machines(db: AsyncSession = Depends(get_db)):
    schedule_names = (
        await db.execute(
            select(ScheduleAssignment.machine_name)
            .where(ScheduleAssignment.machine_name.is_not(None))
            .distinct()
        )
    ).scalars().all()
    production_names = (
        await db.execute(
            select(ProductionLog.machine_name)
            .where(ProductionLog.machine_name.is_not(None))
            .distinct()
        )
    ).scalars().all()
    names = sorted(
        {
            name.strip()
            for name in [*schedule_names, *production_names]
            if name and name.strip() and name.strip().casefold() not in {"m", "未指派"}
        },
        key=lambda value: value.casefold(),
    )
    return {"success": True, "machines": names}


@router.get("/processes-by-drawing")
async def get_processes_by_drawing(
    drawing_no: str = Query(min_length=1),
    db: AsyncSession = Depends(get_db),
):
    product = await _find_product(db, drawing_no)
    processes = []
    for index in range(1, 9):
        process_time = getattr(product, f"proc{index}_time", None)
        if process_time is not None and float(process_time or 0) > 0:
            processes.append(
                {
                    "index": index,
                    "name": f"工序{index}",
                    "normalized_name": f"工序{index}",
                    "process_time": float(process_time),
                }
            )
    return {"success": True, "drawing_no": product.drawing_no, "processes": processes}


@router.post("/assign")
async def create_assignment(
    payload: ScheduleAssignmentPayload,
    db: AsyncSession = Depends(get_db),
):
    data = await _validate_assignment(db, payload)
    item = ScheduleAssignment()
    _apply_assignment_values(item, data)
    db.add(item)
    await db.commit()
    await db.refresh(item)
    invalidate_schedule_data()
    return {
        "success": True,
        "message": "排产创建成功",
        "id": item.id,
        "end_date": item.end_date.isoformat() if item.end_date else None,
        "days_needed": item.days_needed,
    }


@router.put("/assign/{assignment_id}")
async def update_assignment(
    assignment_id: int,
    payload: ScheduleAssignmentPayload,
    db: AsyncSession = Depends(get_db),
):
    item = await db.get(ScheduleAssignment, assignment_id)
    if not item:
        raise HTTPException(status_code=404, detail="排产记录不存在")
    data = await _validate_assignment(db, payload, exclude_id=assignment_id)
    _apply_assignment_values(item, data)
    await db.commit()
    invalidate_schedule_data()
    return {
        "success": True,
        "message": "排产修改成功",
        "id": item.id,
        "end_date": item.end_date.isoformat() if item.end_date else None,
        "days_needed": item.days_needed,
    }


@router.post("/assign/{assignment_id}/complete")
async def complete_assignment(
    assignment_id: int,
    db: AsyncSession = Depends(get_db),
):
    item = await db.get(ScheduleAssignment, assignment_id)
    if not item:
        raise HTTPException(status_code=404, detail="排产记录不存在")
    item.is_completed = True
    item.completed_at = datetime.now()
    await db.commit()
    invalidate_schedule_data()
    return {"success": True, "message": "排产已标记完成", "id": item.id}


@router.delete("/assign/{assignment_id}")
async def delete_assignment(
    assignment_id: int,
    db: AsyncSession = Depends(get_db),
):
    item = await db.get(ScheduleAssignment, assignment_id)
    if not item:
        raise HTTPException(status_code=404, detail="排产记录不存在")
    await db.delete(item)
    await db.commit()
    invalidate_schedule_data()
    return {"success": True, "message": "排产删除成功"}


@router.delete("/assign")
async def delete_assignment_by_key(
    drawing_no: str,
    process_name: str,
    machine_name: str,
    po_no: Optional[str] = None,
    seq_no: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(ScheduleAssignment).where(ScheduleAssignment.is_completed.is_(False))
        )
    ).scalars().all()
    wanted = _assignment_key(drawing_no, po_no, seq_no, process_name, machine_name)
    matches = [
        item
        for item in rows
        if _assignment_key(
            item.drawing_no, item.po_no, item.seq_no, item.process_name, item.machine_name
        )
        == wanted
    ]
    if not matches:
        raise HTTPException(status_code=404, detail="未找到匹配的排产记录")
    if len(matches) > 1:
        raise HTTPException(status_code=409, detail="找到多条匹配记录，请使用排产ID删除")
    await db.delete(matches[0])
    await db.commit()
    invalidate_schedule_data()
    return {"success": True, "message": "排产删除成功"}
