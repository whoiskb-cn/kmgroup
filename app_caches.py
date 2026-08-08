# -*- coding: utf-8 -*-
"""
KMGroup 生产管理系统 - 应用级缓存中心

按"数据集"组织内存 TTL 缓存，写接口通过语义化方法批量失效，避免在路由层
到处散布 `xxx_cache.clear()`。
"""

from cache_utils import TTLCache


class AppCaches:
    """全局缓存实例集合。

    - progress         : /production/progress 聚合
    - process_progress : /report/process-progress, /process-progress-all
    - search_detail    : /search/detail 图号综合信息
    - shipment_stats   : /shipments/stats 出货统计（变化频率低，TTL 长）
    - gantt            : /schedule/gantt 排产甘特图（依赖排产单、生产日志、订单）
    """

    progress = TTLCache(ttl_seconds=60.0)
    process_progress = TTLCache(ttl_seconds=60.0)
    search_detail = TTLCache(ttl_seconds=60.0)
    shipment_stats = TTLCache(ttl_seconds=300.0)
    gantt = TTLCache(ttl_seconds=60.0)


# Compatibility alias for legacy route imports.
# New code should prefer AppCaches.gantt directly.
gantt_cache = AppCaches.gantt


def invalidate_production_data() -> None:
    """生产相关数据变更后调用：新增/修改/删除生产日志、外协记录、订单状态、工序状态。"""
    AppCaches.progress.clear()
    AppCaches.process_progress.clear()
    AppCaches.search_detail.clear()
    AppCaches.gantt.clear()


def invalidate_shipment_data() -> None:
    """出货数据变更后调用：新增/修改/删除出货记录。"""
    AppCaches.shipment_stats.clear()
    AppCaches.search_detail.clear()


def invalidate_order_data() -> None:
    """订单数据变更后调用：新增/修改/删除订单。"""
    AppCaches.progress.clear()
    AppCaches.search_detail.clear()
    AppCaches.gantt.clear()


def invalidate_schedule_data() -> None:
    """排产数据变更后调用：新增/修改/删除排产分配。"""
    AppCaches.gantt.clear()


def invalidate_all() -> None:
    """兜底：清空所有缓存。"""
    AppCaches.progress.clear()
    AppCaches.process_progress.clear()
    AppCaches.search_detail.clear()
    AppCaches.shipment_stats.clear()
    AppCaches.gantt.clear()
