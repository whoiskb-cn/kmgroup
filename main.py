# -*- coding: utf-8 -*-
"""
KMGroup 生产管理系统 - 后端主程序
"""

from contextlib import asynccontextmanager
import logging
import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, RedirectResponse, ORJSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.encoders import jsonable_encoder
import json
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select

from auth_session import get_session, clear_expired_sessions
from cache_warmup import warm_caches
from database import engine
from models import Base
from security import hash_password
from routers import (
    search,
    report,
    production,
    orders,
    products,
    users,
    operation_logs,
    shipments,
    inventory,
    config,
    schedule,
    wechat,
    outsourcing,
    material_inventory,
)
from routers.wechat import send_daily_summary_notification

LOGGER = logging.getLogger("KMGroup")

PROTECTED_HTML_PATHS = {
    "/static/search.html",
    "/static/report.html",
    "/static/production.html",
    "/static/orders.html",
    "/static/shipments.html",
    "/static/outsourcing.html",
    "/static/products.html",
    "/static/inventory.html",
    "/static/material_inventory.html",
    "/static/operation_logs.html",
    "/static/users.html",
    "/static/schedule.html",
}

HK_REDIRECT_HTML_PATHS = {
    "/static/search.html",
    "/static/report.html",
    "/static/production.html",
    "/static/schedule.html",
}

PUBLIC_API_PATHS = {
    "/api/users/login",
    "/api/users/logout",
    "/api/health",
}


def _get_cors_settings() -> tuple[list[str], bool]:
    raw_origins = (os.getenv("CORS_ALLOW_ORIGINS") or "").strip()
    if not raw_origins:
        return (
            [
                "http://localhost:2006",
                "http://127.0.0.1:2006",
                "http://localhost:8000",
                "http://127.0.0.1:8000",
            ],
            True,
        )

    origins = [item.strip() for item in raw_origins.split(",") if item.strip()]
    if "*" in origins:
        return ["*"], False
    return origins, True


def _scheduler_enabled() -> bool:
    return (os.getenv("ENABLE_SCHEDULER", "true").strip().lower() != "false")


async def _initialize_database() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # 兼容性处理：自动补全缺失的 unit_price 列
        from sqlalchemy import text
        try:
            await conn.execute(text("ALTER TABLE product ADD COLUMN IF NOT EXISTS unit_price NUMERIC(10, 2) DEFAULT 0;"))
        except Exception as e:
            LOGGER.warning(f"Auto add product.unit_price failed: {e}")

        try:
            await conn.execute(text("ALTER TABLE product DROP COLUMN IF EXISTS material_stock;"))
        except Exception as e:
            LOGGER.warning(f"Auto drop product.material_stock failed: {e}")

        try:
            await conn.execute(text("ALTER TABLE production_log ADD COLUMN IF NOT EXISTS order_type VARCHAR(50) DEFAULT '正常';"))
        except Exception as e:
            LOGGER.warning(f"自动补全 order_type 列失败 (可能已存在): {e}")

        try:
            await conn.execute(text("ALTER TABLE schedule_assignment ADD COLUMN IF NOT EXISTS daily_output NUMERIC(10, 2);"))
        except Exception as e:
            LOGGER.warning(f"自动补全 schedule_assignment.daily_output 列失败 (可能已存在): {e}")

        try:
            await conn.execute(text('ALTER TABLE "order" ADD COLUMN IF NOT EXISTS delivery_date DATE;'))
        except Exception as e:
            LOGGER.warning(f"自动补全 order.delivery_date 列失败 (可能已存在): {e}")

        inventory_columns_sql = [
            "ALTER TABLE inventory ADD COLUMN IF NOT EXISTS plating_defect INTEGER DEFAULT 0;",
            "ALTER TABLE inventory ADD COLUMN IF NOT EXISTS pending_processing INTEGER DEFAULT 0;",
            "ALTER TABLE inventory ADD COLUMN IF NOT EXISTS processing_batch_qty INTEGER DEFAULT 0;",
            "ALTER TABLE inventory ADD COLUMN IF NOT EXISTS processing_defect INTEGER DEFAULT 0;",
            "CREATE TABLE IF NOT EXISTS material_inventory (id SERIAL PRIMARY KEY, supplier VARCHAR(100), material_spec VARCHAR(200) NOT NULL, bar_length_m NUMERIC(10, 2), remaining_qty INTEGER DEFAULT 0, unit_weight_kg NUMERIC(10, 3), total_weight_kg NUMERIC(10, 3), created_at TIMESTAMP DEFAULT NOW(), updated_at TIMESTAMP DEFAULT NOW());",
            "CREATE INDEX IF NOT EXISTS ix_material_inventory_supplier ON material_inventory (supplier);",
            "CREATE INDEX IF NOT EXISTS ix_material_inventory_material_spec ON material_inventory (material_spec);",
        ]
        for column_sql in inventory_columns_sql:
            try:
                await conn.execute(text(column_sql))
            except Exception as e:
                LOGGER.warning(f"自动补全库存闭环字段失败: {column_sql} / {e}")

        index_sql_list = [
            "CREATE INDEX IF NOT EXISTS ix_order_updated_at_desc ON \"order\" (updated_at DESC);",
            "CREATE INDEX IF NOT EXISTS ix_order_product_po_seq ON \"order\" (product_id, po_no, seq_no);",
            "CREATE INDEX IF NOT EXISTS ix_order_delivery_date ON \"order\" (delivery_date);",
            "CREATE INDEX IF NOT EXISTS ix_production_log_product_report_desc ON production_log (product_id, report_date DESC);",
            "CREATE INDEX IF NOT EXISTS ix_daily_report_report_date_desc ON daily_report (report_date DESC);",
            "CREATE INDEX IF NOT EXISTS ix_production_log_report_date_desc ON production_log (report_date DESC);",
            "CREATE INDEX IF NOT EXISTS ix_outsourcing_record_date_desc ON outsourcing_record (record_date DESC);",
            "CREATE INDEX IF NOT EXISTS ix_operation_log_created_at_desc ON operation_log (created_at DESC);",
        ]
        for index_sql in index_sql_list:
            try:
                await conn.execute(text(index_sql))
            except Exception as e:
                LOGGER.warning(f"自动创建性能索引失败: {index_sql} / {e}")

        # 启用 pg_trgm 扩展，为 ILIKE '%...%' 模糊搜索提供 GIN 索引支持
        # 没有这个扩展时，所有带前导通配符的搜索都会全表扫描
        try:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm;"))
        except Exception as e:
            LOGGER.warning(f"启用 pg_trgm 扩展失败（需要 PG 超级用户权限）: {e}")

        trgm_index_sql_list = [
            # 产品库 - 几乎所有页面都搜
            "CREATE INDEX IF NOT EXISTS ix_product_drawing_no_trgm ON product USING gin (drawing_no gin_trgm_ops);",
            "CREATE INDEX IF NOT EXISTS ix_product_code_trgm ON product USING gin (code gin_trgm_ops);",
            "CREATE INDEX IF NOT EXISTS ix_product_name_trgm ON product USING gin (name gin_trgm_ops);",
            "CREATE INDEX IF NOT EXISTS ix_product_category_trgm ON product USING gin (category gin_trgm_ops);",
            # 订单
            "CREATE INDEX IF NOT EXISTS ix_order_po_no_trgm ON \"order\" USING gin (po_no gin_trgm_ops);",
            # 生产日志
            "CREATE INDEX IF NOT EXISTS ix_production_log_drawing_trgm ON production_log USING gin (drawing_no gin_trgm_ops);",
            "CREATE INDEX IF NOT EXISTS ix_production_log_po_trgm ON production_log USING gin (po_no gin_trgm_ops);",
            "CREATE INDEX IF NOT EXISTS ix_production_log_machine_trgm ON production_log USING gin (machine_name gin_trgm_ops);",
            # 外协
            "CREATE INDEX IF NOT EXISTS ix_outsourcing_project_trgm ON outsourcing_record USING gin (project_name gin_trgm_ops);",
            "CREATE INDEX IF NOT EXISTS ix_outsourcing_drawing_trgm ON outsourcing_record USING gin (drawing_no gin_trgm_ops);",
            "CREATE INDEX IF NOT EXISTS ix_outsourcing_customer_trgm ON outsourcing_record USING gin (customer gin_trgm_ops);",
            "CREATE INDEX IF NOT EXISTS ix_operation_log_content_trgm ON operation_log USING gin (content gin_trgm_ops);",
        ]
        for index_sql in trgm_index_sql_list:
            try:
                await conn.execute(text(index_sql))
            except Exception as e:
                LOGGER.warning(f"自动创建性能索引失败: {index_sql} / {e}")


async def _initialize_default_admin() -> None:
    from database import AsyncSessionLocal
    from models import User

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).limit(1))
        if result.scalar():
            return

        admin_username = (os.getenv("ADMIN_USERNAME") or "").strip()
        admin_password = os.getenv("ADMIN_PASSWORD") or ""
        if admin_username and admin_password:
            admin = User(
                username=admin_username,
                password_hash=hash_password(admin_password),
                role="admin",
            )
            db.add(admin)
            await db.commit()
        else:
            LOGGER.warning("数据库为空，但未提供 ADMIN_USERNAME/ADMIN_PASSWORD，已跳过默认管理员初始化。")


def _create_scheduler() -> AsyncIOScheduler | None:
    if not _scheduler_enabled():
        return None

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        send_daily_summary_notification,
        CronTrigger(hour=10, minute=0),
        id="daily_summary_report",
        replace_existing=True,
    )
    # 缓存预热：每 45 秒在后台刷新 /production/progress 和 /schedule/gantt
    # TTL=60s，所以用户永远命中缓存
    scheduler.add_job(
        warm_caches,
        IntervalTrigger(seconds=45),
        id="cache_warmup",
        replace_existing=True,
        coalesce=True,       # 若上次还没跑完，跳过本次而不是堆积
        max_instances=1,
    )
    return scheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用启动时初始化数据库、定时任务和默认管理员。"""
    scheduler = _create_scheduler()
    try:
        await _initialize_database()
        await _initialize_default_admin()
    except Exception:
        LOGGER.exception("数据库初始化失败")

    if scheduler is not None:
        try:
            scheduler.start()
            app.state.scheduler = scheduler
        except Exception:
            LOGGER.exception("定时任务启动失败")
            scheduler = None

    # 启动后立即预热一次，避免第一个用户访问时承担冷启动开销
    try:
        await warm_caches()
    except Exception:
        LOGGER.exception("启动预热失败")

    yield

    if scheduler is not None:
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            LOGGER.exception("定时任务关闭失败")

    try:
        await engine.dispose()
    except Exception:
        LOGGER.exception("数据库连接释放失败")


app = FastAPI(
    title="KMGroup 生产管理系统",
    description="KMGroup 生产管理后端 API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
    default_response_class=ORJSONResponse,
    json_encoders={
        str: lambda v: v if isinstance(v, str) else str(v),
    }
)

cors_origins, cors_allow_credentials = _get_cors_settings()

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=cors_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 响应 GZip 压缩，对 JSON 大列表能减少 70-90% 带宽
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    path = request.url.path
    clear_expired_sessions()

    if path in PROTECTED_HTML_PATHS:
        session = get_session(request.cookies.get("km_session"))
        if not session:
            return RedirectResponse(url="/", status_code=302)
        # 香港/内地用户默认仅使用订单管理页，访问受限页面时统一跳转
        if (session.get("role") or "").lower() in {"hongkong", "mainland"} and path in HK_REDIRECT_HTML_PATHS:
            return RedirectResponse(url="/static/orders.html", status_code=302)
        request.state.session_user = session

    if path.startswith("/api/") and path not in PUBLIC_API_PATHS:
        session = get_session(request.cookies.get("km_session"))
        if not session:
            return ORJSONResponse(status_code=401, content={"code": 401, "detail": "请先登录"})
        request.state.session_user = session

    response = await call_next(request)

    # 强制为 HTML 文件设置 charset=utf-8，防止中文乱码
    if path.endswith(".html"):
        ct = response.headers.get("content-type", "")
        if "text/html" in ct and "charset" not in ct.lower():
            response.headers["content-type"] = "text/html; charset=utf-8"

    return response


@app.middleware("http")
async def cache_control_middleware(request: Request, call_next):
    """按路径设置 Cache-Control 头，让浏览器最大化复用静态资源。"""
    response = await call_next(request)
    # 仅对成功响应设置缓存策略；路由已自行设置时不覆盖
    if 200 <= response.status_code < 300 and "cache-control" not in response.headers:
        path = request.url.path
        if path.startswith("/api/"):
            # API 响应后端已有 TTL 缓存，浏览器不要二次缓存避免脏数据
            response.headers["Cache-Control"] = "no-store"
        elif path == "/" or path.endswith(".html"):
            # HTML 入口页每次必须验证
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        elif path.startswith("/static/vendor/"):
            # 第三方库（Vue/axios/three 等）固定版本，缓存 7 天
            response.headers["Cache-Control"] = "public, max-age=604800"
        elif path.startswith("/static/models/") or path.startswith("/static/background/"):
            # 3D 模型、背景图基本不变，缓存 30 天
            response.headers["Cache-Control"] = "public, max-age=2592000"
        elif path.startswith("/static/css/") or path.startswith("/static/js/"):
            # 自己的 CSS/JS 经常改动，每次请求必须重新校验（未变时由 ETag 返回 304，无额外开销）
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


app.include_router(search.router, prefix="/api")
app.include_router(report.router, prefix="/api")
app.include_router(production.router, prefix="/api")
app.include_router(schedule.router, prefix="/api")
app.include_router(orders.router, prefix="/api")
app.include_router(shipments.router, prefix="/api")
app.include_router(inventory.router, prefix="/api")
app.include_router(material_inventory.router, prefix="/api")
app.include_router(products.router, prefix="/api")
app.include_router(users.router, prefix="/api")
app.include_router(operation_logs.router, prefix="/api")
app.include_router(config.router, prefix="/api")
app.include_router(outsourcing.router, prefix="/api")
app.include_router(wechat.router)

_static_dir = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=_static_dir), name="static")


@app.get("/", include_in_schema=False)
async def serve_index():
    """返回登录页，并清理旧会话 Cookie。"""
    index_path = os.path.join(os.path.dirname(__file__), "static", "index.html")
    response = FileResponse(index_path)
    response.delete_cookie("km_session", path="/")
    return response


@app.get("/api/health", tags=["系统"])
async def health_check():
    return {"status": "ok", "service": "KMGroup生产管理系统"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=os.getenv("APP_HOST", "0.0.0.0"),
        port=int(os.getenv("APP_PORT") or "2006"),
        reload=(os.getenv("APP_DEBUG", "").strip().lower() == "true"),
    )
