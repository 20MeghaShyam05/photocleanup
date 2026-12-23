"""The web server: one process serves the API and the built frontend."""

from __future__ import annotations

import logging
import secrets
import shutil
import socket
import subprocess
import threading
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from photoclean import __version__
from photoclean.actions.undo import CannotUndo
from photoclean.api import routes_actions, routes_fs, routes_photos, routes_scans
from photoclean.api.deps import install_security
from photoclean.config import AppPaths
from photoclean.db import repo
from photoclean.instance import InstanceLock
from photoclean.jobs.manager import Busy, Manager, NeedsConfirmation, Refused
from photoclean.logs import setup_logging
from photoclean.scanner.discovery import RootError

log = logging.getLogger(__name__)
HOST = "127.0.0.1"
STATIC = Path(__file__).parent / "static"
_OPEN_DELAY_SECONDS = 0.6


def create_app(manager: Manager, token: str, port: int) -> FastAPI:
    app = FastAPI(title="PhotoClean", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)  # fmt: skip
    app.state.manager = manager
    install_security(app, token, port)

    def error(status: int) -> object:
        async def handler(_: Request, err: Exception) -> Response:
            return JSONResponse({"detail": str(err)}, status_code=status)

        return handler

    for kind, status in (
        (repo.NotFound, 404), (RootError, 400), (Refused, 409), (Busy, 409), (CannotUndo, 409),
    ):  # fmt: skip
        app.add_exception_handler(kind, error(status))  # type: ignore[arg-type]

    @app.exception_handler(NeedsConfirmation)
    async def needs_confirmation(_: Request, err: NeedsConfirmation) -> Response:
        return JSONResponse({"detail": str(err), "all_delete_groups": err.groups}, status_code=409)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, err: Exception) -> Response:
        log.error("%s %s failed", request.method, request.url.path, exc_info=err)
        return JSONResponse({"detail": f"Something went wrong: {err}"}, status_code=500)

    for routes in (routes_fs, routes_scans, routes_photos, routes_actions):
        app.include_router(routes.router)
    app.include_router(routes_photos.skipped_router)

    @app.get("/")
    def index() -> Response:
        page = STATIC / "index.html"
        if not page.exists():
            return JSONResponse(
                {"detail": "The frontend is not built. Run `npm run build` in frontend/."}, 503
            )
        return FileResponse(page, headers={"Cache-Control": "no-store"})

    if STATIC.exists():
        app.mount("/", StaticFiles(directory=STATIC))
    return app


def bind_socket(port: int) -> socket.socket:
    """The preferred port on 127.0.0.1, or any free one if it is taken."""
    for candidate in (port, 0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((HOST, candidate))
            return sock
        except OSError:
            sock.close()
    raise RuntimeError("No free port was found")


def open_browser(url: str) -> None:
    if routes_photos.is_wsl() and shutil.which("explorer.exe"):  # the Windows default browser
        subprocess.Popen(
            ["explorer.exe", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        return
    webbrowser.open(url)


def run_server(port: int, browser: bool = True) -> None:
    paths = AppPaths.default().ensure()
    setup_logging(paths)
    sock = bind_socket(port)
    actual = int(sock.getsockname()[1])
    token = secrets.token_hex(32)
    lock = InstanceLock(paths)
    if not lock.acquire(actual, token):
        sock.close()
        url = lock.running_url()
        if url is None:
            print("PhotoClean is busy with a command in another window. Try again when it is done.")
            raise SystemExit(1)
        print("PhotoClean is already running. Opening it.")
        if browser:
            open_browser(url)
        else:
            print(url)
        return
    manager = None
    try:
        manager = Manager(paths)
        app = create_app(manager, token, actual)
        url = f"http://{HOST}:{actual}/?token={token}"
        print(f"PhotoClean is running. If the browser does not open, go to:\n  {url}", flush=True)
        print("Press Ctrl+C to stop.", flush=True)
        if browser:
            threading.Timer(_OPEN_DELAY_SECONDS, open_browser, (url,)).start()
        config = uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=3)
        uvicorn.Server(config).run(sockets=[sock])
    finally:
        if manager:
            manager.close()
        lock.release()
        sock.close()
