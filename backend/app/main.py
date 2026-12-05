"""文物修复保护档案系统 后端服务入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 8000
健康检查：GET /api/health
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import ROUTERS
from app.routers.resource import cross_router
from app.routers.census import census_router, module_alias_router
from app.store import store

app = FastAPI(title="文物修复保护档案系统", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查：确认服务已经监听、示例数据已经就绪。"""
    return {"ok": True, "app": settings.app_name, "modules": len(store.module_names())}


@app.get("/api/overview")
def overview() -> dict[str, object]:
    """运营概览：把各业务模块的待处理量汇总成看板卡片。"""
    return store.overview()


# 跨模块查询路由，prefix由main.py指定，放在 /api/{module} 之前注册
app.include_router(cross_router, prefix="/api/cross")

# 普查批量签收领域路由（固定前缀，须在 /api/{module} 动态路由之前注册）。
# 同时挂载 /api/census-signoff 别名前缀，方便不同调用方接入。
app.include_router(census_router, prefix="/api/census")
app.include_router(census_router, prefix="/api/census-signoff")
# 兼容既有跨模块路由风格与 survey 命名
app.include_router(census_router, prefix="/api/cross/census")
app.include_router(census_router, prefix="/api/survey")
# 贴近既有模块的兼容入口（/api/damage_assess/batch-sign 等）
app.include_router(module_alias_router)

# 资源路由含 /api/{module}，必须放在 health / overview / cross / census 之后注册，
# 否则固定路径会被动态路径抢先匹配。
for module in ROUTERS:
    app.include_router(module.router)
