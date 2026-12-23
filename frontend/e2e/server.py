"""Starts the app on generated photos in a new temporary folder, for the browser tests only."""

import os
import sys
import tempfile
from pathlib import Path

import uvicorn

REPO = Path(__file__).resolve().parents[2]
PORT = int(os.environ.get("E2E_PORT", "8791"))
TOKEN = "e2e-token"


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="photoclean-e2e-"))
    os.environ["PHOTOCLEAN_HOME"] = str(work / "home")
    os.environ.setdefault("PHOTOCLEAN_EMBEDDER", "layout")
    sys.path.insert(0, os.environ.get("E2E_SCRIPTS", str(REPO / "scripts")))
    import make_fixtures

    from photoclean.config import AppPaths
    from photoclean.jobs.manager import Manager
    from photoclean.main import HOST, create_app

    make_fixtures.build(work / "fx")
    Path(os.environ.get("E2E_INFO", str(Path(tempfile.gettempdir()) / "photoclean-e2e.txt"))).write_text(
        str(work / "fx" / "photos"), "utf-8"
    )
    manager = Manager(AppPaths.default().ensure())
    try:
        uvicorn.run(create_app(manager, TOKEN, PORT), host=HOST, port=PORT, log_level="warning")
    finally:
        manager.close()


if __name__ == "__main__":
    main()
