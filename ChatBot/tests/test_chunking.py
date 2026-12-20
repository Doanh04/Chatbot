"""Unit tests for structured and unstructured text chunking."""

from __future__ import annotations

import unittest

from chatbot.service.chunking import (
    MAX_STRUCTURED_WORDS,
    MIN_STRUCTURED_WORDS,
    UNSTRUCTURED_CHUNK_WORDS,
    UNSTRUCTURED_OVERLAP_WORDS,
    ChunkingConfig,
    TextChunker,
    chunk_text,
    is_heading_line,
)


def _words(n: int, prefix: str = "w") -> str:
    return " ".join(f"{prefix}{i}" for i in range(n))


class HeadingDetectionTests(unittest.TestCase):
    def test_detects_supported_heading_formats(self) -> None:
        valid_headings = [
            "I. Giới thiệu chung",
            "II. Nội dung chính",
            "III) Kết luận",
            "1. Tổng quan hệ thống",
            "1.1 Kiến trúc dịch vụ",
            "2.3.1. Chi tiết triển khai",
            "A. Phần bắt buộc",
            "B) Phần mở rộng",
            "a) Quy định nhỏ",
            "Chương 1: Mở đầu",
            "Điều 5. Quyền và nghĩa vụ",
            "# Markdown Title",
            "## Sub Heading",
        ]
        for heading in valid_headings:
            self.assertTrue(is_heading_line(heading), f"Expected heading: {heading}")

    def test_ignores_normal_sentences_and_years(self) -> None:
        non_headings = [
            "",
            "   ",
            "Đây là một câu bình thường không có tiêu đề.",
            "2026 là năm triển khai dự án.",
            "abc. Không phải tiêu đề",
        ]
        for line in non_headings:
            self.assertFalse(is_heading_line(line), f"Unexpected heading: {line}")


class StructuredChunkingTests(unittest.TestCase):
    def test_merges_small_sections_into_600_to_under_1800_words(self) -> None:
        doc = "\n".join(
            [
                "I. Phần một",
                _words(250, "p1_"),
                "II. Phần hai",
                _words(250, "p2_"),
                "III. Phần ba",
                _words(250, "p3_"),
                "IV. Phần bốn",
                _words(350, "p4_"),
                "V. Phần năm",
                _words(350, "p5_"),
            ]
        )
        chunks = chunk_text(doc)
        self.assertEqual(len(chunks), 2)
        for chunk in chunks:
            self.assertEqual(chunk.mode, "structured")
            self.assertGreaterEqual(chunk.word_count, MIN_STRUCTURED_WORDS)
            self.assertLess(chunk.word_count, MAX_STRUCTURED_WORDS)
        self.assertEqual(
            chunks[0].headings,
            ("I. Phần một", "II. Phần hai", "III. Phần ba"),
        )
        self.assertEqual(
            chunks[1].headings,
            ("IV. Phần bốn", "V. Phần năm"),
        )

    def test_merges_short_trailing_section_into_previous_when_under_1800(self) -> None:
        doc = "\n".join(
            [
                "1. Mục một",
                _words(700, "s1_"),
                "2. Mục hai",
                _words(200, "s2_"),
            ]
        )
        chunks = chunk_text(doc)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].mode, "structured")
        self.assertGreaterEqual(chunks[0].word_count, MIN_STRUCTURED_WORDS)
        self.assertLess(chunks[0].word_count, MAX_STRUCTURED_WORDS)
        self.assertEqual(chunks[0].headings, ("1. Mục một", "2. Mục hai"))

    def test_splits_oversized_section_below_1800_words(self) -> None:
        big_section = "\n\n".join(_words(500, f"para{i}_") for i in range(5))
        doc = "\n".join(
            [
                "A. Mục lớn",
                big_section,
                "B. Mục nhỏ",
                _words(700, "b_"),
            ]
        )
        chunks = chunk_text(doc)
        self.assertGreaterEqual(len(chunks), 3)
        for chunk in chunks:
            self.assertEqual(chunk.mode, "structured")
            self.assertLess(chunk.word_count, MAX_STRUCTURED_WORDS)


class UnstructuredChunkingTests(unittest.TestCase):
    def test_sliding_window_600_words_with_over_100_words_overlap(self) -> None:
        self.assertEqual(UNSTRUCTURED_CHUNK_WORDS, 600)
        self.assertGreater(UNSTRUCTURED_OVERLAP_WORDS, 100)

        doc = _words(1500, "t")
        chunks = chunk_text(doc)
        self.assertEqual(len(chunks), 3)
        self.assertEqual(chunks[0].mode, "unstructured")
        self.assertEqual(chunks[0].word_count, 600)
        self.assertEqual(chunks[1].word_count, 600)

        # Verify overlap between consecutive chunks matches configured overlap.
        w0 = chunks[0].content.split()
        w1 = chunks[1].content.split()
        self.assertEqual(
            w0[-UNSTRUCTURED_OVERLAP_WORDS:],
            w1[:UNSTRUCTURED_OVERLAP_WORDS],
        )

        w2 = chunks[2].content.split()
        self.assertEqual(
            w1[-UNSTRUCTURED_OVERLAP_WORDS:],
            w2[:UNSTRUCTURED_OVERLAP_WORDS],
        )

    def test_empty_and_short_text_and_config_validation(self) -> None:
        self.assertEqual(chunk_text("   \n\t  "), [])

        short_chunks = chunk_text("Xin chào thế giới")
        self.assertEqual(len(short_chunks), 1)
        self.assertEqual(short_chunks[0].mode, "unstructured")
        self.assertEqual(short_chunks[0].word_count, 4)

        with self.assertRaises(ValueError):
            TextChunker(ChunkingConfig(min_structured_words=1800, max_structured_words=1800))
        with self.assertRaises(ValueError):
            TextChunker(
                ChunkingConfig(
                    unstructured_chunk_words=600,
                    unstructured_overlap_words=600,
                )
            )


if __name__ == "__main__":
    unittest.main()
