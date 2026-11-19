# Dạy model tiếng Việt 110M

Chạy `RUN_DISTILL.cmd`, rồi nhập một prompt tại `Prompt>`. Terminal in câu trả lời của teacher OpenRouter, câu trả lời của model 110M trước khi học, loss từng epoch và câu trả lời sau khi học.

- `/ask câu hỏi` gọi riêng model 110M.
- `/exit` kết thúc phiên.
- `RUN_DISTILL.cmd --device cpu` dùng CPU. Mặc định ưu tiên CUDA khi có.

Teacher và giới hạn gọi API nằm trong `configs/distillation.json`. API key đọc từ `OPENROUTER_API_KEY` trong `.env` hoặc môi trường, có hỗ trợ tên cũ `API`. Xem `requirements.txt` nếu thiếu thư viện và dùng bản PyTorch hiện có.

Model gốc và tokenizer ở `runs/hf_model_eval/AgentContentVietnamese-110m`. Adapter, cặp prompt–đáp án và báo cáo lưu trong `runs/newsroom/prompt_distillation/`. Phiên mới nạp adapter đã hoàn tất và học lại tối đa 16 prompt gần đây. Độ giống hiển thị đo kết quả trên prompt vừa học.

Chạy `CHECK.cmd` để kiểm tra lớp gọi API và huấn luyện.
