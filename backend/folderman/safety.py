"""Clean model output into safe names, and apply / undo changes with a journal.

Safety rules:
- Nothing changes until the user approves it in the UI and presses Apply.
- A target must stay inside the scanned root; ".." and absolute paths are refused.
- Existing files are never overwritten: a clash gets " (2)", " (3)"... and a note.
- Every move is written to the database and to a plain JSONL log before and after it happens.
- Undo replays a batch backwards and removes only folders the batch created, if they are empty.
"""
from __future__ import annotations

import errno
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .store import Store

ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def _fit(name: str, chars: int) -> str:
    """Shorten to a length every file system accepts: 255 bytes, less room for " (2)" and the extension."""
    name = name[:chars].encode()[:200].decode(errors="ignore")
    return name.strip(" .")


def clean_name(name: str, ext: str = "") -> str:
    name = ILLEGAL.sub(" ", name)
    if ext and name.lower().endswith(ext.lower()):
        name = name[: -len(ext)]
    name = re.sub(r"\s+", " ", name).strip(" .")
    if name.upper() in RESERVED:
        name = f"{name}_"
    return _fit(name, 120)


def clean_folder(folder: str) -> str:
    parts = []
    for seg in re.split(r"[/\\]+", folder):
        seg = clean_name(seg)
        if seg and seg not in {".", ".."}:
            parts.append(_fit(seg, 60))
    return "/".join(parts[:4])


class SafetyError(ValueError):
    pass


def inside(root: Path, p: Path) -> bool:
    root, p = root.resolve(), p.resolve()
    return p == root or root in p.parents


@dataclass
class PlannedOp:
    suggestion_id: int
    src: Path
    dst: Path
    note: str = ""


def plan(root: Path, items: list[dict]) -> tuple[list[PlannedOp], list[dict]]:
    """Turn approved suggestions into moves. Returns (ops, skipped-with-reason)."""
    root = root.resolve()
    ops: list[PlannedOp] = []
    skipped: list[dict] = []
    taken: set[str] = set()
    for it in items:
        src = (root / it["rel_path"]).resolve()
        name = clean_name(it["new_name"] or "", it["ext"] or "")
        folder = clean_folder(it["folder"] or "")
        if not name:
            skipped.append({"id": it["id"], "reason": "empty name"})
            continue
        if not inside(root, src) or not src.is_file():
            skipped.append({"id": it["id"], "reason": "source file no longer exists"})
            continue
        dst = (root / folder / f"{name}{it['ext'] or ''}").resolve()
        if not inside(root, dst):
            skipped.append({"id": it["id"], "reason": "target is outside the scanned folder"})
            continue
        if dst == src:
            skipped.append({"id": it["id"], "reason": "already has this name and folder"})
            continue
        note = ""
        base, n = dst, 2
        while (dst.exists() and not _same(dst, src)) or str(dst).lower() in taken:
            dst = base.with_name(f"{base.stem} ({n}){base.suffix}")
            n += 1
        if dst != base:
            note = f"'{base.name}' already existed, so it was saved as '{dst.name}'"
        taken.add(str(dst).lower())
        ops.append(PlannedOp(it["id"], src, dst, note))
    return ops, skipped


class Journal:
    def __init__(self, store: Store, log_path: Path):
        self.store = store
        self.log_path = log_path

    def _log(self, event: dict) -> None:
        event = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), **event}
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(event) + "\n")

    def apply(self, root: Path, scan_id: int | None, ops: list[PlannedOp]) -> int:
        batch = self.store.x(
            "INSERT INTO batches(scan_id, root, applied_at) VALUES (?,?,?)", (scan_id, str(root), time.time())
        )
        self._log({"event": "batch_start", "batch": batch, "root": str(root), "count": len(ops)})
        for seq, op in enumerate(ops):
            op_id = self.store.x(
                "INSERT INTO ops(batch_id, seq, suggestion_id, src, dst, note, status) VALUES (?,?,?,?,?,?,?)",
                (batch, seq, op.suggestion_id, str(op.src), str(op.dst), op.note, "pending"),
            )
            created: list[str] = []
            try:
                if op.dst.exists() and not _same(op.dst, op.src):
                    raise SafetyError(f"refusing to overwrite {op.dst}")
                missing = []
                d = op.dst.parent
                while not d.exists():
                    missing.append(d)
                    d = d.parent
                for d in reversed(missing):
                    d.mkdir()
                    created.append(str(d))
                _move(op.src, op.dst)
                self.store.x(
                    "UPDATE ops SET status='done', created_dirs=? WHERE id=?", (json.dumps(created), op_id)
                )
                self.store.x("UPDATE suggestions SET status='applied', error=NULL WHERE id=?", (op.suggestion_id,))
                self._log({"event": "move", "batch": batch, "from": str(op.src), "to": str(op.dst), "note": op.note})
            except Exception as e:
                for c in reversed(created):
                    _rmdir_if_empty(Path(c))
                self.store.x("UPDATE ops SET status='failed', error=? WHERE id=?", (str(e), op_id))
                self.store.x("UPDATE suggestions SET status='failed', error=? WHERE id=?", (str(e), op.suggestion_id))
                self._log({"event": "move_failed", "batch": batch, "from": str(op.src), "to": str(op.dst), "error": str(e)})
        return batch

    def recover(self) -> None:
        """After a crash or restart: a move that happened but was not recorded is recorded, so it can be undone."""
        for op in self.store.q("SELECT * FROM ops WHERE status='pending'"):
            moved = Path(op["dst"]).exists() and not Path(op["src"]).exists()
            status, error = ("done", None) if moved else ("failed", "interrupted by restart")
            self.store.x("UPDATE ops SET status=?, error=? WHERE id=?", (status, error, op["id"]))
            self.store.x("UPDATE suggestions SET status=?, error=? WHERE id=?",
                         ("applied" if moved else "failed", error, op["suggestion_id"]))
            self._log({"event": "recovered", "batch": op["batch_id"], "from": op["src"], "to": op["dst"], "moved": moved})

    def undo(self, batch_id: int) -> dict:
        b = self.store.one("SELECT * FROM batches WHERE id=?", (batch_id,))
        if not b:
            raise SafetyError("no such batch")
        if b["undone_at"]:
            raise SafetyError("this batch was already undone")
        ops = self.store.q("SELECT * FROM ops WHERE batch_id=? AND status IN ('done','undo_failed') ORDER BY seq DESC", (batch_id,))
        undone, failed = 0, []
        for op in ops:
            src, dst = Path(op["src"]), Path(op["dst"])
            try:
                if not dst.exists():
                    raise SafetyError(f"{dst} is gone; it was moved or deleted after the change")
                if src.exists():
                    raise SafetyError(f"{src} exists again; refusing to overwrite it")
                src.parent.mkdir(parents=True, exist_ok=True)
                _move(dst, src)
                for c in reversed(json.loads(op["created_dirs"] or "[]")):
                    _rmdir_if_empty(Path(c))
                self.store.x("UPDATE ops SET status='undone', error=NULL WHERE id=?", (op["id"],))
                self.store.x("UPDATE suggestions SET status='approved' WHERE id=?", (op["suggestion_id"],))
                self._log({"event": "undo", "batch": batch_id, "from": str(dst), "to": str(src)})
                undone += 1
            except Exception as e:
                self.store.x("UPDATE ops SET status='undo_failed', error=? WHERE id=?", (str(e), op["id"]))
                self._log({"event": "undo_failed", "batch": batch_id, "path": str(dst), "error": str(e)})
                failed.append({"op": op["id"], "error": str(e)})
        if not failed:  # otherwise the rest can be tried again
            self.store.x("UPDATE batches SET undone_at=? WHERE id=?", (time.time(), batch_id))
        return {"undone": undone, "failed": failed}


def _move(src: Path, dst: Path) -> None:
    try:
        os.rename(src, dst)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        # Different filesystem (e.g. two mounted volumes): copy then delete.
        shutil.move(str(src), str(dst))


def _same(a: Path, b: Path) -> bool:
    """True when two paths are the same file (a case-only rename on macOS/Windows)."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _rmdir_if_empty(d: Path) -> None:
    try:
        d.rmdir()
    except OSError:
        pass
