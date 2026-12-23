"""Resilience and safety: bad files, bad answers, long names, interrupted changes, and who may call the API."""
import base64
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from folderman import safety, scanner
from folderman.app import create_app
from folderman.llm import LLMClient
from folderman.safety import clean_folder, clean_name

from test_flow import env, fake_lmstudio, wait_scan  # noqa: F401


def scan(client, lib):
    sid = client.post("/api/scans", json={"root": str(lib)}).json()["id"]
    return sid, wait_scan(client, sid)


def approve(client, sid, *names):
    rows = client.get(f"/api/scans/{sid}/suggestions").json()
    ids = [r["id"] for r in rows if r["rel_path"] in names]
    client.post("/api/suggestions/status", json={"ids": ids, "status": "approved"})
    return ids


def test_one_unreadable_file_does_not_stop_the_scan(env, monkeypatch):
    client, lib, *_ = env
    real = scanner.fingerprint
    monkeypatch.setattr(scanner, "fingerprint", lambda p: (_ for _ in ()).throw(PermissionError("denied")) if p.name == "IMG_0001.jpg" else real(p))
    sid, s = scan(client, lib)
    assert s["status"] == "done", s
    rows = {r["rel_path"]: r for r in client.get(f"/api/scans/{sid}/suggestions").json()}
    assert rows["IMG_0001.jpg"]["status"] == "error" and rows["inv.txt"]["status"] == "pending"


@pytest.mark.parametrize("reply", [
    {"choices": []}, {"choices": [{"message": None}]}, {"error": "x"},
    {"choices": [{"message": {"content": '{"new_name":"a","folder":"b","reason":"","evidence":null,"confidence":0.5}'}}]},
    {"choices": [{"message": {"content": '{"new_name":"a","folder":"b","reason":"","evidence":[],"confidence":NaN}'}}]},
])
def test_odd_model_answers_do_not_break_the_app(env, reply):
    _, lib, settings, _ = env

    def handler(req):
        return httpx.Response(200, json={"data": [{"id": "m"}]} if req.url.path.endswith("/models") else reply)

    client = TestClient(create_app(settings, client_factory=lambda: LLMClient("http://lm/v1", transport=httpx.MockTransport(handler))))
    sid, s = scan(client, lib)
    assert s["status"] == "done", s
    assert client.get(f"/api/scans/{sid}/suggestions").status_code == 200


def test_names_fit_the_file_system_in_any_language(env):
    client, lib, *_ = env
    assert len(clean_name("മലയാളം " * 40).encode()) <= 200
    assert all(len(p.encode()) <= 200 for p in clean_folder("മ" * 90 + "/x").split("/"))
    sid, _ = scan(client, lib)
    ids = approve(client, sid, "inv.txt")
    client.patch(f"/api/suggestions/{ids[0]}", json={"new_name": "മലയാളം " * 40})
    r = client.post(f"/api/scans/{sid}/apply", json={})
    assert r.status_code == 200 and r.json()["batch"]["ops"][0]["status"] == "done"


def test_a_failed_undo_can_be_tried_again(env):
    client, lib, *_ = env
    sid, _ = scan(client, lib)
    approve(client, sid, "inv.txt", "IMG_0001.jpg")
    batch = client.post(f"/api/scans/{sid}/apply", json={}).json()["batch"]["id"]
    (lib / "inv.txt").write_text("in the way")
    r = client.post(f"/api/batches/{batch}/undo").json()
    assert r["undone"] == 1 and len(r["failed"]) == 1
    (lib / "inv.txt").unlink()
    r = client.post(f"/api/batches/{batch}/undo").json()
    assert r["undone"] == 1 and not r["failed"] and "1042" in (lib / "inv.txt").read_text()


def test_a_move_cut_off_by_a_restart_can_be_undone(env, monkeypatch):
    client, lib, settings, _ = env
    sid, _ = scan(client, lib)
    approve(client, sid, "inv.txt")

    def crash(src, dst):
        src.rename(dst)
        raise KeyboardInterrupt

    monkeypatch.setattr(safety, "_move", crash)
    with pytest.raises(BaseException):
        client.post(f"/api/scans/{sid}/apply", json={})
    monkeypatch.undo()
    assert not (lib / "inv.txt").exists()
    again = TestClient(create_app(settings, client_factory=lambda: LLMClient("http://lm/v1", transport=fake_lmstudio([]))))
    batch = again.get("/api/batches").json()[0]
    assert batch["ops"][0]["status"] == "done"
    assert again.post(f"/api/batches/{batch['id']}/undo").json()["undone"] == 1
    assert (lib / "inv.txt").exists()


def test_a_refused_move_leaves_no_copy(tmp_path, monkeypatch):
    (tmp_path / "a").write_text("x")
    monkeypatch.setattr(safety.os, "rename", lambda *a: (_ for _ in ()).throw(PermissionError(13, "denied")))
    with pytest.raises(PermissionError):
        safety._move(tmp_path / "a", tmp_path / "b")
    assert not (tmp_path / "b").exists()


def test_a_huge_document_is_not_unpacked_whole(tmp_path, monkeypatch):
    p = tmp_path / "bomb.docx"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "<w:p>hello</w:p>" + " " * 60_000_000)
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda *a: pytest.fail("read whole"))
    assert scanner.extract(p, tmp_path).text_excerpt.startswith("hello")


def test_other_websites_cannot_change_files(env):
    client, *_ = env
    assert client.post("/api/batches/1/undo", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/batches/1/undo", headers={"Origin": "http://testserver"}).status_code == 400  # no such batch


def test_optional_password(env):
    _, _, settings, _ = env
    settings.password = "s3cret"
    c = TestClient(create_app(settings, client_factory=lambda: LLMClient("http://lm/v1", transport=fake_lmstudio([]))))
    assert c.get("/api/scans").status_code == 401
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/scans", headers={"Authorization": "Basic " + base64.b64encode(b"x:wrong").decode()}).status_code == 401
    assert c.get("/api/scans", headers={"Authorization": "Basic %%%"}).status_code == 401
    assert c.get("/api/scans", headers={"Authorization": "Basic " + base64.b64encode(b"x:s3cret").decode()}).status_code == 200
