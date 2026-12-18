#!/usr/bin/env python3
"""
QA Parser, Deduplicator, and Excel (.xlsx) / CSV / Markdown Exporter.

Parses structured `extracted/answers.txt` (and optionally `extracted/questions.txt`)
using the block format:
  === Câu N (image.jpg) ===   (or === Q N (...) === / === Question N (...) ===)
  Type: ...
  Question: ...
  Answer: ...
  Reason: ...
  Evidence:
  - Source: ...
  - Chapter / Slide: ...
  - Page: ... | Cache: ...
  - Quote: ...

Deduplicates repeated question numbers (keeping the latest block),
sanitizes leading "- " bullets into "• " so Excel/Google Sheets never treats
cells as formulas, and highlights low-confidence / unverified rows in yellow.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HEADERS = [
    "Câu",
    "Ảnh",
    "Loại",
    "Câu hỏi",
    "Đáp án",
    "Giải thích",
    "Nguồn",
    "Chương / Mục",
    "Trang / Cache",
    "Bằng chứng (trích)",
]

BLOCK_HEADER_RE = re.compile(
    r"^===\s*(?:Câu|Question|Q)\s*(\d+)\s*(?:\(([^)]+)\))?\s*===\s*$",
    re.IGNORECASE,
)


@dataclass
class QaRecord:
    number: int
    image: str = ""
    q_type: str = ""
    question: str = ""
    answer: str = ""
    reason: str = ""
    source: str = ""
    chapter: str = ""
    page_cache: str = ""
    quote: str = ""
    low_confidence: bool = False

    def as_row(self) -> List:
        return [
            self.number,
            self.image,
            self.q_type,
            self.question,
            self.answer,
            sanitize_sheet_cell(self.reason),
            self.source,
            self.chapter,
            self.page_cache,
            sanitize_sheet_cell(self.quote),
        ]


def sanitize_sheet_cell(text: str) -> str:
    """Replace leading '- ' or '= ' with safe bullet so Excel/Sheets never parses it as a formula."""
    if not text:
        return ""
    lines = []
    for ln in text.splitlines():
        stripped = ln.lstrip()
        if stripped.startswith("- "):
            ln = "• " + stripped[2:]
        lines.append(ln)
    joined = "\n".join(lines).strip()
    if joined.startswith(("=", "+", "-")):
        joined = "• " + joined.lstrip("=+- ").strip()
    return joined


def split_blocks(raw_text: str) -> List[Tuple[int, str, List[str]]]:
    """Split text into (question_number, image_name, body_lines)."""
    blocks: List[Tuple[int, str, List[str]]] = []
    current_num: Optional[int] = None
    current_img = ""
    current_lines: List[str] = []

    for raw_line in raw_text.splitlines():
        line = raw_line.rstrip()
        if set(line.strip()) == {"="} and len(line.strip()) >= 10:
            continue
        m = BLOCK_HEADER_RE.match(line.strip())
        if m:
            if current_num is not None:
                blocks.append((current_num, current_img, current_lines))
            current_num = int(m.group(1))
            current_img = (m.group(2) or "").strip()
            current_lines = []
        elif current_num is not None:
            current_lines.append(line)

    if current_num is not None:
        blocks.append((current_num, current_img, current_lines))
    return blocks


def parse_answer_block(num: int, img: str, lines: List[str]) -> QaRecord:
    rec = QaRecord(number=num, image=img)
    section = "head"
    question_parts: List[str] = []
    reason_parts: List[str] = []
    quote_parts: List[str] = []

    for line in lines:
        s = line.strip()
        if not s:
            if section == "question" and question_parts:
                question_parts.append("")
            continue

        if s.lower().startswith("type:"):
            rec.q_type = s.split(":", 1)[1].strip()
            section = "head"
            continue

        if s.lower().startswith("question:"):
            question_parts.append(s.split(":", 1)[1].strip())
            section = "question"
            continue

        if s.lower().startswith("answer:"):
            rec.answer = s.split(":", 1)[1].strip()
            section = "answer"
            continue

        if s.lower().startswith(("reason:", "explanation:", "giải thích:")):
            reason_parts.append(s.split(":", 1)[1].strip())
            section = "reason"
            continue

        if s.lower().startswith(("evidence:", "bằng chứng:")):
            section = "evidence"
            continue

        if section == "evidence":
            cleaned = re.sub(r"^[-•*]\s*", "", s)
            low = cleaned.lower()
            if low.startswith("source:"):
                val = cleaned.split(":", 1)[1].strip()
                rec.source = f"{rec.source}; {val}".strip("; ") if rec.source else val
            elif low.startswith(("chapter", "section", "slide")):
                val = cleaned.split(":", 1)[1].strip() if ":" in cleaned else cleaned
                rec.chapter = f"{rec.chapter}; {val}".strip("; ") if rec.chapter else val
            elif low.startswith("page:"):
                val = cleaned.split(":", 1)[1].strip()
                rec.page_cache = f"{rec.page_cache}; {val}".strip("; ") if rec.page_cache else val
            elif low.startswith("quote:"):
                quote_parts.append(cleaned.split(":", 1)[1].strip())
            else:
                quote_parts.append(cleaned)
        elif section == "answer":
            reason_parts.append(s)
        elif section == "reason":
            reason_parts.append(s)
        elif section == "question":
            question_parts.append(s)

    rec.question = "\n".join(question_parts).strip()
    rec.reason = "\n".join(reason_parts).strip()
    rec.quote = "\n".join(quote_parts).strip()

    full_check = f"{rec.answer} {rec.reason} {rec.source} {rec.quote}".lower()
    if (
        "⚠" in full_check
        or "không nêu" in full_check
        or "ngoài pdf" in full_check
        or "không có nguồn" in full_check
        or "not found in pdf" in full_check
        or "unverified" in full_check
    ):
        rec.low_confidence = True

    return rec


def parse_qa_files(answers_path: Path, questions_path: Optional[Path] = None) -> List[QaRecord]:
    """Parse answers.txt (deduping by keeping latest block), filling missing question text from questions.txt."""
    q_fallback: Dict[int, Tuple[str, str, str]] = {}
    if questions_path and questions_path.exists():
        for num, img, lines in split_blocks(questions_path.read_text(encoding="utf-8")):
            rec = parse_answer_block(num, img, lines)
            q_fallback[num] = (img, rec.q_type, rec.question)

    records_by_num: Dict[int, QaRecord] = {}
    if answers_path.exists():
        for num, img, lines in split_blocks(answers_path.read_text(encoding="utf-8")):
            rec = parse_answer_block(num, img, lines)
            if num in q_fallback:
                fb_img, fb_type, fb_q = q_fallback[num]
                if not rec.image:
                    rec.image = fb_img
                if not rec.q_type:
                    rec.q_type = fb_type
                if not rec.question:
                    rec.question = fb_q
            records_by_num[num] = rec  # latest wins on duplicates

    return [records_by_num[n] for n in sorted(records_by_num.keys())]


def export_xlsx(records: List[QaRecord], out_path: Path, sheet_name: str = "QA") -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name[:31]

    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10)
    bold_font = Font(name="Calibri", size=10, bold=True)
    warn_fill = PatternFill("solid", fgColor="FFF2CC")
    zebra_fill = PatternFill("solid", fgColor="F7FAFC")

    thin = Side(border_style="thin", color="D9E1F2")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.append(HEADERS)
    for col_idx in range(1, len(HEADERS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[1].height = 26

    for row_offset, rec in enumerate(records, start=2):
        ws.append(rec.as_row())
        is_zebra = (row_offset % 2) == 1
        for col_idx in range(1, len(HEADERS) + 1):
            cell = ws.cell(row=row_offset, column=col_idx)
            cell.font = bold_font if col_idx in (1, 5) else body_font
            cell.border = border
            cell.alignment = Alignment(
                horizontal="center" if col_idx in (1, 2, 3) else "left",
                vertical="top",
                wrap_text=True,
            )
            if rec.low_confidence and col_idx in (5, 6):
                cell.fill = warn_fill
            elif is_zebra:
                cell.fill = zebra_fill

    col_widths = [7, 12, 16, 48, 22, 42, 28, 32, 26, 56]
    for idx, width in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{max(1, len(records) + 1)}"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out_path))
    return out_path


def export_csv(records: List[QaRecord], out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(HEADERS)
        for rec in records:
            writer.writerow(rec.as_row())
    return out_path
