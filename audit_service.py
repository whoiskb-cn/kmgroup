# -*- coding: utf-8 -*-
from typing import Optional

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from auth_session import get_session
from models import OperationLog


MODULE_REPORT = "报表汇总"
MODULE_ORDER = "订单管理"
MODULE_SHIPMENT = "出货管理"
MODULE_OUTSOURCING = "外协管理"
MODULE_INVENTORY = "库存管理"
MODULE_LOGIN = "系统登录"


def current_username(request: Optional[Request]) -> str:
    if request is None:
        return "系统"
    session = getattr(request.state, "session_user", None) or get_session(request.cookies.get("km_session"))
    return (session or {}).get("username") or "未知用户"


async def record_operation(
    db: AsyncSession,
    *,
    request: Optional[Request] = None,
    module: str,
    action_type: str,
    content: str,
    username: Optional[str] = None,
) -> None:
    actor = (username or current_username(request) or "未知用户").strip()
    db.add(
        OperationLog(
            module=module,
            action_type=action_type,
            username=actor,
            content=content.strip(),
        )
    )
