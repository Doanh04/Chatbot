"""Unit tests for document parser service (.txt, .md, .pdf, .docx, .doc)."""

from __future__ import annotations

import io
import unittest
from unittest.mock import patch

import docx
import pymupdf

from chatbot.service.parser import (
    DocumentParseError,
    UnsupportedDocumentError,
    parse_document,
)


def _make_pdf_bytes(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    try:
        for text in pages:
            page = doc.new_page()
            page.insert_text((72, 72), text)
        return doc.tobytes()
    finally:
        doc.close()


def _make_docx_bytes() -> bytes:
    doc = docx.Document()
    doc.add_paragraph("I. Gioi thieu")
    doc.add_paragraph("Noi dung doan mot.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Ten"
    table.cell(0, 1).text = "Gia tri"
    table.cell(1, 0).text = "A"
    table.cell(1, 1).text = "100"
    doc.add_paragraph("II. Ket luan")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class DocumentParserTests(unittest.TestCase):
    def test_parse_txt_and_markdown(self) -> None:
        raw = "\ufeff# Tieu de\r\n\r\n\r\nNoi dung tieng Viet.\r\n".encode("utf-8")
        parsed = parse_document("guide.md", raw)
        self.assertEqual(parsed.extension, ".md")
        self.assertIsNone(parsed.page_count)
        self.assertEqual(parsed.text, "# Tieu de\n\nNoi dung tieng Viet.")
        self.assertEqual(parsed.char_count, len(parsed.text))

        txt = parse_document("notes.TXT", b"Line 1\r\nLine 2")
        self.assertEqual(txt.extension, ".txt")
        self.assertEqual(txt.text, "Line 1\nLine 2")

    def test_parse_pdf_multipage(self) -> None:
        pdf_bytes = _make_pdf_bytes(
            [
                "Page 1 content",
                "Page 2 content",
                "Page 3 content",
                "Page 4 should not be in preview",
                "Page 5 should not be in preview",
            ]
        )
        parsed = parse_document("report.pdf", pdf_bytes)
        self.assertEqual(parsed.extension, ".pdf")
        self.assertEqual(parsed.page_count, 5)
        self.assertIn("Page 1 content", parsed.text)
        self.assertIn("Page 5 should not be in preview", parsed.text)
        self.assertIn("Page 1 content", parsed.preview_text)
        self.assertIn("Page 3 content", parsed.preview_text)
        self.assertNotIn("Page 4 should not be in preview", parsed.preview_text)

    def test_parse_docx_with_paragraphs_and_table_order(self) -> None:
        parsed = parse_document("spec.docx", _make_docx_bytes())
        self.assertEqual(parsed.extension, ".docx")
        self.assertIsNone(parsed.page_count)
        self.assertIn("I. Gioi thieu", parsed.text)
        self.assertIn("| Ten | Gia tri |", parsed.text)
        self.assertIn("| A | 100 |", parsed.text)
        self.assertLess(parsed.text.index("I. Gioi thieu"), parsed.text.index("| Ten |"))
        self.assertLess(parsed.text.index("| A | 100 |"), parsed.text.index("II. Ket luan"))

    def test_errors_on_empty_corrupted_or_unsupported_files(self) -> None:
        with self.assertRaises(DocumentParseError):
            parse_document("empty.txt", b"")
        with self.assertRaises(DocumentParseError):
            parse_document("blank.txt", b"   \n\t  ")
        with self.assertRaises(DocumentParseError):
            parse_document("broken.pdf", b"not-a-pdf")
        with self.assertRaises(DocumentParseError):
            parse_document("broken.docx", b"not-a-docx")
        with self.assertRaises(UnsupportedDocumentError):
            parse_document("photo.png", b"\x89PNG\r\n")
        with patch("chatbot.service.parser.shutil.which", return_value=None):
            with self.assertRaises(UnsupportedDocumentError):
                parse_document("legacy.doc", b"fake-doc")


if __name__ == "__main__":
    unittest.main()
