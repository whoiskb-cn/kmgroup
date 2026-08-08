# -*- coding: utf-8 -*-
import asyncio
from datetime import datetime, timedelta
from typing import Optional
import io
import urllib.parse

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app_caches import AppCaches, invalidate_shipment_data
from audit_service import MODULE_SHIPMENT, current_username, record_operation
from database import AsyncSessionLocal, get_db


async def _shipment_aggregate(start: datetime, end: datetime) -> tuple[int, float]:
    """独立 session 执行单段统计，便于 asyncio.gather 真正并行。"""
    async with AsyncSessionLocal() as session:
        res = await session.execute(
            select(
                func.sum(Shipment.quantity).label("total_qty"),
                func.sum(Shipment.quantity * Product.unit_price).label("total_val"),
            )
            .outerjoin(Product, Shipment.product_id == Product.id)
            .where(Shipment.shipment_date >= start, Shipment.shipment_date <= end)
        )
        row = res.one()
        return int(row.total_qty or 0), float(row.total_val or 0)
from import_utils import read_upload_table
from models import InventoryItem, Order, Product, Shipment
from product_service import ensure_products_by_drawing
from seq_utils import normalize_po_no, normalize_seq_no, po_seq_tuple
from wechat_runtime import send_wechat_notification

router = APIRouter(prefix="/shipments", tags=["出货记录"])


class ShipmentCreate(BaseModel):
    shipment_date: str
    drawing_no: str
    po_no: Optional[str] = None
    seq_no: Optional[str] = None
    quantity: int


def _first_non_empty(row, keys: list[str]):
    for key in keys:
        if key in row:
            value = row.get(key)
            if value is not None and str(value).strip() != "":
                return value
    return None


def _inventory_shortage_detail(drawing_no: str, available_qty: int, request_qty: int) -> str:
    return f"库存不足：{drawing_no} 当前可出货库存 {available_qty} pcs，申请出货 {request_qty} pcs"


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    month_index = year * 12 + (month - 1) + delta
    new_year = month_index // 12
    new_month = month_index % 12 + 1
    return new_year, new_month


@router.get("/", summary="获取出货列表")
async def list_shipments(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    drawing_no: Optional[str] = None,
    page: int = 1,
    page_size: int = 100,
    db: AsyncSession = Depends(get_db),
):
    query = select(Shipment, Product).outerjoin(Product, Shipment.product_id == Product.id)
    count_query = select(func.count()).select_from(Shipment)
    if drawing_no:
        count_query = count_query.join(Product, Shipment.product_id == Product.id)

    if start_date:
        try:
            s_date = datetime.strptime(start_date, "%Y-%m-%d")
            query = query.where(Shipment.shipment_date >= s_date)
            count_query = count_query.where(Shipment.shipment_date >= s_date)
        except ValueError:
            pass

    if end_date:
        try:
            e_date = datetime.strptime(end_date, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            query = query.where(Shipment.shipment_date <= e_date)
            count_query = count_query.where(Shipment.shipment_date <= e_date)
        except ValueError:
            pass

    if drawing_no:
        query = query.where(Product.drawing_no.ilike(f"%{drawing_no}%"))
        count_query = count_query.where(Product.drawing_no.ilike(f"%{drawing_no}%"))

    total = int((await db.execute(count_query)).scalar() or 0)
    query = query.order_by(Shipment.shipment_date.desc()).offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    rows = result.all()

    response_list = []
    total_quantity = 0
    for s, p in rows:
        total_quantity += int(s.quantity or 0)
        response_list.append(
            {
                "id": s.id,
                "shipment_date": s.shipment_date.strftime("%Y-%m-%d %H:%M"),
                "drawing_no": p.drawing_no if p else "-",
                "po_no": s.po_no or "-",
                "seq_no": normalize_seq_no(s.seq_no) or "-",
                "customer": s.customer or (p.category if p else "-"),
                "quantity": s.quantity,
                "unit_price": float(p.unit_price or 0) if p else 0,
                "total_value": round(float(s.quantity or 0) * float(p.unit_price or 0), 2) if p else 0,
            }
        )

    return {
        "code": 0,
        "data": {
            "list": response_list,
            "total_quantity": total_quantity,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": (total + page_size - 1) // page_size if total else 0,
            },
        },
    }


@router.get("/stats", summary="获取出货统计（含本年度、本期、上期）")
async def get_shipment_stats(db: AsyncSession = Depends(get_db)):
    now = datetime.now()
    year_start = datetime(now.year, 1, 1, 0, 0, 0)
    year_end = datetime(now.year, 12, 31, 23, 59, 59)

    # 统计周期使用每月 25~次月24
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

    cache_key = (
        "stats",
        current_start.strftime("%Y-%m-%d"),
        current_end.strftime("%Y-%m-%d"),
    )
    cache_hit, cached_payload = AppCaches.shipment_stats.get(cache_key)
    if cache_hit:
        return cached_payload

    # 3 段聚合并发执行，各自独立连接
    (current_period_total, current_period_value), \
    (last_period_total, last_period_value), \
    (current_year_total, current_year_value) = await asyncio.gather(
        _shipment_aggregate(current_start, current_end),
        _shipment_aggregate(last_start, last_end),
        _shipment_aggregate(year_start, year_end),
    )

    payload = {
        "code": 0,
        "data": {
            "current_year_total": current_year_total,
            "current_year_value": round(current_year_value, 2),
            "current_year_start": year_start.strftime("%Y-%m-%d"),
            "current_year_end": year_end.strftime("%Y-%m-%d"),
            "current_period_total": current_period_total,
            "current_period_value": round(current_period_value, 2),
            "last_period_total": last_period_total,
            "last_period_value": round(last_period_value, 2),
            "current_period_start": current_start.strftime("%Y-%m-%d"),
            "current_period_end": current_end.strftime("%Y-%m-%d"),
            "last_period_start": last_start.strftime("%Y-%m-%d"),
            "last_period_end": last_end.strftime("%Y-%m-%d"),
            "current_month": current_period_total,
            "last_month": last_period_total,
        },
    }
    AppCaches.shipment_stats.set(cache_key, payload)
    return payload


@router.get("/orders-by-drawing", summary="根据图号获取可用 PO 和序号")
async def get_orders_by_drawing(drawing_no: str, db: AsyncSession = Depends(get_db)):
    if not drawing_no:
        return {"code": 0, "data": []}

    query = (
        select(Order.product_id, Order.po_no, Order.seq_no, func.sum(Order.order_quantity).label("total_ordered"))
        .join(Product, Order.product_id == Product.id)
        .where(Product.drawing_no == drawing_no.strip())
        .where(Order.po_no.isnot(None))
        .group_by(Order.product_id, Order.po_no, Order.seq_no)
    )
    res = await db.execute(query)
    orders = res.all()
    if not orders:
        return {"code": 0, "data": []}

    product_id = orders[0].product_id
    s_query = (
        select(Shipment.po_no, Shipment.seq_no, func.sum(Shipment.quantity).label("shipped_qty"))
        .where(Shipment.product_id == product_id)
        .group_by(Shipment.po_no, Shipment.seq_no)
    )
    s_res = await db.execute(s_query)
    shipments_agg = {}
    for row in s_res.all():
        shipments_agg[po_seq_tuple(row.po_no, row.seq_no)] = int(row.shipped_qty or 0)

    options = []
    for row in orders:
        if not row.po_no:
            continue
        key = po_seq_tuple(row.po_no, row.seq_no)
        shipped = shipments_agg.get(key, 0)
        if shipped < int(row.total_ordered or 0):
            options.append({"po_no": row.po_no, "seq_no": normalize_seq_no(row.seq_no) or ""})

    return {"code": 0, "data": options}


@router.post("/", summary="新增出货记录")
async def create_shipment(request: Request, data: ShipmentCreate, db: AsyncSession = Depends(get_db)):
    drawing_no = (data.drawing_no or "").strip()
    if not drawing_no:
        raise HTTPException(status_code=400, detail="产品图号不能为空")
    if int(data.quantity or 0) <= 0:
        raise HTTPException(status_code=400, detail="出货数量必须大于 0")

    result = await db.execute(select(Product).where(Product.drawing_no == drawing_no))
    prod = result.scalars().first()
    if not prod:
        raise HTTPException(status_code=404, detail="产品库中未找到该图号，请先创建产品档案")

    s_date = datetime.now()
    raw_date = (data.shipment_date or "").replace("T", " ").strip()
    if raw_date:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                s_date = datetime.strptime(raw_date, fmt)
                break
            except ValueError:
                continue

    normalized_po = normalize_po_no(data.po_no)
    normalized_seq = normalize_seq_no(data.seq_no)

    inv_res = await db.execute(select(InventoryItem).where(InventoryItem.product_id == prod.id))
    inv = inv_res.scalars().first()
    before_qty = int(inv.quantity or 0) if inv else 0
    request_qty = int(data.quantity)
    if before_qty < request_qty:
        raise HTTPException(status_code=400, detail=_inventory_shortage_detail(drawing_no, before_qty, request_qty))
    after_qty = before_qty - request_qty

    db.add(
        Shipment(
            shipment_date=s_date,
            po_no=normalized_po,
            seq_no=normalized_seq,
            product_id=prod.id,
            quantity=int(data.quantity),
            customer=prod.category,
        )
    )

    inv.quantity = after_qty

    actor = current_username(request)
    await record_operation(
        db,
        request=request,
        module=MODULE_SHIPMENT,
        action_type="出货",
        content=f"{actor}仓库出货 {drawing_no} PO {normalized_po or '-'} 序号 {normalized_seq or '-'} 出货数量 {int(data.quantity)} 库存数量 {before_qty}-{int(data.quantity)} 剩余库存 {after_qty}",
    )

    await db.commit()
    invalidate_shipment_data()

    msg = (
        "出货通知\n"
        f"图号: {drawing_no}\n"
        f"PO: {normalized_po or '-'}\n"
        f"序号: {normalized_seq or '-'}\n"
        f"出货数量: {int(data.quantity)}\n"
        "当前库存已自动扣减。"
    )
    await send_wechat_notification(msg)

    return {"code": 0, "message": "出货记录已保存"}


@router.delete("/{shipment_id}", summary="删除出货记录")
async def delete_shipment(shipment_id: int, request: Request, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Shipment, Product).join(Product, Product.id == Shipment.product_id).where(Shipment.id == shipment_id))
    row = result.one_or_none()
    shipment = row[0] if row else None
    prod = row[1] if row else None
    if not shipment:
        raise HTTPException(status_code=404, detail="未找到该出货记录")

    inv_res = await db.execute(select(InventoryItem).where(InventoryItem.product_id == shipment.product_id))
    inv = inv_res.scalars().first()
    if inv:
        inv.quantity = int(inv.quantity or 0) + int(shipment.quantity or 0)

    actor = current_username(request)
    await record_operation(
        db,
        request=request,
        module=MODULE_SHIPMENT,
        action_type="删除",
        content=f"{actor}删除了出货记录 {prod.drawing_no if prod else '-'} PO {shipment.po_no or '-'} 序号 {shipment.seq_no or '-'} 出货数量 {int(shipment.quantity or 0)} 库存已回退",
    )
    await db.delete(shipment)
    await db.commit()
    invalidate_shipment_data()
    return {"code": 0, "message": "记录已删除，库存已回退"}


@router.put("/{shipment_id}", summary="修改出货记录")
async def update_shipment(shipment_id: int, request: Request, data: ShipmentCreate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Shipment, Product).join(Product, Product.id == Shipment.product_id).where(Shipment.id == shipment_id))
    row = result.one_or_none()
    shipment = row[0] if row else None
    old_prod = row[1] if row else None
    if not shipment:
        raise HTTPException(status_code=404, detail="未找到该出货记录")
    old_po = shipment.po_no or ""
    old_seq = shipment.seq_no or ""
    old_qty = int(shipment.quantity or 0)

    drawing_no = (data.drawing_no or "").strip()
    prod_res = await db.execute(select(Product).where(Product.drawing_no == drawing_no))
    prod = prod_res.scalars().first()
    if not prod:
        raise HTTPException(status_code=404, detail="产品库中未找到该图号")
    new_qty = int(data.quantity or 0)
    if new_qty <= 0:
        raise HTTPException(status_code=400, detail="出货数量必须大于 0")

    if shipment.product_id == prod.id:
        inv_res = await db.execute(select(InventoryItem).where(InventoryItem.product_id == prod.id))
        inv = inv_res.scalars().first()
        available_qty = (int(inv.quantity or 0) if inv else 0) + int(shipment.quantity or 0)
        if available_qty < new_qty:
            raise HTTPException(status_code=400, detail=_inventory_shortage_detail(drawing_no, available_qty, new_qty))
        if inv:
            inv.quantity = available_qty - new_qty
    else:
        new_inv_res = await db.execute(select(InventoryItem).where(InventoryItem.product_id == prod.id))
        new_inv = new_inv_res.scalars().first()
        available_qty = int(new_inv.quantity or 0) if new_inv else 0
        if available_qty < new_qty:
            raise HTTPException(status_code=400, detail=_inventory_shortage_detail(drawing_no, available_qty, new_qty))

        old_inv_res = await db.execute(select(InventoryItem).where(InventoryItem.product_id == shipment.product_id))
        old_inv = old_inv_res.scalars().first()
        if old_inv:
            old_inv.quantity = int(old_inv.quantity or 0) + int(shipment.quantity or 0)
        if new_inv:
            new_inv.quantity = available_qty - new_qty

    s_date = shipment.shipment_date
    raw_date = (data.shipment_date or "").replace("T", " ").strip()
    if raw_date:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                s_date = datetime.strptime(raw_date, fmt)
                break
            except ValueError:
                continue

    shipment.shipment_date = s_date
    shipment.po_no = normalize_po_no(data.po_no)
    shipment.seq_no = normalize_seq_no(data.seq_no)
    shipment.product_id = prod.id
    shipment.quantity = new_qty
    shipment.customer = prod.category

    actor = current_username(request)
    await record_operation(
        db,
        request=request,
        module=MODULE_SHIPMENT,
        action_type="修改",
        content=f"{actor}修改了出货记录 {old_prod.drawing_no if old_prod else '-'} PO {old_po or '-'} 序号 {old_seq or '-'} 出货数量 {old_qty} 改为了 {drawing_no} PO {shipment.po_no or '-'} 序号 {shipment.seq_no or '-'} 出货数量 {int(shipment.quantity or 0)}",
    )
    await db.commit()
    invalidate_shipment_data()
    return {"code": 0, "message": "记录已更新"}


@router.post("/batch-import", summary="批量导入出货记录")
async def import_shipments(request: Request, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    try:
        df = await read_upload_table(file)
        if "产品图号" not in df.columns:
            raise HTTPException(status_code=400, detail="文件必须包含“产品图号”列")

        drawing_nos = {
            str(_first_non_empty(row, ["产品图号"]) or "").strip()
            for _, row in df.iterrows()
            if str(_first_non_empty(row, ["产品图号"]) or "").strip().lower() not in {"", "none", "nan"}
        }
        product_map = await ensure_products_by_drawing(db, drawing_nos)

        product_ids = [prod.id for prod in product_map.values() if getattr(prod, "id", None)]
        inventory_map = {}
        if product_ids:
            inv_res = await db.execute(select(InventoryItem).where(InventoryItem.product_id.in_(product_ids)))
            inventory_map = {inv.product_id: inv for inv in inv_res.scalars().all()}

        count = 0
        for row_index, row in df.iterrows():
            d_no = str(_first_non_empty(row, ["产品图号"]) or "").strip()
            if not d_no or d_no.lower() in ["none", "nan"]:
                continue

            po_raw = _first_non_empty(row, ["PO号", "PO", "po_no"])
            seq_raw = _first_non_empty(row, ["序号", "seq_no"])
            qty_raw = _first_non_empty(row, ["出货数量", "数量", "shipment_quantity"])
            date_raw = _first_non_empty(row, ["出货日期", "shipment_date", "日期"])

            po = normalize_po_no(po_raw)
            seq = normalize_seq_no(seq_raw)
            try:
                qty = int(qty_raw or 0)
            except Exception:
                qty = 0
            if qty <= 0:
                continue

            prod = product_map.get(d_no)
            if not prod:
                continue

            inv = inventory_map.get(prod.id)
            available_qty = int(inv.quantity or 0) if inv else 0
            if available_qty < qty:
                raise HTTPException(
                    status_code=400,
                    detail=f"第 {row_index + 2} 行{_inventory_shortage_detail(d_no, available_qty, qty)}",
                )

            try:
                s_date = pd.to_datetime(str(date_raw)).to_pydatetime() if date_raw else datetime.now()
            except Exception:
                s_date = datetime.now()

            db.add(
                Shipment(
                    shipment_date=s_date,
                    po_no=po,
                    seq_no=seq,
                    product_id=prod.id,
                    quantity=qty,
                    customer=prod.category,
                )
            )

            inv.quantity = available_qty - qty

            count += 1

        actor = current_username(request)
        await record_operation(
            db,
            request=request,
            module=MODULE_SHIPMENT,
            action_type="批量上传",
            content=f"{actor}批量上传了出货记录，共 {count} 条",
        )
        await db.commit()
        invalidate_shipment_data()
        await send_wechat_notification(
            f"批量出货导入通知\n系统已成功导入 {count} 条出货记录，库存已同步更新。"
        )
        return {"code": 0, "msg": f"成功导入 {count} 条出货记录"}
    except HTTPException:
        await db.rollback()
        raise
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"导入失败: {str(e)}")


@router.get("/template", summary="下载出货导入模板")
async def get_template():
    columns = ["出货日期", "产品图号", "PO号", "序号", "出货数量"]
    example_data = [[datetime.now().strftime("%Y-%m-%d"), "1M15E53603", "PO20240311", "010", 500]]
    df = pd.DataFrame(example_data, columns=columns)

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="出货导入模板")
    output.seek(0)

    filename = "出货管理批量导入模板.xlsx"
    encoded_filename = urllib.parse.quote(filename)
    headers = {
        "Content-Disposition": f"attachment; filename=\"{encoded_filename}\"; filename*=UTF-8''{encoded_filename}"
    }
    return StreamingResponse(
        output,
        headers=headers,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
