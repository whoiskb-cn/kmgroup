# KMGroup 生产管理系统

> 基于 FastAPI + PostgreSQL 的现代化制造业生产管理平台

一个面向中小型制造企业的全流程生产管理系统，覆盖从订单下达、排产、生产追踪、库存周转到出货交付的完整闭环，并通过企业微信实现移动端实时协同。

![Python](https://img.shields.io/badge/Python-3.12+-blue.svg)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688.svg)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-14+-336791.svg)
![License](https://img.shields.io/badge/License-MIT-green.svg)

---

## ✨ 核心特性

- **订单全生命周期管理** — 从录入、排产、生产到出货闭环追踪
- **可视化甘特图排产** — 自动算料 / 拖拽调整 / Excel 导出 / 120 天日期范围
- **8 工序流水线追踪** — 实时工序状态、ETA 预测、每日产能统计
- **3D 产品档案** — 支持上传 STP / STEP / GLB 模型，浏览器直接查看
- **多仓库存管理** — 成品库 / 待电镀 / 寄电镀 多状态库存周转
- **企业微信深度集成** — 命令式查询 / 出入库登记 / 每日 10 点自动汇总推送
- **多角色权限** — 管理员 / 操作工 / 香港 / 大陆 四级权限模型
- **批量数据导入** — 订单 / 出货 / 报表全支持 Excel 一键导入
- **高性能异步架构** — FastAPI + asyncpg + 多层缓存，毫秒级响应

---

## 📦 功能模块

| 模块 | 功能要点 |
|------|---------|
| 📋 **订单管理** | 订单 CRUD、批量导入、材料需求自动计算 |
| 📅 **订单排产** | Gantt 图可视化排产、缩放、Excel 导出、120 天范围 |
| ⚙️ **生产进度** | 8 工序状态机、完工标记、ETA 计算、每日产出统计 |
| 🔩 **产品管理** | 产品档案、3D 模型上传（STP/STEP → GLB）、工时配置 |
| 📦 **仓库库存** | 库存查询、入/出库、待电镀、半成品管理 |
| 🚚 **出货记录** | 出货登记、批量导入、库存自动扣减 |
| 📊 **生产报表** | 生产日志、达标率计算、批量导入 |
| 🔍 **进度查询** | 图号搜索、订单+库存+生产进度综合视图 |
| 🤝 **外协管理** | 外协订单追踪、外协厂商管理 |
| 💬 **微信集成** | 企业微信命令交互、自定义菜单、每日汇总 |

---

## 🛠 技术栈

| 层 | 技术 |
|---|------|
| **后端框架** | FastAPI + Uvicorn |
| **ORM** | SQLAlchemy 2.x (async) |
| **数据库** | PostgreSQL 14+ / asyncpg |
| **任务调度** | APScheduler |
| **认证** | HMAC-SHA256 签名会话（12h TTL）|
| **密码加密** | PBKDF2-SHA256（390000 迭代）|
| **企业微信** | wechatpy-enterprise |
| **数据处理** | openpyxl + pandas |
| **前端** | Vue 3 (CDN) + Tailwind CSS + model-viewer |
| **缓存** | 进程内多层缓存（订单 / 库存 / 产品）|

---

## 🚀 快速开始

### 环境要求

- Python 3.12+
- PostgreSQL 14+
- Docker & Docker Compose（推荐）

### 方式一：Docker Compose（推荐）

```bash
# 1. 克隆项目
git clone https://github.com/whoiskb-cn/gatewayproxy.git
cd gatewayproxy

# 2. 复制环境变量模板并填入实际值
cp .env.example .env
# 编辑 .env，至少填写 DB_PASSWORD / SECRET_KEY / ADMIN_PASSWORD

# 3. 启动
docker-compose up -d

# 4. 查看日志
docker-compose logs -f app
```

服务启动后访问 `http://localhost:2006`，使用 `.env` 中配置的管理员账号登录。

### 方式二：本地开发

```bash
# 1. 创建虚拟环境
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

# 2. 安装依赖
pip install -r requirements.txt

# 3. 配置 .env
cp .env.example .env

# 4. 初始化数据库索引（可选，已有数据时）
python optimize_indexes.py

# 5. 启动服务
uvicorn main:app --host 0.0.0.0 --port 2006 --reload
```

### 方式三：前端样式构建（仅在修改 Tailwind 配置时）

```bash
npm install
npm run build:css
```

---

## ⚙️ 配置说明

### 基础环境变量

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `DB_HOST` | 数据库地址 | `localhost` |
| `DB_PORT` | 数据库端口 | `5432` |
| `DB_NAME` | 数据库名 | `kmgroup_db` |
| `DB_USER` | 数据库用户 | `postgres` |
| `DB_PASSWORD` | 数据库密码 | **必填** |
| `SECRET_KEY` | 会话签名密钥 | **必填** |
| `ADMIN_USERNAME` | 初始管理员账号 | `admin` |
| `ADMIN_PASSWORD` | 初始管理员密码 | **必填** |
| `APP_PORT` | 服务端口 | `2006` |
| `APP_DEBUG` | 调试模式 | `false` |
| `ENABLE_SCHEDULER` | 启用定时任务 | `true` |

### 企业微信配置（可选）

| 变量 | 说明 |
|------|------|
| `WECHAT_TOKEN` | 回调 Token |
| `WECHAT_ENCODING_AES_KEY` | AES 加密密钥 |
| `WECHAT_CORP_ID` | 企业 ID |
| `WECHAT_SECRET` | 应用 Secret |
| `WECHAT_AGENT_ID` | 应用 AgentId |
| `WECHAT_PROXY` | HTTP 代理（境外部署可选）|
| `WECHAT_ADMIN_USER_IDS` | 管理员用户 ID（逗号分隔）|
| `WECHAT_NORMAL_USER_IDS` | 普通用户 ID（逗号分隔）|

> 💡 企业微信配置可在系统启动后通过 Web UI 的「系统配置」页面修改，无需重启服务。

---

## 📂 目录结构

```
.
├── main.py                  # FastAPI 入口
├── models.py                # SQLAlchemy ORM 模型
├── database.py              # 数据库连接配置
├── security.py              # 密码哈希与会话签名
├── auth_session.py          # 会话管理
├── product_service.py       # 产品自动建档
├── seq_utils.py             # PO/序号工具
├── import_utils.py          # Excel/CSV 导入工具
├── wechat_runtime.py        # 企业微信运行时
├── app_caches.py            # 应用级缓存
├── cache_utils.py           # 缓存工具
├── cache_warmup.py          # 缓存预热
├── optimize_indexes.py      # 数据库索引优化脚本
├── routers/                 # API 路由
│   ├── users.py             # 用户认证 & 管理
│   ├── orders.py            # 订单
│   ├── products.py          # 产品
│   ├── production.py        # 生产进度
│   ├── inventory.py         # 库存
│   ├── shipments.py         # 出货
│   ├── report.py            # 报表
│   ├── search.py            # 进度查询
│   ├── schedule.py          # 排产 (Gantt)
│   ├── outsourcing.py       # 外协
│   ├── config.py            # 系统配置
│   └── wechat.py            # 企业微信
├── static/                  # 前端
│   ├── *.html               # 各业务页面
│   ├── css/                 # 样式（含 Tailwind 产物）
│   ├── js/                  # 公共脚本
│   ├── vendor/              # Vue / axios / xlsx / model-viewer
│   ├── models/              # 3D 模型 (gitignored)
│   └── background/          # 背景图片
├── config/                  # 运行时配置目录
│   └── config.json.example
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── package.json             # Tailwind 构建脚本
├── tailwind.config.js
└── .env.example
```

---

## 📖 API 文档

服务启动后自动生成的交互式 API 文档：

- **Swagger UI**: `http://localhost:2006/api/docs`
- **ReDoc**: `http://localhost:2006/api/redoc`

---

## 💬 企业微信命令

### 管理员可用命令

| 命令 | 说明 |
|------|------|
| `库存 图号` | 查询库存 |
| `进度 图号` | 查询生产进度 |
| `订单 图号` | 查询订单 |
| `入库 图号 数量` | 产品入库 |
| `待电镀 图号 数量` | 待电镀入库 |
| `寄电镀 图号 数量` | 寄电镀出库 |
| `出货 图号 PO 序号 数量` | 产品出货 |
| `报表 机床 图号 PO 序号 数量 时间 工序` | 上报生产记录 |
| `修改 图号 数量` | 库存修正 |

### 普通用户可用

库存查询、产品入库、待电镀入库、寄电镀出库、产品出货、报表上传

### 自动推送

每日 10:00 自动向所有管理员推送昨日生产汇总（订单完成情况、库存变动、产能达标率）。

---

## 🗃 数据模型

| 模型 | 说明 |
|------|------|
| `User` | 用户（admin / operator / hongkong / mainland）|
| `Product` | 产品（图号、8 工序工时、3D 模型路径）|
| `Order` | 订单（关联产品、PO/序号、数量）|
| `ProductionLog` | 生产日志 |
| `ProductionProcessState` | 工序完成状态 |
| `ProductionOrderState` | 订单完成状态 |
| `InventoryItem` | 库存（可出货 / 待电镀）|
| `Shipment` | 出货记录 |
| `Outsourcing` | 外协订单 |
| `DailyReport` | 每日汇总 |

---

## 🔒 安全说明

- 所有密码使用 PBKDF2-SHA256（390000 次迭代）加盐存储
- 会话使用 HMAC-SHA256 签名，12 小时 TTL，自动续期
- 敏感配置（DB / 微信凭据）通过环境变量或 `config/config.json` 注入，**永远不提交到代码库**
- 生产环境务必：
  - 自定义 `SECRET_KEY`（建议 64 字符随机串）
  - 设置 `SESSION_COOKIE_SECURE=true`
  - 收紧 `CORS_ALLOW_ORIGINS` 白名单
  - 关闭 `APP_DEBUG`

---

## 🤝 贡献

欢迎提交 Issue 与 Pull Request。提交 PR 前请确保：

1. 通过本地启动测试
2. 不要提交 `.env`、`config/config.json` 等敏感文件
3. 遵循现有代码风格

---

## 📄 License

MIT License — 详见 [LICENSE](LICENSE)
