"""Runs a scan: collect inputs, ask the model per file, then tidy the folder tree."""
from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from pathlib import Path
from typing import Callable

from . import scanner
from .llm import PROMPT_VERSION, LLMClient
from .safety import clean_folder, clean_name
from .store import Store


class ScanRunner:
    def __init__(self, store: Store, client_factory: Callable[[], LLMClient], thumbnail_px: int = 512):
        self.store = store
        self.client_factory = client_factory
        self.thumbnail_px = thumbnail_px
        self.cancelled: set[int] = set()

    def cancel(self, scan_id: int) -> None:
        self.cancelled.add(scan_id)

    def run(self, scan_id: int, root: Path, options: dict) -> None:
        try:
            self._run(scan_id, root, options)
        except Exception as e:
            self.store.x(
                "UPDATE scans SET status='failed', error=?, finished_at=? WHERE id=?",
                (f"{type(e).__name__}: {e}", time.time(), scan_id),
            )

    def _run(self, scan_id: int, root: Path, options: dict) -> None:
        use_images = bool(options.get("use_images", True))
        files = list(scanner.iter_files(root, bool(options.get("include_hidden")), int(options.get("max_files", 500))))
        self.store.x("UPDATE scans SET total=? WHERE id=?", (len(files), scan_id))
        client = self.client_factory()
        model = client.model
        self.store.x("UPDATE scans SET model=? WHERE id=?", (model, scan_id))

        for i, path in enumerate(files):
            if scan_id in self.cancelled:
                self.store.x("UPDATE scans SET status='cancelled', finished_at=? WHERE id=?", (time.time(), scan_id))
                return
            try:
                info = scanner.extract(path, root, use_images=use_images, thumbnail_px=self.thumbnail_px)
            except OSError as e:  # no permission, or moved away during the scan: note it and go on
                info = scanner.FileInputs(path.relative_to(root).as_posix(), path.name, path.suffix.lower(), "other", 0, "", "")
                self._save(scan_id, info, None, {"error": f"Could not read the file: {e.strerror or e}"}, 0)
                self.store.x("UPDATE scans SET done=? WHERE id=?", (i + 1, scan_id))
                continue
            key = hashlib.sha1(
                json.dumps([PROMPT_VERSION, model, use_images, info.name, info.fingerprint]).encode()
            ).hexdigest()
            cached = self.store.cache_get(key)
            if cached:
                sug, transcript, from_cache = cached.get("suggestion"), cached["transcript"], 1
            else:
                s, t = client.suggest(info)
                sug, transcript, from_cache = (s.__dict__ if s else None), t.to_dict(), 0
                if s:
                    self.store.cache_put(key, {"suggestion": sug, "transcript": transcript})
            self._save(scan_id, info, sug, transcript, from_cache)
            self.store.x("UPDATE scans SET done=? WHERE id=?", (i + 1, scan_id))

        if options.get("consolidate", True):
            self._consolidate(scan_id, client)
        self.store.x("UPDATE scans SET status='done', finished_at=? WHERE id=?", (time.time(), scan_id))

    def _save(self, scan_id: int, info: scanner.FileInputs, sug: dict | None, transcript: dict, from_cache: int) -> None:
        current_folder = str(Path(info.rel_path).parent.as_posix()).strip(".")
        if sug:
            name = clean_name(sug["new_name"], info.ext) or Path(info.name).stem
            folder = clean_folder(sug["folder"])
            status, error = "pending", None
        else:
            name, folder, status = Path(info.name).stem, current_folder, "error"
            error = transcript.get("error") or "model gave no answer"
        self.store.x(
            """INSERT INTO suggestions(scan_id, rel_path, new_name, ext, folder, model_name, model_folder, reason,
               evidence, confidence, inputs, thumbnail, transcript, from_cache, status, error)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                scan_id, info.rel_path, name, info.ext, folder, name, folder,
                (sug or {}).get("reason", ""), json.dumps((sug or {}).get("evidence", [])),
                (sug or {}).get("confidence", 0.0), json.dumps(info.public()), info.thumbnail or None,
                json.dumps(transcript), from_cache, status, error,
            ),
        )

    def _consolidate(self, scan_id: int, client: LLMClient) -> None:
        rows = self.store.q("SELECT id, folder FROM suggestions WHERE scan_id=? AND status='pending'", (scan_id,))
        counts = Counter(r["folder"] for r in rows if r["folder"])
        tree = {"before": dict(counts), "mapping": {f: f for f in counts}, "reason": "", "transcript": None}
        if len(counts) > 1:
            mapping, reason, t = client.consolidate(dict(counts))
            mapping = {k: (clean_folder(v) or k) for k, v in mapping.items()}
            tree.update(mapping=mapping, reason=reason, transcript=t.to_dict())
            for r in rows:
                new = mapping.get(r["folder"], r["folder"])
                if new != r["folder"]:
                    self.store.x("UPDATE suggestions SET folder=? WHERE id=?", (new, r["id"]))
        self.store.x("UPDATE scans SET tree=? WHERE id=?", (json.dumps(tree), scan_id))
