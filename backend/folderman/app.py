"""HTTP API and static UI."""
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import Settings
from .engine import ScanRunner
from .llm import LLMClient
from .safety import Journal, SafetyError, clean_folder, clean_name, plan
from .store import Store, suggestion_row


class ScanRequest(BaseModel):
    root: str
    max_files: int = Field(200, ge=1, le=5000)
    include_hidden: bool = False
    use_images: bool = True
    consolidate: bool = True


class SuggestionPatch(BaseModel):
    new_name: str | None = None
    folder: str | None = None
    status: str | None = None  # pending | approved | rejected


class BulkStatus(BaseModel):
    ids: list[int]
    status: str


class ApplyRequest(BaseModel):
    ids: list[int] | None = None  # default: every approved suggestion of the scan
    dry_run: bool = False


def create_app(settings: Settings | None = None, client_factory=None) -> FastAPI:
    settings = settings or Settings()
    store = Store(settings.db_path)
    journal = Journal(store, settings.changelog_path)
    make_client = client_factory or (lambda: LLMClient(settings.llm_url, settings.llm_model, settings.llm_timeout))
    runner = ScanRunner(store, make_client, settings.thumbnail_px)
    pool = ThreadPoolExecutor(max_workers=1)  # the model answers one file at a time anyway
    apply_lock = threading.Lock()

    # Scans interrupted by a restart can't resume.
    store.x("UPDATE scans SET status='failed', error='interrupted by restart' WHERE status='running'")

    app = FastAPI(title="folderman")

    def scan_or_404(scan_id: int) -> dict:
        s = store.scan(scan_id)
        if not s:
            raise HTTPException(404, "scan not found")
        return s

    @app.get("/api/status")
    def status():
        out = {"llm_url": settings.llm_url, "roots": [str(r) for r in settings.roots], "configured_model": settings.llm_model}
        try:
            c = make_client()
            out["models"] = c.models()
            out["model"] = c.model
            out["llm_ok"] = True
        except Exception as e:
            out["llm_ok"] = False
            out["llm_error"] = str(e)
        return out

    @app.get("/api/browse")
    def browse(path: str = ""):
        """List sub-folders so the user can pick what to scan, only inside allowed roots."""
        if not path:
            return {"path": "", "parent": None, "dirs": [str(r) for r in settings.roots if r.is_dir()]}
        p = Path(path).resolve()
        if not settings.allowed(p) or not p.is_dir():
            raise HTTPException(400, "folder is outside the mounted folders")
        dirs = sorted(str(d) for d in p.iterdir() if d.is_dir() and not d.name.startswith("."))
        parent = str(p.parent) if p not in settings.roots else ""
        return {"path": str(p), "parent": parent, "dirs": dirs}

    @app.post("/api/scans")
    def start_scan(req: ScanRequest):
        root = Path(req.root).resolve()
        if not settings.allowed(root):
            raise HTTPException(400, f"{root} is outside the mounted folders ({', '.join(map(str, settings.roots))})")
        if not root.is_dir():
            raise HTTPException(400, f"{root} is not a folder")
        opts = req.model_dump(exclude={"root"})
        scan_id = store.create_scan(str(root), opts)
        pool.submit(runner.run, scan_id, root, opts)
        return scan_or_404(scan_id)

    @app.get("/api/scans")
    def list_scans():
        return store.q("SELECT id, root, status, total, done, model, started_at, finished_at FROM scans ORDER BY id DESC LIMIT 50")

    @app.get("/api/scans/{scan_id}")
    def get_scan(scan_id: int):
        s = scan_or_404(scan_id)
        s["counts"] = {
            r["status"]: r["n"]
            for r in store.q("SELECT status, COUNT(*) n FROM suggestions WHERE scan_id=? GROUP BY status", (scan_id,))
        }
        return s

    @app.post("/api/scans/{scan_id}/cancel")
    def cancel_scan(scan_id: int):
        scan_or_404(scan_id)
        runner.cancel(scan_id)
        return {"ok": True}

    @app.get("/api/scans/{scan_id}/suggestions")
    def list_suggestions(scan_id: int):
        scan_or_404(scan_id)
        rows = store.q("SELECT * FROM suggestions WHERE scan_id=? ORDER BY rel_path", (scan_id,))
        return [suggestion_row(r) for r in rows]

    @app.get("/api/suggestions/{sid}")
    def get_suggestion(sid: int):
        r = store.one("SELECT * FROM suggestions WHERE id=?", (sid,))
        if not r:
            raise HTTPException(404, "suggestion not found")
        return suggestion_row(r, full=True)

    @app.patch("/api/suggestions/{sid}")
    def patch_suggestion(sid: int, body: SuggestionPatch):
        r = store.one("SELECT * FROM suggestions WHERE id=?", (sid,))
        if not r:
            raise HTTPException(404, "suggestion not found")
        if r["status"] == "applied":
            raise HTTPException(409, "already applied; undo the batch first")
        if body.new_name is not None:
            name = clean_name(body.new_name, r["ext"] or "")
            if not name:
                raise HTTPException(400, "name cannot be empty")
            store.x("UPDATE suggestions SET new_name=?, edited=1 WHERE id=?", (name, sid))
        if body.folder is not None:
            store.x("UPDATE suggestions SET folder=?, edited=1 WHERE id=?", (clean_folder(body.folder), sid))
        if body.status is not None:
            if body.status not in {"pending", "approved", "rejected"}:
                raise HTTPException(400, "bad status")
            store.x("UPDATE suggestions SET status=? WHERE id=?", (body.status, sid))
        return suggestion_row(store.one("SELECT * FROM suggestions WHERE id=?", (sid,)))

    @app.post("/api/suggestions/status")
    def bulk_status(body: BulkStatus):
        if body.status not in {"pending", "approved", "rejected"}:
            raise HTTPException(400, "bad status")
        for sid in body.ids:
            store.x(
                "UPDATE suggestions SET status=? WHERE id=? AND status IN ('pending','approved','rejected','failed')",
                (body.status, sid),
            )
        return {"ok": True}

    @app.post("/api/scans/{scan_id}/apply")
    def apply(scan_id: int, body: ApplyRequest):
        s = scan_or_404(scan_id)
        root = Path(s["root"])
        if not settings.allowed(root):
            raise HTTPException(400, "folder is no longer allowed")
        rows = store.q("SELECT * FROM suggestions WHERE scan_id=? AND status='approved'", (scan_id,))
        if body.ids is not None:
            wanted = set(body.ids)
            rows = [r for r in rows if r["id"] in wanted]
        with apply_lock:
            ops, skipped = plan(root, rows)
            preview = [
                {"suggestion_id": o.suggestion_id, "from": str(o.src.relative_to(root)), "to": str(o.dst.relative_to(root)), "note": o.note}
                for o in ops
            ]
            if body.dry_run or not ops:
                return {"dry_run": True, "ops": preview, "skipped": skipped, "batch": None}
            batch = journal.apply(root, scan_id, ops)
        return {"dry_run": False, "ops": preview, "skipped": skipped, "batch": get_batch(batch)}

    @app.get("/api/batches")
    def list_batches():
        out = []
        for b in store.q("SELECT * FROM batches ORDER BY id DESC LIMIT 100"):
            b["ops"] = store.q("SELECT * FROM ops WHERE batch_id=? ORDER BY seq", (b["id"],))
            out.append(b)
        return out

    @app.get("/api/batches/{batch_id}")
    def get_batch(batch_id: int):
        b = store.one("SELECT * FROM batches WHERE id=?", (batch_id,))
        if not b:
            raise HTTPException(404, "batch not found")
        b["ops"] = store.q("SELECT * FROM ops WHERE batch_id=? ORDER BY seq", (batch_id,))
        return b

    @app.post("/api/batches/{batch_id}/undo")
    def undo(batch_id: int):
        with apply_lock:
            try:
                result = journal.undo(batch_id)
            except SafetyError as e:
                raise HTTPException(400, str(e))
        return {**result, "batch": get_batch(batch_id)}

    static = Path(os.environ.get("FOLDERMAN_STATIC", Path(__file__).parent / "static"))
    if static.is_dir():
        if (static / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

        @app.get("/{path:path}")
        def spa(path: str):
            f = (static / path).resolve()
            if path and f.is_file() and static.resolve() in f.parents:
                return FileResponse(f)
            return FileResponse(static / "index.html")

    return app

