# -*- coding: utf-8 -*-
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Request
from fastapi.responses import StreamingResponse
import pandas as pd
import io
import urllib.parse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, or_, select
from pydantic import BaseModel
from typing import Optional
from database import get_db
from audit_service import MODULE_INVENTORY, current_username, record_operation
from import_utils import read_upload_table
from models import InventoryItem, Product
from product_service import ensure_products_by_drawing

router = APIRouter(prefix="/inventory", tags=["仓库库存"])

class InventoryUpdate(BaseModel):
    quantity: Optional[int] = None
    pending_plating: Optional[int] = None
    plating_defect: Optional[int] = None
    pending_processing: Optional[int] = None
    processing_defect: Optional[int] = None
    safety_stock: Optional[int] = None
    warehouse: Optional[str] = None

class InventoryCreate(BaseModel):
    drawing_no: str
    quantity: int = 0
    pending_plating: int = 0
    plating_defect: int = 0
    pending_processing: int = 0
    processing_defect: int = 0


class FinishedGoodsInbound(BaseModel):
    finished_qty: int


def _as_int(value) -> int:
    return int(value or 0)


def _validate_non_negative(*values: int) -> None:
    if any(int(value or 0) < 0 for value in values):
        raise HTTPException(status_code=400, detail="数量不能为负数")


def _processing_defect_threshold(batch_qty: int) -> int:
    if batch_qty <= 0:
        return 0
    if batch_qty <= 600:
        rate = 0.10
    elif batch_qty <= 1000:
        rate = 0.07
    elif batch_qty <= 1500:
        rate = 0.06
    else:
        rate = 0.05
    return int(batch_qty * rate)


@router.get("/", summary="获取库存列表")
async def list_inventory(
    q: str = Query("", description="搜索图号或代码"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(200, ge=1, le=1000, description="每页条数"),
    sort: str = Query("", description="排序字段: quantity_desc"),
    db: AsyncSession = Depends(get_db),
):
    # 核心：使用连接查询以便排序
    query = select(Product, InventoryItem).outerjoin(InventoryItem, Product.id == InventoryItem.product_id)
    
    if q:
        query = query.where(
            or_(Product.drawing_no.ilike(f"%{q}%"), Product.code.ilike(f"%{q}%"))
        )
    
    # 获取总数
    count_query = select(func.count(Product.id)).select_from(Product)
    if q:
        count_query = count_query.where(
            or_(Product.drawing_no.ilike(f"%{q}%"), Product.code.ilike(f"%{q}%"))
        )
    total = int((await db.execute(count_query)).scalar() or 0)

    # 处理排序：默认按库存数量降序
    if sort == "updated":
        query = query.order_by(Product.updated_at.desc(), Product.id.desc())
    else:
        query = query.order_by(InventoryItem.quantity.desc().nulls_last(), Product.updated_at.desc())

    # 分页执行
    query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    rows = result.all()
    
    response_list = []
    
    # 组装数据
    for prod, inv_item in rows:
        response_list.append({
            "id": inv_item.id if inv_item else None,
            "product_id": prod.id,
            "drawing_no": prod.drawing_no or prod.code,
            "material_spec": prod.material_spec,
            "category": prod.category,
            "model_file": prod.model_file,
            "quantity": int(inv_item.quantity or 0) if inv_item else 0,
            "pending_plating": int(inv_item.pending_plating or 0) if inv_item else 0,
            "plating_defect": int(inv_item.plating_defect or 0) if inv_item else 0,
            "pending_processing": int(inv_item.pending_processing or 0) if inv_item else 0,
            "processing_defect": int(inv_item.processing_defect or 0) if inv_item else 0,
            "warehouse": inv_item.warehouse if inv_item else "default",
            "safety_stock": int(inv_item.safety_stock or 10) if inv_item else 10,
            "updated_at": inv_item.updated_at if inv_item else prod.updated_at
        })
        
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


@router.put("/{inv_id}", summary="更新产品库存数量")
async def update_inventory(inv_id: int, request: Request, data: InventoryUpdate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(InventoryItem, Product).join(Product, Product.id == InventoryItem.product_id).where(InventoryItem.id == inv_id))
    row = result.one_or_none()
    inv = row[0] if row else None
    prod = row[1] if row else None
    if not inv:
        raise HTTPException(status_code=404, detail="库存记录不存在")

    old_values = {
        "待电镀": _as_int(inv.pending_plating),
        "电镀不良": _as_int(inv.plating_defect),
        "待加工": _as_int(inv.pending_processing),
        "加工不良": _as_int(inv.processing_defect),
        "可出货成品": _as_int(inv.quantity),
    }

    _validate_non_negative(
        data.quantity if data.quantity is not None else 0,
        data.pending_plating if data.pending_plating is not None else 0,
        data.plating_defect if data.plating_defect is not None else 0,
        data.pending_processing if data.pending_processing is not None else 0,
        data.processing_defect if data.processing_defect is not None else 0,
    )

    if data.quantity is not None:
        inv.quantity = data.quantity
    if data.pending_plating is not None:
        inv.pending_plating = data.pending_plating
    if data.plating_defect is not None:
        inv.plating_defect = data.plating_defect
    if data.pending_processing is not None:
        inv.pending_processing = data.pending_processing
        inv.processing_batch_qty = data.pending_processing
    if data.processing_defect is not None:
        inv.processing_defect = data.processing_defect
    if data.safety_stock is not None:
        inv.safety_stock = data.safety_stock
    if data.warehouse is not None:
        inv.warehouse = data.warehouse

    new_values = {
        "待电镀": _as_int(inv.pending_plating),
        "电镀不良": _as_int(inv.plating_defect),
        "待加工": _as_int(inv.pending_processing),
        "加工不良": _as_int(inv.processing_defect),
        "可出货成品": _as_int(inv.quantity),
    }
    changes = [f"{key} {old_values[key]} 改为了 {new_values[key]}" for key in old_values if old_values[key] != new_values[key]]
    actor = current_username(request)
    await record_operation(
        db,
        request=request,
        module=MODULE_INVENTORY,
        action_type="修改",
        content=f"{actor}修改了库存 {prod.drawing_no if prod else '-'} {'，'.join(changes) if changes else '未变更数量'}",
    )
        
    await db.commit()
    await db.refresh(inv)
    return {"code": 0, "message": "库存更新成功"}

@router.post("/", summary="新增库存（按图号自动创建产品）")
async def create_inventory(request: Request, data: InventoryCreate, db: AsyncSession = Depends(get_db)):
    if not data.drawing_no.strip():
        raise HTTPException(status_code=400, detail="产品图号不能为空")
    _validate_non_negative(
        data.quantity,
        data.pending_plating,
        data.plating_defect,
        data.pending_processing,
        data.processing_defect,
    )
    
    # 查找产品是否存在
    prod_query = select(Product).where(Product.drawing_no == data.drawing_no)
    result = await db.execute(prod_query)
    prod = result.scalar_one_or_none()
    
    if not prod:
        # 自动创建一条基本的产品档案以便关联，并默认填充代号
        prod = Product(drawing_no=data.drawing_no, code=data.drawing_no)
        db.add(prod)
        await db.flush() # 获取插入的 ID
        
    # 查询是否存在库存
    inv_query = select(InventoryItem).where(InventoryItem.product_id == prod.id)
    inv_res = await db.execute(inv_query)
    inv = inv_res.scalar_one_or_none()
    
    if inv:
        before_pending = _as_int(inv.pending_plating)
        before_finished = _as_int(inv.quantity)
        # 已存在直接累加或者覆盖？ 这里理解为建立初始或增加数量比较合理，或者直接当作更新
        inv.quantity += data.quantity
        inv.pending_plating += data.pending_plating
        inv.plating_defect += data.plating_defect
        inv.pending_processing += data.pending_processing
        inv.processing_batch_qty = _as_int(getattr(inv, "processing_batch_qty", 0)) + data.pending_processing
        inv.processing_defect += data.processing_defect
    else:
        before_pending = 0
        before_finished = 0
        # 不存在则新建
        inv = InventoryItem(
            product_id=prod.id,
            quantity=data.quantity,
            pending_plating=data.pending_plating,
            plating_defect=data.plating_defect,
            pending_processing=data.pending_processing,
            processing_batch_qty=data.pending_processing,
            processing_defect=data.processing_defect,
        )
        db.add(inv)

    actor = current_username(request)
    if int(data.pending_plating or 0) > 0:
        await record_operation(
            db,
            request=request,
            module=MODULE_INVENTORY,
            action_type="入库",
            content=f"{actor}新增了待电镀入库 {data.drawing_no.strip()} 数量 {int(data.pending_plating or 0)} 仓库数量{before_pending} +{int(data.pending_plating or 0)} 增加后的数量为{before_pending + int(data.pending_plating or 0)}",
        )
    if int(data.quantity or 0) > 0:
        await record_operation(
            db,
            request=request,
            module=MODULE_INVENTORY,
            action_type="入库",
            content=f"{actor}新增了可出货产品入库 {data.drawing_no.strip()} 数量 {int(data.quantity or 0)} 仓库数量{before_finished} +{int(data.quantity or 0)} 增加后的数量为{before_finished + int(data.quantity or 0)}",
        )
        
    await db.commit()
    return {"code": 0, "message": "库存新增成功"}

@router.delete("/{inv_id}", summary="删除库存记录")
async def delete_inventory(inv_id: int, request: Request, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(InventoryItem, Product).join(Product, Product.id == InventoryItem.product_id).where(InventoryItem.id == inv_id))
    row = result.one_or_none()
    inv = row[0] if row else None
    prod = row[1] if row else None
    if inv:
        actor = current_username(request)
        await record_operation(
            db,
            request=request,
            module=MODULE_INVENTORY,
            action_type="删除",
            content=f"{actor}删除了库存记录 {prod.drawing_no if prod else '-'} 待电镀 {_as_int(inv.pending_plating)} 电镀不良 {_as_int(inv.plating_defect)} 待加工 {_as_int(inv.pending_processing)} 加工不良 {_as_int(inv.processing_defect)} 可出货成品 {_as_int(inv.quantity)}",
        )
        await db.delete(inv)
        await db.commit()
    return {"code": 0, "message": "删除成功"}


@router.post("/{inv_id}/finished-inbound", summary="成品入库并计算加工不良")
async def finished_goods_inbound(inv_id: int, request: Request, data: FinishedGoodsInbound, db: AsyncSession = Depends(get_db)):
    finished_qty = _as_int(data.finished_qty)
    _validate_non_negative(finished_qty)

    result = await db.execute(select(InventoryItem, Product).join(Product, Product.id == InventoryItem.product_id).where(InventoryItem.id == inv_id))
    row = result.one_or_none()
    inv = row[0] if row else None
    prod = row[1] if row else None
    if not inv:
        raise HTTPException(status_code=404, detail="库存记录不存在")
    before_pending_processing = _as_int(inv.pending_processing)
    if finished_qty > before_pending_processing:
        raise HTTPException(status_code=400, detail="可出货成品不能大于当前待加工数量")

    batch_qty = _as_int(getattr(inv, "processing_batch_qty", 0)) or before_pending_processing
    remaining_pending_processing = before_pending_processing - finished_qty
    defect_threshold = _processing_defect_threshold(batch_qty)
    processing_defect = remaining_pending_processing if remaining_pending_processing <= defect_threshold else 0
    after_pending_processing = 0 if processing_defect else remaining_pending_processing
    after_batch_qty = 0 if processing_defect else batch_qty
    before_finished = _as_int(inv.quantity)
    inv.pending_processing = after_pending_processing
    inv.processing_batch_qty = after_batch_qty
    inv.quantity = _as_int(inv.quantity) + finished_qty
    inv.processing_defect = _as_int(inv.processing_defect) + processing_defect

    actor = current_username(request)
    await record_operation(
        db,
        request=request,
        module=MODULE_INVENTORY,
        action_type="入库",
        content=f"{actor}新增了可出货产品入库 {prod.drawing_no if prod else '-'} 数量 {finished_qty} 仓库数量{before_finished} +{finished_qty} 增加后的数量为{before_finished + finished_qty} 待加工 {before_pending_processing}-{finished_qty} 剩余待加工 {after_pending_processing} 加工批次 {batch_qty} 阈值 {defect_threshold} 自动结算加工不良 {processing_defect}",
    )

    await db.commit()
    await db.refresh(inv)
    return {
        "code": 0,
        "message": "成品入库成功",
        "data": {
            "processing_defect": processing_defect,
            "processing_batch_qty": _as_int(inv.processing_batch_qty),
            "processing_defect_threshold": defect_threshold,
            "quantity": _as_int(inv.quantity),
            "pending_processing": _as_int(inv.pending_processing),
            "processing_defect_total": _as_int(inv.processing_defect),
        },
    }

@router.post("/batch-import", summary="批量导入库存")
async def import_inventory(request: Request, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    try:
        df = await read_upload_table(file)

        if "产品图号" not in df.columns:
            raise HTTPException(status_code=400, detail="文件必须包含 '产品图号' 列")
            
        drawing_nos = {
            str(row.get("产品图号", "")).strip()
            for _, row in df.iterrows()
            if str(row.get("产品图号", "")).strip().lower() not in {"", "none", "nan"}
        }
        product_map = await ensure_products_by_drawing(db, drawing_nos)

        product_ids = [prod.id for prod in product_map.values() if getattr(prod, "id", None)]
        inventory_map = {}
        if product_ids:
            inv_res = await db.execute(select(InventoryItem).where(InventoryItem.product_id.in_(product_ids)))
            inventory_map = {inv.product_id: inv for inv in inv_res.scalars().all()}

        count = 0
        for _, row in df.iterrows():
            d_no = str(row.get("产品图号", "")).strip()
            if not d_no or d_no.lower() in ["none", "nan", ""]:
                continue

            try:
                qty = int(row.get("可出货数量", 0) or 0)
                if "可出货成品" in df.columns:
                    qty = int(row.get("可出货成品", 0) or 0)
                pending = int(row.get("待电镀", row.get("待电镀数量", 0)) or 0)
                plating_defect = int(row.get("电镀不良", 0) or 0)
                pending_processing = int(row.get("待加工", 0) or 0)
                processing_defect = int(row.get("加工不良", 0) or 0)
                safety = int(row.get("安全库存", 10) or 10)
            except Exception:
                qty, pending, plating_defect, pending_processing, processing_defect, safety = 0, 0, 0, 0, 0, 10

            wh = row.get("仓库")
            wh = str(wh).strip() if wh is not None else "default"
            if not wh or wh.lower() in ["none", "nan"]:
                wh = "default"

            prod = product_map.get(d_no)
            if not prod:
                continue

            inv = inventory_map.get(prod.id)
            if inv:
                inv.quantity = qty
                inv.pending_plating = pending
                inv.plating_defect = plating_defect
                inv.pending_processing = pending_processing
                inv.processing_batch_qty = pending_processing
                inv.processing_defect = processing_defect
                inv.safety_stock = safety
                inv.warehouse = wh
            else:
                inv = InventoryItem(
                    product_id=prod.id,
                    quantity=qty,
                    pending_plating=pending,
                    plating_defect=plating_defect,
                    pending_processing=pending_processing,
                    processing_batch_qty=pending_processing,
                    processing_defect=processing_defect,
                    safety_stock=safety,
                    warehouse=wh
                )
                db.add(inv)
                inventory_map[prod.id] = inv

            count += 1
            
        actor = current_username(request)
        await record_operation(
            db,
            request=request,
            module=MODULE_INVENTORY,
            action_type="批量上传",
            content=f"{actor}批量上传了库存，共 {count} 条",
        )
        await db.commit()
        return {"code": 0, "msg": f"成功导入 {count} 条库存记录"}
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"导入失败: {str(e)}")

@router.get("/template", summary="下载库存导入模板")
async def get_template():
    columns = ["产品图号", "待电镀", "电镀不良", "待加工", "加工不良", "可出货成品", "安全库存", "仓库"]
    example_data = [["1M15E53603", 200, 0, 0, 0, 500, 100, "1号仓"]]
    df = pd.DataFrame(example_data, columns=columns)
    
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='库存导入模板')
    output.seek(0)
    
    filename = "仓库库存批量添加模板.xlsx"
    encoded_filename = urllib.parse.quote(filename)
    headers = {
        'Content-Disposition': f'attachment; filename="{encoded_filename}"; filename*=UTF-8\'\'{encoded_filename}'
    }
    return StreamingResponse(output, headers=headers, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
