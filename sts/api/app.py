"""FastAPI 应用：装配路由、统一错误、托管前端产物。

用法：
    python -m sts.api                 # http://127.0.0.1:8600
    STS_API_PORT=8601 python -m sts.api

生产形态是「一个进程同时提供 API 与前端静态文件」：``web/dist`` 存在时，
根路径直接返回 SPA 的 ``index.html``，前端用相对路径 ``/api/...`` 调接口，
不需要配置 CORS，也不需要第二个端口。开发时前端跑 Vite（5173），
由 ``web/vite.config.ts`` 的 proxy 转发到本服务。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from sts.paths import PROJECT_ROOT

logger = logging.getLogger("sts.api")

WEB_DIST = PROJECT_ROOT / "web" / "dist"


def _install_error_handlers(app: FastAPI) -> None:
    """把「可展示给用户的错误」与「程序异常」分开返回。

    记账、持仓、基金这些服务抛的是 ``ValueError`` 子类（TradeError / PositionError /
    FundError / CashError），它们代表用户的输入问题，应当原样展示；
    其余异常一律 500 且不泄露堆栈。
    """
    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(ValueError)
    async def _value_error(_: Request, exc: ValueError):  # noqa: ANN202
        return JSONResponse(status_code=400, content={"detail": str(exc) or "参数不合法"})

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):  # noqa: ANN202
        first = (exc.errors() or [{}])[0]
        loc = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        message = first.get("msg") or "请求参数不合法"
        return JSONResponse(
            status_code=422,
            content={"detail": f"{loc}: {message}" if loc else message},
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):  # noqa: ANN202
        logger.exception("未处理的接口异常: %s", exc)
        return JSONResponse(status_code=500, content={"detail": "服务端异常，请查看后端日志"})


def _mount_spa(app: FastAPI) -> None:
    """托管 ``web/dist``：静态资源走 /assets，其余路径回落 index.html。

    必须在所有 ``/api`` 路由注册之后挂载，否则根路径会抢走接口。
    """
    if not WEB_DIST.exists():
        @app.get("/", include_in_schema=False)
        async def _no_frontend():  # noqa: ANN202
            return JSONResponse(
                status_code=200,
                content={
                    "service": "sts-api",
                    "detail": "前端尚未构建：在 web/ 下执行 pnpm install && pnpm build",
                    "docs": "/docs",
                },
            )
        return

    assets = WEB_DIST / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

    index = WEB_DIST / "index.html"

    @app.get("/", include_in_schema=False)
    async def _index():  # noqa: ANN202
        return FileResponse(index)

    @app.get("/{full_path:path}", include_in_schema=False)
    async def _spa_fallback(full_path: str):  # noqa: ANN202
        candidate = (WEB_DIST / full_path).resolve()
        try:
            candidate.relative_to(WEB_DIST.resolve())
        except ValueError:
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(index)


def create_app() -> FastAPI:
    from sts.api.routers import (
        accounts,
        funds,
        futures,
        market,
        meta,
        monitor,
        screener,
        settings,
        stocks,
        trades,
        watchlist,
    )

    app = FastAPI(
        title="STS API",
        version="0.3.0",
        description="STS（Smarter Trade System）本地 HTTP 接口：行情 / 持仓 / 交易 / 监控 / 设置。",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )

    # 开发期前端跑在 5173，允许本机跨端口；生产由同源托管，实际不会用到。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173", "http://localhost:5173",
            "http://127.0.0.1:4173", "http://localhost:4173",
        ],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    _install_error_handlers(app)

    for router in (
        meta.router,
        market.router,
        stocks.router,
        watchlist.router,
        accounts.router,
        trades.router,
        funds.router,
        futures.router,
        screener.router,
        monitor.router,
        settings.router,
    ):
        app.include_router(router, prefix="/api")

    _mount_spa(app)
    return app


app = create_app()


def main() -> None:
    import uvicorn

    host = os.getenv("STS_API_HOST", "127.0.0.1")
    port = int(os.getenv("STS_API_PORT", "8600"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
