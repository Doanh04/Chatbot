"""Document parser service for extracting clean text from MD, TXT, PDF, and Word files."""

from __future__ import annotations

from collections.abc import Iterator
import io
from pathlib import PurePosixPath
import re
import shutil
import subprocess
import tempfile

import docx
from docx.document import Document as DocxDocument
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
import pymupdf

from chatbot.schemas.parser import ParsedDocument

PREVIEW_MAX_PAGES = 3
PREVIEW_MAX_WORDS = 1500
PREVIEW_MAX_CHARS = 12000


class DocumentParseError(RuntimeError):
    """Raised when a document cannot be parsed or contains no extractable text."""


class UnsupportedDocumentError(DocumentParseError):
    """Raised when a file extension is not supported by the parser."""


def _normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _decode_plain_text(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise DocumentParseError("Unable to decode text file")


def _parse_pdf(content: bytes) -> tuple[str, str, int]:
    try:
        doc = pymupdf.open(stream=content, filetype="pdf")
    except Exception as exc:
        raise DocumentParseError(f"Failed to open PDF file: {exc}") from exc

    try:
        page_count = len(doc)
        pages: list[str] = []
        preview_pages: list[str] = []
        for idx, page in enumerate(doc):
            page_text = page.get_text("text").strip()
            if page_text:
                pages.append(page_text)
                if idx < PREVIEW_MAX_PAGES:
                    preview_pages.append(page_text)
        return "\n\n".join(pages), "\n\n".join(preview_pages), page_count
    except Exception as exc:
        raise DocumentParseError(f"Failed to read PDF content: {exc}") from exc
    finally:
        doc.close()


def _iter_docx_blocks(document: DocxDocument) -> Iterator[Paragraph | Table]:
    body = document.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, document)
        elif isinstance(child, CT_Tbl):
            yield Table(child, document)


def _format_table_markdown(table: Table) -> str:
    rows: list[list[str]] = []
    for row in table.rows:
        cells = [
            " ".join(cell.text.split()).replace("|", "\\|")
            for cell in row.cells
        ]
        if any(cells):
            rows.append(cells)

    if not rows:
        return ""

    col_count = max(len(row) for row in rows)
    padded = [row + [""] * (col_count - len(row)) for row in rows]
    header = "| " + " | ".join(padded[0]) + " |"
    separator = "| " + " | ".join(["---"] * col_count) + " |"
    body_lines = ["| " + " | ".join(row) + " |" for row in padded[1:]]
    return "\n".join([header, separator, *body_lines])


def _parse_docx(content: bytes) -> str:
    try:
        document = docx.Document(io.BytesIO(content))
    except Exception as exc:
        raise DocumentParseError(f"Failed to open DOCX file: {exc}") from exc

    blocks: list[str] = []
    for block in _iter_docx_blocks(document):
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if text:
                blocks.append(text)
        elif isinstance(block, Table):
            table_md = _format_table_markdown(block)
            if table_md:
                blocks.append(table_md)

    return "\n\n".join(blocks)


def _parse_legacy_doc(content: bytes) -> str:
    antiword = shutil.which("antiword")
    if antiword is None:
        raise UnsupportedDocumentError(
            "Legacy .doc format requires 'antiword' on the host/container. "
            "Please convert the file to .docx or install antiword."
        )

    with tempfile.NamedTemporaryFile(suffix=".doc", delete=True) as tmp:
        tmp.write(content)
        tmp.flush()
        result = subprocess.run(
            [antiword, "-m", "UTF-8.txt", tmp.name],
            capture_output=True,
            text=True,
            check=False,
        )
    if result.returncode != 0:
        raise DocumentParseError(
            f"Failed to parse .doc file: {result.stderr.strip() or 'antiword error'}"
        )
    return result.stdout


def _build_preview_text(cleaned_text: str, raw_preview: str | None = None) -> str:
    source = _normalize_text(raw_preview) if raw_preview else cleaned_text
    if not source:
        source = cleaned_text
    words = source.split()
    if len(words) > PREVIEW_MAX_WORDS:
        source = " ".join(words[:PREVIEW_MAX_WORDS])
    if len(source) > PREVIEW_MAX_CHARS:
        source = source[:PREVIEW_MAX_CHARS].rstrip()
    return source


def parse_document(filename: str, content: bytes) -> ParsedDocument:
    """Extract normalized text and first-3-pages preview from supported documents."""
    if not content:
        raise DocumentParseError("Document content is empty")

    extension = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    page_count: int | None = None
    raw_preview: str | None = None

    if extension in {".txt", ".md"}:
        raw_text = _decode_plain_text(content)
    elif extension == ".pdf":
        raw_text, raw_preview, page_count = _parse_pdf(content)
    elif extension == ".docx":
        raw_text = _parse_docx(content)
    elif extension == ".doc":
        raw_text = _parse_legacy_doc(content)
    else:
        raise UnsupportedDocumentError(
            f"Unsupported document extension '{extension or '(none)'}'"
        )

    cleaned = _normalize_text(raw_text)
    if not cleaned:
        raise DocumentParseError("No extractable text found in document")

    preview = _build_preview_text(cleaned, raw_preview)
    return ParsedDocument(
        filename=filename,
        extension=extension,
        text=cleaned,
        preview_text=preview,
        page_count=page_count,
        char_count=len(cleaned),
    )
