#!/usr/bin/env python3
"""
Configuration management for doc_kit.

Keeps all project-specific settings (PDF directories, document aliases,
domain stopwords, OCR glossary/term fixes, QA file paths) out of the code
so doc_kit can be dropped into any project without editing Python scripts.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

TOOL_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = TOOL_DIR.parent
CONFIG_PATH = TOOL_DIR / "config.json"
CACHE_DIR = TOOL_DIR / "cache"
PREVIEW_DIR = TOOL_DIR / "previews"
DB_PATH = TOOL_DIR / "index.db"

DEFAULT_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "can",
    "could", "do", "does", "did", "for", "from", "had", "has", "have", "how",
    "in", "into", "is", "it", "its", "may", "might", "must", "not", "of", "on",
    "or", "should", "that", "the", "their", "them", "there", "these", "they",
    "this", "those", "to", "was", "were", "what", "when", "where", "which",
    "who", "will", "with", "would", "following", "statement", "statements",
    "about", "regarding", "correct", "incorrect", "true", "false", "wrong",
    "select", "choose", "describe", "describes", "description", "descriptions",
}


@dataclass
class OcrConfig:
    domain_context: str = "technical documentation or exam questions"
    default_engine: str = "auto"
    default_lang: str = "en-US"
    default_output: str = "extracted"
    term_fixes: List[List[str]] = field(default_factory=list)

    def compiled_fixes(self) -> List[Tuple[re.Pattern[str], str]]:
        compiled: List[Tuple[re.Pattern[str], str]] = []
        for entry in self.term_fixes:
            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                continue
            pattern_str, replacement = str(entry[0]), str(entry[1])
            flags = re.IGNORECASE if (len(entry) < 3 or bool(entry[2])) else 0
            try:
                compiled.append((re.compile(pattern_str, flags), replacement))
            except re.error:
                continue
        return compiled


@dataclass
class QaConfig:
    questions_file: str = "extracted/questions.txt"
    answers_file: str = "extracted/answers.txt"
    excel_output: str = ""


@dataclass
class DocKitConfig:
    project_name: str = ""
    pdf_dirs: List[str] = field(default_factory=lambda: ["."])
    recursive: bool = False
    exclude_dirs: List[str] = field(
        default_factory=lambda: ["doc_kit", ".git", ".venv", "__pycache__", "node_modules"]
    )
    alias_rules: Dict[str, str] = field(default_factory=dict)
    extra_stopwords: List[str] = field(default_factory=list)
    ocr: OcrConfig = field(default_factory=OcrConfig)
    qa: QaConfig = field(default_factory=QaConfig)

    @property
    def stopwords(self) -> set[str]:
        return DEFAULT_STOPWORDS | {w.strip().lower() for w in self.extra_stopwords if w.strip()}

    def resolved_project_name(self, root_dir: Path = PROJECT_ROOT) -> str:
        return self.project_name.strip() or root_dir.name

    def resolved_excel_path(self, root_dir: Path = PROJECT_ROOT) -> Path:
        if self.qa.excel_output.strip():
            p = Path(self.qa.excel_output)
            return p if p.is_absolute() else (root_dir / p)
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", self.resolved_project_name(root_dir)).strip("_") or "Project"
        return root_dir / f"{safe_name}_QA.xlsx"

    def to_dict(self) -> Dict:
        return {
            "project_name": self.project_name,
            "pdf_dirs": self.pdf_dirs,
            "recursive": self.recursive,
            "exclude_dirs": self.exclude_dirs,
            "alias_rules": self.alias_rules,
            "extra_stopwords": self.extra_stopwords,
            "ocr": {
                "domain_context": self.ocr.domain_context,
                "default_engine": self.ocr.default_engine,
                "default_lang": self.ocr.default_lang,
                "default_output": self.ocr.default_output,
                "term_fixes": self.ocr.term_fixes,
            },
            "qa": {
                "questions_file": self.qa.questions_file,
                "answers_file": self.qa.answers_file,
                "excel_output": self.qa.excel_output,
            },
        }


def load_config(config_path: Path = CONFIG_PATH, root_dir: Path = PROJECT_ROOT) -> DocKitConfig:
    if not config_path.exists():
        return DocKitConfig(project_name=root_dir.name)
    data = json.loads(config_path.read_text(encoding="utf-8"))
    ocr_raw = data.get("ocr") or {}
    qa_raw = data.get("qa") or {}
    return DocKitConfig(
        project_name=data.get("project_name") or root_dir.name,
        pdf_dirs=list(data.get("pdf_dirs") or ["."]),
        recursive=bool(data.get("recursive", False)),
        exclude_dirs=list(
            data.get("exclude_dirs")
            or ["doc_kit", ".git", ".venv", "__pycache__", "node_modules"]
        ),
        alias_rules=dict(data.get("alias_rules") or {}),
        extra_stopwords=list(data.get("extra_stopwords") or []),
        ocr=OcrConfig(
            domain_context=str(ocr_raw.get("domain_context", "technical documentation or exam questions")),
            default_engine=str(ocr_raw.get("default_engine", "auto")),
            default_lang=str(ocr_raw.get("default_lang", "en-US")),
            default_output=str(ocr_raw.get("default_output", "extracted")),
            term_fixes=list(ocr_raw.get("term_fixes") or []),
        ),
        qa=QaConfig(
            questions_file=str(qa_raw.get("questions_file", "extracted/questions.txt")),
            answers_file=str(qa_raw.get("answers_file", "extracted/answers.txt")),
            excel_output=str(qa_raw.get("excel_output", "")),
        ),
    )


def save_config(cfg: DocKitConfig, config_path: Path = CONFIG_PATH) -> Path:
    config_path.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return config_path


def make_alias(filename: str, alias_rules: Optional[Dict[str, str]] = None) -> str:
    """Create a short, clean alias for a PDF filename using configured rules or slugification."""
    lower = filename.lower()
    for needle, target_alias in (alias_rules or {}).items():
        if needle.lower() in lower:
            clean = re.sub(r"[^a-z0-9_]+", "_", target_alias.lower()).strip("_")
            if clean:
                return clean[:32]
    stem = Path(filename).stem.lower()
    slug = re.sub(r"[^a-z0-9]+", "_", stem).strip("_")
    return slug[:32] or "doc"


def discover_pdfs(root_dir: Path, cfg: DocKitConfig, recursive_override: Optional[bool] = None) -> List[Path]:
    """Find all PDFs under configured pdf_dirs while skipping excluded folders."""
    use_recursive = cfg.recursive if recursive_override is None else recursive_override
    excluded = {d.lower() for d in cfg.exclude_dirs}
    found: List[Path] = []
    seen = set()

    for raw_dir in cfg.pdf_dirs:
        base = Path(raw_dir)
        search_dir = base if base.is_absolute() else (root_dir / base)
        if not search_dir.exists() or not search_dir.is_dir():
            continue
        iterator = search_dir.rglob("*.pdf") if use_recursive else search_dir.glob("*.pdf")
        for pdf in iterator:
            try:
                rel_parts = pdf.relative_to(root_dir).parts[:-1]
            except ValueError:
                rel_parts = pdf.parts[:-1]
            if any(part.lower() in excluded for part in rel_parts):
                continue
            resolved = pdf.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(pdf)

    return sorted(found, key=lambda p: str(p).lower())
