#!/usr/bin/env python3
"""
Ultra-fast, project-agnostic PDF Lookup, Page Reader, TOC Browser,
Diagram Renderer, and Quiz Verifier.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from core.config import (
    DB_PATH,
    PREVIEW_DIR,
    PROJECT_ROOT,
    DocKitConfig,
    load_config,
)
from core.pdf_indexer import build_index


def ensure_db(
    cfg: Optional[DocKitConfig] = None,
    db_path: Path = DB_PATH,
    root_dir: Path = PROJECT_ROOT,
) -> sqlite3.Connection:
    if not db_path.exists():
        print("Index not found. Building index first...", file=sys.stderr)
        rc = build_index(root_dir=root_dir, cfg=cfg, db_path=db_path)
        if rc != 0:
            raise SystemExit(rc)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def resolve_doc_alias(conn: sqlite3.Connection, doc_filter: Optional[str]) -> Optional[str]:
    if not doc_filter:
        return None
    q = doc_filter.strip().lower()
    rows = conn.execute("SELECT alias, filename FROM documents").fetchall()
    for r in rows:
        if r["alias"].lower() == q or r["filename"].lower() == q:
            return r["alias"]
    for r in rows:
        if q in r["alias"].lower() or q in r["filename"].lower():
            return r["alias"]
    aliases = ", ".join(r["alias"] for r in rows)
    raise SystemExit(f"Unknown document '{doc_filter}'. Available: {aliases}")


def parse_page_spec(spec: str, max_page: int) -> List[int]:
    pages = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a_str, b_str = part.split("-", 1)
            a, b = int(a_str.strip()), int(b_str.strip())
            for p in range(max(1, a), min(max_page, b) + 1):
                pages.add(p)
        else:
            p = int(part)
            if 1 <= p <= max_page:
                pages.add(p)
    return sorted(pages)


def tokenize_query(
    query: str,
    stopwords: Set[str],
    keep_stopwords: bool = False,
) -> Tuple[List[str], List[str]]:
    phrases = re.findall(r'"([^"]+)"', query)
    remaining = re.sub(r'"[^"]+"', " ", query)
    raw_tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-_+./:]*", remaining)
    terms: List[str] = []
    seen = set()
    for tok in raw_tokens:
        cleaned = tok.strip(".,:;!?()[]{}")
        if not cleaned:
            continue
        low = cleaned.lower()
        if not keep_stopwords and low in stopwords and len(raw_tokens) > 2:
            continue
        if low not in seen:
            seen.add(low)
            terms.append(cleaned)
    if not terms and raw_tokens:
        for tok in raw_tokens:
            cleaned = tok.strip(".,:;!?()[]{}")
            if cleaned and cleaned.lower() not in seen:
                seen.add(cleaned.lower())
                terms.append(cleaned)
    return phrases, terms


def fts_quote(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def build_fts_expr(phrases: Sequence[str], terms: Sequence[str], operator: str = "AND") -> str:
    parts = [fts_quote(p) for p in phrases]
    for t in terms:
        if re.fullmatch(r"[A-Za-z]{4,}", t):
            parts.append(f"{fts_quote(t)}*")
        else:
            parts.append(fts_quote(t))
    return f" {operator} ".join(parts)


def extract_snippet_lines(
    text: str,
    terms: Sequence[str],
    phrases: Sequence[str],
    max_lines: int = 8,
    context: int = 1,
) -> List[str]:
    lines = text.splitlines()
    if not lines:
        return []
    p_low = [p.lower() for p in phrases]
    t_low = [t.lower() for t in terms]
    scored_idx: List[Tuple[int, int]] = []
    for idx, line in enumerate(lines):
        low = line.lower()
        hits = sum(2 for n in p_low if n in low) + sum(1 for n in t_low if n in low)
        if hits > 0:
            scored_idx.append((hits, idx))

    if not scored_idx:
        return lines[:max_lines]

    scored_idx.sort(key=lambda x: (-x[0], x[1]))
    chosen = set()
    for _, idx in scored_idx:
        for c in range(max(0, idx - context), min(len(lines), idx + context + 1)):
            chosen.add(c)
        if len(chosen) >= max_lines:
            break

    result: List[str] = []
    prev = -2
    for idx in sorted(chosen):
        if prev >= 0 and idx > prev + 1:
            result.append("  ...")
        result.append(lines[idx])
        prev = idx
        if len(result) >= max_lines + 3:
            break
    return result


def highlight_terms(line: str, terms: Sequence[str], phrases: Sequence[str]) -> str:
    all_needles = sorted(set(list(phrases) + list(terms)), key=len, reverse=True)
    needles = [re.escape(n) for n in all_needles if len(n) >= 2]
    if not needles:
        return line
    pattern = re.compile("(" + "|".join(needles) + ")", re.IGNORECASE)
    return pattern.sub(r"[\1]", line)


def search_bm25(
    conn: sqlite3.Connection,
    query: str,
    stopwords: Set[str],
    doc_alias: Optional[str] = None,
    top_k: int = 8,
) -> List[Dict]:
    phrases, terms = tokenize_query(query, stopwords=stopwords)
    if not phrases and not terms:
        return []

    where_doc = "AND p.alias = ?" if doc_alias else ""
    base_params = [doc_alias] if doc_alias else []

    scores: Dict[int, float] = {}
    rows_by_id: Dict[int, sqlite3.Row] = {}

    def run_fts(table: str, expr: str, weight: float, limit: int = 40) -> int:
        sql = f"""
            SELECT p.page_id, p.alias, p.filename, p.page_num, p.section_path,
                   p.md_line_start, p.md_line_end, p.image_count, p.text,
                   bm25({table}, 3.0, 1.0) AS rank_score
            FROM {table}
            JOIN pages p ON p.page_id = {table}.rowid
            WHERE {table} MATCH ? {where_doc}
            ORDER BY rank_score
            LIMIT ?
        """
        try:
            rows = conn.execute(sql, [expr] + base_params + [limit]).fetchall()
        except sqlite3.OperationalError:
            return 0
        for r in rows:
            pid = r["page_id"]
            pos_score = max(0.01, -float(r["rank_score"])) * weight
            scores[pid] = scores.get(pid, 0.0) + pos_score
            rows_by_id[pid] = r
        return len(rows)

    and_expr = build_fts_expr(phrases, terms, "AND")
    hits_tech = run_fts("pages_fts_tech", and_expr, weight=1.6)
    hits_stem = run_fts("pages_fts", and_expr, weight=1.2)

    if (hits_tech + hits_stem) < top_k and (len(phrases) + len(terms)) > 1:
        or_expr = build_fts_expr(phrases, terms, "OR")
        run_fts("pages_fts_tech", or_expr, weight=0.7, limit=60)
        run_fts("pages_fts", or_expr, weight=0.5, limit=60)

    q_lower = query.strip().lower()
    ranked = []
    for pid, base_score in scores.items():
        r = rows_by_id[pid]
        text_low = r["text"].lower()
        sec_low = r["section_path"].lower()

        coverage = sum(1 for t in terms if t.lower() in text_low or t.lower() in sec_low)
        coverage_ratio = coverage / max(1, len(terms))

        bonus = 1.0 + coverage_ratio * 1.5
        if len(q_lower) >= 4 and q_lower in text_low:
            bonus += 1.5
        if any(p.lower() in text_low for p in phrases):
            bonus += 1.2
        if any(t.lower() in sec_low for t in terms):
            bonus += 0.5

        ranked.append((base_score * bonus, r))

    ranked.sort(key=lambda x: -x[0])

    results = []
    for score, r in ranked[:top_k]:
        snippet_lines = extract_snippet_lines(r["text"], terms, phrases, max_lines=7, context=1)
        results.append({
            "score": round(score, 2),
            "alias": r["alias"],
            "filename": r["filename"],
            "page": r["page_num"],
            "section": r["section_path"],
            "md_lines": f"L{r['md_line_start']}-L{r['md_line_end']}",
            "images": r["image_count"],
            "snippet": snippet_lines,
            "terms": terms,
            "phrases": phrases,
        })
    return results


def search_exact_or_regex(
    conn: sqlite3.Connection,
    pattern_str: str,
    is_regex: bool = False,
    case_sensitive: bool = False,
    doc_alias: Optional[str] = None,
    top_k: int = 15,
    context: int = 1,
) -> List[Dict]:
    flags = 0 if case_sensitive else re.IGNORECASE
    regex = re.compile(pattern_str if is_regex else re.escape(pattern_str), flags)

    where_doc = "WHERE alias = ?" if doc_alias else ""
    params = [doc_alias] if doc_alias else []
    rows = conn.execute(
        f"SELECT alias, filename, page_num, section_path, md_line_start, md_line_end, image_count, text "
        f"FROM pages {where_doc} ORDER BY alias, page_num",
        params,
    ).fetchall()

    results = []
    for r in rows:
        lines = r["text"].splitlines()
        match_indices = [i for i, ln in enumerate(lines) if regex.search(ln)]
        if not match_indices:
            continue
        chosen = set()
        for idx in match_indices[:4]:
            for c in range(max(0, idx - context), min(len(lines), idx + context + 1)):
                chosen.add(c)
        snippet = []
        prev = -2
        for idx in sorted(chosen):
            if prev >= 0 and idx > prev + 1:
                snippet.append("  ...")
            snippet.append(lines[idx])
            prev = idx
        results.append({
            "score": len(match_indices),
            "alias": r["alias"],
            "filename": r["filename"],
            "page": r["page_num"],
            "section": r["section_path"],
            "md_lines": f"L{r['md_line_start']}-L{r['md_line_end']}",
            "images": r["image_count"],
            "matches": len(match_indices),
            "snippet": snippet,
            "terms": [] if is_regex else [pattern_str],
            "phrases": [],
        })
        if len(results) >= top_k:
            break
    return results


def print_results(results: List[Dict], compact: bool = False) -> None:
    if not results:
        print("  (No matches found)")
        return
    for i, r in enumerate(results, 1):
        img_badge = f" [IMG:{r['images']}]" if r["images"] > 0 else ""
        sec = f" | {r['section']}" if r["section"] else ""
        print(f"{i}. [{r['alias']}] p.{r['page']} ({r['md_lines']}) score={r['score']}{img_badge}{sec}")
        max_ln = 4 if compact else 8
        for ln in r["snippet"][:max_ln]:
            highlighted = highlight_terms(ln, r.get("terms", []), r.get("phrases", []))
            print(f"   {highlighted}")
        if not compact:
            print()


def cmd_search(
    query_str: str,
    cfg: DocKitConfig,
    doc_filter: Optional[str] = None,
    top_k: int = 8,
    exact: bool = False,
    regex: bool = False,
    case_sensitive: bool = False,
    context: int = 1,
    as_json: bool = False,
) -> int:
    conn = ensure_db(cfg=cfg)
    try:
        doc_alias = resolve_doc_alias(conn, doc_filter) if doc_filter else None
        t0 = time.perf_counter()
        if exact or regex:
            results = search_exact_or_regex(
                conn,
                query_str,
                is_regex=regex,
                case_sensitive=case_sensitive,
                doc_alias=doc_alias,
                top_k=top_k,
                context=context,
            )
        else:
            results = search_bm25(
                conn,
                query_str,
                stopwords=cfg.stopwords,
                doc_alias=doc_alias,
                top_k=top_k,
            )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        if as_json:
            print(json.dumps({"query": query_str, "elapsed_ms": round(elapsed_ms, 1), "results": results}, ensure_ascii=False, indent=2))
        else:
            mode = "REGEX" if regex else ("EXACT" if exact else "BM25")
            scope = f"doc={doc_alias}" if doc_alias else "all docs"
            print(f"[{mode}] Query: {query_str} ({scope}) — {len(results)} hits in {elapsed_ms:.1f} ms\n")
            print_results(results)
        return 0
    finally:
        conn.close()


def cmd_read(doc_filter: str, page_spec: str, cfg: DocKitConfig) -> int:
    conn = ensure_db(cfg=cfg)
    try:
        alias = resolve_doc_alias(conn, doc_filter)
        doc = conn.execute("SELECT filename, page_count FROM documents WHERE alias = ?", (alias,)).fetchone()
        pages = parse_page_spec(page_spec, doc["page_count"])
        if not pages:
            print(f"No valid pages in '{page_spec}' (1..{doc['page_count']})", file=sys.stderr)
            return 1

        placeholders = ",".join("?" for _ in pages)
        rows = conn.execute(
            f"SELECT page_num, section_path, md_line_start, md_line_end, image_count, text "
            f"FROM pages WHERE alias = ? AND page_num IN ({placeholders}) ORDER BY page_num",
            [alias] + pages,
        ).fetchall()

        for r in rows:
            img_info = f" | {r['image_count']} image(s)" if r["image_count"] else ""
            print("=" * 80)
            print(f"[{alias}] {doc['filename']} | Page {r['page_num']} | cache {alias}.md:{r['md_line_start']}-{r['md_line_end']}{img_info}")
            if r["section_path"]:
                print(f"Section: {r['section_path']}")
            print("-" * 80)
            print(r["text"] or "(No extractable text on this page)")
            print()
        return 0
    finally:
        conn.close()


def cmd_render(doc_filter: str, page_spec: str, dpi: int, cfg: DocKitConfig) -> int:
    import pymupdf

    conn = ensure_db(cfg=cfg)
    try:
        alias = resolve_doc_alias(conn, doc_filter)
        doc_row = conn.execute("SELECT filename, rel_path, page_count FROM documents WHERE alias = ?", (alias,)).fetchone()
        pages = parse_page_spec(page_spec, doc_row["page_count"])
        if not pages:
            print(f"No valid pages in '{page_spec}' (1..{doc_row['page_count']})", file=sys.stderr)
            return 1

        raw_rel = Path(doc_row["rel_path"])
        pdf_path = raw_rel if raw_rel.is_absolute() else (PROJECT_ROOT / raw_rel)
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        doc = pymupdf.open(str(pdf_path))
        zoom = dpi / 72.0
        mat = pymupdf.Matrix(zoom, zoom)

        for pno in pages:
            page = doc[pno - 1]
            pix = page.get_pixmap(matrix=mat, alpha=False)
            out_path = PREVIEW_DIR / f"{alias}_p{pno:03d}.png"
            pix.save(str(out_path))
            print(f"Rendered: {out_path} ({pix.width}x{pix.height}px)")
        doc.close()
        return 0
    finally:
        conn.close()


def cmd_toc(doc_filter: Optional[str], keyword: Optional[str], cfg: DocKitConfig) -> int:
    conn = ensure_db(cfg=cfg)
    try:
        alias = resolve_doc_alias(conn, doc_filter) if doc_filter else None
        where_doc = "WHERE d.alias = ?" if alias else ""
        params = [alias] if alias else []
        docs = conn.execute(
            f"SELECT d.doc_id, d.alias, d.filename, d.page_count FROM documents d {where_doc} ORDER BY d.alias",
            params,
        ).fetchall()

        kw = keyword.lower().strip() if keyword else None
        for d in docs:
            rows = conn.execute(
                "SELECT level, title, page_num, section_path FROM toc WHERE doc_id = ? ORDER BY id",
                (d["doc_id"],),
            ).fetchall()
            matched = [r for r in rows if not kw or kw in r["section_path"].lower()]
            print(f"=== [{d['alias']}] {d['filename']} ({d['page_count']} pages) ===")
            if not matched:
                print("  (No matching TOC entries)")
            else:
                for r in matched:
                    indent = "  " * max(0, r["level"] - 1)
                    print(f"  {indent}p.{r['page_num']:<4} {r['title']}")
            print()
        return 0
    finally:
        conn.close()


def cmd_quiz(text: str, doc_filter: Optional[str], top_k: int, cfg: DocKitConfig) -> int:
    conn = ensure_db(cfg=cfg)
    try:
        doc_alias = resolve_doc_alias(conn, doc_filter) if doc_filter else None
        lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
        stem_lines: List[str] = []
        options: List[Tuple[str, str]] = []

        opt_re = re.compile(r"^(?:[-*]\s+)?(?:\*\*)?([A-F])[.)\]:](?:\*\*)?\s+(.+)$")
        for ln in lines:
            m = opt_re.match(ln)
            if m:
                options.append((m.group(1), m.group(2).strip()))
            elif options:
                lbl, prev = options[-1]
                options[-1] = (lbl, prev + " " + ln)
            else:
                stem_lines.append(ln)

        stem = " ".join(stem_lines).strip()
        print("=" * 80)
        print(f"QUIZ STEM: {stem}")
        print("=" * 80)
        if stem:
            hits = search_bm25(conn, stem, stopwords=cfg.stopwords, doc_alias=doc_alias, top_k=top_k)
            print_results(hits, compact=True)

        for lbl, opt_text in options:
            print("-" * 80)
            print(f"OPTION {lbl}: {opt_text}")
            _, stem_terms = tokenize_query(stem, stopwords=cfg.stopwords)
            combined = " ".join(stem_terms[:3]) + " " + opt_text if stem_terms else opt_text
            hits = search_bm25(
                conn, combined, stopwords=cfg.stopwords, doc_alias=doc_alias, top_k=max(2, top_k // 2)
            )
            print_results(hits, compact=True)
        return 0
    finally:
        conn.close()
