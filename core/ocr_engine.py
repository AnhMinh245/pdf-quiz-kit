#!/usr/bin/env python3
"""
Configurable Screen-Photo OCR Engine for doc_kit.

Supports:
  - rapidocr : Local offline PaddleOCR v4 ONNX + OpenCV anti-moire/glare preprocessing
  - winocr   : Zero-dependency Windows built-in OCR (works immediately without extra packages)
  - gemini   : Google Gemini Vision API (best for heavy glare, diagrams, tables)
  - openai   : OpenAI Vision API (best for heavy glare, diagrams, tables)

All domain-specific term fixes and Vision LLM context come from doc_kit/config.json.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from core.config import TOOL_DIR, DocKitConfig

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".heic", ".heif"}
WINOCR_PS1 = TOOL_DIR / "winocr.ps1"


def build_vision_prompt(domain_context: str) -> str:
    return f"""You are transcribing a phone-camera photo or screenshot of a computer screen showing {domain_context}.
Extract ONLY the question/document text and answer choices accurately.
Ignore browser chrome, monitor bezels, timestamps, exam timers, watermarks, and unrelated UI buttons.

Formatting rules:
- Preserve exact technical terms, model numbers, flags, abbreviations, and numbers.
- If it is a multiple-choice / exam question, format in clean Markdown:
  **Question:** <question text>
  - A. <option A>
  - B. <option B>
  - C. <option C>
  - D. <option D>
  (Include E/F or True/False if present.)
- If there is a diagram, table, or topology in the image, transcribe its text/values in a short note `[Diagram/Table: ...]`.
- Do NOT answer the question. Only transcribe what is shown on the screen.
- If a word is unreadable due to glare/blur, mark it as `[?]`.
"""


@dataclass
class ExtractionResult:
    source_file: str
    engine: str
    raw_text: str
    formatted_markdown: str
    elapsed_sec: float


def _try_import_cv2_pil():
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
        from PIL import Image, ImageOps  # type: ignore
        try:
            import pillow_heif  # type: ignore
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        return cv2, np, Image, ImageOps
    except ImportError:
        return None, None, None, None


def parse_crop(crop_str: Optional[str]) -> Optional[Tuple[float, float, float, float]]:
    if not crop_str:
        return None
    parts = [float(x.strip()) for x in crop_str.split(",")]
    if len(parts) != 4:
        raise ValueError("--crop must have 4 comma-separated percentages: x1,y1,x2,y2 (e.g. 5,10,95,90)")
    x1, y1, x2, y2 = parts
    if not (0 <= x1 < x2 <= 100 and 0 <= y1 < y2 <= 100):
        raise ValueError("--crop values must satisfy 0 <= x1 < x2 <= 100 and 0 <= y1 < y2 <= 100")
    return x1, y1, x2, y2


def _deskew_image(cv2, np, img):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 50, 150, apertureSize=3)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180.0, threshold=100, minLineLength=80, maxLineGap=10)
    if lines is None:
        return img
    angles = []
    for line in lines[:, 0]:
        x1, y1, x2, y2 = line
        angle = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        if -15.0 <= angle <= 15.0:
            angles.append(angle)
    if not angles:
        return img
    median_angle = float(np.median(angles))
    if abs(median_angle) < 0.4:
        return img
    h, w = img.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), median_angle, 1.0)
    return cv2.warpAffine(img, matrix, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def preprocess_screen_photo(
    image_path: Path,
    crop: Optional[Tuple[float, float, float, float]] = None,
    deskew: bool = False,
    enhance: bool = True,
    max_width: int = 2200,
    debug_dir: Optional[Path] = None,
) -> Tuple[Path, Optional[Path]]:
    cv2, np, Image, ImageOps = _try_import_cv2_pil()
    if cv2 is None:
        return image_path, None

    with Image.open(image_path) as pil_img:
        pil_img = ImageOps.exif_transpose(pil_img).convert("RGB")
        if crop:
            w, h = pil_img.size
            x1, y1, x2, y2 = crop
            box = (
                int(w * x1 / 100.0),
                int(h * y1 / 100.0),
                int(w * x2 / 100.0),
                int(h * y2 / 100.0),
            )
            pil_img = pil_img.crop(box)
        img_rgb = np.array(pil_img)

    img = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)
    h, w = img.shape[:2]
    if w > max_width:
        scale = max_width / float(w)
        img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

    if enhance:
        img = cv2.bilateralFilter(img, d=5, sigmaColor=40, sigmaSpace=40)
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
        l_ch = clahe.apply(l_ch)
        img = cv2.cvtColor(cv2.merge((l_ch, a_ch, b_ch)), cv2.COLOR_LAB2BGR)
        blur = cv2.GaussianBlur(img, (0, 0), sigmaX=1.2)
        img = cv2.addWeighted(img, 1.35, blur, -0.35, 0)

    if deskew:
        img = _deskew_image(cv2, np, img)

    if debug_dir is not None:
        debug_dir.mkdir(parents=True, exist_ok=True)
        out_path = debug_dir / f"{image_path.stem}_preprocessed.png"
        cv2.imwrite(str(out_path), img)
        return out_path, None

    tmp = tempfile.NamedTemporaryFile(prefix="ocr_prep_", suffix=".png", delete=False)
    tmp.close()
    cv2.imwrite(tmp.name, img)
    return Path(tmp.name), Path(tmp.name)


_RAPIDOCR_CACHE = None


def run_rapidocr(image_path: Path) -> str:
    global _RAPIDOCR_CACHE
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "rapidocr-onnxruntime is not installed. Run `.\\doc_kit\\setup.ps1 -WithOCR` "
            "or use `--engine winocr` for zero-install Windows OCR."
        ) from exc

    if _RAPIDOCR_CACHE is None:
        _RAPIDOCR_CACHE = RapidOCR()
    result, _ = _RAPIDOCR_CACHE(str(image_path))
    if not result:
        return ""

    items = []
    for box, text, _score in result:
        if not text or not text.strip():
            continue
        xs = [pt[0] for pt in box]
        ys = [pt[1] for pt in box]
        y_center = (min(ys) + max(ys)) / 2.0
        height = max(ys) - min(ys)
        items.append((y_center, min(xs), height, text.strip()))

    if not items:
        return ""

    items.sort(key=lambda it: (it[0], it[1]))
    heights = sorted(it[2] for it in items)
    median_h = heights[len(heights) // 2] if heights else 20.0
    line_tol = max(10.0, median_h * 0.65)

    lines: List[List[Tuple[float, float, float, str]]] = []
    for item in items:
        if not lines:
            lines.append([item])
            continue
        last_line_y = sum(x[0] for x in lines[-1]) / len(lines[-1])
        if abs(item[0] - last_line_y) <= line_tol:
            lines[-1].append(item)
        else:
            lines.append([item])

    output_lines = []
    for line in lines:
        line.sort(key=lambda it: it[1])
        output_lines.append(" ".join(it[3] for it in line))
    return "\n".join(output_lines)


def run_winocr(image_path: Path, language: str = "en-US") -> str:
    if not WINOCR_PS1.exists():
        raise RuntimeError(f"Missing helper script: {WINOCR_PS1}")
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(WINOCR_PS1),
        "-ImagePath",
        str(image_path.resolve()),
        "-Language",
        language,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"Windows OCR failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def run_gemini(image_path: Path, prompt: str, model: str = "gemini-2.5-flash") -> str:
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("Set GEMINI_API_KEY environment variable to use --engine gemini.")
    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore
    except ImportError as exc:
        raise RuntimeError("Install Vision LLM extras: .\\doc_kit\\setup.ps1 -WithLLM") from exc

    mime, _ = mimetypes.guess_type(str(image_path))
    mime = mime or "image/jpeg"
    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model,
        contents=[types.Part.from_bytes(data=image_path.read_bytes(), mime_type=mime), prompt],
    )
    return (response.text or "").strip()


def run_openai(image_path: Path, prompt: str, model: str = "gpt-4o-mini") -> str:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("Set OPENAI_API_KEY environment variable to use --engine openai.")
    try:
        from openai import OpenAI  # type: ignore
    except ImportError as exc:
        raise RuntimeError("Install Vision LLM extras: .\\doc_kit\\setup.ps1 -WithLLM") from exc

    mime, _ = mimetypes.guess_type(str(image_path))
    mime = mime or "image/jpeg"
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    client = OpenAI(api_key=api_key)
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            }
        ],
    )
    return (resp.choices[0].message.content or "").strip()


def apply_term_fixes(text: str, cfg: DocKitConfig) -> str:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    for pattern, replacement in cfg.ocr.compiled_fixes():
        cleaned = pattern.sub(replacement, cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


def format_mcq_markdown(raw_text: str, source_name: str, cfg: DocKitConfig, is_llm_output: bool = False) -> str:
    text = apply_term_fixes(raw_text, cfg)
    if not text:
        return f"### {source_name}\n\n*(No extractable text)*\n"
    if is_llm_output:
        return f"### {source_name}\n\n{text}\n"

    option_re = re.compile(r"^(?:[\(\[]?([A-F])[\)\]\.\、:])\s+(.+)$")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    question_lines: List[str] = []
    options: List[Tuple[str, str]] = []
    in_options = False

    for line in lines:
        m = option_re.match(line)
        if m:
            in_options = True
            options.append((m.group(1), m.group(2).strip()))
        elif in_options and options:
            letter, content = options[-1]
            options[-1] = (letter, f"{content} {line}")
        else:
            question_lines.append(line)

    out = [f"### {source_name}", ""]
    if question_lines:
        out.append("**Question:** " + " ".join(question_lines))
        out.append("")
    if options:
        for letter, content in options:
            out.append(f"- **{letter}.** {content}")
        out.append("")
    elif not question_lines:
        out.append(text)
        out.append("")
    return "\n".join(out)


def resolve_engine(requested: str) -> str:
    if requested != "auto":
        return requested
    try:
        import rapidocr_onnxruntime  # type: ignore  # noqa: F401
        return "rapidocr"
    except ImportError:
        return "winocr"


def detect_available_engines() -> List[str]:
    engines = []
    try:
        import rapidocr_onnxruntime  # type: ignore  # noqa: F401
        engines.append("rapidocr")
    except ImportError:
        pass
    if WINOCR_PS1.exists() and os.name == "nt":
        engines.append("winocr")
    try:
        import google.genai  # type: ignore  # noqa: F401
        engines.append("gemini")
    except ImportError:
        pass
    try:
        import openai  # type: ignore  # noqa: F401
        engines.append("openai")
    except ImportError:
        pass
    return engines


def collect_images(paths: Sequence[str]) -> List[Path]:
    files: List[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            if p.suffix.lower() in SUPPORTED_EXTENSIONS:
                files.append(p)
        elif p.is_dir():
            for child in sorted(p.iterdir()):
                if child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS:
                    files.append(child)
        else:
            print(f"[WARN] Not found: {raw}", file=sys.stderr)
    return files


def copy_to_clipboard(text: str) -> bool:
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ([Console]::In.ReadToEnd())"],
            input=text,
            text=True,
            encoding="utf-8",
            capture_output=True,
        )
        return proc.returncode == 0
    except OSError:
        return False


def extract_one(
    image_path: Path,
    cfg: DocKitConfig,
    engine: str,
    crop: Optional[Tuple[float, float, float, float]],
    deskew: bool,
    enhance: bool,
    language: str,
    model: Optional[str],
    debug_dir: Optional[Path],
) -> ExtractionResult:
    t0 = time.perf_counter()
    use_preprocess = engine in {"rapidocr", "winocr"}
    work_path = image_path
    tmp_path: Optional[Path] = None
    prompt = build_vision_prompt(cfg.ocr.domain_context)

    try:
        if use_preprocess:
            work_path, tmp_path = preprocess_screen_photo(
                image_path,
                crop=crop,
                deskew=deskew,
                enhance=enhance,
                debug_dir=debug_dir,
            )

        if engine == "rapidocr":
            raw = run_rapidocr(work_path)
        elif engine == "winocr":
            raw = run_winocr(work_path, language=language)
        elif engine == "gemini":
            raw = run_gemini(image_path, prompt=prompt, model=model or "gemini-2.5-flash")
        elif engine == "openai":
            raw = run_openai(image_path, prompt=prompt, model=model or "gpt-4o-mini")
        else:
            raise ValueError(f"Unsupported engine: {engine}")
    finally:
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    elapsed = round(time.perf_counter() - t0, 2)
    md = format_mcq_markdown(raw, image_path.name, cfg=cfg, is_llm_output=engine in {"gemini", "openai"})
    return ExtractionResult(
        source_file=str(image_path),
        engine=engine,
        raw_text=raw,
        formatted_markdown=md,
        elapsed_sec=elapsed,
    )


def run_ocr_command(
    inputs: Sequence[str],
    cfg: DocKitConfig,
    engine_req: Optional[str] = None,
    output_dir: Optional[str] = None,
    out_format: str = "md",
    crop_str: Optional[str] = None,
    deskew: bool = False,
    no_enhance: bool = False,
    lang: Optional[str] = None,
    model: Optional[str] = None,
    copy_clip: bool = False,
    watch: bool = False,
    skip_existing: bool = False,
    debug: bool = False,
) -> int:
    engine = resolve_engine(engine_req or cfg.ocr.default_engine)
    crop = parse_crop(crop_str)
    out_dir = Path(output_dir or cfg.ocr.default_output)
    language = lang or cfg.ocr.default_lang

    if watch:
        folder = Path(inputs[0])
        folder.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        seen = {p.resolve() for p in collect_images([str(folder)])} if skip_existing else set()
        print(f"[WATCH] Monitoring {folder.resolve()} (engine={engine}). Press Ctrl+C to stop.")
        try:
            while True:
                for img in collect_images([str(folder)]):
                    resolved = img.resolve()
                    if resolved in seen:
                        continue
                    time.sleep(0.5)
                    print(f"[OCR] Processing {img.name} ...", flush=True)
                    try:
                        res = extract_one(
                            img,
                            cfg=cfg,
                            engine=engine,
                            crop=crop,
                            deskew=deskew,
                            enhance=not no_enhance,
                            language=language,
                            model=model,
                            debug_dir=out_dir / "_debug" if debug else None,
                        )
                        (out_dir / f"{img.stem}.md").write_text(res.formatted_markdown, encoding="utf-8")
                        with (out_dir / "all_questions.md").open("a", encoding="utf-8") as fh:
                            fh.write(res.formatted_markdown + "\n---\n\n")
                        print(res.formatted_markdown)
                        if copy_clip:
                            copy_to_clipboard(res.formatted_markdown)
                            print("[CLIPBOARD] Copied to clipboard.")
                        seen.add(resolved)
                    except Exception as exc:
                        print(f"[ERROR] {img.name}: {exc}", file=sys.stderr)
                time.sleep(1.5)
        except KeyboardInterrupt:
            print("\n[WATCH] Stopped.")
        return 0

    images = collect_images(inputs)
    if not images:
        print("[ERROR] No supported image files found.", file=sys.stderr)
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)
    debug_dir = out_dir / "_debug" if debug else None
    results: List[ExtractionResult] = []

    for idx, img in enumerate(images, start=1):
        md_file = out_dir / f"{img.stem}.md"
        if skip_existing and md_file.exists():
            print(f"[{idx}/{len(images)}] Skipping existing {img.name}", file=sys.stderr)
            continue
        print(f"[{idx}/{len(images)}] Extracting {img.name} ({engine}) ...", file=sys.stderr)
        res = extract_one(
            img,
            cfg=cfg,
            engine=engine,
            crop=crop,
            deskew=deskew,
            enhance=not no_enhance,
            language=language,
            model=model,
            debug_dir=debug_dir,
        )
        results.append(res)
        if out_format in {"md", "both"}:
            md_file.write_text(res.formatted_markdown, encoding="utf-8")

    if not results:
        print("No new images processed.")
        return 0

    combined_md = "\n---\n\n".join(r.formatted_markdown for r in results)
    if out_format in {"md", "both"}:
        (out_dir / "all_questions.md").write_text(combined_md, encoding="utf-8")
    if out_format in {"json", "both"}:
        (out_dir / "all_questions.json").write_text(
            json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    print(combined_md)
    if copy_clip:
        if copy_to_clipboard(combined_md):
            print("[CLIPBOARD] Copied extracted text to clipboard.", file=sys.stderr)
        else:
            print("[WARN] Failed to copy to clipboard.", file=sys.stderr)

    print(f"\n[DONE] Processed {len(results)} image(s) -> {out_dir.resolve()}", file=sys.stderr)
    return 0
