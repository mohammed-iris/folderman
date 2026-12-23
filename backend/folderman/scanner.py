"""Walk a folder and collect what the model is allowed to see about each file.

Everything collected here is stored and shown in the UI, so the user can see
exactly what the model looked at for every suggestion.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

TEXT_EXT = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".html", ".htm",
    ".log", ".ini", ".cfg", ".toml", ".py", ".js", ".ts", ".sh", ".srt", ".nfo",
}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".folderman", "@eaDir", "$RECYCLE.BIN", "System Volume Information"}
TEXT_LIMIT = 1500


@dataclass
class FileInputs:
    rel_path: str
    name: str
    ext: str
    kind: str  # image | pdf | document | text | other
    size: int
    modified: str
    fingerprint: str
    metadata: dict = field(default_factory=dict)
    text_excerpt: str = ""
    thumbnail: str = ""  # data URL (jpeg), empty if none

    def public(self) -> dict:
        """Everything except the thumbnail (stored separately)."""
        d = asdict(self)
        d.pop("thumbnail")
        d["has_thumbnail"] = bool(self.thumbnail)
        return d


def iter_files(root: Path, include_hidden: bool = False, max_files: int = 500) -> Iterator[Path]:
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in SKIP_DIRS and (include_hidden or not d.startswith("."))
        )
        for fn in sorted(filenames):
            if not include_hidden and fn.startswith("."):
                continue
            p = Path(dirpath) / fn
            if p.is_symlink() or not p.is_file():
                continue
            yield p
            count += 1
            if count >= max_files:
                return


def fingerprint(path: Path) -> str:
    """Cheap content fingerprint: size + first 64 KB. Used for the cache."""
    h = hashlib.sha1()
    st = path.stat()
    h.update(str(st.st_size).encode())
    with open(path, "rb") as f:
        h.update(f.read(65536))
    return h.hexdigest()


def kind_of(ext: str) -> str:
    if ext in IMAGE_EXT:
        return "image"
    if ext == ".pdf":
        return "pdf"
    if ext in {".docx", ".odt"}:
        return "document"
    if ext in TEXT_EXT:
        return "text"
    return "other"


def extract(path: Path, root: Path, use_images: bool = True, thumbnail_px: int = 512) -> FileInputs:
    st = path.stat()
    ext = path.suffix.lower()
    info = FileInputs(
        rel_path=path.relative_to(root).as_posix(),
        name=path.name,
        ext=ext,
        kind=kind_of(ext),
        size=st.st_size,
        modified=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d"),
        fingerprint=fingerprint(path),
    )
    try:
        if info.kind == "image":
            _image(path, info, use_images, thumbnail_px)
        elif info.kind == "pdf":
            _pdf(path, info)
        elif info.kind == "document":
            _docx(path, info)
        elif info.kind == "text":
            _text(path, info)
    except Exception as e:  # unreadable file: still suggest from the name alone
        info.metadata["extract_error"] = f"{type(e).__name__}: {e}"[:200]
    return info


def _clean(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:TEXT_LIMIT]


def _text(path: Path, info: FileInputs) -> None:
    with open(path, "rb") as f:
        raw = f.read(TEXT_LIMIT * 4)
    if b"\x00" in raw[:1024]:
        return
    info.text_excerpt = _clean(raw.decode("utf-8", errors="replace"))


def _pdf(path: Path, info: FileInputs) -> None:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    meta = reader.metadata or {}
    for key, label in (("/Title", "title"), ("/Author", "author"), ("/CreationDate", "created")):
        v = meta.get(key)
        if v:
            info.metadata[label] = str(v)[:200]
    info.metadata["pages"] = len(reader.pages)
    parts = []
    for page in reader.pages[:2]:
        parts.append(page.extract_text() or "")
        if sum(map(len, parts)) > TEXT_LIMIT:
            break
    info.text_excerpt = _clean("\n".join(parts))


def _docx(path: Path, info: FileInputs) -> None:
    member = "word/document.xml" if info.ext == ".docx" else "content.xml"
    with zipfile.ZipFile(path) as z:
        with z.open(member) as f:  # only the start is needed, and a small file can unpack to gigabytes
            xml = f.read(2_000_000).decode("utf-8", errors="replace")
    xml = re.sub(r"</(w:p|text:p)>", "\n", xml)
    info.text_excerpt = _clean(re.sub(r"<[^>]+>", "", xml))


EXIF_TAGS = {271: "camera_make", 272: "camera_model", 306: "datetime", 36867: "date_taken", 270: "description"}


def _image(path: Path, info: FileInputs, use_images: bool, px: int) -> None:
    from PIL import Image

    with Image.open(path) as im:
        info.metadata["dimensions"] = f"{im.width}x{im.height}"
        exif = im.getexif()
        merged = dict(exif)
        try:
            merged.update(exif.get_ifd(0x8769))
        except Exception:
            pass
        for tag, label in EXIF_TAGS.items():
            v = merged.get(tag)
            if v:
                info.metadata[label] = str(v).strip("\x00 ")[:100]
        if use_images:
            im.seek(0)
            thumb = im.convert("RGB")
            thumb.thumbnail((px, px))
            buf = io.BytesIO()
            thumb.save(buf, "JPEG", quality=80)
            info.thumbnail = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
