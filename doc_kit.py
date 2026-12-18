#!/usr/bin/env python3
"""
doc_kit — Unified Portable CLI for PDF Indexing, Fast Lookup, Screen-Photo OCR,
QA Excel Export, and One-Command Project Deployment.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import List, Optional

# Ensure UTF-8 stdout/stderr on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

TOOL_DIR = Path(__file__).resolve().parent
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

from core.config import (  # noqa: E402
    CACHE_DIR,
    CONFIG_PATH,
    DB_PATH,
    PROJECT_ROOT,
    DocKitConfig,
    discover_pdfs,
    load_config,
    save_config,
)
from core.ocr_engine import detect_available_engines, run_ocr_command  # noqa: E402
from core.pdf_indexer import build_index  # noqa: E402
from core.pdf_search import cmd_quiz, cmd_read, cmd_render, cmd_search, cmd_toc  # noqa: E402
from core.qa_exporter import export_csv, export_xlsx, parse_qa_files  # noqa: E402

DEPLOY_SKIP_NAMES = {
    ".venv",
    "__pycache__",
    "cache",
    "previews",
    "index.db",
    "index.db-wal",
    "index.db-shm",
    "config.json",
}


def render_ai_guide(cfg: DocKitConfig, root_dir: Path) -> str:
    template_path = TOOL_DIR / "templates" / "AI_GUIDE.template.md"
    template = template_path.read_text(encoding="utf-8")

    doc_lines: List[str] = []
    total_pages = 0
    aliases: List[str] = []
    if DB_PATH.exists():
        conn = sqlite3.connect(str(DB_PATH))
        rows = conn.execute("SELECT alias, filename, page_count FROM documents ORDER BY alias").fetchall()
        conn.close()
        for alias, filename, page_count in rows:
            aliases.append(alias)
            total_pages += int(page_count)
            doc_lines.append(f"- `{alias}` — `{filename}` ({page_count} trang)")

    if not doc_lines:
        doc_lines.append("- *(Chưa lập chỉ mục PDF — chạy `.\\doc_kit\\run.ps1 index`)*")

    alias_hint = "|".join(aliases) if aliases else "<alias>"
    return (
        template.replace("{{PROJECT_NAME}}", cfg.resolved_project_name(root_dir))
        .replace("{{TOTAL_PAGES}}", str(total_pages))
        .replace("{{DOC_COUNT}}", str(len(aliases)))
        .replace("{{DOC_LIST}}", "\n".join(doc_lines))
        .replace("{{ALIAS_HINT}}", alias_hint)
    )


def handle_init(args: argparse.Namespace) -> int:
    cfg = load_config(root_dir=PROJECT_ROOT)
    if args.name:
        cfg.project_name = args.name
    if args.recursive:
        cfg.recursive = True

    if not CONFIG_PATH.exists() or args.force_config:
        save_config(cfg, CONFIG_PATH)
        print(f"[CONFIG] Wrote {CONFIG_PATH}")
    else:
        print(f"[CONFIG] Kept existing {CONFIG_PATH}")

    rc = build_index(root_dir=PROJECT_ROOT, cfg=cfg, force=args.force, recursive=args.recursive or None)
    if rc != 0:
        print("[INFO] Drop PDF files into the project folder, then run `.\\doc_kit\\run.ps1 index`.")

    if args.ai_guide:
        guide_path = PROJECT_ROOT / args.ai_guide
        if guide_path.exists() and not args.force_guide:
            print(f"[AI GUIDE] Exists, skipped (use --force-guide to overwrite): {guide_path}")
        else:
            guide_path.write_text(render_ai_guide(cfg, PROJECT_ROOT), encoding="utf-8")
            print(f"[AI GUIDE] Generated {guide_path}")

    return 0


def handle_status(_args: argparse.Namespace) -> int:
    cfg = load_config(root_dir=PROJECT_ROOT)
    print(f"Project   : {cfg.resolved_project_name(PROJECT_ROOT)}")
    print(f"Root      : {PROJECT_ROOT}")
    print(f"Config    : {CONFIG_PATH} ({'exists' if CONFIG_PATH.exists() else 'default/not saved'})")
    print(f"OCR ready : {', '.join(detect_available_engines()) or 'none'}")

    pdfs = discover_pdfs(PROJECT_ROOT, cfg)
    print(f"PDFs found: {len(pdfs)}")

    if DB_PATH.exists():
        conn = sqlite3.connect(str(DB_PATH))
        rows = conn.execute(
            "SELECT alias, filename, page_count, indexed_at FROM documents ORDER BY alias"
        ).fetchall()
        conn.close()
        total = sum(r[2] for r in rows)
        print(f"Indexed   : {len(rows)} doc(s), {total} pages total (DB: {DB_PATH.name})")
        for alias, filename, pages, idx_at in rows:
            print(f"  - {alias:<14} | {pages:>4} pages | {idx_at} | {filename}")
    else:
        print("Indexed   : Not built yet (run `.\\doc_kit\\run.ps1 index`)")

    ans_path = PROJECT_ROOT / cfg.qa.answers_file
    q_path = PROJECT_ROOT / cfg.qa.questions_file
    if ans_path.exists():
        recs = parse_qa_files(ans_path, q_path if q_path.exists() else None)
        low_cnt = sum(1 for r in recs if r.low_confidence)
        print(f"QA records: {len(recs)} parsed from {cfg.qa.answers_file} ({low_cnt} flagged low-confidence)")
    return 0


def handle_deploy(args: argparse.Namespace) -> int:
    target_project = Path(args.target).resolve()
    dest = target_project / "doc_kit"
    if dest.exists() and not args.force:
        print(f"[ERROR] Target already exists: {dest} (use --force to overwrite)", file=sys.stderr)
        return 1

    if dest.exists() and args.force:
        shutil.rmtree(dest)

    def ignore_func(_src: str, names: List[str]) -> List[str]:
        return [n for n in names if n in DEPLOY_SKIP_NAMES or n.endswith(".pyc")]

    target_project.mkdir(parents=True, exist_ok=True)
    shutil.copytree(TOOL_DIR, dest, ignore=ignore_func)
    print(f"[DEPLOYED] Clean doc_kit template -> {dest}")
    print("\nNext steps in the new project:")
    print(f"  cd \"{target_project}\"")
    print("  .\\doc_kit\\setup.ps1               # Core PDF index + search + QA Excel")
    print("  .\\doc_kit\\setup.ps1 -WithOCR      # + Offline RapidOCR & OpenCV preprocessing")
    print("  .\\doc_kit\\run.ps1 init --ai-guide CLAUDE.md")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="doc_kit",
        description="Unified portable toolkit: PDF FTS5 indexing, fast search, diagram rendering, screen OCR & QA Excel export.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    # init
    sp_init = sub.add_parser("init", help="Initialize config.json, index PDFs, and optionally write AI guide.")
    sp_init.add_argument("--name", help="Project display name (default: parent folder name)")
    sp_init.add_argument("--recursive", action="store_true", help="Scan subdirectories for PDFs")
    sp_init.add_argument("--force", action="store_true", help="Force full PDF re-index")
    sp_init.add_argument("--force-config", action="store_true", help="Overwrite existing config.json")
    sp_init.add_argument("--ai-guide", metavar="FILE", help="Generate AI guide file (e.g. CLAUDE.md or AGENTS.md)")
    sp_init.add_argument("--force-guide", action="store_true", help="Overwrite existing AI guide file")

    # status
    sub.add_parser("status", help="Show project config, indexed PDFs, OCR engines, and QA stats.")

    # index
    sp_idx = sub.add_parser("index", help="Build or refresh PDF SQLite FTS5 index, Markdown cache, and TOC.md.")
    sp_idx.add_argument("--force", action="store_true", help="Force full re-index of all PDFs")
    sp_idx.add_argument("--recursive", action="store_true", help="Recursively scan subdirectories for PDFs")

    # search
    sp_s = sub.add_parser("search", help="Fast BM25 / exact / regex search across indexed PDFs.")
    sp_s.add_argument("query", nargs="+", help="Search query")
    sp_s.add_argument("-d", "--doc", help="Filter by document alias or filename")
    sp_s.add_argument("-k", "--top", type=int, default=8, help="Max results (default: 8)")
    sp_s.add_argument("--exact", action="store_true", help="Exact substring match")
    sp_s.add_argument("--regex", action="store_true", help="Regular expression search")
    sp_s.add_argument("-s", "--case-sensitive", action="store_true", help="Case-sensitive for --exact/--regex")
    sp_s.add_argument("-C", "--context", type=int, default=1, help="Context lines (default: 1)")
    sp_s.add_argument("--json", action="store_true", help="Output as JSON")

    # read
    sp_r = sub.add_parser("read", help="Read full page(s) of an indexed PDF.")
    sp_r.add_argument("doc", help="Document alias or filename")
    sp_r.add_argument("--pages", required=True, help="Page spec, e.g. '42' or '42,45-47'")

    # render
    sp_ren = sub.add_parser("render", help="Render PDF page(s) to PNG for diagram/table inspection.")
    sp_ren.add_argument("doc", help="Document alias or filename")
    sp_ren.add_argument("--pages", required=True, help="Page spec, e.g. '158' or '157-159'")
    sp_ren.add_argument("--dpi", type=int, default=180, help="Render DPI (default: 180)")

    # toc
    sp_toc = sub.add_parser("toc", help="Browse or search PDF Table of Contents.")
    sp_toc.add_argument("keyword", nargs="?", default=None, help="Optional keyword filter")
    sp_toc.add_argument("-d", "--doc", help="Filter by document alias")

    # quiz
    sp_q = sub.add_parser("quiz", help="Parse multiple-choice stem + A/B/C/D options and search all in one shot.")
    sp_q.add_argument("text", nargs="*", help="Quiz text (or pipe via stdin)")
    sp_q.add_argument("-d", "--doc", help="Filter by document alias")
    sp_q.add_argument("-k", "--top", type=int, default=6, help="Top results for stem (default: 6)")

    # ocr
    sp_ocr = sub.add_parser("ocr", help="Extract text/questions from screen photos or screenshots.")
    sp_ocr.add_argument("inputs", nargs="+", help="Image file(s) or folder(s)")
    sp_ocr.add_argument("-e", "--engine", choices=["auto", "rapidocr", "winocr", "gemini", "openai"], default=None)
    sp_ocr.add_argument("-o", "--output", default=None, help="Output folder (default from config: extracted)")
    sp_ocr.add_argument("--format", choices=["md", "json", "both"], default="md")
    sp_ocr.add_argument("--crop", default=None, help="Crop percentages x1,y1,x2,y2")
    sp_ocr.add_argument("--deskew", action="store_true", help="Auto-straighten tilted screen photos")
    sp_ocr.add_argument("--no-enhance", action="store_true", help="Disable anti-moire/CLAHE preprocessing")
    sp_ocr.add_argument("--lang", default=None, help="Language tag for winocr (default: en-US)")
    sp_ocr.add_argument("--model", default=None, help="Override Vision LLM model name")
    sp_ocr.add_argument("--copy", action="store_true", help="Copy extracted Markdown to clipboard")
    sp_ocr.add_argument("--watch", action="store_true", help="Watch folder for new photos")
    sp_ocr.add_argument("--skip-existing", action="store_true", help="Skip already extracted photos")
    sp_ocr.add_argument("--debug", action="store_true", help="Save preprocessed images to <output>/_debug/")

    # export-qa
    sp_exp = sub.add_parser("export-qa", help="Deduplicate & export extracted QA files to styled Excel (.xlsx) / CSV.")
    sp_exp.add_argument("--questions", default=None, help="Path to questions.txt (default from config)")
    sp_exp.add_argument("--answers", default=None, help="Path to answers.txt (default from config)")
    sp_exp.add_argument("-o", "--out", default=None, help="Output .xlsx path (default: <Project>_QA.xlsx)")
    sp_exp.add_argument("--csv", action="store_true", help="Also write a UTF-8 CSV file alongside .xlsx")
    sp_exp.add_argument("--sheet", default="QA", help="Excel worksheet name (default: QA)")

    # deploy
    sp_dep = sub.add_parser("deploy", help="Copy clean doc_kit template (no .venv/cache/db) into another project.")
    sp_dep.add_argument("target", help="Target project directory path")
    sp_dep.add_argument("--force", action="store_true", help="Overwrite existing doc_kit in target directory")

    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(root_dir=PROJECT_ROOT)

    if args.command == "init":
        return handle_init(args)
    if args.command == "status":
        return handle_status(args)
    if args.command == "index":
        return build_index(root_dir=PROJECT_ROOT, cfg=cfg, force=args.force, recursive=args.recursive or None)
    if args.command == "search":
        return cmd_search(
            query_str=" ".join(args.query).strip(),
            cfg=cfg,
            doc_filter=args.doc,
            top_k=args.top,
            exact=args.exact,
            regex=args.regex,
            case_sensitive=args.case_sensitive,
            context=args.context,
            as_json=args.json,
        )
    if args.command == "read":
        return cmd_read(args.doc, args.pages, cfg=cfg)
    if args.command == "render":
        return cmd_render(args.doc, args.pages, args.dpi, cfg=cfg)
    if args.command == "toc":
        return cmd_toc(args.doc, args.keyword, cfg=cfg)
    if args.command == "quiz":
        quiz_text = " ".join(args.text).strip()
        if not quiz_text and not sys.stdin.isatty():
            quiz_text = sys.stdin.read()
        if not quiz_text:
            print("Pass quiz text via arguments or stdin.", file=sys.stderr)
            return 1
        return cmd_quiz(quiz_text, args.doc, args.top, cfg=cfg)
    if args.command == "ocr":
        return run_ocr_command(
            inputs=args.inputs,
            cfg=cfg,
            engine_req=args.engine,
            output_dir=args.output,
            out_format=args.format,
            crop_str=args.crop,
            deskew=args.deskew,
            no_enhance=args.no_enhance,
            lang=args.lang,
            model=args.model,
            copy_clip=args.copy,
            watch=args.watch,
            skip_existing=args.skip_existing,
            debug=args.debug,
        )
    if args.command == "export-qa":
        q_path = Path(args.questions) if args.questions else (PROJECT_ROOT / cfg.qa.questions_file)
        a_path = Path(args.answers) if args.answers else (PROJECT_ROOT / cfg.qa.answers_file)
        if not a_path.exists():
            print(f"[ERROR] Answers file not found: {a_path}", file=sys.stderr)
            return 1
        records = parse_qa_files(a_path, q_path if q_path.exists() else None)
        if not records:
            print(f"[WARN] No QA blocks parsed from {a_path}", file=sys.stderr)
            return 1
        out_xlsx = Path(args.out) if args.out else cfg.resolved_excel_path(PROJECT_ROOT)
        export_xlsx(records, out_xlsx, sheet_name=args.sheet)
        low_cnt = sum(1 for r in records if r.low_confidence)
        print(f"[EXCEL] Exported {len(records)} QA record(s) ({low_cnt} flagged) -> {out_xlsx}")
        if args.csv:
            out_csv = out_xlsx.with_suffix(".csv")
            export_csv(records, out_csv)
            print(f"[CSV]   Exported {len(records)} QA record(s) -> {out_csv}")
        return 0
    if args.command == "deploy":
        return handle_deploy(args)

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
