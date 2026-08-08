# -*- coding: utf-8 -*-
"""
KMGroup 生产管理系统 - 缓存预热

定时任务调用，把热点接口结果回填到 AppCaches 中，避免 TTL 到期后第一个访问者
承担 1-3 秒的聚合开销。

策略：
- TTL 设为 60s，预热间隔 45s
- 每次预热都重新计算并写入缓存，所以缓存对用户永远命中
- 失败单独捕获，预热一个接口失败不影响另一个
- 后台开销很小：2 个接口 × ~1 次/45s ≈ 3 个查询/分钟
"""

import logging

from database import AsyncSessionLocal

LOGGER = logging.getLogger("KMGroup.warmup")


async def warm_caches() -> None:
    """预热高频接口缓存。失败单独捕获，互不影响。"""
    # 延迟导入避免循环依赖
    from routers.production import get_progress
    from routers.schedule import get_gantt_data

    async with AsyncSessionLocal() as session:
        try:
            await get_progress(
                include_completed_orders=False,
                drawing_no=None,
                po_no=None,
                seq_no=None,
                process_name=None,
                all_dates=False,
                db=session,
            )
        except Exception:
            LOGGER.exception("预热失败: /production/progress")

        try:
            await get_gantt_data(days_ahead=120, db=session)
        except Exception:
            LOGGER.exception("预热失败: /schedule/gantt")
