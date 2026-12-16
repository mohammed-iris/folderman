import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from folderman.app import create_app
from folderman.config import Settings
from folderman.llm import LLMClient, parse_json
from folderman.safety import clean_folder, clean_name, plan


def fake_lmstudio(requests_seen: list):
    """A stand-in for LM Studio's OpenAI-compatible server."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "text-embedding-nomic"}, {"id": "qwen/qwen3-vl-8b"}]})
        body = json.loads(request.content)
        requests_seen.append(body)
        user = body["messages"][1]["content"]
        text = user if isinstance(user, str) else user[0]["text"]
        if body["response_format"]["json_schema"]["name"] == "folder_tree":
            reply = {
                "mapping": [{"from": "Pictures/Beach", "to": "Photos/Beach"}, {"from": "Photos/Beach", "to": "Photos/Beach"},
                            {"from": "Finance/Invoices", "to": "Finance/Invoices"}],
                "reason": "Merged Pictures into Photos.",
            }
        elif "IMG_0001" in text:
            reply = {"new_name": "2024-07-14 Beach day", "folder": "Photos/Beach", "reason": "Beach photo.",
                     "evidence": ["image shows a beach"], "confidence": 0.9}
        elif "IMG_0002" in text:
            reply = {"new_name": "2024-07-14 Beach day", "folder": "Pictures/Beach", "reason": "Same beach.",
                     "evidence": [], "confidence": 0.6}
        elif "inv" in text:
            reply = {"new_name": "2024 Invoice 1042 Acme", "folder": "Finance/Invoices", "reason": "Invoice text.",
                     "evidence": ["Invoice #1042"], "confidence": 0.8}
        else:
            return httpx.Response(500, text="boom")
        content = "<think>thinking...</think>\n```json\n" + json.dumps(reply) + "\n```"
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    return httpx.MockTransport(handler)


@pytest.fixture
def env(tmp_path):
    lib = tmp_path / "data" / "inbox"
    lib.mkdir(parents=True)
    Image.new("RGB", (64, 64), "skyblue").save(lib / "IMG_0001.jpg")
    Image.new("RGB", (64, 64), "yellow").save(lib / "IMG_0002.jpg")
    (lib / "inv.txt").write_text("Invoice #1042 from Acme Ltd, 2024")
    (lib / "weird.bin").write_bytes(b"\x00\x01")
    settings = Settings(roots=[(tmp_path / "data").resolve()], config_dir=tmp_path / "config", llm_url="http://lm/v1")
    seen: list = []
    transport = fake_lmstudio(seen)
    app = create_app(settings, client_factory=lambda: LLMClient("http://lm/v1", transport=transport))
    return TestClient(app), lib, settings, seen


def wait_scan(client, sid):
    for _ in range(100):
        s = client.get(f"/api/scans/{sid}").json()
        if s["status"] != "running":
            return s
        time.sleep(0.05)
    raise AssertionError("scan did not finish")


def test_full_flow_preview_apply_undo(env):
    client, lib, settings, seen = env
    assert client.get("/api/status").json()["model"] == "qwen/qwen3-vl-8b"

    sid = client.post("/api/scans", json={"root": str(lib)}).json()["id"]
    scan = wait_scan(client, sid)
    assert scan["status"] == "done", scan
    # The folder tree pass merged Pictures/Beach into Photos/Beach and explains why.
    assert scan["tree"]["mapping"]["Pictures/Beach"] == "Photos/Beach"
    assert scan["tree"]["reason"]

    sugs = {s["rel_path"]: s for s in client.get(f"/api/scans/{sid}/suggestions").json()}
    img = sugs["IMG_0001.jpg"]
    assert img["folder"] == "Photos/Beach" and img["new_name"] == "2024-07-14 Beach day"
    assert img["evidence"] == ["image shows a beach"] and img["has_thumbnail"]
    assert sugs["IMG_0002.jpg"]["model_folder"] == "Pictures/Beach"  # original answer kept for transparency
    assert sugs["weird.bin"]["status"] == "error"  # model failed: shown, never applied

    # Transparency: the exact prompt, image flag and raw reply are stored.
    full = client.get(f"/api/suggestions/{img['id']}").json()
    assert "IMG_0001.jpg" in full["transcript"]["user"]
    assert full["transcript"]["image_attached"] is True
    assert "<think>" in full["transcript"]["raw_reply"]
    assert full["thumbnail"].startswith("data:image/jpeg;base64,")
    # The vision model really got the image.
    assert any(isinstance(r["messages"][1]["content"], list) for r in seen)

    # Nothing moves before approval.
    r = client.post(f"/api/scans/{sid}/apply", json={}).json()
    assert r["ops"] == [] and (lib / "IMG_0001.jpg").exists()

    ids = [sugs[k]["id"] for k in ("IMG_0001.jpg", "IMG_0002.jpg", "inv.txt")]
    client.post("/api/suggestions/status", json={"ids": ids, "status": "approved"})
    client.patch(f"/api/suggestions/{sugs['inv.txt']['id']}", json={"new_name": "Acme invoice 1042"})

    preview = client.post(f"/api/scans/{sid}/apply", json={"dry_run": True}).json()
    assert preview["dry_run"] and len(preview["ops"]) == 3
    assert (lib / "IMG_0001.jpg").exists()  # dry run changes nothing
    tos = sorted(o["to"] for o in preview["ops"])
    assert tos == ["Finance/Invoices/Acme invoice 1042.txt", "Photos/Beach/2024-07-14 Beach day (2).jpg",
                   "Photos/Beach/2024-07-14 Beach day.jpg"]
    assert any("already existed" in o["note"] for o in preview["ops"])

    res = client.post(f"/api/scans/{sid}/apply", json={}).json()
    batch = res["batch"]
    assert all(o["status"] == "done" for o in batch["ops"])
    assert (lib / "Photos/Beach/2024-07-14 Beach day.jpg").exists()
    assert not (lib / "IMG_0001.jpg").exists()
    log = settings.changelog_path.read_text().splitlines()
    assert sum('"event": "move"' in line for line in log) == 3

    undo = client.post(f"/api/batches/{batch['id']}/undo").json()
    assert undo["undone"] == 3 and not undo["failed"]
    assert (lib / "IMG_0001.jpg").exists() and (lib / "inv.txt").exists()
    assert not (lib / "Photos").exists() and not (lib / "Finance").exists()  # created folders cleaned up
    assert client.post(f"/api/batches/{batch['id']}/undo").status_code == 400

    # Second scan of the same files uses the cache.
    n = len(seen)
    sid2 = client.post("/api/scans", json={"root": str(lib), "consolidate": False}).json()["id"]
    wait_scan(client, sid2)
    assert len(seen) == n + 1  # only weird.bin (which failed) is asked again
    assert any(s["from_cache"] for s in client.get(f"/api/scans/{sid2}/suggestions").json())


def test_refuses_folders_outside_roots(env, tmp_path):
    client, *_ = env
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    assert client.post("/api/scans", json={"root": str(outside)}).status_code == 400
    assert client.get("/api/browse", params={"path": "/"}).status_code == 400


def test_plan_blocks_escape_and_cleans_names(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    item = {"id": 1, "rel_path": "a.txt", "ext": ".txt", "new_name": "b", "folder": "../../etc"}
    ops, skipped = plan(tmp_path, [item])
    assert ops[0].dst == (tmp_path / "etc" / "b.txt").resolve()  # ".." removed, stays inside
    assert clean_name('re:port?/x.txt', ".txt") == "re port x"
    assert clean_folder("/abs//Photos\\2024/../x") == "abs/Photos/2024/x"
    assert clean_name("CON") == "CON_"


def test_undo_refuses_to_overwrite(env):
    client, lib, *_ = env
    sid = client.post("/api/scans", json={"root": str(lib)}).json()["id"]
    wait_scan(client, sid)
    s = next(s for s in client.get(f"/api/scans/{sid}/suggestions").json() if s["rel_path"] == "inv.txt")
    client.patch(f"/api/suggestions/{s['id']}", json={"status": "approved"})
    batch = client.post(f"/api/scans/{sid}/apply", json={}).json()["batch"]
    (lib / "inv.txt").write_text("a new file with the old name")
    r = client.post(f"/api/batches/{batch['id']}/undo").json()
    assert r["undone"] == 0 and r["failed"]
    assert (lib / "inv.txt").read_text() == "a new file with the old name"


def test_parse_json_tolerates_noise():
    assert parse_json('<think>hmm {"no": 1}</think> sure: {"a": 1}') == {"a": 1}
    with pytest.raises(ValueError):
        parse_json("no json here")
