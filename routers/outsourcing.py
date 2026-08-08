# -*- coding: utf-8 -*-
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app_caches import invalidate_production_data
from audit_service import MODULE_OUTSOURCING, current_username, record_operation
from database import get_db
from models import InventoryItem, OutsourcingRecord
from product_service import ensure_products_by_drawing
from seq_utils import normalize_po_no, normalize_seq_no, po_seq_tuple

router = APIRouter(prefix="/outsourcing", tags=["外协管理"])


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    month_index = year * 12 + (month - 1) + delta
    new_year = month_index // 12
    new_month = month_index % 12 + 1
    return new_year, new_month


class OutsourcingRecordCreate(BaseModel):
    project: str
    date: str
    drawing_no: str
    po_no: Optional[str] = None
    seq_no: Optional[str] = None
    customer: Optional[str] = None
    sent_qty: int
    returned_qty: int
    defect_reason: Optional[str] = None


class OutsourcingRecordUpdate(OutsourcingRecordCreate):
    id: int


def _as_int(value) -> int:
    return int(value or 0)


def _rate_text(sent_qty: int, defect_qty: int) -> str:
    if int(sent_qty or 0) <= 0:
        return "0.00%"
    return f"{(int(defect_qty or 0) / int(sent_qty or 0) * 100):.2f}%"


async def _get_inventory_for_drawing(db: AsyncSession, drawing_no: str) -> InventoryItem:
    product_map = await ensure_products_by_drawing(db, [drawing_no])
    product = product_map.get(drawing_no)
    if not product:
        raise HTTPException(status_code=400, detail="产品图号不存在")

    result = await db.execute(select(InventoryItem).where(InventoryItem.product_id == product.id))
    inv = result.scalar_one_or_none()
    if not inv:
        inv = InventoryItem(product_id=product.id, quantity=0, pending_plating=0)
        db.add(inv)
        await db.flush()
    return inv


def _apply_outsourcing_delta(inv: InventoryItem, sent_delta: int, returned_delta: int, defect_delta: int) -> None:
    pending_plating = _as_int(inv.pending_plating) - sent_delta
    pending_processing = _as_int(inv.pending_processing) + returned_delta
    processing_batch_qty = _as_int(getattr(inv, "processing_batch_qty", 0)) + returned_delta
    plating_defect = _as_int(inv.plating_defect) + defect_delta
    if pending_plating < 0:
        raise HTTPException(status_code=400, detail="寄出数量不能大于当前待电镀数量")
    if pending_processing < 0:
        raise HTTPException(status_code=400, detail="库存待加工数量不足，不能修改或删除该外协记录")
    if processing_batch_qty < 0:
        raise HTTPException(status_code=400, detail="库存加工批次数量不足，不能修改或删除该外协记录")
    if plating_defect < 0:
        raise HTTPException(status_code=400, detail="库存电镀不良数量不足，不能修改或删除该外协记录")
    inv.pending_plating = pending_plating
    inv.pending_processing = pending_processing
    inv.processing_batch_qty = processing_batch_qty
    inv.plating_defect = plating_defect


def _parse_record_date(raw_date: Optional[str]) -> datetime:
    value = (raw_date or "").strip()
    if not value:
        return datetime.now()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y/%m/%d", "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise ValueError("无效的日期格式")


@router.get("/stats", summary="获取外协统计（年度、本月、上月）")
async def get_outsourcing_stats(db: AsyncSession = Depends(get_db)):
    now = datetime.now()
    year_start = datetime(now.year, 1, 1, 0, 0, 0)
    year_end = datetime(now.year, 12, 31, 23, 59, 59)

    if now.day >= 25:
        current_start = datetime(now.year, now.month, 25, 0, 0, 0)
        end_year, end_month = _shift_month(now.year, now.month, 1)
        current_end = datetime(end_year, end_month, 24, 23, 59, 59)
    else:
        start_year, start_month = _shift_month(now.year, now.month, -1)
        current_start = datetime(start_year, start_month, 25, 0, 0, 0)
        current_end = datetime(now.year, now.month, 24, 23, 59, 59)

    last_start_year, last_start_month = _shift_month(current_start.year, current_start.month, -1)
    last_start = datetime(last_start_year, last_start_month, 25, 0, 0, 0)
    last_end = current_start - timedelta(seconds=1)

    async def get_stats_for_range(start, end):
        res = await db.execute(
            select(
                func.sum(OutsourcingRecord.sent_qty).label("total_sent"),
                func.sum(OutsourcingRecord.returned_qty).label("total_returned"),
                func.sum(case((OutsourcingRecord.project_name == "喷砂", OutsourcingRecord.sent_qty), else_=0)).label("sandblasting_sent"),
                func.sum(case((OutsourcingRecord.project_name == "喷砂", OutsourcingRecord.returned_qty), else_=0)).label("sandblasting_returned"),
                func.sum(case((OutsourcingRecord.project_name == "电镀", OutsourcingRecord.sent_qty), else_=0)).label("anodizing_sent"),
                func.sum(case((OutsourcingRecord.project_name == "电镀", OutsourcingRecord.returned_qty), else_=0)).label("anodizing_returned"),
            ).where(
                OutsourcingRecord.record_date >= start,
                OutsourcingRecord.record_date <= end,
            )
        )
        row = res.one()
        sent = int(row.total_sent or 0)
        returned = int(row.total_returned or 0)
        sandblasting_sent = int(row.sandblasting_sent or 0)
        sandblasting_returned = int(row.sandblasting_returned or 0)
        anodizing_sent = int(row.anodizing_sent or 0)
        anodizing_returned = int(row.anodizing_returned or 0)
        return sent, returned, sandblasting_sent, sandblasting_returned, anodizing_sent, anodizing_returned

    annual_sent, annual_returned, annual_sand_sent, annual_sand_returned, annual_ano_sent, annual_ano_returned = await get_stats_for_range(year_start, year_end)
    cur_sent, cur_returned, cur_sand_sent, cur_sand_returned, cur_ano_sent, cur_ano_returned = await get_stats_for_range(current_start, current_end)
    last_sent, last_returned, last_sand_sent, last_sand_returned, last_ano_sent, last_ano_returned = await get_stats_for_range(last_start, last_end)

    return {
        "code": 0,
        "data": {
            "annual_total": annual_sent,
            "annual_returned": annual_returned,
            "annual_sandblasting_total": annual_sand_sent,
            "annual_sandblasting_returned": annual_sand_returned,
            "annual_anodizing_total": annual_ano_sent,
            "annual_anodizing_returned": annual_ano_returned,
            "annual_start": year_start.strftime("%Y-%m-%d"),
            "annual_end": year_end.strftime("%Y-%m-%d"),
            "current_period_total": cur_sent,
            "current_period_returned": cur_returned,
            "current_period_sandblasting_total": cur_sand_sent,
            "current_period_sandblasting_returned": cur_sand_returned,
            "current_period_anodizing_total": cur_ano_sent,
            "current_period_anodizing_returned": cur_ano_returned,
            "current_period_start": current_start.strftime("%Y-%m-%d"),
            "current_period_end": current_end.strftime("%Y-%m-%d"),
            "last_period_total": last_sent,
            "last_period_returned": last_returned,
            "last_period_sandblasting_total": last_sand_sent,
            "last_period_sandblasting_returned": last_sand_returned,
            "last_period_anodizing_total": last_ano_sent,
            "last_period_anodizing_returned": last_ano_returned,
            "last_period_start": last_start.strftime("%Y-%m-%d"),
            "last_period_end": last_end.strftime("%Y-%m-%d"),
        },
    }


@router.get("/records", summary="获取外协记录列表")
async def list_outsourcing_records(
    project: Optional[str] = None,
    drawing_no: Optional[str] = None,
    po_no: Optional[str] = None,
    seq_no: Optional[str] = None,
    customer: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    page: int = 1,
    page_size: int = 200,
    db: AsyncSession = Depends(get_db),
):
    query = select(OutsourcingRecord)
    count_query = select(func.count()).select_from(OutsourcingRecord)

    try:
        start_datetime = datetime.strptime(start_date, "%Y-%m-%d") if start_date else None
        end_datetime = datetime.strptime(end_date, "%Y-%m-%d") if end_date else None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="日期格式必须为 YYYY-MM-DD") from exc

    if start_datetime and end_datetime and start_datetime > end_datetime:
        raise HTTPException(status_code=400, detail="开始日期不能晚于结束日期")

    if start_datetime:
        query = query.where(OutsourcingRecord.record_date >= start_datetime)
        count_query = count_query.where(OutsourcingRecord.record_date >= start_datetime)
    if end_datetime:
        end_exclusive = end_datetime + timedelta(days=1)
        query = query.where(OutsourcingRecord.record_date < end_exclusive)
        count_query = count_query.where(OutsourcingRecord.record_date < end_exclusive)

    if project:
        query = query.where(OutsourcingRecord.project_name.ilike(f"%{project.strip()}%"))
        count_query = count_query.where(OutsourcingRecord.project_name.ilike(f"%{project.strip()}%"))
    if drawing_no:
        query = query.where(OutsourcingRecord.drawing_no.ilike(f"%{drawing_no.strip()}%"))
        count_query = count_query.where(OutsourcingRecord.drawing_no.ilike(f"%{drawing_no.strip()}%"))
    if po_no:
        query = query.where(OutsourcingRecord.po_no == normalize_po_no(po_no))
        count_query = count_query.where(OutsourcingRecord.po_no == normalize_po_no(po_no))
    if seq_no:
        query = query.where(OutsourcingRecord.seq_no == normalize_seq_no(seq_no))
        count_query = count_query.where(OutsourcingRecord.seq_no == normalize_seq_no(seq_no))
    if customer:
        query = query.where(OutsourcingRecord.customer.ilike(f"%{customer.strip()}%"))
        count_query = count_query.where(OutsourcingRecord.customer.ilike(f"%{customer.strip()}%"))

    total = int((await db.execute(count_query)).scalar() or 0)
    query = query.order_by(OutsourcingRecord.record_date.desc()).offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    rows = result.scalars().all()

    data = [
        {
            "id": row.id,
            "project": row.project_name,
            "date": row.record_date.strftime("%Y-%m-%d"),
            "drawing_no": row.drawing_no,
            "po_no": row.po_no or "",
            "seq_no": row.seq_no or "",
            "customer": row.customer or "",
            "sent_qty": int(row.sent_qty or 0),
            "returned_qty": int(row.returned_qty or 0),
            "defect_qty": int(row.defect_qty or 0),
            "defect_reason": row.defect_reason or "",
        }
        for row in rows
    ]

    return {
        "code": 0,
        "data": {
            "list": data,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": (total + page_size - 1) // page_size if total else 0,
            },
        },
    }


@router.post("/records", summary="新增外协记录")
async def create_outsourcing_record(request: Request, data: OutsourcingRecordCreate, db: AsyncSession = Depends(get_db)):
    if not data.project.strip():
        raise HTTPException(status_code=400, detail="外协项目不能为空")
    if not data.drawing_no.strip():
        raise HTTPException(status_code=400, detail="产品图号不能为空")
    if int(data.sent_qty or 0) < 0 or int(data.returned_qty or 0) < 0:
        raise HTTPException(status_code=400, detail="数量不能为负数")

    returned_qty = min(int(data.returned_qty or 0), int(data.sent_qty or 0))
    defect_qty = max(int(data.sent_qty or 0) - returned_qty, 0)
    record_date = _parse_record_date(data.date)
    po_no = normalize_po_no(data.po_no)
    seq_no = normalize_seq_no(data.seq_no)
    drawing_no = data.drawing_no.strip()

    inv = await _get_inventory_for_drawing(db, drawing_no)
    _apply_outsourcing_delta(inv, int(data.sent_qty or 0), returned_qty, defect_qty)

    record = OutsourcingRecord(
        project_name=data.project.strip(),
        record_date=record_date,
        drawing_no=drawing_no,
        po_no=po_no,
        seq_no=seq_no,
        customer=(data.customer or "").strip() or None,
        sent_qty=int(data.sent_qty or 0),
        returned_qty=returned_qty,
        defect_qty=defect_qty,
        defect_reason=(data.defect_reason or "").strip(),
    )
    try:
        db.add(record)
        actor = current_username(request)
        await record_operation(
            db,
            request=request,
            module=MODULE_OUTSOURCING,
            action_type="新增",
            content=f"{actor}新增了外协记录 {drawing_no} PO {po_no or '-'} 序号 {seq_no or '-'} 服务商 {record.customer or '-'} 寄电镀数量 {int(record.sent_qty or 0)} 回厂数量 {returned_qty} 不良数量 {defect_qty} 不良原因 {record.defect_reason or '-'} 不良率 {_rate_text(record.sent_qty, defect_qty)}",
        )
        await db.commit()
        await db.refresh(record)
        invalidate_production_data()
        return {"code": 0, "data": {"id": record.id}, "message": "外协记录已保存"}
    except Exception:
        await db.rollback()
        raise


@router.put("/records/{record_id}", summary="修改外协记录")
async def update_outsourcing_record(record_id: int, request: Request, data: OutsourcingRecordCreate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(OutsourcingRecord).where(OutsourcingRecord.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="未找到该外协记录")

    if not data.project.strip():
        raise HTTPException(status_code=400, detail="外协项目不能为空")
    if not data.drawing_no.strip():
        raise HTTPException(status_code=400, detail="产品图号不能为空")
    if int(data.sent_qty or 0) < 0 or int(data.returned_qty or 0) < 0:
        raise HTTPException(status_code=400, detail="数量不能为负数")

    returned_qty = min(int(data.returned_qty or 0), int(data.sent_qty or 0))
    defect_qty = max(int(data.sent_qty or 0) - returned_qty, 0)
    record_date = _parse_record_date(data.date)
    new_drawing_no = data.drawing_no.strip()

    old_drawing_no = record.drawing_no
    old_sent_qty = int(record.sent_qty or 0)
    old_returned_qty = int(record.returned_qty or 0)
    old_defect_qty = int(record.defect_qty or 0)
    old_reason = record.defect_reason or ""
    old_customer = record.customer or ""

    try:
        if old_drawing_no == new_drawing_no:
            inv = await _get_inventory_for_drawing(db, new_drawing_no)
            _apply_outsourcing_delta(
                inv,
                int(data.sent_qty or 0) - old_sent_qty,
                returned_qty - old_returned_qty,
                defect_qty - old_defect_qty,
            )
        else:
            old_inv = await _get_inventory_for_drawing(db, old_drawing_no)
            _apply_outsourcing_delta(old_inv, -old_sent_qty, -old_returned_qty, -old_defect_qty)
            new_inv = await _get_inventory_for_drawing(db, new_drawing_no)
            _apply_outsourcing_delta(new_inv, int(data.sent_qty or 0), returned_qty, defect_qty)

        record.project_name = data.project.strip()
        record.record_date = record_date
        record.drawing_no = new_drawing_no
        record.po_no = normalize_po_no(data.po_no)
        record.seq_no = normalize_seq_no(data.seq_no)
        record.customer = (data.customer or "").strip() or None
        record.sent_qty = int(data.sent_qty or 0)
        record.returned_qty = returned_qty
        record.defect_qty = defect_qty
        record.defect_reason = (data.defect_reason or "").strip()
        actor = current_username(request)
        await record_operation(
            db,
            request=request,
            module=MODULE_OUTSOURCING,
            action_type="修改",
            content=f"{actor}修改了外协记录 {record.drawing_no} PO {record.po_no or '-'} 序号 {record.seq_no or '-'} 服务商 {record.customer or '-'} 寄电镀数量 {int(record.sent_qty or 0)} 回厂数量 {returned_qty} 不良数量 {defect_qty} 不良原因 {record.defect_reason or '-'} 不良率 {_rate_text(record.sent_qty, defect_qty)}；原寄电镀数量 {old_sent_qty} 原回厂数量 {old_returned_qty} 原不良数量 {old_defect_qty} 原不良原因 {old_reason or '-'}",
        )
        await db.commit()
        invalidate_production_data()
        return {"code": 0, "message": "外协记录已更新"}
    except Exception:
        await db.rollback()
        raise


@router.delete("/records/{record_id}", summary="删除外协记录")
async def delete_outsourcing_record(record_id: int, request: Request, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(OutsourcingRecord).where(OutsourcingRecord.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="未找到该外协记录")
    try:
        inv = await _get_inventory_for_drawing(db, record.drawing_no)
        sent_qty = int(record.sent_qty or 0)
        returned_qty = int(record.returned_qty or 0)
        defect_qty = int(record.defect_qty or 0)
        pending_before = _as_int(inv.pending_processing)
        defect_before = _as_int(inv.plating_defect)
        batch_before = _as_int(getattr(inv, "processing_batch_qty", 0))
        pending_revert = min(pending_before, returned_qty)
        defect_revert = min(defect_before, defect_qty)
        batch_revert = min(batch_before, returned_qty)
        inv.pending_plating = _as_int(inv.pending_plating) + sent_qty
        inv.pending_processing = pending_before - pending_revert
        inv.plating_defect = defect_before - defect_revert
        inv.processing_batch_qty = batch_before - batch_revert
        actor = current_username(request)
        rollback_note = ""
        if pending_revert < returned_qty or defect_revert < defect_qty or batch_revert < returned_qty:
            rollback_note = f"；库存已被后续操作消耗，实际回退待加工 {pending_revert}/{returned_qty}，电镀不良 {defect_revert}/{defect_qty}，加工批次 {batch_revert}/{returned_qty}"
        await record_operation(
            db,
            request=request,
            module=MODULE_OUTSOURCING,
            action_type="删除",
            content=f"{actor}删除了外协记录 {record.drawing_no} PO {record.po_no or '-'} 序号 {record.seq_no or '-'} 服务商 {record.customer or '-'} 寄电镀数量 {sent_qty} 回厂数量 {returned_qty} 不良数量 {defect_qty} 不良原因 {record.defect_reason or '-'} 不良率 {_rate_text(record.sent_qty, record.defect_qty)}{rollback_note}",
        )
        await db.delete(record)
        await db.commit()
        invalidate_production_data()
        return {"code": 0, "message": "外协记录已删除"}
    except Exception:
        await db.rollback()
        raise


@router.get("/orders", summary="获取外协回厂统计按图号PO序号")
async def get_outsourcing_by_order(
    drawing_no: Optional[str] = None,
    po_no: Optional[str] = None,
    seq_no: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    drawing_filter = (drawing_no or "").strip() or None
    po_filter, seq_filter = po_seq_tuple(po_no, seq_no)
    po_filter = po_filter or None
    seq_filter = seq_filter or None

    stmt = select(
        OutsourcingRecord.drawing_no,
        OutsourcingRecord.po_no,
        OutsourcingRecord.seq_no,
        OutsourcingRecord.project_name,
        func.sum(OutsourcingRecord.sent_qty).label("sent_qty"),
        func.sum(OutsourcingRecord.returned_qty).label("returned_qty"),
    ).group_by(
        OutsourcingRecord.drawing_no,
        OutsourcingRecord.po_no,
        OutsourcingRecord.seq_no,
        OutsourcingRecord.project_name,
    )
    if drawing_filter:
        stmt = stmt.where(OutsourcingRecord.drawing_no == drawing_filter)
    if po_filter:
        stmt = stmt.where(OutsourcingRecord.po_no == po_filter)
    if seq_filter:
        stmt = stmt.where(OutsourcingRecord.seq_no == seq_filter)

    result = await db.execute(stmt)
    rows = result.all()

    aggregated: dict[tuple[str, str, str], dict] = {}
    for d_no, p_no, s_no, project_name, sent_qty, returned_qty in rows:
        key = (_normalize_outsourcing_key(d_no), _normalize_outsourcing_key(p_no), _normalize_outsourcing_key(s_no))
        if key not in aggregated:
            aggregated[key] = {
                "drawing_no": key[0],
                "po_no": key[1],
                "seq_no": key[2],
                "total_sent_qty": 0,
                "total_returned_qty": 0,
                "sandblasting_returned_qty": 0,
                "anodizing_returned_qty": 0,
            }
        aggregated[key]["total_sent_qty"] += int(sent_qty or 0)
        aggregated[key]["total_returned_qty"] += int(returned_qty or 0)
        if project_name == "喷砂":
            aggregated[key]["sandblasting_returned_qty"] += int(returned_qty or 0)
        elif project_name == "电镀":
            aggregated[key]["anodizing_returned_qty"] += int(returned_qty or 0)

    return {"code": 0, "data": list(aggregated.values())}


def _normalize_outsourcing_key(value: Optional[str]) -> str:
    return (value or "").strip()
