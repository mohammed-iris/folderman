"""Talks to an OpenAI-compatible server (LM Studio) and records every exchange.

Each call returns the parsed answer *and* a transcript (prompt sent, raw reply)
so the UI can show exactly how a suggestion was produced.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import httpx

from .scanner import FileInputs

PROMPT_VERSION = "1"

SYSTEM_PROMPT = """You are a careful file librarian. You suggest a clear, human-friendly file name and a \
category folder for ONE file, based only on the information given.

Rules:
- new_name: descriptive, without the extension, 3-80 characters. Put a date first as YYYY-MM-DD when \
a reliable date is known (EXIF date taken, document date). Keep meaningful parts of the original name \
(numbers, people, project names). Do not invent facts.
- folder: a category path relative to the library root, 1 to 3 levels, Title Case, separated by "/", \
e.g. "Photos/2024" or "Finance/Invoices". Prefer broad, reusable categories.
- If the current name is already good, return it unchanged.
- reason: one or two sentences explaining the suggestion in plain language.
- evidence: short quotes or facts from the input that support it (e.g. "EXIF date_taken 2024:07:14", \
"image shows a beach", "text mentions 'Invoice #1042'").
- confidence: 0.0 to 1.0. Use below 0.5 when you are mostly guessing.
Reply with JSON only."""

SUGGESTION_SCHEMA = {
    "type": "object",
    "properties": {
        "new_name": {"type": "string"},
        "folder": {"type": "string"},
        "reason": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
    },
    "required": ["new_name", "folder", "reason", "evidence", "confidence"],
}

TREE_SYSTEM_PROMPT = """You tidy a proposed folder tree. You get folder paths suggested one file at a time, \
with file counts. Merge near-duplicates and synonyms (e.g. "Pictures/Beach" and "Photos/Beach Trip") into \
one clean tree with few top-level folders. Every input path must appear once in "mapping". Map a path to \
itself when it is already fine. Reply with JSON only."""

TREE_SCHEMA = {
    "type": "object",
    "properties": {
        "mapping": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"from": {"type": "string"}, "to": {"type": "string"}},
                "required": ["from", "to"],
            },
        },
        "reason": {"type": "string"},
    },
    "required": ["mapping", "reason"],
}


class LLMError(RuntimeError):
    pass


@dataclass
class Transcript:
    model: str
    system: str
    user: str
    image_attached: bool
    raw_reply: str = ""
    error: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Suggestion:
    new_name: str
    folder: str
    reason: str
    evidence: list[str] = field(default_factory=list)
    confidence: float = 0.0


class LLMClient:
    def __init__(self, base_url: str, model: str = "", timeout: float = 180, transport: httpx.BaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self._model = model
        self.http = httpx.Client(timeout=timeout, transport=transport)

    # --- server info ---------------------------------------------------------
    def models(self) -> list[str]:
        r = self.http.get(f"{self.base_url}/models")
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", [])]

    @property
    def model(self) -> str:
        if not self._model:
            ids = self.models()
            if not ids:
                raise LLMError("LM Studio has no model loaded")
            # Prefer a vision model if several are loaded.
            vl = [i for i in ids if "vl" in i.lower() and "embed" not in i.lower()]
            self._model = (vl or [i for i in ids if "embed" not in i.lower()] or ids)[0]
        return self._model

    # --- calls ---------------------------------------------------------------
    def _chat(self, system: str, user_content, schema: dict, name: str) -> str:
        body = {
            "model": self.model,
            "temperature": 0.2,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_content}],
            "response_format": {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}},
        }
        try:
            r = self.http.post(f"{self.base_url}/chat/completions", json=body)
        except httpx.HTTPError as e:
            raise LLMError(f"Cannot reach model server at {self.base_url}: {e}") from e
        if r.status_code >= 400:
            raise LLMError(f"Model server returned {r.status_code}: {r.text[:300]}")
        return r.json()["choices"][0]["message"].get("content") or ""

    def suggest(self, info: FileInputs) -> tuple[Suggestion | None, Transcript]:
        user_text = describe(info)
        content: list | str = user_text
        if info.thumbnail:
            content = [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {"url": info.thumbnail}},
            ]
        t = Transcript(model=self._model or "", system=SYSTEM_PROMPT, user=user_text, image_attached=bool(info.thumbnail))
        try:
            t.raw_reply = self._chat(SYSTEM_PROMPT, content, SUGGESTION_SCHEMA, "file_suggestion")
            t.model = self.model
            data = parse_json(t.raw_reply)
            s = Suggestion(
                new_name=str(data.get("new_name", "")).strip(),
                folder=str(data.get("folder", "")).strip(),
                reason=str(data.get("reason", "")).strip(),
                evidence=[str(e) for e in data.get("evidence", []) if str(e).strip()][:8],
                confidence=max(0.0, min(1.0, float(data.get("confidence", 0) or 0))),
            )
            return s, t
        except (LLMError, ValueError, TypeError, KeyError, IndexError, AttributeError) as e:
            t.error = str(e)
            return None, t

    def consolidate(self, folder_counts: dict[str, int]) -> tuple[dict[str, str], str, Transcript]:
        listing = "\n".join(f"- {f} ({n} files)" for f, n in sorted(folder_counts.items()))
        user = f"Proposed folders:\n{listing}"
        t = Transcript(model=self._model or "", system=TREE_SYSTEM_PROMPT, user=user, image_attached=False)
        identity = {f: f for f in folder_counts}
        try:
            t.raw_reply = self._chat(TREE_SYSTEM_PROMPT, user, TREE_SCHEMA, "folder_tree")
            t.model = self.model
            data = parse_json(t.raw_reply)
            mapping = dict(identity)
            for m in data.get("mapping", []):
                src, dst = str(m.get("from", "")).strip(), str(m.get("to", "")).strip()
                if src in mapping and dst:
                    mapping[src] = dst
            return mapping, str(data.get("reason", "")), t
        except (LLMError, ValueError, TypeError, KeyError, IndexError, AttributeError) as e:
            t.error = str(e)
            return identity, "", t


def describe(info: FileInputs) -> str:
    lines = [
        f"Current path: {info.rel_path}",
        f"File name: {info.name}",
        f"Type: {info.kind} ({info.ext or 'no extension'}), {human_size(info.size)}",
        f"Last modified: {info.modified}",
    ]
    for k, v in info.metadata.items():
        lines.append(f"{k}: {v}")
    if info.text_excerpt:
        lines.append(f"Content excerpt:\n\"\"\"\n{info.text_excerpt}\n\"\"\"")
    if info.thumbnail:
        lines.append("A thumbnail of the image is attached.")
    return "\n".join(lines)


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def parse_json(text: str) -> dict:
    """Parse a JSON object from a model reply, tolerating <think> blocks and code fences."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("model reply contained no JSON object")
    return json.loads(text[start : end + 1])
