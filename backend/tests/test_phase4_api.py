"""The HTTP API: security, scans, review, apply, history."""

from __future__ import annotations

import json
import os
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from helpers import make_manager, tree

from photoclean.api import routes_photos
from photoclean.config import AppPaths
from photoclean.instance import InstanceLock
from photoclean.jobs.manager import Manager
from photoclean.main import HOST, bind_socket, create_app

PORT, TOKEN = 8765, "a" * 64
BASE = f"http://127.0.0.1:{PORT}"


def client_for(manager: Manager, **headers: str) -> TestClient:
    return TestClient(create_app(manager, TOKEN, PORT), base_url=BASE, headers=headers)


@pytest.fixture
def api(manager: Manager) -> TestClient:
    return client_for(manager, **{"X-Token": TOKEN})


def run_scan(api: TestClient, root: Path, **body: Any) -> int:
    started = api.post("/api/scans", json={"root": str(root), **body})
    assert started.status_code == 202, started.text
    api.app.state.manager.wait()  # type: ignore[attr-defined]
    return int(started.json()["scan_id"])


@pytest.fixture(scope="module")
def shared(fixture_master: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    home = tmp_path_factory.mktemp("home")
    m = make_manager(AppPaths(home / "data", home / "cache", home / "logs"))
    api = client_for(m, **{"X-Token": TOKEN})
    yield api, run_scan(api, fixture_master / "photos")
    m.close()


# ------------------------------------------------------------------ criterion 10
def test_requests_need_the_token(manager: Manager) -> None:
    api = client_for(manager)
    for method, path in (("GET", "/api/roots"), ("GET", "/api/fs/list"), ("POST", "/api/scans"),
                         ("PUT", "/api/settings"), ("GET", "/api/photos/1/full")):  # fmt: skip
        assert api.request(method, path).status_code == 401
        assert api.request(method, path, headers={"X-Token": "wrong"}).status_code == 401
    assert api.get("/api/roots", headers={"X-Token": TOKEN}).status_code == 200


def test_foreign_host_and_origin_are_rejected(api: TestClient) -> None:
    for host in ("evil.example", f"evil.example:{PORT}", "127.0.0.1:1", "127.0.0.1"):
        assert api.get("/api/roots", headers={"Host": host}).status_code == 403
        assert api.get("/", headers={"Host": host}).status_code == 403
    assert api.get("/api/roots", headers={"Host": f"localhost:{PORT}"}).status_code == 200
    assert api.get("/api/roots", headers={"Origin": "http://localhost:3000"}).status_code == 403
    assert api.get("/api/roots", headers={"Origin": BASE}).status_code == 200


def test_token_link_sets_a_strict_cookie(manager: Manager) -> None:
    api = client_for(manager)
    assert api.get("/?token=wrong").status_code == 401
    answer = api.get(f"/?token={TOKEN}", follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/"
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert api.get("/api/roots").status_code == 200


def test_port_taken_picks_another() -> None:
    first = bind_socket(0)
    port = first.getsockname()[1]
    first.listen()
    second = bind_socket(port)
    assert second.getsockname()[0] == HOST and second.getsockname()[1] != port
    first.close()
    second.close()


def test_second_instance_finds_the_first(paths: AppPaths) -> None:
    first, second = InstanceLock(paths), InstanceLock(paths)
    assert first.acquire(1234, "t")
    assert not second.acquire(5678, "u")
    assert (second.read() or {})["port"] == 1234
    if os.name != "nt":
        assert paths.lock.stat().st_mode & 0o077 == 0
    first.release()
    assert second.acquire(5678, "u")
    second.release()
    paths.lock.write_text(json.dumps({"pid": 1, "started": 5.0, "port": 1, "token": "x"}))
    assert first.acquire(1, "t"), "a lock left by a crash is taken over"
    first.release()


# ------------------------------------------------------------------ folders and errors
def test_folder_browser_lists_folders_only(api: TestClient, photos: Path) -> None:
    data = api.get("/api/fs/list", params={"path": str(photos)}).json()
    names = [f["name"] for f in data["folders"]]
    assert "camera" in names and ".hiddenfolder" not in names
    assert data["parent"] == str(photos.parent)
    camera = api.get("/api/fs/list", params={"path": str(photos / "camera")}).json()
    assert camera["folders"] == []
    assert api.get("/api/fs/list").json()["folders"]
    assert api.get("/api/fs/list", params={"path": "/no/such"}).status_code == 400


def test_scan_errors(api: TestClient, tmp_path: Path) -> None:
    bad = api.post("/api/scans", json={"root": str(tmp_path / "missing")})
    assert bad.status_code == 400 and "missing" in bad.json()["detail"]
    assert api.get("/api/scans/99").status_code == 404
    assert api.post("/api/scans", json={"root": "/", "detectors": ["magic"]}).status_code == 422


def test_empty_folder_says_no_photos(api: TestClient, tmp_path: Path) -> None:
    folder = tmp_path / "empty"
    folder.mkdir()
    (folder / "notes.txt").write_text("x")
    data = api.get(f"/api/scans/{run_scan(api, folder)}/summary").json()
    assert data["photos"] == 0 and "No photos found" in data["banners"]
    assert data["skipped"] == {"not_image": 1}


# ------------------------------------------------------------------ reading results
def test_summary_and_pages(shared: Any, expected: dict) -> None:
    api, scan_id = shared
    data = api.get(f"/api/scans/{scan_id}/summary").json()
    assert data["cards"]["exact"]["groups"] == len(expected["exact"])
    assert data["cards"]["exact"]["extra"] == sum(len(g["members"]) - 1 for g in expected["exact"])
    assert data["cards"]["exact"]["bytes"] > 0
    pages = [
        api.get(f"/api/scans/{scan_id}/groups", params={"kind": "near", "offset": o, "limit": 2})
        .json()
        for o in (0, 2)
    ]  # fmt: skip
    ids = [g["id"] for p in pages for g in p["groups"]]
    assert len(set(ids)) == 4 and pages[0]["total"] == len(expected["near"])
    one = api.get(f"/api/groups/{ids[0]}").json()
    assert one["members"][0]["photo"]["width"] and one["members"][0]["score"]["total"]
    low = api.get(f"/api/scans/{scan_id}/standalone", params={"max_sharpness": 5}).json()
    values = [i["photo"]["sharpness"] for i in low["items"]]
    assert values == sorted(values) and max(values) < 5
    problems = api.get(f"/api/scans/{scan_id}/problems").json()
    assert {f["reason"] for f in problems["files"]} >= {"zero_bytes", "decode_error"}


def test_progress_events(shared: Any) -> None:
    api, scan_id = shared
    text = api.get(f"/api/scans/{scan_id}/events").text
    assert text.startswith("event: progress") and '"status": "done"' in text


def test_photo_endpoints(shared: Any) -> None:
    api, scan_id = shared
    items = []
    for kind in ("near", "exact"):
        groups = api.get(f"/api/scans/{scan_id}/groups", params={"kind": kind}).json()["groups"]
        items += [m["photo"] for g in groups for m in g["members"]]
    for photo in items:
        thumb = api.get(f"/api/photos/{photo['id']}/thumb")
        assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/webp"
    by_format = {p["format"]: p for p in items}
    for fmt, media in (("jpeg", "image/jpeg"), ("tiff", "image/jpeg"), ("heic", "image/jpeg")):
        if fmt in by_format:
            full = api.get(f"/api/photos/{by_format[fmt]['id']}/full")
            assert full.status_code == 200 and full.headers["content-type"] == media
    assert api.get(f"/api/photos/{items[0]['id']}").json()["camera"] is not None
    assert api.get("/api/photos/999999/thumb").status_code == 404


def test_files_outside_the_root_are_not_served(api: TestClient, photos: Path) -> None:
    run_scan(api, photos / "camera")
    secret = photos.parent / "secret.jpg"
    secret.write_bytes(b"secret")
    m = api.app.state.manager  # type: ignore[attr-defined]
    with m.db.write() as c:
        c.execute("UPDATE photos SET path=?, format='jpeg' WHERE id=1", (str(secret),))
    assert api.get("/api/photos/1/full").status_code == 403


# ------------------------------------------------------------------ deciding, applying, undoing
def test_review_apply_undo_over_http(api: TestClient, photos: Path) -> None:
    before = tree(photos)
    scan_id = run_scan(api, photos)
    m = api.app.state.manager  # type: ignore[attr-defined]
    groups = api.get(f"/api/scans/{scan_id}/groups", params={"kind": "similar"}).json()["groups"]
    group = groups[0]
    keep = group["keeper"]
    other = next(x["unit_id"] for x in group["members"] if x["unit_id"] != keep)
    saved = api.put(f"/api/groups/{group['id']}/decisions", json={str(other): "delete"}).json()
    assert saved["marked"]["photos"] == 1
    assert saved["undo"][0]["decisions"] == {str(other): None}
    accepted = api.post(f"/api/groups/{group['id']}/accept").json()["group"]
    assert accepted["reviewed"]
    assert {x["unit_id"]: x["decision"] for x in accepted["members"]}[keep] == "keep"
    preview = api.get(f"/api/scans/{scan_id}/apply-preview", params={"scope": "decisions"}).json()
    assert preview["photos"] == 1 and preview["blocked"] is None
    assert preview["destination"].endswith(".photoclean-quarantine")
    body = {"scan_id": scan_id, "scope": "decisions"}
    batch = api.post("/api/apply", json=body).json()["batch_id"]
    m.wait()
    detail = api.get(f"/api/batches/{batch}").json()
    assert detail["status"] == "done" and detail["undoable"] == 1
    assert api.post("/api/apply", json=body).status_code == 409  # nothing left
    undone = api.post(f"/api/actions/{detail['actions'][0]['id']}/undo")
    assert undone.status_code == 202
    m.wait()
    assert tree(photos) == before
    marked = api.get(f"/api/scans/{scan_id}/summary").json()["marked"]
    assert marked["photos"] == 0, "an undone photo must not be moved again by the next Apply"
    assert api.post(f"/api/batches/{batch}/undo").status_code == 409


def test_keep_best_in_all_groups_and_undo(api: TestClient, photos: Path) -> None:
    before = tree(photos)
    scan_id = run_scan(api, photos)
    url = f"/api/scans/{scan_id}/groups"

    def similar() -> list[dict[str, Any]]:
        groups: list[dict[str, Any]] = api.get(url, params={"kind": "similar"}).json()["groups"]
        return groups

    first = similar()
    assert len(first) >= 2
    # The user already handled one group by hand: keep everything in it.
    mine = first[0]
    api.put(
        f"/api/groups/{mine['id']}/decisions?reviewed=true",
        json={str(x["unit_id"]): "keep" for x in mine["members"]},
    )
    extra = sum(len(g["members"]) - 1 for g in first[1:])
    counted = api.post(f"{url}/keep-best", json={"kind": "similar", "dry_run": True}).json()
    assert counted["groups"] == len(first) - 1 and counted["photos_to_delete"] == extra
    assert counted["marked"]["photos"] == 0  # a count changes nothing

    done = api.post(f"{url}/keep-best", json={"kind": "similar"}).json()
    assert done["groups"] == len(first) - 1 and done["marked"]["photos"] == extra
    for g in similar():
        decisions = {x["unit_id"]: x["decision"] for x in g["members"]}
        assert g["reviewed"]
        if g["id"] == mine["id"]:
            assert set(decisions.values()) == {"keep"}  # reviewed groups are left alone
        else:
            assert decisions.pop(g["keeper"]) == "keep"
            assert set(decisions.values()) == {"delete"}
    near = api.get(url, params={"kind": "near"}).json()["groups"]
    assert all(x["decision"] is None for g in near for x in g["members"])  # other tabs untouched

    restored = api.post(f"{url}/restore", json={"steps": done["undo"]}).json()
    assert restored["marked"]["photos"] == 0
    after = similar()
    assert after[0]["reviewed"] and {x["decision"] for x in after[0]["members"]} == {"keep"}
    assert all(not g["reviewed"] for g in after[1:])
    assert all(x["decision"] is None for g in after[1:] for x in g["members"])

    everything = api.post(f"{url}/keep-best", json={"kind": "similar", "include_reviewed": True})
    assert everything.json()["groups"] == len(first)
    assert tree(photos) == before  # deciding never moves a file
    assert api.post(f"{url}/keep-best", json={"kind": "exact"}).status_code == 422


def test_all_delete_group_needs_confirmation_over_http(api: TestClient, photos: Path) -> None:
    scan_id = run_scan(api, photos / "similar")
    group = api.get(f"/api/scans/{scan_id}/groups", params={"kind": "similar"}).json()["groups"][0]
    everyone = {str(x["unit_id"]): "delete" for x in group["members"]}
    api.put(f"/api/groups/{group['id']}/decisions", json=everyone)
    body = {"scan_id": scan_id, "scope": "decisions"}
    refused = api.post("/api/apply", json=body)
    assert refused.status_code == 409 and len(refused.json()["all_delete_groups"]) == 1
    allowed = api.post("/api/apply", json=body | {"confirm_all_delete_groups": True})
    assert allowed.status_code == 202


def test_problem_files_can_be_quarantined_by_hand(api: TestClient, photos: Path) -> None:
    scan_id = run_scan(api, photos / "problems")
    files = api.get(f"/api/scans/{scan_id}/problems").json()["files"]
    empty = next(f for f in files if f["reason"] == "zero_bytes")
    other = next(f for f in files if f["reason"] == "unsupported")
    url = f"/api/scans/{scan_id}/standalone/decisions"
    assert api.put(url, json={str(empty["unit_id"]): "delete"}).status_code == 200
    assert api.put(url, json={str(other["unit_id"]): "delete"}).status_code == 404
    api.post("/api/apply", json={"scan_id": scan_id, "scope": "decisions"})
    api.app.state.manager.wait()  # type: ignore[attr-defined]
    assert not (photos / "problems/empty.jpg").exists()
    assert (photos / "problems/notes.jpg").exists()


def test_changing_the_exact_keeper_follows_into_other_groups(
    manager: Manager, tmp_path: Path
) -> None:
    from conftest import fx
    from PIL import Image

    api = client_for(manager, **{"X-Token": TOKEN})
    root = tmp_path / "r"
    (root / "b").mkdir(parents=True)
    Image.fromarray(fx.scene(1)).save(root / "a.jpg", quality=95)
    (root / "b/a.jpg").write_bytes((root / "a.jpg").read_bytes())
    Image.fromarray(fx.scene(1)).resize((512, 384)).save(root / "small.jpg")
    scan_id = run_scan(api, root)

    def get(kind: str) -> Any:
        page = api.get(f"/api/scans/{scan_id}/groups", params={"kind": kind}).json()
        return page["groups"][0]

    exact = get("exact")
    old, new = exact["keeper"], next(
        x["unit_id"] for x in exact["members"] if x["unit_id"] != exact["keeper"]
    )  # fmt: skip
    assert old in {x["unit_id"] for x in get("near")["members"]}
    api.put(f"/api/groups/{exact['id']}/decisions", json={str(old): "delete", str(new): "keep"})
    near = get("near")
    assert new in {x["unit_id"] for x in near["members"]} and near["keeper"] == new
    assert old not in {x["unit_id"] for x in near["members"]}
    assert get("exact")["keeper"] == new


def test_show_in_folder(api: TestClient, photos: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[str] = []
    monkeypatch.setattr(routes_photos, "_reveal", shown.append)
    scan_id = run_scan(api, photos)
    page = api.get(f"/api/scans/{scan_id}/problems").json()
    assert api.post(f"/api/photos/{page['files'][0]['photo_id']}/reveal").status_code == 200
    library = next(s for s in page["skipped"] if s["reason"] == "app_library")
    assert api.post(f"/api/scans/{scan_id}/skipped/{library['id']}/reveal").status_code == 200
    assert shown == [page["files"][0]["path"], library["path"]]
    assert api.post(f"/api/scans/{scan_id}/skipped/999999/reveal").status_code == 404


def test_scan_conflict_is_409(api: TestClient, photos: Path) -> None:
    started = api.post("/api/scans", json={"root": str(photos)})
    assert api.post("/api/scans", json={"root": str(photos / "near")}).status_code == 409
    scan_id = started.json()["scan_id"]
    assert api.post(f"/api/scans/{scan_id}/pause").json()["status"] in ("paused", "done")
    assert api.post(f"/api/scans/{scan_id}/cancel").status_code in (200, 409)


def test_settings_over_http(api: TestClient) -> None:
    data = api.get("/api/settings").json()
    changed = data["settings"] | {"blur_hard": 20}
    assert api.put("/api/settings", json=changed).json()["settings"]["blur_hard"] == 20
    assert api.get("/api/settings").json()["defaults"]["blur_hard"] == 35
    assert api.put("/api/settings", json=changed | {"blur_hard": 500}).status_code == 422


def test_empty_quarantine_needs_confirm(api: TestClient) -> None:
    assert api.post("/api/quarantine/empty", json={"root_id": 1}).status_code == 400


def test_server_socket_is_local_only() -> None:
    sock = bind_socket(0)
    assert sock.getsockname()[0] == "127.0.0.1"
    assert sock.family == socket.AF_INET
    sock.close()
