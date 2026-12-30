"""Text extraction for PDF / DOCX / TXT with clear, user-facing errors."""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass

ALLOWED_EXTENSIONS = {"pdf", "docx", "txt"}


class DocumentParseError(Exception):
    """Raised with a message that is safe to show to end users."""


@dataclass
class TextUnit:
    text: str
    page: int | None = None
    section: str | None = None


@dataclass
class ParsedDocument:
    file_type: str
    units: list[TextUnit]
    page_count: int | None = None

    @property
    def char_count(self) -> int:
        return sum(len(u.text) for u in self.units)


def file_extension(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def parse_document(filename: str, data: bytes) -> ParsedDocument:
    ext = file_extension(filename)
    if ext not in ALLOWED_EXTENSIONS:
        raise DocumentParseError(
            f"Unsupported file type '.{ext}'. Please upload a PDF, DOCX or TXT file."
            if ext
            else "Unsupported file: the filename has no extension. Please upload a PDF, DOCX or TXT file."
        )
    if not data:
        raise DocumentParseError("The uploaded file is empty.")
    parser = {"pdf": _parse_pdf, "docx": _parse_docx, "txt": _parse_txt}[ext]
    parsed = parser(data)
    parsed.units = [u for u in parsed.units if u.text.strip()]
    if not parsed.units:
        hint = (
            " It may be a scanned/image-only PDF (OCR is not supported in this MVP)."
            if ext == "pdf"
            else ""
        )
        raise DocumentParseError(f"No readable text was found in this file.{hint}")
    return parsed


# ---- PDF --------------------------------------------------------------------------
def _parse_pdf(data: bytes) -> ParsedDocument:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    if not data.lstrip()[:5].startswith(b"%PDF"):
        raise DocumentParseError(
            "This file is not a valid PDF (missing PDF header). It may be corrupted or mislabeled."
        )
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                ok = reader.decrypt("")
            except Exception:
                ok = 0
            if not ok:
                raise DocumentParseError(
                    "This PDF is password-protected. Remove the password and upload it again."
                )
        units: list[TextUnit] = []
        for i, page in enumerate(reader.pages, start=1):
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""  # one bad page should not sink the whole document
            units.append(TextUnit(text=_normalise(text), page=i))
        return ParsedDocument("pdf", units, page_count=len(reader.pages))
    except DocumentParseError:
        raise
    except (PdfReadError, Exception) as exc:  # noqa: BLE001
        raise DocumentParseError(
            "Could not read this PDF - the file appears to be corrupted or malformed."
        ) from exc


# ---- DOCX -------------------------------------------------------------------------
def _parse_docx(data: bytes) -> ParsedDocument:
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise DocumentParseError(
            "This file is not a valid DOCX (it is not a Word document archive). "
            "Legacy .doc files must be re-saved as .docx."
        )
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        doc = Document(io.BytesIO(data))
        units: list[TextUnit] = []
        section: str | None = None
        buf: list[str] = []

        def flush():
            if buf:
                units.append(TextUnit(text=_normalise("\n".join(buf)), section=section))
                buf.clear()

        for block in doc.iter_inner_content():
            if isinstance(block, Paragraph):
                text = block.text.strip()
                style = (block.style.name if block.style is not None else "") or ""
                if text and (style.startswith("Heading") or style == "Title"):
                    flush()
                    section = text[:250]
                    buf.append(text)
                elif text:
                    buf.append(text)
            elif isinstance(block, Table):
                for row in block.rows:
                    cells = []
                    for c in row.cells:
                        t = c.text.strip()
                        if t and (not cells or cells[-1] != t):  # skip merged duplicates
                            cells.append(t)
                    if cells:
                        buf.append(" | ".join(cells))
        flush()
        return ParsedDocument("docx", units, page_count=None)
    except DocumentParseError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DocumentParseError(
            "Could not read this DOCX - the file appears to be corrupted."
        ) from exc


# ---- TXT --------------------------------------------------------------------------
_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")


def _decode_text(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    if b"\x00" in data[:4096]:
        raise DocumentParseError(
            "This file looks like binary data, not plain text. Is it really a .txt file?"
        )
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise DocumentParseError("Could not decode this text file.")  # pragma: no cover


def _parse_txt(data: bytes) -> ParsedDocument:
    text = _decode_text(data).replace("\r\n", "\n").replace("\r", "\n")
    units: list[TextUnit] = []
    section: str | None = None
    buf: list[str] = []

    def flush():
        if buf:
            units.append(TextUnit(text=_normalise("\n".join(buf)), section=section))
            buf.clear()

    for line in text.split("\n"):
        m = _MD_HEADING.match(line)
        if m:
            flush()
            section = m.group(1)[:250]
        buf.append(line)
    flush()
    return ParsedDocument("txt", units, page_count=None)


def _normalise(text: str) -> str:
    text = text.replace("\x00", "")
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
