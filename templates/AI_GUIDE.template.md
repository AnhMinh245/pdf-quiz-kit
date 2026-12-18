# {{PROJECT_NAME}}

Thư mục tài liệu PDF và tra cứu nhanh bằng `doc_kit/` ({{DOC_COUNT}} tài liệu, {{TOTAL_PAGES}} trang đã lập chỉ mục).

## Tài liệu đã lập chỉ mục

{{DOC_LIST}}

## Quy tắc tra cứu PDF (Bắt buộc)

- **Không đọc trực tiếp file PDF lớn.** Luôn dùng `doc_kit/`:
  - **Tìm kiếm thông minh (BM25, <10ms)**: `.\doc_kit\run.ps1 search "<từ khóa>"` (lọc theo tài liệu: `-d {{ALIAS_HINT}}`).
  - **Tìm cụm từ chính xác / regex**: `.\doc_kit\run.ps1 search "<cụm từ>" --exact` hoặc `--regex`, hoặc `rg` trên `doc_kit/cache/*.md`.
  - **Tra cả câu trắc nghiệm + A/B/C/D**: pipe câu hỏi vào `.\doc_kit\run.ps1 quiz`.
  - **Đọc chi tiết đúng trang**: `.\doc_kit\run.ps1 read <alias> --pages N` (hoặc `read_file` trên `doc_kit/cache/<alias>.md` theo số dòng `Lstart-Lend`).
  - **Tra mục lục**: `.\doc_kit\run.ps1 toc "<từ khóa>"` hoặc đọc `doc_kit/cache/TOC.md`.
  - **Render trang có sơ đồ / bảng biểu (`[IMG:N]`)**: `.\doc_kit\run.ps1 render <alias> --pages N` -> mở kiểm tra ảnh trong `doc_kit/previews/`.
  - **Cập nhật chỉ mục khi thêm/sửa PDF**: `.\doc_kit\run.ps1 index`.

## Quy trình trích xuất ảnh & trả lời câu hỏi

1. **OCR ảnh chụp màn hình (nếu có)**: `.\doc_kit\run.ps1 ocr .\photos -o .\extracted` (hoặc `--copy` / `--watch`).
2. **Tra cứu & đối chiếu**:
   - Rút từ khóa chính từ câu hỏi và từng phương án.
   - Tra nhanh bằng `.\doc_kit\run.ps1 search` / `quiz` trên toàn bộ tài liệu, đọc đúng trang bằng `read`.
   - Với câu dựa vào sơ đồ/hình ảnh (`[IMG:N]`), render trang ra PNG rồi kiểm tra trực tiếp.
3. **Định dạng trả lời chuẩn**:
   - Ngắn gọn: `Đáp án: X`, lý do 1–2 câu, kèm nguồn (file, chương/mục, số trang, số dòng cache, trích đoạn).
   - Nếu tài liệu không nêu: ghi rõ `"tài liệu không nêu"` và đánh dấu `⚠` nếu dùng kiến thức ngoài PDF.
4. **Xuất bảng tổng hợp Excel (`.xlsx`)**:
   - Lưu câu hỏi/đáp án theo chuẩn `=== Câu N (ảnh) ===` vào `extracted/answers.txt`.
   - Chạy `.\doc_kit\run.ps1 export-qa` để tự động loại trùng và xuất file Excel chuẩn định dạng.
