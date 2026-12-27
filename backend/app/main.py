"""FastAPI application: one deployment hosting the REST API, the MCP server and the Genie agent.

    uvicorn app.main:app --reload            (from the backend/ folder)
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app import provider
from app.commerce.errors import CommerceError
from app.config import get_settings
from app.logging_setup import configure_logging, get_logger
from app.web_security import SecurityHeaders

log = get_logger("main")


def create_app() -> FastAPI:
    configure_logging()
    settings = get_settings()

    from app.mcp_server.server import build_mcp_endpoint

    mcp_route, mcp_endpoint = build_mcp_endpoint()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if settings.llm_enabled:
            provider.kept_open()  # now, so the first visitor does not wait for it
        async with mcp_endpoint.lifespan():
            yield
        await provider.close()

    app = FastAPI(title="Twiggy Genie", version="1.0.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    app.add_middleware(SecurityHeaders)  # added last, so it is the outermost: errors and refusals get the headers too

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


class _Assets(StaticFiles):
    """Their names contain a hash of the content, so a browser may keep them."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def _mount_frontend(app: FastAPI, dist_dir: str | None) -> None:
    """Serve the built React app from the same origin when FRONTEND_DIST_DIR is set (local prod mode)."""
    if not dist_dir:
        return
    dist = Path(dist_dir)
    if not (dist / "index.html").exists():
        log.warning("frontend_dist_dir=%s has no index.html; not serving the SPA", dist)
        return
    app.mount("/assets", _Assets(directory=dist / "assets"), name="assets")
    # A fixed list of files. A requested path is only looked up here, never joined to a folder, so "../.env" finds nothing.
    files = {file.name: file for file in dist.iterdir() if file.is_file() and file.name != "index.html"}

    @app.get("/{path:path}", include_in_schema=False)
    async def _spa(path: str):
        if path.startswith("api/") or path == "mcp":
            return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "Not found"}})
        if path in files:
            return FileResponse(files[path])
        # The page itself is checked again on every visit, or a browser could ask for scripts of an older version.
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})


app = create_app()
