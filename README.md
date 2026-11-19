# Dạy model tiếng Việt 110M

Chạy `RUN_DISTILL.cmd`, rồi nhập một prompt tại `Prompt>`. Terminal in câu trả lời của teacher OpenRouter, câu trả lời của model 110M trước khi học, loss từng epoch và câu trả lời sau khi học.

- `/ask câu hỏi` gọi riêng model 110M.
- `/exit` kết thúc phiên.
- `RUN_DISTILL.cmd --device cpu` dùng CPU. Mặc định ưu tiên CUDA khi có.

Teacher và giới hạn gọi API nằm trong `configs/distillation.json`. API key đọc từ `OPENROUTER_API_KEY` trong `.env` hoặc môi trường, có hỗ trợ tên cũ `API`. Xem `requirements.txt` nếu thiếu thư viện và dùng bản PyTorch hiện có.

Model gốc và tokenizer ở `runs/hf_model_eval/AgentContentVietnamese-110m`. Adapter, cặp prompt–đáp án và báo cáo lưu trong `runs/newsroom/prompt_distillation/`. Phiên mới nạp adapter đã hoàn tất và học lại tối đa 16 prompt gần đây. Độ giống hiển thị đo kết quả trên prompt vừa học.

Chạy `CHECK.cmd` để kiểm tra lớp gọi API và huấn luyện.

## Bản tin Google Trends bằng Qwen local

Trên Windows, mở PowerShell tại thư mục dự án và chạy một file.

```powershell
$python = 'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe'
& $python -B -X utf8 .\qwen_trends.py
```

Chương trình dùng Ollama đã cài trên máy và tải `qwen3:4b` khi cần. Cần kết nối Internet để lấy RSS Google Trends Việt Nam, tìm trên Bing News và đọc nội dung bài công khai. Qwen nhận các đoạn liên quan nhất qua API localhost và viết từng mục bằng tiếng Việt. Top 5 được xếp theo lượt tìm kiếm ước tính trong RSS, giữ thứ tự của feed khi bằng nhau.

```powershell
& $python -B -X utf8 .\qwen_trends.py --prompt 'Viết gọn, ưu tiên diễn biến mới nhất.'
& $python -B -X utf8 .\qwen_trends.py --input .\thong-tin.txt
& $python -B -X utf8 .\qwen_trends.py --collect-only
```

`--input` thêm một mục tóm tắt từ tệp UTF-8. Terminal hiển thị số nguồn, số đoạn, tốc độ sinh và bản tin. Mỗi lượt lưu `article.md`, `evidence.json` và `report.json` trong `runs/qwen_trends/`. Mục thiếu nguồn hoặc không qua kiểm tra sẽ hiện lý do. `--collect-only` lưu riêng bằng chứng và kết quả tìm kiếm.
