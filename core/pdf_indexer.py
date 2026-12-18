#!/usr/bin/env python3
"""
High-speed, project-agnostic PDF Indexer & Markdown Cache Builder.

Generates inside doc_kit/:
  - cache/<alias>.md : Clean, page-anchored Markdown for ripgrep / read_file
  - cache/TOC.md     : Master Table of Contents across all indexed PDFs
  - index.db         : Dual SQLite FTS5 index (Porter-stemmed + Technical tokenchars)
"""

from __future__ import annotations

import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.config import (
    CACHE_DIR,
    DB_PATH,
    PROJECT_ROOT,
    DocKitConfig,
    discover_pdfs,
    load_config,
    make_alias,
)

LIGATURE_MAP = str.maketrans({
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\u00a0": " ",
    "\u200b": "",
    "\u200c": "",
    "\u200d": "",
    "\ufeff": "",
})


def clean_page_text(raw: str) -> str:
    """Clean PDF extraction artifacts while preserving structure and technical tokens."""
    if not raw:
        return ""
    text = raw.translate(LIGATURE_MAP)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    cleaned_lines: List[str] = []
    blank_run = 0
    for line in lines:
        if not line.strip():
            blank_run += 1
            if blank_run <= 1:
                cleaned_lines.append("")
        else:
            blank_run = 0
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines).strip()


def build_toc_map(doc) -> Tuple[List[Tuple[int, str, int, str]], Dict[int, str]]:
    """Extract PDF bookmarks/TOC and build page -> full section path map."""
    raw_toc = doc.get_toc(simple=True) or []
    toc_entries: List[Tuple[int, str, int, str]] = []
    stack: List[Tuple[int, str]] = []
    page_to_section: Dict[int, str] = {}

    for level, title, page_num in raw_toc:
        clean_title = re.sub(r"\s+", " ", (title or "").translate(LIGATURE_MAP)).strip()
        if not clean_title:
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, clean_title))
        section_path = " > ".join(item[1] for item in stack)
        toc_entries.append((level, clean_title, page_num, section_path))
        if page_num >= 1 and page_num not in page_to_section:
            page_to_section[page_num] = section_path

    filled_map: Dict[int, str] = {}
    current_section = ""
    for p in range(1, len(doc) + 1):
        if p in page_to_section:
            current_section = page_to_section[p]
        filled_map[p] = current_section

    return toc_entries, filled_map


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode = WAL;
        PRAGMA synchronous = NORMAL;

        CREATE TABLE IF NOT EXISTS documents (
            doc_id      INTEGER PRIMARY KEY AUTOINCREMENT,
            alias       TEXT UNIQUE NOT NULL,
            filename    TEXT NOT NULL,
            rel_path    TEXT NOT NULL,
            page_count  INTEGER NOT NULL,
            file_size   INTEGER NOT NULL,
            mtime_ns    INTEGER NOT NULL,
            md_path     TEXT NOT NULL,
            indexed_at  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS toc (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id       INTEGER NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
            level        INTEGER NOT NULL,
            title        TEXT NOT NULL,
            page_num     INTEGER NOT NULL,
            section_path TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS pages (
            page_id       INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id        INTEGER NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
            alias         TEXT NOT NULL,
            filename      TEXT NOT NULL,
            page_num      INTEGER NOT NULL,
            section_path  TEXT NOT NULL,
            md_line_start INTEGER NOT NULL,
            md_line_end   INTEGER NOT NULL,
            image_count   INTEGER NOT NULL,
            char_count    INTEGER NOT NULL,
            text          TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_pages_doc_page ON pages(doc_id, page_num);
        CREATE INDEX IF NOT EXISTS idx_pages_alias_page ON pages(alias, page_num);
        CREATE INDEX IF NOT EXISTS idx_toc_doc_page ON toc(doc_id, page_num);

        CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
            section_path,
            text,
            content='pages',
            content_rowid='page_id',
            tokenize='porter unicode61 remove_diacritics 2'
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts_tech USING fts5(
            section_path,
            text,
            content='pages',
            content_rowid='page_id',
            tokenize="unicode61 remove_diacritics 2 tokenchars '-_+./:'"
        );
        """
    )
    conn.commit()


def rebuild_fts(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO pages_fts(pages_fts) VALUES('rebuild');")
    conn.execute("INSERT INTO pages_fts_tech(pages_fts_tech) VALUES('rebuild');")
    conn.execute("INSERT INTO pages_fts(pages_fts) VALUES('optimize');")
    conn.execute("INSERT INTO pages_fts_tech(pages_fts_tech) VALUES('optimize');")
    conn.commit()


def index_pdf(
    conn: sqlite3.Connection,
    pdf_path: Path,
    root_dir: Path,
    alias: str,
    cache_dir: Path = CACHE_DIR,
    force: bool = False,
) -> Tuple[bool, int, float]:
    """Index a single PDF if new or modified. Returns (reindexed, page_count, elapsed_sec)."""
    import pymupdf

    stat = pdf_path.stat()
    try:
        rel_path = str(pdf_path.relative_to(root_dir)).replace("\\", "/")
    except ValueError:
        rel_path = str(pdf_path)
    md_path = cache_dir / f"{alias}.md"

    existing = conn.execute(
        "SELECT doc_id, file_size, mtime_ns, page_count, rel_path FROM documents WHERE alias = ?",
        (alias,),
    ).fetchone()

    if (
        not force
        and existing is not None
        and existing[1] == stat.st_size
        and existing[2] == stat.st_mtime_ns
        and existing[4] == rel_path
        and md_path.exists()
    ):
        return False, existing[3], 0.0

    t0 = time.perf_counter()
    doc = pymupdf.open(str(pdf_path))
    page_count = len(doc)
    toc_entries, page_to_section = build_toc_map(doc)

    if existing is not None:
        old_doc_id = existing[0]
        conn.execute("DELETE FROM pages WHERE doc_id = ?", (old_doc_id,))
        conn.execute("DELETE FROM toc WHERE doc_id = ?", (old_doc_id,))
        conn.execute("DELETE FROM documents WHERE doc_id = ?", (old_doc_id,))

    try:
        md_rel = str(md_path.relative_to(root_dir)).replace("\\", "/")
    except ValueError:
        md_rel = str(md_path)

    cur = conn.execute(
        """
        INSERT INTO documents (alias, filename, rel_path, page_count, file_size, mtime_ns, md_path, indexed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            alias,
            pdf_path.name,
            rel_path,
            page_count,
            stat.st_size,
            stat.st_mtime_ns,
            md_rel,
            datetime.now().isoformat(timespec="seconds"),
        ),
    )
    doc_id = cur.lastrowid

    if toc_entries:
        conn.executemany(
            "INSERT INTO toc (doc_id, level, title, page_num, section_path) VALUES (?, ?, ?, ?, ?)",
            [(doc_id, lvl, title, pno, spath) for lvl, title, pno, spath in toc_entries],
        )

    cache_dir.mkdir(parents=True, exist_ok=True)
    md_lines: List[str] = [
        f"# {pdf_path.name}",
        "",
        f"- **Alias**: `{alias}`",
        f"- **Pages**: {page_count}",
        f"- **Source**: `{rel_path}`",
        "",
    ]
    current_line = len(md_lines) + 1

    page_rows = []
    for idx in range(page_count):
        page_num = idx + 1
        page = doc[idx]
        raw_text = page.get_text("text", sort=True)
        text = clean_page_text(raw_text)
        section_path = page_to_section.get(page_num, "")
        image_count = len(page.get_images(full=False))

        header_title = f"Page {page_num}"
        if section_path:
            header_title += f" — {section_path}"

        img_tag = f" | images: {image_count}" if image_count > 0 else ""
        block_lines = [
            "---",
            f"<!-- page: {page_num} | doc: {alias}{img_tag} -->",
            f"## {header_title}",
            "",
        ]
        if text:
            block_lines.extend(text.split("\n"))
        else:
            block_lines.append("*(No extractable text on this page — likely image/diagram only)*")
        block_lines.append("")

        line_start = current_line
        line_end = current_line + len(block_lines) - 1
        md_lines.extend(block_lines)
        current_line = line_end + 1

        page_rows.append(
            (
                doc_id,
                alias,
                pdf_path.name,
                page_num,
                section_path,
                line_start,
                line_end,
                image_count,
                len(text),
                text,
            )
        )

    doc.close()
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    conn.executemany(
        """
        INSERT INTO pages (
            doc_id, alias, filename, page_num, section_path,
            md_line_start, md_line_end, image_count, char_count, text
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        page_rows,
    )
    conn.commit()
    elapsed = time.perf_counter() - t0
    return True, page_count, elapsed


def write_master_toc(conn: sqlite3.Connection, cache_dir: Path = CACHE_DIR) -> None:
    docs = conn.execute(
        "SELECT doc_id, alias, filename, page_count, md_path FROM documents ORDER BY alias"
    ).fetchall()

    lines = ["# Master Table of Contents", ""]
    for doc_id, alias, filename, page_count, md_path in docs:
        lines.append(f"## `{alias}` — {filename} ({page_count} pages)")
        lines.append(f"- Cache: `{md_path}`")
        toc_rows = conn.execute(
            "SELECT level, title, page_num FROM toc WHERE doc_id = ? ORDER BY id",
            (doc_id,),
        ).fetchall()
        if not toc_rows:
            lines.append("- *(No embedded PDF bookmarks)*")
        else:
            for level, title, page_num in toc_rows:
                indent = "  " * max(0, level - 1)
                lines.append(f"{indent}- **p.{page_num}** {title}")
        lines.append("")

    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "TOC.md").write_text("\n".join(lines), encoding="utf-8")


def build_index(
    root_dir: Path = PROJECT_ROOT,
    cfg: Optional[DocKitConfig] = None,
    force: bool = False,
    recursive: Optional[bool] = None,
    db_path: Path = DB_PATH,
    cache_dir: Path = CACHE_DIR,
) -> int:
    cfg = cfg or load_config(root_dir=root_dir)
    pdf_files = discover_pdfs(root_dir, cfg, recursive_override=recursive)
    if not pdf_files:
        print(f"[WARN] No PDF files found in {cfg.pdf_dirs} under: {root_dir}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON;")
    init_db(conn)

    used_aliases: Dict[str, int] = {}
    current_aliases = set()
    any_updated = False
    total_pages = 0
    t_total = time.perf_counter()

    for pdf_path in pdf_files:
        base_alias = make_alias(pdf_path.name, cfg.alias_rules)
        count = used_aliases.get(base_alias, 0) + 1
        used_aliases[base_alias] = count
        alias = base_alias if count == 1 else f"{base_alias}_{count}"
        current_aliases.add(alias)

        reindexed, page_count, elapsed = index_pdf(
            conn, pdf_path, root_dir, alias, cache_dir=cache_dir, force=force
        )
        total_pages += page_count
        if reindexed:
            any_updated = True
            print(f"[INDEXED] {alias:<14} | {page_count:>4} pages | {elapsed:.2f}s | {pdf_path.name}")
        else:
            print(f"[CACHED]  {alias:<14} | {page_count:>4} pages | up-to-date | {pdf_path.name}")

    existing_aliases = {row[0] for row in conn.execute("SELECT alias FROM documents").fetchall()}
    stale = existing_aliases - current_aliases
    if stale:
        for alias in stale:
            conn.execute("DELETE FROM documents WHERE alias = ?", (alias,))
            md_file = cache_dir / f"{alias}.md"
            if md_file.exists():
                md_file.unlink()
        conn.commit()
        any_updated = True

    if any_updated or force or not (cache_dir / "TOC.md").exists():
        t_fts = time.perf_counter()
        rebuild_fts(conn)
        write_master_toc(conn, cache_dir=cache_dir)
        print(f"[FTS5]    Rebuilt & optimized search indexes in {time.perf_counter() - t_fts:.2f}s")

    conn.close()
    print(
        f"\nDone: {len(pdf_files)} PDF(s), {total_pages} pages total ({time.perf_counter() - t_total:.2f}s). "
        f"DB: {db_path.name}"
    )
    return 0
