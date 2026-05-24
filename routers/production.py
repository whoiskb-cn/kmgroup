# -*- coding: utf-8 -*-
from datetime import datetime, timedelta
from typing import Any, Optional
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Float, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app_caches import AppCaches, invalidate_production_data
from database import get_db
from models import DailyReport, Order, Product, OutsourcingRecord, ProductionLog, ProductionOrderState, ProductionProcessState
from seq_utils import po_seq_tuple

router = APIRouter(prefix="/production", tags=["生产进度"])

# 默认只扫描最近 12 个月数据，避免随历史增长线性变慢
_DEFAULT_LOOKBACK_DAYS = 366


def _normalize_drawing_no(value: Optional[str]) -> str:
    text = (value or "").strip()
    return text or "未知图号"


def _normalize_process_name(value: Optional[str]) -> str:
    name = (value or "").strip()
    # 历史兼容："阳极氧化" 统一为 "电镀"
    if name == "阳极氧化":
        name = "电镀"
    return name


def _parse_processing_time(value: Optional[str]) -> float:
    digits = "".join([ch for ch in str(value or "") if ch.isdigit() or ch == "."])
    if not digits:
        return 0.0
    try:
        return float(digits)
    except Exception:
        return 0.0


def _processing_time_sql(column):
    cleaned = func.regexp_replace(func.coalesce(column, ""), "[^0-9.]", "", "g")
    return case(
        (cleaned.op("~")("^[0-9]+(\\.[0-9]+)?$"), cast(cleaned, Float)),
        else_=0.0,
    )


def _normalize_daily_report_value(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(float(str(value).strip()))
    except Exception:
        return 0


def _parse_daily_report_replenishments(summary: Any) -> dict[tuple[str, str, str], int]:
    replenishments: dict[tuple[str, str, str], int] = {}

    def normalize_text(value: Any) -> str:
        return str(value or "").strip()

    def parse_summary_key(raw_key: str) -> tuple[str, str, str] | None:
        parts = [p.strip() for p in re.split(r"[|,+;\t]+", raw_key) if p.strip()]
        if len(parts) < 4:
            return None
        drawing = normalize_text(parts[0])
        po_no, seq_no = po_seq_tuple(parts[1], parts[2])
        return (drawing, po_no, seq_no)

    def is_replenishment_type(order_type: str) -> bool:
        text = order_type.lower()
        return "补货" in text or "replen" in text

    if isinstance(summary, dict):
        for raw_key, raw_value in summary.items():
            if not isinstance(raw_key, str):
                continue
            if "补货" not in raw_key and "replen" not in raw_key.lower():
                continue
            parsed = parse_summary_key(raw_key)
            if not parsed:
                continue
            replenishments[parsed] = replenishments.get(parsed, 0) + _normalize_daily_report_value(raw_value)
    elif isinstance(summary, list):
        for item in summary:
            if not isinstance(item, dict):
                continue
            order_type = normalize_text(item.get("order_type") or item.get("type") or "")
            if not is_replenishment_type(order_type):
                continue
            drawing = normalize_text(item.get("drawing_no") or item.get("drawing") or item.get("图号"))
            po_raw = normalize_text(item.get("po_no") or item.get("po") or item.get("PO"))
            seq_raw = normalize_text(item.get("seq_no") or item.get("seq") or item.get("序号"))
            po_no, seq_no = po_seq_tuple(po_raw, seq_raw)
            if not drawing or not po_no or not seq_no:
                continue
            qty = _normalize_daily_report_value(item.get("quantity") or item.get("qty") or item.get("replenishment_qty") or item.get("补货数量"))
            key = (drawing, po_no, seq_no)
            replenishments[key] = replenishments.get(key, 0) + qty

    return replenishments


class ProcessStateUpdate(BaseModel):
    drawing_no: str
    po_no: Optional[str] = None
    seq_no: Optional[str] = None
    process_name: Optional[str] = None
    is_completed: bool


class OrderStateUpdate(BaseModel):
    drawing_no: str
    po_no: Optional[str] = None
    seq_no: Optional[str] = None
    is_completed: bool


@router.get("/progress", summary="生产进度聚合")
async def get_progress(
    include_completed_orders: bool = Query(False, description="是否包含手动标记为已完工的订单"),
    drawing_no: Optional[str] = Query(None, description="按图号过滤"),
    po_no: Optional[str] = Query(None, description="按 PO 过滤"),
    seq_no: Optional[str] = Query(None, description="按序号过滤"),
    process_name: Optional[str] = Query(None, description="按工序过滤"),
    all_dates: bool = Query(False, description="是否扫描全部历史日期（默认仅最近 12 个月）"),
    db: AsyncSession = Depends(get_db),
):
    drawing_filter = (drawing_no or "").strip() or None
    po_filter, seq_filter = po_seq_tuple(po_no, seq_no)
    po_filter = po_filter or None
    seq_filter = seq_filter or None
    process_filter = _normalize_process_name(process_name) or None

    cache_key = (
        "progress",
        bool(include_completed_orders),
        drawing_filter or "",
        po_filter or "",
        seq_filter or "",
        process_filter or "",
        bool(all_dates),
    )
    cache_hit, cached_payload = AppCaches.progress.get(cache_key)
    if cache_hit:
        return cached_payload

    date_cutoff = None if all_dates else datetime.now() - timedelta(days=_DEFAULT_LOOKBACK_DAYS)

    order_stmt = (
        select(Product.drawing_no, Order.po_no, Order.seq_no, Order.order_quantity)
        .join(Product, Order.product_id == Product.id, isouter=True)
    )
    if drawing_filter:
        order_stmt = order_stmt.where(Product.drawing_no == drawing_filter)
    if po_filter:
        order_stmt = order_stmt.where(Order.po_no == po_filter)
    if seq_filter:
        order_stmt = order_stmt.where(Order.seq_no == seq_filter)

    process_state_stmt = select(
        ProductionProcessState.drawing_no,
        ProductionProcessState.po_no,
        ProductionProcessState.seq_no,
        ProductionProcessState.process_name,
        ProductionProcessState.is_completed,
    )
    if drawing_filter:
        process_state_stmt = process_state_stmt.where(ProductionProcessState.drawing_no == drawing_filter)
    if po_filter:
        process_state_stmt = process_state_stmt.where(ProductionProcessState.po_no == po_filter)
    if seq_filter:
        process_state_stmt = process_state_stmt.where(ProductionProcessState.seq_no == seq_filter)
    if process_filter:
        process_state_stmt = process_state_stmt.where(ProductionProcessState.process_name == process_filter)

    order_state_stmt = select(
        ProductionOrderState.drawing_no,
        ProductionOrderState.po_no,
        ProductionOrderState.seq_no,
        ProductionOrderState.is_completed,
    )
    if drawing_filter:
        order_state_stmt = order_state_stmt.where(ProductionOrderState.drawing_no == drawing_filter)
    if po_filter:
        order_state_stmt = order_state_stmt.where(ProductionOrderState.po_no == po_filter)
    if seq_filter:
        order_state_stmt = order_state_stmt.where(ProductionOrderState.seq_no == seq_filter)

    log_is_replenishment = or_(
        func.coalesce(ProductionLog.order_type, "").like("%补货%"),
        func.coalesce(ProductionLog.order_type, "").ilike("%replen%"),
    )
    log_report_day = func.date(ProductionLog.report_date).label("report_day")
    log_stmt = select(
        ProductionLog.drawing_no,
        ProductionLog.po_no,
        ProductionLog.seq_no,
        ProductionLog.process_name,
        ProductionLog.machine_name,
        log_report_day,
        func.sum(case((log_is_replenishment, 0), else_=ProductionLog.quantity)).label("normal_qty"),
        func.sum(case((log_is_replenishment, ProductionLog.quantity), else_=0)).label("replenishment_qty"),
        func.sum(ProductionLog.quantity).label("daily_qty"),
        func.bool_or(log_is_replenishment).label("has_replenishment"),
        func.sum(case((log_is_replenishment, 0.0), else_=_processing_time_sql(ProductionLog.processing_time))).label("normal_time"),
        func.max(func.coalesce(ProductionLog.processing_time, "")).label("processing_time"),
    )
    if drawing_filter:
        log_stmt = log_stmt.where(ProductionLog.drawing_no == drawing_filter)
    if po_filter:
        log_stmt = log_stmt.where(ProductionLog.po_no == po_filter)
    if seq_filter:
        log_stmt = log_stmt.where(ProductionLog.seq_no == seq_filter)
    if process_filter:
        log_stmt = log_stmt.where(ProductionLog.process_name == process_filter)
    if date_cutoff is not None:
        log_stmt = log_stmt.where(ProductionLog.report_date >= date_cutoff)
    log_stmt = log_stmt.group_by(
        ProductionLog.drawing_no,
        ProductionLog.po_no,
        ProductionLog.seq_no,
        ProductionLog.process_name,
        ProductionLog.machine_name,
        log_report_day,
    )

    outsourcing_record_day = func.date(OutsourcingRecord.record_date).label("record_day")
    outsourcing_stmt = select(
        OutsourcingRecord.drawing_no,
        OutsourcingRecord.po_no,
        OutsourcingRecord.seq_no,
        OutsourcingRecord.project_name,
        outsourcing_record_day,
        OutsourcingRecord.customer,
        func.sum(OutsourcingRecord.sent_qty).label("sent_qty"),
        func.sum(OutsourcingRecord.returned_qty).label("returned_qty"),
        func.sum(OutsourcingRecord.defect_qty).label("defect_qty"),
    )
    if drawing_filter:
        outsourcing_stmt = outsourcing_stmt.where(OutsourcingRecord.drawing_no == drawing_filter)
    if po_filter:
        outsourcing_stmt = outsourcing_stmt.where(OutsourcingRecord.po_no == po_filter)
    if seq_filter:
        outsourcing_stmt = outsourcing_stmt.where(OutsourcingRecord.seq_no == seq_filter)
    if date_cutoff is not None:
        outsourcing_stmt = outsourcing_stmt.where(OutsourcingRecord.record_date >= date_cutoff)
    outsourcing_stmt = outsourcing_stmt.group_by(
        OutsourcingRecord.drawing_no,
        OutsourcingRecord.po_no,
        OutsourcingRecord.seq_no,
        OutsourcingRecord.project_name,
        outsourcing_record_day,
        OutsourcingRecord.customer,
    )

    daily_report_stmt = select(DailyReport.summary).order_by(DailyReport.report_date.desc()).limit(1)

    # 顺序执行所有查询（保持稳定）
    order_res = await db.execute(order_stmt)
    process_state_res = await db.execute(process_state_stmt)
    order_state_res = await db.execute(order_state_stmt)
    log_res = await db.execute(log_stmt)
    outsourcing_res = await db.execute(outsourcing_stmt)
    daily_report_res = await db.execute(daily_report_stmt)

    order_qty_map: dict[tuple[str, str, str], int] = {}
    for drawing_value, po_value, seq_value, order_quantity in order_res.all():
        key = (_normalize_drawing_no(drawing_value), *po_seq_tuple(po_value, seq_value))
        order_qty_map[key] = order_qty_map.get(key, 0) + int(order_quantity or 0)

    process_state_map = {
        (_normalize_drawing_no(d_no), *po_seq_tuple(po, seq), _normalize_process_name(proc)): bool(is_completed)
        for d_no, po, seq, proc, is_completed in process_state_res.all()
    }

    order_state_map = {
        (_normalize_drawing_no(d_no), *po_seq_tuple(po, seq)): bool(is_completed)
        for d_no, po, seq, is_completed in order_state_res.all()
    }
    outsourcing_returned_map: dict[tuple[str, str, str], int] = {}
    outsourcing_process_sent_map: dict[tuple[str, str, str, str], int] = {}
    outsourcing_process_map: dict[tuple[str, str, str, str], int] = {}
    outsourcing_process_defect_map: dict[tuple[str, str, str, str], int] = {}
    outsourcing_process_supplier_map: dict[tuple[str, str, str, str], set[str]] = {}
    # 外协每日寄出明细: (drawing, po, seq, project) -> [(date_str, qty), ...]
    outsourcing_daily_detail: dict[tuple[str, str, str, str], list[tuple[str, int]]] = {}
    for d_no, po, seq, project_name, rec_date, customer, sent_qty, returned_qty, defect_qty in outsourcing_res.all():
        key = (_normalize_drawing_no(d_no), *po_seq_tuple(po, seq))
        sent_qty_int = int(sent_qty or 0)
        returned_qty_int = int(returned_qty or 0)
        defect_qty_int = int(defect_qty or 0)
        outsourcing_returned_map[key] = outsourcing_returned_map.get(key, 0) + returned_qty_int
        normalized_project = _normalize_process_name(project_name or "")
        if normalized_project:
            process_key = (*key, normalized_project)
            outsourcing_process_sent_map[process_key] = outsourcing_process_sent_map.get(process_key, 0) + sent_qty_int
            outsourcing_process_map[process_key] = outsourcing_process_map.get(process_key, 0) + returned_qty_int
            outsourcing_process_defect_map[process_key] = outsourcing_process_defect_map.get(process_key, 0) + defect_qty_int
            supplier = str(customer or "").strip()
            if supplier:
                outsourcing_process_supplier_map.setdefault(process_key, set()).add(supplier)
            # 记录带日期的明细
            date_str = rec_date.strftime("%Y-%m-%d") if rec_date else "未知日期"
            detail_list = outsourcing_daily_detail.setdefault(process_key, [])
            detail_list.append((date_str, sent_qty_int))

    replenishment_map: dict[tuple[str, str, str], int] = {}
    for summary in daily_report_res.scalars().all():
        replenishment_map.update(_parse_daily_report_replenishments(summary))

    grouped: dict[tuple[str, str, str, str], dict] = {}

    for (
        drawing_value,
        po_value,
        seq_value,
        process_value,
        machine_value,
        report_day,
        normal_qty,
        replenishment_qty,
        daily_qty,
        has_replenishment,
        normal_time,
        processing_time,
    ) in log_res.all():
        d_no = _normalize_drawing_no(drawing_value)
        p_no, s_no = po_seq_tuple(po_value, seq_value)
        proc = _normalize_process_name(process_value)
        order_key = (d_no, p_no, s_no)
        order_manual_completed = bool(order_state_map.get(order_key, False))

        if order_manual_completed and not include_completed_orders:
            continue

        key = (d_no, p_no, s_no, proc)
        if key not in grouped:
            order_qty = int(order_qty_map.get(order_key, 0) or 0)
            grouped[key] = {
                "drawing_no": d_no,
                "po_no": p_no,
                "seq_no": s_no,
                "process_name": proc,
                "normal_qty": 0,
                "replenishment_qty": 0,
                "order_qty": order_qty,
                "machines_data": {},
                "machine_daily_qty": {},
                "process_manual_completed": bool(process_state_map.get(key, False)),
                "order_manual_completed": order_manual_completed,
            }

        group = grouped[key]
        normal_qty_int = int(normal_qty or 0)
        replenishment_qty_int = int(replenishment_qty or 0)
        daily_qty_int = int(daily_qty or 0)
        group["normal_qty"] += normal_qty_int
        group["replenishment_qty"] += replenishment_qty_int

        machine_name = (machine_value or "未知机床").strip() or "未知机床"
        if normal_qty_int:
            machine_data = group["machines_data"].setdefault(machine_name, {"qty": 0, "time": 0.0})
            machine_data["qty"] += normal_qty_int
            machine_data["time"] += float(normal_time or 0)

        report_day_str = report_day.strftime("%Y-%m-%d") if report_day else "未知日期"
        daily_map = group["machine_daily_qty"].setdefault(machine_name, {})
        if report_day_str not in daily_map:
            daily_map[report_day_str] = {"qty": 0, "time": "", "has_replenishment": False}

        daily_map[report_day_str]["qty"] += daily_qty_int
        if has_replenishment:
            daily_map[report_day_str]["has_replenishment"] = True

        current_time_str = (processing_time or "").strip()
        if current_time_str:
            daily_map[report_day_str]["time"] = current_time_str

    # 注入外协记录作为对应的实际工序
    outsourcing_process_keys = set(outsourcing_process_sent_map) | set(outsourcing_process_map) | set(outsourcing_process_defect_map) | set(outsourcing_process_supplier_map)
    for d_no, p_no, s_no, project_name in outsourcing_process_keys:
        proc = _normalize_process_name(project_name)
        if not proc:
            continue
        order_key = (d_no, p_no, s_no)
        order_manual_completed = bool(order_state_map.get(order_key, False))
        if order_manual_completed and not include_completed_orders:
            continue

        key = (d_no, p_no, s_no, proc)
        if key not in grouped:
            order_qty = int(order_qty_map.get(order_key, 0) or 0)
            grouped[key] = {
                "drawing_no": d_no,
                "po_no": p_no,
                "seq_no": s_no,
                "process_name": proc,
                "normal_qty": 0,
                "replenishment_qty": 0,
                "order_qty": order_qty,
                "machines_data": {},
                "machine_daily_qty": {},
                "process_manual_completed": bool(process_state_map.get(key, False)),
                "order_manual_completed": order_manual_completed,
            }

        group = grouped[key]
        qty = int(outsourcing_process_map.get((d_no, p_no, s_no, project_name), 0) or 0)
        group["normal_qty"] += qty

        machine_name = "外协"
        machine_data = group["machines_data"].setdefault(machine_name, {"qty": 0, "time": 0.0})
        machine_data["qty"] += qty

        daily_map = group["machine_daily_qty"].setdefault(machine_name, {})
        detail_key = (d_no, p_no, s_no, project_name)
        detail_records = outsourcing_daily_detail.get(detail_key, [])
        if detail_records:
            for date_str, day_qty in detail_records:
                if date_str not in daily_map:
                    daily_map[date_str] = {"qty": 0, "time": "", "has_replenishment": False}
                daily_map[date_str]["qty"] += day_qty

    results = []
    for value in grouped.values():
        total_daily_output = 0.0
        for machine_data in value["machines_data"].values():
            if machine_data["time"] > 0:
                hourly_rate = machine_data["qty"] / machine_data["time"]
                total_daily_output += hourly_rate * 10.0

        machine_daily_output = []
        for machine_name, daily_map in value["machine_daily_qty"].items():
            day_items = []
            machine_total = 0
            for day, day_info in sorted(daily_map.items(), reverse=True):
                qty_int = int(day_info["qty"] or 0)
                machine_total += qty_int
                # 格式化时间，去掉空格
                time_val = (day_info.get("time") or "").replace(" ", "").upper().replace("H", "")
                formatted_time = ""
                if time_val:
                    try:
                        # 尝试转换为浮点数并检查是否为整数
                        f_time = float(time_val)
                        if f_time == int(f_time):
                            formatted_time = str(int(f_time))
                        else:
                            formatted_time = str(f_time)
                        formatted_time += "H"
                    except:
                        # 如果不是纯数字（比如带单位但不是H），保持原样加H或者保留原样
                        formatted_time = time_val + "H"
                
                day_items.append({
                    "date": day,
                    "quantity": qty_int,
                    "time": formatted_time,
                    "display": f"{qty_int}/{formatted_time}" if formatted_time else str(qty_int),
                    "has_replenishment": bool(day_info.get("has_replenishment", False)),
                })
            machine_daily_output.append(
                {
                    "machine_name": machine_name,
                    "total_qty": machine_total,
                    "days": day_items,
                }
            )

        order_key = (value["drawing_no"], value["po_no"], value["seq_no"])
        total_outsourcing_returned_qty = outsourcing_returned_map.get(order_key, 0)
        sandblasting_returned_qty = outsourcing_process_map.get((*order_key, "喷砂"), 0)
        anodizing_returned_qty = outsourcing_process_map.get((*order_key, "电镀"), 0)
        outsourcing_process_key = (*order_key, value["process_name"])
        replenishment_qty = int(replenishment_map.get(order_key, 0) or 0)
        normal_order_qty = max(0, int(value["order_qty"] or 0) - replenishment_qty)
        normal_target_qty = int(normal_order_qty * 1.1)

        item_order_qty = int(value.get("normal_qty", 0) or 0)
        item_target_qty = normal_target_qty

        if value["process_manual_completed"]:
            eta = "手动完成"
            eta_days = 0.0
        elif item_target_qty > 0 and item_order_qty >= item_target_qty:
            eta = "已完成"
            eta_days = 0.0
        elif item_target_qty > 0 and total_daily_output > 0:
            remaining_qty = max(0, item_target_qty - item_order_qty)
            eta_days = remaining_qty / total_daily_output
            eta = f"{eta_days:.1f} 天"
        elif item_target_qty == 0:
            eta = "无订单基数"
        else:
            eta = "进度不足以评估"

        progress_pct = 0
        if item_target_qty > 0:
            progress_pct = 100 if item_order_qty >= item_target_qty else min(100, int((item_order_qty / item_target_qty) * 100))

        results.append(
            {
                "drawing_no": value["drawing_no"],
                "po_no": value["po_no"],
                "seq_no": value["seq_no"],
                "process_name": value["process_name"],
                "machine_names": " / ".join(sorted(value["machines_data"].keys())),
                "total_qty": item_order_qty,
                "order_qty": item_order_qty,
                "target_qty": item_target_qty,
                "normal_order_qty": normal_order_qty,
                "normal_target_qty": normal_target_qty,
                "replenishment_qty": max(replenishment_qty, int(value.get("replenishment_qty", 0) or 0)),
                "progress_pct": progress_pct,
                "eta": eta,
                "eta_days": eta_days,
                "machine_daily_output": machine_daily_output,
                "process_manual_completed": bool(value["process_manual_completed"]),
                "is_outsourcing_item": "外协" in value["machines_data"],
                "order_manual_completed": bool(value["order_manual_completed"]),
                "outsourcing_returned_qty": total_outsourcing_returned_qty,
                "outsourcing_process_sent_qty": outsourcing_process_sent_map.get(outsourcing_process_key, 0),
                "outsourcing_process_returned_qty": outsourcing_process_map.get(outsourcing_process_key, 0),
                "outsourcing_process_defect_qty": outsourcing_process_defect_map.get(outsourcing_process_key, 0),
                "outsourcing_process_supplier": " / ".join(sorted(outsourcing_process_supplier_map.get(outsourcing_process_key, set()))),
                "sandblasting_returned_qty": sandblasting_returned_qty,
                "anodizing_returned_qty": anodizing_returned_qty,
            }
        )

    results.sort(
        key=lambda item: (
            str(item.get("drawing_no") or ""),
            str(item.get("po_no") or ""),
            str(item.get("seq_no") or ""),
            str(item.get("process_name") or ""),
        )
    )
    payload = {"code": 0, "data": {"list": results}}
    AppCaches.progress.set(cache_key, payload)
    return payload


@router.put("/process-state", summary="更新工序手动完成状态")
async def update_process_state(data: ProcessStateUpdate, db: AsyncSession = Depends(get_db)):
    drawing_no = _normalize_drawing_no(data.drawing_no)
    if not drawing_no:
        raise HTTPException(status_code=400, detail="drawing_no 不能为空")

    po_no, seq_no = po_seq_tuple(data.po_no, data.seq_no)
    process_name = _normalize_process_name(data.process_name)

    stmt = select(ProductionProcessState).where(
        ProductionProcessState.drawing_no == drawing_no,
        ProductionProcessState.po_no == po_no,
        ProductionProcessState.seq_no == seq_no,
        ProductionProcessState.process_name == process_name,
    )
    result = await db.execute(stmt)
    state = result.scalar_one_or_none()

    if state is None:
        state = ProductionProcessState(
            drawing_no=drawing_no,
            po_no=po_no,
            seq_no=seq_no,
            process_name=process_name,
        )
        db.add(state)

    state.is_completed = bool(data.is_completed)
    state.completed_at = datetime.now() if state.is_completed else None
    await db.commit()
    invalidate_production_data()
    return {"code": 0, "message": "工序状态已更新"}


@router.put("/order-state", summary="更新订单手动完成状态")
async def update_order_state(data: OrderStateUpdate, db: AsyncSession = Depends(get_db)):
    drawing_no = _normalize_drawing_no(data.drawing_no)
    if not drawing_no:
        raise HTTPException(status_code=400, detail="drawing_no 不能为空")

    po_no, seq_no = po_seq_tuple(data.po_no, data.seq_no)
    stmt = select(ProductionOrderState).where(
        ProductionOrderState.drawing_no == drawing_no,
        ProductionOrderState.po_no == po_no,
        ProductionOrderState.seq_no == seq_no,
    )
    result = await db.execute(stmt)
    state = result.scalar_one_or_none()

    if state is None:
        state = ProductionOrderState(
            drawing_no=drawing_no,
            po_no=po_no,
            seq_no=seq_no,
        )
        db.add(state)

    state.is_completed = bool(data.is_completed)
    state.completed_at = datetime.now() if state.is_completed else None
    await db.commit()
    invalidate_production_data()
    return {"code": 0, "message": "订单状态已更新"}
