"""What every route needs: the manager, and the token and Host checks."""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from photoclean.jobs.manager import Manager

COOKIE = "photoclean_token"
_CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def get_manager(request: Request) -> Manager:
    manager: Manager = request.app.state.manager
    return manager


ManagerDep = Annotated[Manager, Depends(get_manager)]


def install_security(app: FastAPI, token: str, port: int) -> None:
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origins = {f"http://{h}" for h in hosts}

    def valid(value: str | None) -> bool:
        return value is not None and secrets.compare_digest(value.encode(), token.encode())

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Host check first: it defeats DNS rebinding, where a foreign name points at 127.0.0.1.
        if request.headers.get("host", "").lower() not in hosts:
            return JSONResponse({"detail": "Unknown host"}, status_code=403)
        # Cookies are shared between ports of one host, so other local pages are refused by origin.
        origin = request.headers.get("origin")
        if origin is not None and origin.lower() not in origins:
            return JSONResponse({"detail": "Unknown origin"}, status_code=403)
        if request.url.path == "/" and "token" in request.query_params:
            if not valid(request.query_params["token"]):
                return JSONResponse({"detail": "This link is out of date"}, status_code=401)
            redirect = RedirectResponse("/", status_code=303)
            redirect.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/")
            return redirect
        if request.url.path.startswith("/api") and not (
            valid(request.headers.get("x-token")) or valid(request.cookies.get(COOKIE))
        ):
            return JSONResponse(
                {"detail": "This page is out of date. Please start PhotoClean again."},
                status_code=401,
            )
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = _CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response
