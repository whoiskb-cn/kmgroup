# -*- coding: utf-8 -*-
import io
import re
import urllib.parse
from decimal import Decimal
from typing import Optional

import pandas as pd
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from audit_service import MODULE_INVENTORY, current_username, record_operation
from database import get_db
from import_utils import read_upload_table
from models import MaterialInventoryItem, Product


router = APIRouter(prefix="/material-inventory", tags=["材料库存"])


class MaterialInventoryBase(BaseModel):
    supplier: Optional[str] = None
    material_spec: str
    bar_length_m: Optional[float] = None
    remaining_qty: Optional[int] = 0
    unit_weight_kg: Optional[float] = None
    total_weight_kg: Optional[float] = None


class MaterialInventoryCreate(MaterialInventoryBase):
    pass


class MaterialInventoryUpdate(BaseModel):
    supplier: Optional[str] = None
    material_spec: Optional[str] = None
    bar_length_m: Optional[float] = None
    remaining_qty: Optional[int] = None
    unit_weight_kg: Optional[float] = None
    total_weight_kg: Optional[float] = None


class MaterialInventoryStockAdjust(BaseModel):
    quantity: int
    record_date: Optional[str] = None
    drawing_no: Optional[str] = None
    po_no: Optional[str] = None
    seq_no: Optional[str] = None
    order_quantity: Optional[int] = None


def _to_clean_str(value) -> Optional[str]:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = str(value).strip()
    if text.lower() in {"", "none", "nan"}:
        return None
    return text


def _to_int(value, default: int = 0) -> int:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return default
    try:
        return int(float(value))
    except Exception:
        return default


def _to_float(value, default: Optional[float] = None) -> Optional[float]:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return default
    try:
        return float(value)
    except Exception:
        return default


def _quantize_total(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(Decimal("0.001")))


def _quantize_weight(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(Decimal("0.001")))


def _format_spec_number(value: float) -> str:
    decimal_value = Decimal(str(value)).normalize()
    return format(decimal_value, "f")


def _parse_material_spec(value: str) -> tuple[float, float, str]:
    text = _to_clean_str(value)
    if text is None:
        raise HTTPException(status_code=400, detail="材料规格不能为空")
    match = re.match(r"^(\d+(?:\.\d+)?)\s*[xX×*＊]\s*(\d+(?:\.\d+)?)", text)
    if not match:
        raise HTTPException(status_code=400, detail="材料规格格式必须类似 25X10")
    width = float(match.group(1))
    height = float(match.group(2))
    normalized = f"{_format_spec_number(width)}X{_format_spec_number(height)}"
    return width, height, normalized


def _apply_material_weight_calculation(data: dict) -> dict:
    material_spec = data.get("material_spec")
    if material_spec is None:
        return data

    width, height, normalized_spec = _parse_material_spec(material_spec)
    data["material_spec"] = normalized_spec

    bar_length = data.get("bar_length_m")
    if bar_length is None:
        data["unit_weight_kg"] = None
        data["total_weight_kg"] = None
        return data

    remaining_qty = int(data.get("remaining_qty") or 0)
    raw_unit_weight = width * height * float(bar_length) * 0.0028
    unit_weight = _quantize_weight(raw_unit_weight)
    data["unit_weight_kg"] = unit_weight
    data["total_weight_kg"] = _quantize_total(raw_unit_weight * remaining_qty)
    return data


def _fmt_num(value) -> str:
    if value is None:
        return "-"
    try:
        number = float(value)
    except Exception:
        return str(value)
    return str(int(number)) if number.is_integer() else f"{number:.3f}".rstrip("0").rstrip(".")


def _parse_capacity(value) -> float:
    match = re.search(r"(\d+(?:\.\d+)?)", str(value or ""))
    if not match:
        return 0
    try:
        return float(match.group(1))
    except Exception:
        return 0


def _material_summary(data) -> str:
    return (
        f"供应商 {data.get('supplier') or '-'} "
        f"材料规格 {data.get('material_spec') or '-'} "
        f"单条长度 {_fmt_num(data.get('bar_length_m'))}M "
        f"余存 {int(data.get('remaining_qty') or 0)} "
        f"单条重量 {_fmt_num(data.get('unit_weight_kg'))}KG "
        f"总重量 {_fmt_num(data.get('total_weight_kg'))}KG"
    )


def _item_snapshot(item: MaterialInventoryItem) -> dict:
    return {
        "supplier": item.supplier,
        "material_spec": item.material_spec,
        "bar_length_m": float(item.bar_length_m) if item.bar_length_m is not None else None,
        "remaining_qty": int(item.remaining_qty or 0),
        "unit_weight_kg": float(item.unit_weight_kg) if item.unit_weight_kg is not None else None,
        "total_weight_kg": float(item.total_weight_kg) if item.total_weight_kg is not None else None,
    }


def _normalize_payload(payload: MaterialInventoryBase | MaterialInventoryUpdate) -> dict:
    data = payload.model_dump(exclude_unset=True)
    if "supplier" in data:
        data["supplier"] = _to_clean_str(data.get("supplier"))
    if "material_spec" in data:
        material_spec = _to_clean_str(data.get("material_spec"))
        if material_spec is None:
            raise HTTPException(status_code=400, detail="材料规格不能为空")
        data["material_spec"] = material_spec
    if "remaining_qty" in data and data["remaining_qty"] is not None and int(data["remaining_qty"]) < 0:
        raise HTTPException(status_code=400, detail="余存不能为负数")
    if "bar_length_m" in data and data["bar_length_m"] is not None and float(data["bar_length_m"]) < 0:
        raise HTTPException(status_code=400, detail="单条长度不能为负数")
    if "unit_weight_kg" in data and data["unit_weight_kg"] is not None and float(data["unit_weight_kg"]) < 0:
        raise HTTPException(status_code=400, detail="单条重量不能为负数")
    if "total_weight_kg" in data and data["total_weight_kg"] is not None and float(data["total_weight_kg"]) < 0:
        raise HTTPException(status_code=400, detail="总重量不能为负数")
    return _apply_material_weight_calculation(data)


def _recalculate_item_weights(item: MaterialInventoryItem) -> dict:
    data = _item_snapshot(item)
    calculated = _apply_material_weight_calculation(data)
    item.material_spec = calculated["material_spec"]
    item.unit_weight_kg = calculated["unit_weight_kg"]
    item.total_weight_kg = calculated["total_weight_kg"]
    return calculated


@router.get("/", summary="获取材料库存列表")
async def list_material_inventory(
    q: str = Query("", description="搜索供应商或材料规格"),
    page: int = Query(1, ge=1),
    page_size: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(MaterialInventoryItem)
    count_stmt = select(func.count()).select_from(MaterialInventoryItem)

    q = (q or "").strip()
    if q:
        filters = or_(
            MaterialInventoryItem.supplier.ilike(f"%{q}%"),
            MaterialInventoryItem.material_spec.ilike(f"%{q}%"),
        )
        stmt = stmt.where(filters)
        count_stmt = count_stmt.where(filters)

    total = int((await db.execute(count_stmt)).scalar() or 0)
    stmt = stmt.order_by(desc(MaterialInventoryItem.updated_at), desc(MaterialInventoryItem.id))
    stmt = stmt.offset((page - 1) * page_size).limit(page_size)

    rows = (await db.execute(stmt)).scalars().all()
    return {
        "code": 0,
        "data": {
            "list": [
                {
                    "id": row.id,
                    "supplier": row.supplier,
                    "material_spec": row.material_spec,
                    "bar_length_m": float(row.bar_length_m) if row.bar_length_m is not None else None,
                    "remaining_qty": int(row.remaining_qty or 0),
                    "unit_weight_kg": float(row.unit_weight_kg) if row.unit_weight_kg is not None else None,
                    "total_weight_kg": float(row.total_weight_kg) if row.total_weight_kg is not None else None,
                    "created_at": row.created_at,
                    "updated_at": row.updated_at,
                }
                for row in rows
            ],
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": (total + page_size - 1) // page_size if total else 0,
            },
        },
    }


@router.post("/", summary="新增材料库存")
async def create_material_inventory(request: Request, data: MaterialInventoryCreate, db: AsyncSession = Depends(get_db)):
    payload = _normalize_payload(data)
    spec = payload.get("material_spec")
    if spec:
        existing = await db.execute(select(MaterialInventoryItem).where(MaterialInventoryItem.material_spec == spec))
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=409, detail=f"材料规格 {spec} 已存在，请直接编辑该记录或使用批量导入更新。")
    item = MaterialInventoryItem(**payload)
    db.add(item)
    await db.flush()
    actor = current_username(request)
    qty = int(payload.get("remaining_qty") or 0)
    await record_operation(
        db,
        request=request,
        module=MODULE_INVENTORY,
        action_type="入库" if qty > 0 else "新增",
        content=(
            f"{actor}新增材料库存入库 {item.material_spec} 数量 {qty} "
            f"库存数量 0 +{qty} 增加后的数量为 {qty}，{_material_summary(payload)}"
            if qty > 0
            else f"{actor}新增材料库存 {_material_summary(payload)}"
        ),
    )
    await db.commit()
    return {"code": 0, "msg": "新增成功", "data": {"id": item.id}}


@router.put("/{item_id}", summary="更新材料库存")
async def update_material_inventory(item_id: int, request: Request, data: MaterialInventoryUpdate, db: AsyncSession = Depends(get_db)):
    item = await db.get(MaterialInventoryItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="材料库存记录不存在")

    old = _item_snapshot(item)
    payload = _normalize_payload(data)
    for key, value in payload.items():
        setattr(item, key, value)

    new = {**old, **payload}
    actor = current_username(request)
    old_qty = int(old.get("remaining_qty") or 0)
    new_qty = int(new.get("remaining_qty") or 0)
    delta = new_qty - old_qty
    if delta > 0:
        action_type = "入库"
        content = (
            f"{actor}材料库存入库 {new.get('material_spec') or '-'} 数量 {delta} "
            f"库存数量 {old_qty} +{delta} 增加后的数量为 {new_qty}，{_material_summary(new)}"
        )
    elif delta < 0:
        action_type = "出库"
        out_qty = abs(delta)
        content = (
            f"{actor}材料库存出库 {new.get('material_spec') or '-'} 数量 {out_qty} "
            f"库存数量 {old_qty} -{out_qty} 剩余库存 {new_qty}，{_material_summary(new)}"
        )
    else:
        changes = []
        for key, label in [
            ("supplier", "供应商"),
            ("material_spec", "材料规格"),
            ("bar_length_m", "单条长度"),
            ("unit_weight_kg", "单条重量"),
            ("total_weight_kg", "总重量"),
        ]:
            if old.get(key) != new.get(key):
                changes.append(f"{label} {_fmt_num(old.get(key))} 改为 {_fmt_num(new.get(key))}")
        content = f"{actor}修改材料库存 {new.get('material_spec') or '-'} {'，'.join(changes) if changes else '未变更数量'}，{_material_summary(new)}"
        action_type = "修改"

    await record_operation(
        db,
        request=request,
        module=MODULE_INVENTORY,
        action_type=action_type,
        content=content,
    )
    await db.commit()
    return {"code": 0, "msg": "更新成功"}


@router.post("/{item_id}/inbound", summary="材料库存入库")
async def inbound_material_inventory(item_id: int, request: Request, data: MaterialInventoryStockAdjust, db: AsyncSession = Depends(get_db)):
    if int(data.quantity or 0) <= 0:
        raise HTTPException(status_code=400, detail="入库数量必须大于0")

    item = await db.get(MaterialInventoryItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="材料库存记录不存在")

    qty = int(data.quantity)
    old_qty = int(item.remaining_qty or 0)
    new_qty = old_qty + qty
    item.remaining_qty = new_qty
    snapshot = _recalculate_item_weights(item)
    actor = current_username(request)
    await record_operation(
        db,
        request=request,
        module=MODULE_INVENTORY,
        action_type="入库",
        content=(
            f"{actor}材料库存入库 {item.material_spec} 数量 {qty} "
            f"库存数量 {old_qty} +{qty} 增加后的数量为 {new_qty}，{_material_summary(snapshot)}"
        ),
    )
    await db.commit()
    return {"code": 0, "msg": "入库成功"}


@router.post("/{item_id}/outbound", summary="材料库存出库")
async def outbound_material_inventory(item_id: int, request: Request, data: MaterialInventoryStockAdjust, db: AsyncSession = Depends(get_db)):
    if int(data.quantity or 0) <= 0:
        raise HTTPException(status_code=400, detail="出库数量必须大于0")
    record_date = _to_clean_str(data.record_date)
    if record_date and not re.match(r"^\d{4}-\d{2}-\d{2}$", record_date):
        raise HTTPException(status_code=400, detail="出库日期格式必须为 YYYY-MM-DD")
    drawing_no = _to_clean_str(data.drawing_no)
    if not drawing_no:
        raise HTTPException(status_code=400, detail="产品图号不能为空")

    item = await db.get(MaterialInventoryItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="材料库存记录不存在")

    qty = int(data.quantity)
    old_qty = int(item.remaining_qty or 0)
    if qty > old_qty:
        raise HTTPException(status_code=400, detail="出库数量不能大于当前余存")

    new_qty = old_qty - qty
    item.remaining_qty = new_qty
    snapshot = _recalculate_item_weights(item)
    product_res = await db.execute(select(Product).where(Product.drawing_no == drawing_no))
    product = product_res.scalars().first()
    capacity = _parse_capacity(product.can_produce_2_5m if product else None)
    producible_qty = int(capacity * qty) if capacity > 0 else 0
    actor = current_username(request)
    await record_operation(
        db,
        request=request,
        module=MODULE_INVENTORY,
        action_type="出库",
        content=(
            f"{actor}材料库存出库 {item.material_spec} 数量 {qty} "
            f"出库日期 {record_date or '-'} "
            f"产品图号 {drawing_no} PO {data.po_no or '-'} 序号 {data.seq_no or '-'} "
            f"订单数量 {int(data.order_quantity or 0)} 2.5M可生产 {_fmt_num(capacity)} "
            f"可生产数量 {producible_qty} "
            f"库存数量 {old_qty} -{qty} 剩余库存 {new_qty}，{_material_summary(snapshot)}"
        ),
    )
    await db.commit()
    return {"code": 0, "msg": "出库成功"}


@router.delete("/{item_id}", summary="删除材料库存")
async def delete_material_inventory(item_id: int, request: Request, db: AsyncSession = Depends(get_db)):
    item = await db.get(MaterialInventoryItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="材料库存记录不存在")

    snapshot = _item_snapshot(item)
    spec = item.material_spec
    await db.delete(item)
    await record_operation(
        db,
        request=request,
        module=MODULE_INVENTORY,
        action_type="删除",
        content=f"{current_username(request)}删除材料库存记录 {spec}，{_material_summary(snapshot)}",
    )
    await db.commit()
    return {"code": 0, "msg": "删除成功"}


@router.post("/batch-import", summary="批量导入材料库存")
async def import_material_inventory(request: Request, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    df = await read_upload_table(file)
    if "材料规格" not in df.columns:
        raise HTTPException(status_code=400, detail="文件必须包含 '材料规格' 列")

    specs = set()
    for _, row in df.iterrows():
        material_spec = _to_clean_str(row.get("材料规格"))
        if not material_spec:
            continue
        _, _, normalized_spec = _parse_material_spec(material_spec)
        specs.add(normalized_spec)

    existing_map = {}
    if specs:
        rows = await db.execute(select(MaterialInventoryItem).where(MaterialInventoryItem.material_spec.in_(specs)))
        existing_map = {row.material_spec: row for row in rows.scalars().all()}

    count = 0
    inbound_count = 0
    outbound_count = 0
    detail_logs = []
    for _, row in df.iterrows():
        raw_material_spec = _to_clean_str(row.get("材料规格"))
        if not raw_material_spec:
            continue
        _, _, material_spec = _parse_material_spec(raw_material_spec)

        payload = {
            "supplier": _to_clean_str(row.get("供应商")),
            "material_spec": raw_material_spec,
            "bar_length_m": _to_float(row.get("单条长度（米）")),
            "remaining_qty": _to_int(row.get("余存"), 0),
            "unit_weight_kg": None,
            "total_weight_kg": None,
        }
        payload = _apply_material_weight_calculation(payload)

        item = existing_map.get(material_spec)
        if item:
            old = _item_snapshot(item)
            for key, value in payload.items():
                setattr(item, key, value)
            old_qty = int(old.get("remaining_qty") or 0)
            new_qty = int(payload.get("remaining_qty") or 0)
            delta = new_qty - old_qty
            if delta > 0:
                inbound_count += 1
                detail_logs.append(f"{material_spec} 入库 {delta} 库存 {old_qty}+{delta}={new_qty}")
            elif delta < 0:
                outbound_count += 1
                detail_logs.append(f"{material_spec} 出库 {abs(delta)} 库存 {old_qty}-{abs(delta)}={new_qty}")
        else:
            item = MaterialInventoryItem(**payload)
            db.add(item)
            existing_map[material_spec] = item
            qty = int(payload.get("remaining_qty") or 0)
            if qty > 0:
                inbound_count += 1
                detail_logs.append(f"{material_spec} 入库 {qty} 库存 0+{qty}={qty}")
        count += 1

    detail_text = "；".join(detail_logs[:20])
    if len(detail_logs) > 20:
        detail_text += f"；等 {len(detail_logs)} 条库存变化"
    await record_operation(
        db,
        request=request,
        module=MODULE_INVENTORY,
        action_type="批量上传",
        content=(
            f"{current_username(request)}批量上传材料库存，共 {count} 条，"
            f"入库 {inbound_count} 条，出库 {outbound_count} 条"
            f"{'：' + detail_text if detail_text else ''}"
        ),
    )
    await db.commit()
    return {"code": 0, "msg": f"成功导入 {count} 条材料库存记录"}


@router.get("/template", summary="下载材料库存模板")
async def get_material_inventory_template():
    columns = ["供应商", "材料规格", "单条长度（米）", "余存"]
    example_data = [["供应商A", "25X10", 2.5, 50]]
    df = pd.DataFrame(example_data, columns=columns)

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="材料库存导入模板")
    output.seek(0)

    filename = "材料库存批量导入模板.xlsx"
    encoded = urllib.parse.quote(filename)
    headers = {
        "Content-Disposition": f"attachment; filename=\"{encoded}\"; filename*=UTF-8''{encoded}"
    }
    return StreamingResponse(
        output,
        headers=headers,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
