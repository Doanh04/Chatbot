"""Text chunking service supporting structured headings and unstructured sliding windows."""

from __future__ import annotations

import re

from chatbot.schemas.chunking import (
    MAX_STRUCTURED_WORDS,
    MIN_STRUCTURED_WORDS,
    UNSTRUCTURED_CHUNK_WORDS,
    UNSTRUCTURED_OVERLAP_WORDS,
    ChunkingConfig,
    TextChunk,
    TextSection,
)

# Matches common document section headings at the start of a line:
# - Markdown headings: #, ##, ### ...
# - Vietnamese/English structural markers: Chương/Phần/Mục/Điều/Section/Chapter ...
# - Roman numerals: I., II., III., IV), ...
# - Multi-level or single numbers: 1., 1.1, 1.2.3., 2), ...
# - Lettered headings: A., B., C., A), a), ...
_HEADING_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^#{1,6}\s+\S"),
    re.compile(
        r"^(?:chương|phần|mục|điều|chapter|section|part)\s+"
        r"(?:[IVXLCDM]+|\d+(?:\.\d+)*|[A-Z])(?:[\.\:\-\)]|\s|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3}))"
        r"[\.\)]\s+\S+"
    ),
    re.compile(r"^\d+(?:\.\d+){0,4}[\.\)]?\s+\S+"),
    re.compile(r"^[A-Za-z][\.\)]\s+\S+"),
)

_ROMAN_ONLY_RE = re.compile(r"^[IVXLCDM]+[\.\)]\s+\S+")


def count_words(text: str) -> int:
    """Count whitespace-delimited words in text."""
    return len(text.split())


def is_heading_line(line: str) -> bool:
    """Return True if a line looks like a section heading (I., II., 1., 1.1, A., #, ...)."""
    stripped = line.strip()
    if not stripped or len(stripped) > 200:
        return False

    # Avoid matching plain decimal/year lines or standalone punctuation.
    if re.match(r"^\d{4}\b", stripped):
        return False

    # Check Markdown and keyword headings first.
    if _HEADING_PATTERNS[0].match(stripped) or _HEADING_PATTERNS[1].match(stripped):
        return True

    # Roman numeral headings (must be non-empty uppercase Roman numeral + '.' or ')').
    if _ROMAN_ONLY_RE.match(stripped) and _HEADING_PATTERNS[2].match(stripped):
        return True

    # Numbered headings: '1. Title', '1.1 Title', '1.2.3. Title', '1) Title'.
    if re.match(r"^\d+(?:\.\d+)+[\.\)]?\s+\S+", stripped):
        return True
    if re.match(r"^\d{1,3}[\.\)]\s+\S+", stripped):
        return True

    # Lettered headings: 'A. Title', 'B) Title', 'a) Title'.
    if re.match(r"^[A-Z][\.\)]\s+\S+", stripped):
        return True
    if re.match(r"^[a-z]\)\s+\S+", stripped):
        return True

    return False


def split_into_sections(text: str) -> tuple[list[TextSection], int]:
    """Split text by detected heading lines; return (sections, heading_count)."""
    lines = text.splitlines()
    sections: list[TextSection] = []
    current_heading: str | None = None
    current_lines: list[str] = []
    heading_count = 0

    def _flush() -> None:
        block = "\n".join(current_lines).strip()
        if block:
            sections.append(
                TextSection(
                    heading=current_heading,
                    text=block,
                    word_count=count_words(block),
                )
            )

    for line in lines:
        if is_heading_line(line):
            heading_count += 1
            if current_lines:
                _flush()
            current_heading = line.strip()
            current_lines = [line.strip()]
        else:
            current_lines.append(line)

    if current_lines:
        _flush()

    return sections, heading_count


def _split_words_sliding(
    text: str,
    *,
    chunk_words: int,
    overlap_words: int,
    heading: str | None = None,
) -> list[TextSection]:
    words = text.split()
    if not words:
        return []
    if len(words) <= chunk_words:
        joined = " ".join(words)
        return [TextSection(heading=heading, text=joined, word_count=len(words))]

    step = chunk_words - overlap_words
    parts: list[TextSection] = []
    start = 0
    total = len(words)
    while start < total:
        end = min(start + chunk_words, total)
        piece_words = words[start:end]
        parts.append(
            TextSection(
                heading=heading,
                text=" ".join(piece_words),
                word_count=len(piece_words),
            )
        )
        if end >= total:
            break
        start += step
    return parts


def _split_oversized_section(section: TextSection, config: ChunkingConfig) -> list[TextSection]:
    """Split a single section that has >= max_structured_words into pieces under max."""
    if section.word_count < config.max_structured_words:
        return [section]

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", section.text) if p.strip()]
    if len(paragraphs) <= 1:
        return _split_words_sliding(
            section.text,
            chunk_words=config.unstructured_chunk_words,
            overlap_words=config.unstructured_overlap_words,
            heading=section.heading,
        )

    pieces: list[TextSection] = []
    buf: list[str] = []
    buf_words = 0

    for para in paragraphs:
        p_words = count_words(para)
        if p_words >= config.max_structured_words:
            if buf:
                joined = "\n\n".join(buf)
                pieces.append(TextSection(heading=section.heading, text=joined, word_count=buf_words))
                buf = []
                buf_words = 0
            pieces.extend(
                _split_words_sliding(
                    para,
                    chunk_words=config.unstructured_chunk_words,
                    overlap_words=config.unstructured_overlap_words,
                    heading=section.heading,
                )
            )
            continue

        if buf and buf_words + p_words >= config.max_structured_words:
            joined = "\n\n".join(buf)
            pieces.append(TextSection(heading=section.heading, text=joined, word_count=buf_words))
            buf = [para]
            buf_words = p_words
        else:
            buf.append(para)
            buf_words += p_words
            if buf_words >= config.min_structured_words:
                joined = "\n\n".join(buf)
                pieces.append(TextSection(heading=section.heading, text=joined, word_count=buf_words))
                buf = []
                buf_words = 0

    if buf:
        joined = "\n\n".join(buf)
        if pieces and pieces[-1].word_count + buf_words < config.max_structured_words:
            merged_text = f"{pieces[-1].text}\n\n{joined}"
            pieces[-1] = TextSection(
                heading=section.heading,
                text=merged_text,
                word_count=pieces[-1].word_count + buf_words,
            )
        else:
            pieces.append(TextSection(heading=section.heading, text=joined, word_count=buf_words))

    return pieces


def _merge_structured_sections(
    sections: list[TextSection],
    config: ChunkingConfig,
) -> list[TextChunk]:
    """Merge consecutive sections until each chunk is within [min_words, max_words)."""
    normalized: list[TextSection] = []
    for section in sections:
        normalized.extend(_split_oversized_section(section, config))

    groups: list[list[TextSection]] = []
    current: list[TextSection] = []
    current_words = 0

    for section in normalized:
        if not current:
            current = [section]
            current_words = section.word_count
            continue

        if (
            current_words < config.min_structured_words
            and current_words + section.word_count < config.max_structured_words
        ):
            current.append(section)
            current_words += section.word_count
        else:
            groups.append(current)
            current = [section]
            current_words = section.word_count

    if current:
        if groups:
            prev_words = sum(s.word_count for s in groups[-1])
            if (
                current_words < config.min_structured_words
                and prev_words + current_words < config.max_structured_words
            ):
                groups[-1].extend(current)
            else:
                groups.append(current)
        else:
            groups.append(current)

    chunks: list[TextChunk] = []
    for idx, group in enumerate(groups):
        content = "\n\n".join(s.text for s in group)
        headings = tuple(
            dict.fromkeys(s.heading for s in group if s.heading is not None)
        )
        chunks.append(
            TextChunk(
                index=idx,
                content=content,
                word_count=count_words(content),
                headings=headings,
                mode="structured",
            )
        )
    return chunks


class TextChunker:
    """Chunk structured documents by headings or unstructured text by word window."""

    def __init__(self, config: ChunkingConfig | None = None) -> None:
        self.config = config or ChunkingConfig()

    def chunk(self, text: str) -> list[TextChunk]:
        cleaned = text.strip()
        if not cleaned:
            return []

        sections, heading_count = split_into_sections(cleaned)
        if heading_count >= self.config.min_headings_for_structured and len(sections) >= 2:
            return _merge_structured_sections(sections, self.config)

        parts = _split_words_sliding(
            cleaned,
            chunk_words=self.config.unstructured_chunk_words,
            overlap_words=self.config.unstructured_overlap_words,
        )
        return [
            TextChunk(
                index=idx,
                content=part.text,
                word_count=part.word_count,
                headings=(),
                mode="unstructured",
            )
            for idx, part in enumerate(parts)
        ]


def chunk_text(text: str, config: ChunkingConfig | None = None) -> list[TextChunk]:
    """Convenience function to chunk text with default or custom settings."""
    return TextChunker(config).chunk(text)
