# -*- coding: utf-8 -*-
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import OperationLog

router = APIRouter(prefix="/operation-logs", tags=["操作记录"])


@router.get("/", summary="获取操作记录")
async def list_operation_logs(
    q: str = Query("", description="关键字"),
    module: str = Query("", description="模块"),
    action_type: str = Query("", description="操作类型"),
    start_date: Optional[str] = Query(None, description="开始日期"),
    end_date: Optional[str] = Query(None, description="结束日期"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(OperationLog)
    count_stmt = select(func.count(OperationLog.id))

    filters = []
    if q.strip():
        keyword = f"%{q.strip()}%"
        filters.append(
            or_(
                OperationLog.content.ilike(keyword),
                OperationLog.username.ilike(keyword),
                OperationLog.module.ilike(keyword),
                OperationLog.action_type.ilike(keyword),
            )
        )
    if module.strip():
        filters.append(OperationLog.module == module.strip())
    if action_type.strip():
        filters.append(OperationLog.action_type == action_type.strip())
    if start_date:
        try:
            filters.append(OperationLog.created_at >= datetime.strptime(start_date, "%Y-%m-%d"))
        except ValueError:
            pass
    if end_date:
        try:
            end_dt = datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1)
            filters.append(OperationLog.created_at < end_dt)
        except ValueError:
            pass

    for item in filters:
        stmt = stmt.where(item)
        count_stmt = count_stmt.where(item)

    total = int((await db.execute(count_stmt)).scalar() or 0)
    rows = (
        await db.execute(
            stmt.order_by(OperationLog.created_at.desc(), OperationLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()

    return {
        "code": 0,
        "data": {
            "list": [
                {
                    "id": row.id,
                    "time": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else "",
                    "module": row.module,
                    "action_type": row.action_type,
                    "username": row.username,
                    "content": row.content,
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
