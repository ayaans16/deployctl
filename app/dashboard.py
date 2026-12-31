"""
local web dashboard for releases, logs and rollbacks.

it can change what's running on the VPS, so it only listens on localhost,
rejects other Host headers (DNS rebinding), and requires a per-run token on
every /api request so other websites can't drive it from your browser.
"""

import secrets
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import status

PAGE = Path(__file__).parent / "static" / "dashboard.html"
HOSTS = ["127.0.0.1", "localhost"]
CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; "
    "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


class Rollback(BaseModel):
    release: str


def create_app(token):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        sent = request.headers.get("x-deployctl-token", "")
        if request.url.path.startswith("/api/") and not secrets.compare_digest(sent.encode(), token.encode()):
            return JSONResponse({"error": "Reload the page to continue."}, status_code=403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["Cache-Control"] = "no-store"
        return response

    # added last so it runs first
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)

    @app.exception_handler(status.StatusError)
    def status_error(request: Request, error: status.StatusError):
        return JSONResponse({"error": str(error)}, status_code=502)

    @app.get("/")
    def page():
        return HTMLResponse(PAGE.read_text(encoding="utf-8").replace("__TOKEN__", token))

    @app.get("/api/overview")
    def overview():
        return status.overview()

    @app.get("/api/logs")
    def logs():
        return {"logs": status.logs()}

    @app.post("/api/rollback")
    def rollback(body: Rollback):
        ok, output = status.roll_back_to(body.release)
        return {"ok": ok, "output": output}

    return app


def serve(port):
    print(f"Dashboard running at http://127.0.0.1:{port} (Ctrl+C to stop)")
    uvicorn.run(create_app(secrets.token_urlsafe(32)), host="127.0.0.1", port=port, log_level="warning")
    return True
