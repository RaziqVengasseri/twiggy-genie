"""FastAPI application: one deployment hosting the REST API, the MCP server and the Genie agent.

    uvicorn app.main:app --reload            (from the backend/ folder)
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.commerce.errors import CommerceError
from app.config import get_settings
from app.logging_setup import configure_logging, get_logger

log = get_logger("main")


def create_app() -> FastAPI:
    configure_logging()
    settings = get_settings()

    from app.mcp_server.server import build_mcp_endpoint

    mcp_route, mcp_endpoint = build_mcp_endpoint()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with mcp_endpoint.lifespan():
            yield

    app = FastAPI(title="Twiggy Genie", version="1.0.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.exception_handler(CommerceError)
    async def _commerce_error(_request: Request, exc: CommerceError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content={"error": exc.to_dict()})

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"field": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "INVALID_ARGUMENT", "message": "Invalid request", "details": {"errors": details}}},
        )

    from app.api import routes_auth, routes_chat, routes_commerce, routes_meta, routes_voice

    app.include_router(routes_meta.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_commerce.router)
    app.include_router(routes_chat.router)
    app.include_router(routes_voice.router)

    # The MCP endpoint lives at exactly /mcp (no redirect), as the brief's contract requires.
    app.router.routes.append(mcp_route)

    _mount_frontend(app, settings.frontend_dist_dir)
    return app


def _mount_frontend(app: FastAPI, dist_dir: str | None) -> None:
    """Serve the built React app from the same origin when FRONTEND_DIST_DIR is set (local prod mode)."""
    if not dist_dir:
        return
    dist = Path(dist_dir)
    if not (dist / "index.html").exists():
        log.warning("frontend_dist_dir=%s has no index.html; not serving the SPA", dist)
        return
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def _spa(path: str):
        if path.startswith("api/") or path == "mcp":
            return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "Not found"}})
        candidate = dist / path
        if path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(dist / "index.html")


app = create_app()
