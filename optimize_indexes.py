# -*- coding: utf-8 -*-
"""数据库性能索引维护脚本。

用法：
    python optimize_indexes.py

说明：
    生产库建议在低峰期单独执行。本脚本使用 CREATE INDEX CONCURRENTLY，
    避免把建索引放在应用启动流程里造成长时间锁表。
"""

import asyncio
import logging

from sqlalchemy import text

from database import engine


LOGGER = logging.getLogger("KMGroup.indexes")


INDEX_SQL_LIST = [
    "CREATE EXTENSION IF NOT EXISTS pg_trgm;",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_order_updated_at_desc ON \"order\" (updated_at DESC);",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_order_product_po_seq ON \"order\" (product_id, po_no, seq_no);",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_product_drawing_no_trgm ON product USING gin (drawing_no gin_trgm_ops);",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_product_code_trgm ON product USING gin (code gin_trgm_ops);",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_product_name_trgm ON product USING gin (name gin_trgm_ops);",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_product_category_trgm ON product USING gin (category gin_trgm_ops);",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_production_log_progress_daily ON production_log (drawing_no, po_no, seq_no, process_name, machine_name, (date(report_date)));",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_production_log_product_report_desc ON production_log (product_id, report_date DESC);",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_production_log_date_machine ON production_log (report_date DESC, machine_name);",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_outsourcing_record_progress_daily ON outsourcing_record (drawing_no, po_no, seq_no, project_name, (date(record_date)));",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_daily_report_report_date_desc ON daily_report (report_date DESC);",
]


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    async with engine.connect() as conn:
        await conn.execution_options(isolation_level="AUTOCOMMIT")
        for sql in INDEX_SQL_LIST:
            LOGGER.info("执行: %s", sql)
            await conn.execute(text(sql))
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
