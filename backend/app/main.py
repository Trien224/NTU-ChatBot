"""FastAPI application entrypoint for NTU EduBot - AI Academic Advisor."""
import asyncio
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple
from fastapi import FastAPI, HTTPException, Response, status
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from app.api.router import api_router
from app.core.config import settings
from app.core.key_manager import key_manager
from app.core.logging import get_logger, request_id_ctx, setup_logging
from app.core.security import setup_cors
from app.core.telemetry import init_telemetry, shutdown_telemetry
from app.db.mongodb import close_mongo_connection, connect_to_mongo, get_database, mongo_manager
from app.db.repositories.vector_repo import vector_repo

# Configure structured JSON logging
setup_logging(level="DEBUG" if settings.DEBUG else "INFO")
logger = get_logger("ntu_edubot")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage application startup and shutdown lifecycle events."""
    setup_logging(level="DEBUG" if settings.DEBUG else "INFO")
    try:
        init_telemetry()
    except Exception as exc:
        logger.warning("OpenTelemetry initialization warning: %s", exc)
    logger.info("Initializing NTU EduBot API backend services...")
    try:
        await connect_to_mongo()
        from app.db.repositories.chat_repo import chat_repo
        await chat_repo.cleanup_duplicate_generic_sessions()
    except Exception as exc:
        logger.warning(
            "MongoDB Atlas connection could not be established at startup: %s. "
            "Please verify MONGO_URI in your .env configuration.",
            exc,
        )

    try:
        await vector_repo.ensure_ready()
    except Exception as exc:
        logger.warning("Vector store initialization warning: %s", exc)

    yield

    logger.info("Gracefully shutting down NTU EduBot API backend services...")
    try:
        await vector_repo.close()
    except Exception as exc:
        logger.warning("Vector store close warning: %s", exc)
    await close_mongo_connection()
    try:
        shutdown_telemetry()
    except Exception as exc:
        logger.warning("OpenTelemetry shutdown warning: %s", exc)


class RequestContextLoggingMiddleware:
    """Pure ASGI middleware propagating X-Request-ID and logging HTTP latency without buffering SSE."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    @staticmethod
    def _extract_request_id(scope: Scope) -> str:
        """Read and sanitize incoming X-Request-ID or generate a fresh UUID hex."""
        for raw_name, raw_value in scope.get("headers", ()):
            if raw_name.lower() == b"x-request-id":
                candidate = raw_value.decode("latin-1", errors="ignore")
                cleaned = candidate.replace("\r", "").replace("\n", "").strip()[:128]
                if cleaned:
                    return cleaned
        return uuid.uuid4().hex

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Bind request_id_ctx, inject X-Request-ID response header, and log HTTP metrics."""
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        req_id = self._extract_request_id(scope)
        token = request_id_ctx.set(req_id)
        start = time.perf_counter()
        status_code: int = 500
        exc_error: Optional[str] = None
        method: str = str(scope.get("method", "GET"))
        path: str = str(scope.get("path", "/"))

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 200))
                headers: List[Tuple[bytes, bytes]] = list(message.get("headers", ()))
                has_header = any(k.lower() == b"x-request-id" for k, _ in headers)
                if not has_header:
                    headers.append((b"x-request-id", req_id.encode("latin-1", errors="ignore")))
                    message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            exc_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            is_error = exc_error is not None or status_code >= 500
            extra: Dict[str, Any] = {
                "event": "http_request",
                "stage": "http",
                "latency_ms": latency_ms,
                "status": "error" if is_error else "ok",
                "meta": {
                    "method": method,
                    "path": path,
                    "status_code": status_code,
                },
            }
            if exc_error is not None:
                extra["error"] = exc_error
            if is_error:
                logger.error("http_request", extra=extra)
            else:
                logger.info("http_request", extra=extra)
            request_id_ctx.reset(token)


app = FastAPI(
    title=settings.APP_NAME,
    description="Hệ thống AI Tra cứu Quy chế Học vụ Đại học Nguyễn Trãi ứng dụng RAG (Retrieval-Augmented Generation)",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# Configure Cross-Origin Resource Sharing (CORS)
setup_cors(app, allowed_origins=settings.CORS_ALLOWED_ORIGINS)

# Outermost HTTP context and structured latency logging middleware
app.add_middleware(RequestContextLoggingMiddleware)

# Mount RESTful and SSE API routers (/api/v1/...)
app.include_router(api_router)

BASE_DIR = Path(__file__).resolve().parents[2]
FRONTEND_DIR = BASE_DIR / "frontend"

for mount_path, subdir in (("/css", "css"), ("/js", "js"), ("/assets", "assets")):
    target_dir = FRONTEND_DIR / subdir
    if target_dir.is_dir():
        app.mount(mount_path, StaticFiles(directory=str(target_dir)), name=f"frontend_{subdir}")


@app.get("/", response_class=HTMLResponse, tags=["Interface"], summary="Cổng Sinh viên NTU EduBot")
async def root() -> HTMLResponse:
    """Serve the Student Portal HTML page with cache disabled."""
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy giao diện Cổng Sinh viên (frontend/index.html).",
        )
    return HTMLResponse(
        content=index_path.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@app.get("/admin", response_class=HTMLResponse, tags=["Interface"], summary="Cổng Giáo vụ & Quản trị Quy chế")
async def admin_portal() -> HTMLResponse:
    """Serve the Admin Portal HTML page with cache disabled."""
    admin_path = FRONTEND_DIR / "admin.html"
    if not admin_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy giao diện Cổng Giáo vụ (frontend/admin.html).",
        )
    return HTMLResponse(
        content=admin_path.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@app.get("/api/v1/status", tags=["Interface"], summary="Trạng thái API")
async def api_status() -> Dict[str, Any]:
    """Return API status metadata and documentation endpoints."""
    return {
        "app_name": settings.APP_NAME,
        "status": "online",
        "version": "1.0.0",
        "docs_url": "/docs",
        "api_v1": "/api/v1",
    }


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> Response:
    """Return 204 No Content to prevent browser 404 logs when opening /docs."""
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get(
    "/health",
    tags=["Health"],
    summary="Kiểm tra tình trạng hệ thống",
    description="Kiểm tra kết nối tới cơ sở dữ liệu MongoDB Atlas và số lượng Gemini API Keys sẵn sàng.",
)
async def health_check() -> Any:
    """Health check endpoint probing direct MongoDB connection with 1.5s timeout and available AI keys."""
    keys_count = key_manager.total_keys

    # Automatically re-attach client to the active event loop if closed or changed in async test
    if mongo_manager.client is not None:
        try:
            get_io_loop = getattr(mongo_manager.client, "get_io_loop", None)
            if callable(get_io_loop):
                client_loop = get_io_loop()
                if isinstance(client_loop, asyncio.AbstractEventLoop):
                    current_loop = asyncio.get_running_loop()
                    if client_loop.is_closed() or (current_loop and client_loop is not current_loop):
                        get_database()
        except Exception:
            pass

    vector_store_info = await vector_repo.ping_vector_store()

    if not mongo_manager.client:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "degraded",
                "database": "disconnected",
                "vector_store": vector_store_info,
                "gemini_keys_available": keys_count,
                "version": "1.0.0",
            },
        )

    try:
        await asyncio.wait_for(mongo_manager.client.admin.command("ping"), timeout=1.5)
        if (
            vector_store_info.get("backend") == "qdrant"
            and not getattr(settings, "QDRANT_FAIL_OPEN", True)
            and vector_store_info.get("status") != "connected"
        ):
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "status": "degraded",
                    "database": "connected",
                    "vector_store": vector_store_info,
                    "gemini_keys_available": keys_count,
                    "version": "1.0.0",
                },
            )
        return {
            "status": "healthy",
            "database": "connected",
            "vector_store": vector_store_info,
            "gemini_keys_available": keys_count,
            "version": "1.0.0",
        }
    except Exception as err:
        logger.warning("MongoDB health check ping failed or timed out: %s", err)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "degraded",
                "database": "disconnected",
                "vector_store": vector_store_info,
                "gemini_keys_available": keys_count,
                "version": "1.0.0",
            },
        )
