# `pdf-quiz-kit` — Trích xuất PDF, tra cứu nhanh, OCR ảnh đề và xuất Q&A Excel

`pdf-quiz-kit` (thư mục `doc_kit/` khi đặt trong project) là thư mục template độc lập (portable), không phụ thuộc tên dự án hay lĩnh vực cụ thể. Chỉ cần copy thư mục `doc_kit/` vào bất kỳ project nào có file PDF (tài liệu ôn thi, manual kỹ thuật, tài liệu dự án, RFC, spec...) và chạy **1 lệnh cài đặt**.

---

## 1. Áp dụng cho một project mới (3 bước, < 1 phút)

### Cách A — Tự động copy sạch từ project hiện tại (khuyên dùng)
```powershell
.\doc_kit\run.ps1 deploy "C:\path\to\NewProject"
```
Lệnh này tự động copy bản sạch của `doc_kit/` (bỏ qua `.venv`, `index.db`, `cache`, `previews`, `config.json` cũ) sang thư mục dự án mới.

### Cách B — Copy thủ công
Copy thư mục `doc_kit/` sang project mới (không cần copy `.venv/`, `cache/`, `previews/`, `index.db`, `config.json`).

### Khởi tạo tại project mới
Mở PowerShell tại thư mục project mới (nơi chứa các file `.pdf`) và chạy:
```powershell
# Cài cơ bản (PDF index + search + render + xuất Excel) + tự tạo CLAUDE.md cho AI:
.\doc_kit\setup.ps1 -AiGuide CLAUDE.md

# Hoặc cài thêm bộ OCR offline (RapidOCR + OpenCV chống sọc moiré / lóa màn hình):
.\doc_kit\setup.ps1 -WithOCR -AiGuide CLAUDE.md

# Hoặc cài thêm Vision LLM SDK (Gemini / OpenAI) cho ảnh lóa nặng / sơ đồ:
.\doc_kit\setup.ps1 -WithOCR -WithLLM -AiGuide CLAUDE.md
```
> Nếu file PDF nằm trong các thư mục con, thêm cờ `-Recursive`.

---

## 2. Cấu trúc quy trình 4 bước thống nhất

```
[1. PDF gốc]  ──► index     ──► SQLite FTS5 kép (index.db) + Markdown cache (cache/*.md) + TOC.md
[2. Ảnh chụp] ──► ocr       ──► extracted/*.md + all_questions.md (WinOCR / RapidOCR / Gemini / OpenAI)
[3. Tra cứu]  ──► search / quiz / read / render / toc / fuzzy.ps1  (BM25 <10ms, trích dẫn trang + dòng)
[4. Tổng hợp] ──► export-qa ──► <Project>_QA.xlsx (+ CSV tùy chọn, tự loại trùng, tô vàng câu ⚠)
```

---

## 3. Bảng lệnh nhanh (`.\doc_kit\run.ps1`)

| Tác vụ | Lệnh |
| :--- | :--- |
| Xem trạng thái project, PDF đã index, OCR engine | `.\doc_kit\run.ps1 status` |
| Cập nhật chỉ mục khi thêm/sửa PDF | `.\doc_kit\run.ps1 index` (ép chạy lại: `--force`, quét thư mục con: `--recursive`) |
| Tìm kiếm thông minh BM25 (<10ms) | `.\doc_kit\run.ps1 search "từ khóa kỹ thuật"` (lọc file: `-d <alias>`, số KQ: `-k 10`) |
| Tìm chính xác cụm từ / Regex | `.\doc_kit\run.ps1 search "RAID 2.0+" --exact` hoặc `--regex -C 2` |
| Tra cứu câu trắc nghiệm (đề + A/B/C/D) | `Get-Clipboard \| .\doc_kit\run.ps1 quiz` |
| Đọc nguyên văn trang cụ thể | `.\doc_kit\run.ps1 read <alias> --pages 42` hoặc `--pages 42-45` |
| Xuất trang có sơ đồ/bảng biểu ra PNG | `.\doc_kit\run.ps1 render <alias> --pages 158 --dpi 180` |
| Tra mục lục (TOC) | `.\doc_kit\run.ps1 toc` hoặc `.\doc_kit\run.ps1 toc "từ khóa"` |
| Tìm tương tác real-time (`rg` + `fzf`) | `.\doc_kit\fuzzy.ps1` |
| OCR 1 ảnh hoặc cả thư mục ảnh | `.\doc_kit\run.ps1 ocr .\photos -o .\extracted --copy` |
| OCR cắt viền + xoay thẳng + theo dõi tự động | `.\doc_kit\run.ps1 ocr .\photos --crop 5,12,95,88 --deskew --watch --copy --skip-existing` |
| Xuất `answers.txt` ra Excel chuẩn định dạng | `.\doc_kit\run.ps1 export-qa` (thêm `--csv` nếu muốn xuất cả CSV) |
| Triển khai bản sạch sang project mới | `.\doc_kit\run.ps1 deploy "C:\path\to\NewProject"` |

---

## 4. Tùy biến theo từng project (`doc_kit/config.json`)

Mọi cấu hình đặc thù của từng dự án nằm gọn trong `doc_kit/config.json` (tự tạo khi chạy `setup.ps1`, tham khảo mẫu tại `config.example.json`):

- **`pdf_dirs`** & **`recursive`**: danh sách thư mục chứa PDF (mặc định `["."]`).
- **`alias_rules`**: ánh xạ từ khóa trong tên file -> alias ngắn gọn (VD: `"user guide": "guide"`). Nếu không khớp quy tắc nào, tự động tạo slug sạch từ tên file.
- **`extra_stopwords`**: các từ lặp quá nhiều trong domain dự án để tối ưu xếp hạng BM25.
- **`ocr.domain_context`**: mô tả ngắn bối cảnh dự án cho Vision LLM (`gemini` / `openai`).
- **`ocr.term_fixes`**: danh sách `[regex, replacement, ignore_case]` sửa lỗi nhận diện chữ đặc thù (VD: `["\\bK8s\\b", "K8s", true]`).
- **`qa`**: đường dẫn `questions_file`, `answers_file`, và tên file `excel_output`.
