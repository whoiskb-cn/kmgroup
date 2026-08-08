# -*- coding: utf-8 -*-
from fastapi import APIRouter, Depends, Query, HTTPException, UploadFile, File, Request
from fastapi.responses import StreamingResponse
from datetime import date, datetime
import io
import re
import uuid
import urllib.parse
from typing import Optional

import pandas as pd
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app_caches import invalidate_order_data
from audit_service import MODULE_ORDER, current_username, record_operation
from database import get_db
from import_utils import read_upload_table
from models import InventoryItem, MaterialInventoryItem, Order, Product, ProductionLog, Shipment
from product_service import ensure_products_by_drawing
from seq_utils import normalize_po_no, normalize_seq_no, po_seq_tuple
from wechat_runtime import send_wechat_notification

router = APIRouter(prefix="/orders", tags=["订单管理"])


class OrderCreate(BaseModel):
    drawing_no: str
    po_no: Optional[str] = None
    seq_no: Optional[str] = None
    order_quantity: int = 0
    delivery_date: Optional[str] = None


class OrderUpdate(BaseModel):
    po_no: Optional[str] = None
    seq_no: Optional[str] = None
    order_quantity: Optional[int] = None
    delivery_date: Optional[str] = None


def calc_material(order_quantity: int, can_produce: str) -> str:
    if not order_quantity or not can_produce:
        return "0.00 M"

    match = re.search(r"(\d+(\.\d+)?)", str(can_produce))
    if not match:
        return "0.00 M"

    capability = float(match.group(1))
    if capability <= 0:
        return "0.00 M"

    result = (order_quantity * 1.1) / capability * 2.5
    return f"{result:.2f} M"


def _format_spec_number(value: str) -> str:
    try:
        num = float(value)
    except Exception:
        return value
    return str(int(num)) if num.is_integer() else f"{num:.3f}".rstrip("0").rstrip(".")


def material_stock_key(material_spec: str | None) -> str | None:
    values = re.findall(r"\d+(?:\.\d+)?", str(material_spec or ""))
    if len(values) < 2:
        return None
    return f"{_format_spec_number(values[-2])}X{_format_spec_number(values[-1])}"


def parse_capability(can_produce: str | None) -> float:
    match = re.search(r"(\d+(?:\.\d+)?)", str(can_produce or ""))
    if not match:
        return 0
    try:
        return float(match.group(1))
    except Exception:
        return 0


def parse_delivery_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass

    raw = str(value).strip()
    if not raw or raw.lower() in {"none", "nan", "nat", "-"}:
        return None

    raw = raw.replace("/", "-").replace(".", "-")
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except ValueError:
        try:
            return pd.to_datetime(raw).date()
        except Exception:
            raise HTTPException(status_code=400, detail=f"交货日期格式不正确: {value}")


def _first_non_empty(row, keys: list[str]):
    for key in keys:
        if key in row:
            value = row.get(key)
            if value is not None and str(value).strip() != "":
                return value
    return None


@router.get("/", summary="获取订单列表")
async def list_orders(
    q: str = Query("", description="搜索图号或 PO"),
    status: str = Query("all", description="过滤状态: all/completed/pending/producing"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(200, ge=1, le=1000, description="每页条数"),
    db: AsyncSession = Depends(get_db),
):
    # 先查询所有订单及其关联产品
    stmt = (
        select(Order, Product, InventoryItem.quantity.label("inventory_qty"))
        .outerjoin(Product, Order.product_id == Product.id)
        .outerjoin(InventoryItem, InventoryItem.product_id == Order.product_id)
    )

    query_text = q.lower().strip()
    if query_text:
        text_filter = or_(
            Order.po_no.ilike(f"%{query_text}%"),
            Product.drawing_no.ilike(f"%{query_text}%"),
        )
        stmt = stmt.where(text_filter)

    stmt = stmt.order_by(Order.updated_at.desc())

    rows = (await db.execute(stmt)).all()

    product_material_keys = {
        material_stock_key(product.material_spec)
        for _, product, _ in rows
        if product and product.material_spec
    }
    product_material_keys = {key for key in product_material_keys if key}

    material_inventory_map = {}
    if product_material_keys:
        material_rows = (await db.execute(select(MaterialInventoryItem))).scalars().all()
        for material in material_rows:
            key = material_stock_key(material.material_spec)
            if key in product_material_keys:
                material_inventory_map[key] = material_inventory_map.get(key, 0) + int(material.remaining_qty or 0)

    # 收集当前页订单 key，只汇总当前页需要的数据，避免按产品扫描大量历史记录
    current_order_keys = {
        (order.product_id, normalize_po_no(order.po_no) or "", normalize_seq_no(order.seq_no) or "")
        for order, _, _ in rows
        if order.product_id
    }
    order_product_ids = list({key[0] for key in current_order_keys})
    order_po_seq_pairs = {(key[1], key[2]) for key in current_order_keys}

    # 批量查询出货记录（按产品+po+seq汇总）
    shipments_map = {}  # (product_id, po_no, seq_no) -> shipped_qty
    if order_product_ids and order_po_seq_pairs:
        po_seq_filter = or_(
            *[
                (func.coalesce(Shipment.po_no, "") == po_no)
                & (func.coalesce(Shipment.seq_no, "") == seq_no)
                for po_no, seq_no in order_po_seq_pairs
            ]
        )
        ship_stmt = (
            select(
                Shipment.product_id,
                func.coalesce(Shipment.po_no, "").label("po_no"),
                func.coalesce(Shipment.seq_no, "").label("seq_no"),
                func.sum(Shipment.quantity).label("shipped_qty"),
            )
            .where(Shipment.product_id.in_(order_product_ids), po_seq_filter)
            .group_by(
                Shipment.product_id,
                Shipment.po_no,
                Shipment.seq_no,
            )
        )
        ship_res = await db.execute(ship_stmt)
        for row in ship_res.all():
            shipments_map[(row.product_id, row.po_no, row.seq_no)] = int(row.shipped_qty or 0)

    # 批量查询生产记录
    prod_logs_exist = set()
    if order_product_ids and order_po_seq_pairs:
        log_po_seq_filter = or_(
            *[
                (func.coalesce(ProductionLog.po_no, "") == po_no)
                & (func.coalesce(ProductionLog.seq_no, "") == seq_no)
                for po_no, seq_no in order_po_seq_pairs
            ]
        )
        prod_stmt = (
            select(
                ProductionLog.product_id,
                func.coalesce(ProductionLog.po_no, "").label("po_no"),
                func.coalesce(ProductionLog.seq_no, "").label("seq_no"),
            )
            .where(ProductionLog.product_id.in_(order_product_ids), log_po_seq_filter)
            .group_by(
                ProductionLog.product_id,
                ProductionLog.po_no,
                ProductionLog.seq_no,
            )
        )
        prod_res = await db.execute(prod_stmt)
        for row in prod_res.all():
            prod_logs_exist.add((row.product_id, row.po_no, row.seq_no))

    response_list = []
    for order, product, inventory_qty in rows:
        order_qty = int(order.order_quantity or 0)

        norm_po = normalize_po_no(order.po_no) or ""
        norm_seq = normalize_seq_no(order.seq_no) or ""
        shipped_qty = shipments_map.get((order.product_id, norm_po, norm_seq), 0)
        has_production = (order.product_id, norm_po, norm_seq) in prod_logs_exist if order.product_id else False

        is_completed = order_qty > 0 and shipped_qty >= order_qty

        # 三种状态
        if is_completed:
            order_status = "订单已完成"
        elif has_production:
            order_status = "车间生产中"
        else:
            order_status = "订单待处理"

        # 按状态过滤
        if status != "all":
            if status == "completed" and order_status != "订单已完成":
                continue
            elif status == "pending" and order_status != "订单待处理":
                continue
            elif status == "producing" and order_status != "车间生产中":
                continue

        capability = product.can_produce_2_5m if product else ""
        material_key = material_stock_key(product.material_spec if product else None)
        material_inventory_qty = material_inventory_map.get(material_key) if material_key else None
        capability_qty = parse_capability(capability)
        producible_qty = (
            int(capability_qty * material_inventory_qty)
            if material_inventory_qty is not None and capability_qty > 0
            else 0
        )
        response_list.append(
            {
                "id": order.id,
                "order_no": order.order_no,
                "po_no": order.po_no or "-",
                "seq_no": normalize_seq_no(order.seq_no) or "-",
                "order_quantity": order_qty,
                "drawing_no": product.drawing_no if product else "-",
                "material_spec": product.material_spec if product else "-",
                "material_inventory_spec": material_key,
                "material_inventory_qty": material_inventory_qty,
                "material_inventory_status": "库存不足" if not material_inventory_qty else str(material_inventory_qty),
                "can_produce": capability,
                "producible_qty": producible_qty,
                "material_calc": calc_material(order_qty, capability),
                "inventory_qty": int(inventory_qty or 0),
                "shipped_qty": shipped_qty,
                "pending_qty": max(order_qty - shipped_qty, 0),
                "delivery_date": order.delivery_date.strftime("%Y-%m-%d") if order.delivery_date else "",
                "status": order_status,
                "has_production": has_production,
                "updated_at": order.updated_at.strftime("%Y-%m-%d %H:%M") if order.updated_at else "",
            }
        )

    # 状态过滤后再手动分页（total 基于过滤后的结果）
    total = len(response_list)
    start = (page - 1) * page_size
    response_list = response_list[start:start + page_size]

    return {
        "code": 0,
        "data": {
            "list": response_list,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": (total + page_size - 1) // page_size if total else 0,
            },
        },
    }


@router.post("/", summary="新增订单")
async def create_order(request: Request, data: OrderCreate, db: AsyncSession = Depends(get_db)):
    drawing_no = (data.drawing_no or "").strip()
    if not drawing_no:
        raise HTTPException(status_code=400, detail="产品图号不能为空")

    prod_res = await db.execute(select(Product).where(Product.drawing_no == drawing_no))
    prod = prod_res.scalars().first()
    if not prod:
        prod = Product(drawing_no=drawing_no, code=f"PROD_{drawing_no}")
        db.add(prod)
        await db.flush()

    normalized_po = normalize_po_no(data.po_no)
    normalized_seq = normalize_seq_no(data.seq_no)
    delivery_date = parse_delivery_date(data.delivery_date)

    new_order = Order(
        order_no=f"ORD-{str(uuid.uuid4())[:8].upper()}",
        po_no=normalized_po,
        seq_no=normalized_seq,
        product_id=prod.id,
        order_quantity=int(data.order_quantity or 0),
        delivery_date=delivery_date,
    )
    db.add(new_order)
    actor = current_username(request)
    await record_operation(
        db,
        request=request,
        module=MODULE_ORDER,
        action_type="新增",
        content=f"{actor}新增了订单 {drawing_no} PO {normalized_po or '-'} 序号 {normalized_seq or '-'} 订单数量 {new_order.order_quantity} 交货日期 {delivery_date.isoformat() if delivery_date else '-'}",
    )
    await db.commit()
    invalidate_order_data()

    msg = (
        "新增订单通知\n"
        f"图号: {drawing_no}\n"
        f"PO: {normalized_po or '-'}\n"
        f"序号: {normalized_seq or '-'}\n"
        f"数量: {new_order.order_quantity}\n"
        f"交货日期: {delivery_date.isoformat() if delivery_date else '-'}\n"
        "系统已同步更新。"
    )
    await send_wechat_notification(msg)

    return {"code": 0, "message": "订单创建成功"}


@router.put("/{order_id}", summary="修改订单")
async def update_order(order_id: int, request: Request, data: OrderUpdate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order, Product).join(Product, Product.id == Order.product_id).where(Order.id == order_id))
    row = result.one_or_none()
    order = row[0] if row else None
    prod = row[1] if row else None
    if not order:
        raise HTTPException(status_code=404, detail="订单不存在")

    old_po = order.po_no or ""
    old_seq = order.seq_no or ""
    old_qty = int(order.order_quantity or 0)
    old_delivery_date = order.delivery_date

    if data.po_no is not None:
        order.po_no = normalize_po_no(data.po_no)
    if data.seq_no is not None:
        order.seq_no = normalize_seq_no(data.seq_no)
    if data.order_quantity is not None:
        order.order_quantity = int(data.order_quantity or 0)
    if data.delivery_date is not None:
        order.delivery_date = parse_delivery_date(data.delivery_date)

    changes = []
    if (order.po_no or "") != old_po:
        changes.append(f"PO {old_po or '-'} 改为了 {order.po_no or '-'}")
    if (order.seq_no or "") != old_seq:
        changes.append(f"序号 {old_seq or '-'} 改为了 {order.seq_no or '-'}")
    if int(order.order_quantity or 0) != old_qty:
        changes.append(f"订单数量 {old_qty} 改为了 {int(order.order_quantity or 0)}")
    if order.delivery_date != old_delivery_date:
        changes.append(
            f"交货日期 {old_delivery_date.isoformat() if old_delivery_date else '-'} 改为了 {order.delivery_date.isoformat() if order.delivery_date else '-'}"
        )
    actor = current_username(request)
    await record_operation(
        db,
        request=request,
        module=MODULE_ORDER,
        action_type="修改",
        content=f"{actor}修改了订单 {prod.drawing_no if prod else '-'} PO {old_po or '-'} 序号 {old_seq or '-'} 订单数量 {old_qty} {'，'.join(changes) if changes else '未变更'}",
    )
    await db.commit()
    invalidate_order_data()
    return {"code": 0, "message": "订单更新成功"}


@router.delete("/{order_id}", summary="删除订单")
async def delete_order(order_id: int, request: Request, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order, Product).join(Product, Product.id == Order.product_id).where(Order.id == order_id))
    row = result.one_or_none()
    order = row[0] if row else None
    prod = row[1] if row else None
    if order:
        actor = current_username(request)
        await record_operation(
            db,
            request=request,
            module=MODULE_ORDER,
            action_type="删除",
            content=f"{actor}删除了订单 {prod.drawing_no if prod else '-'} PO {order.po_no or '-'} 序号 {order.seq_no or '-'} 订单数量 {int(order.order_quantity or 0)} 交货日期 {order.delivery_date.isoformat() if order.delivery_date else '-'}",
        )
        await db.delete(order)
        await db.commit()
        invalidate_order_data()
    return {"code": 0, "message": "删除成功"}


@router.post("/batch-import", summary="批量导入订单")
async def import_orders(request: Request, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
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

        count = 0
        new_orders = []
        for _, row in df.iterrows():
            d_no = str(_first_non_empty(row, ["产品图号"]) or "").strip()
            if not d_no or d_no.lower() in ["none", "nan"]:
                continue

            po_raw = _first_non_empty(row, ["PO号", "PO", "po_no"])
            seq_raw = _first_non_empty(row, ["序号", "seq_no"])
            qty_raw = _first_non_empty(row, ["下单数量", "数量", "order_quantity"])
            delivery_raw = _first_non_empty(row, ["交货日期", "delivery_date"])

            po = normalize_po_no(po_raw)
            seq = normalize_seq_no(seq_raw)
            try:
                qty = int(qty_raw or 0)
            except Exception:
                qty = 0
            if qty <= 0:
                continue
            delivery_date = parse_delivery_date(delivery_raw)

            prod = product_map.get(d_no)
            if not prod:
                continue

            new_order = Order(
                order_no=f"ORD-{str(uuid.uuid4())[:8].upper()}",
                po_no=po,
                seq_no=seq,
                product_id=prod.id,
                order_quantity=qty,
                delivery_date=delivery_date,
            )
            db.add(new_order)
            new_orders.append((d_no, po, seq, qty, delivery_date))
            count += 1

        actor = current_username(request)
        await record_operation(
            db,
            request=request,
            module=MODULE_ORDER,
            action_type="批量上传",
            content=f"{actor}批量上传了订单，共 {count} 条",
        )
        await db.commit()
        invalidate_order_data()

        if new_orders:
            lines = ["批量订单导入通知\n系统已成功导入以下订单:"]
            for d_no, po, seq, qty, delivery_date in new_orders[:20]:
                lines.append(f"图号: {d_no} | PO: {po} | 序号: {seq} | 数量: {qty} | 交货日期: {delivery_date.isoformat() if delivery_date else '-'}")
            if len(new_orders) > 20:
                lines.append(f"...还有 {len(new_orders) - 20} 条记录")
            await send_wechat_notification("\n".join(lines))
        else:
            await send_wechat_notification(f"批量订单导入通知\n成功导入 {count} 条订单记录。")
        return {"code": 0, "msg": f"成功导入 {count} 条订单"}
    except HTTPException:
        await db.rollback()
        raise
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"导入失败: {str(e)}")


@router.get("/template", summary="下载订单导入模板")
async def get_template():
    columns = ["产品图号", "PO号", "序号", "下单数量", "交货日期"]
    example_data = [["1M15E53603", "PO20240311", "010", 1000, "2026-07-15"]]
    df = pd.DataFrame(example_data, columns=columns)

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="订单导入模板")
    output.seek(0)

    filename = "订单管理批量导入模板.xlsx"
    encoded_filename = urllib.parse.quote(filename)
    headers = {
        "Content-Disposition": f"attachment; filename=\"{encoded_filename}\"; filename*=UTF-8''{encoded_filename}"
    }
    return StreamingResponse(
        output,
        headers=headers,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
