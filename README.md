# Bàn Tin — Google Trends và bản tin tiếng Việt tại máy

Chạy **START.cmd**, mở **http://127.0.0.1:8765**.

1. Bấm **Cập nhật xu hướng** để xem Google Trends Việt Nam mới nhất.
2. Chọn 1–5 xu hướng rồi bấm **Bắt đầu quá trình**; không chọn thì tự chọn tối đa ba chủ đề.
3. Theo dõi lấy nguồn → học sinh viết → teacher sửa → video → học từ phản hồi.
4. Đọc văn bản cuối, xem video, sao chép nội dung hoặc tải MP4/WAV/SRT/ASS.

Không có bước duyệt thủ công. Không đăng lên nền tảng. **Mọi API đều miễn phí**;
OpenRouter kiểm tra giá 0 trước khi gọi, không chuyển sang model trả phí.

| Lệnh | Chức năng |
| --- | --- |
| START.cmd | Khởi động ứng dụng |
| RUN_DAILY.cmd | Tạo bản tin bằng cùng pipeline |
| RUN_DISTILL.cmd | Nhập prompt, xem teacher trả lời và cho model 110M học ngay |
| STOP.cmd | Dừng đúng tiến trình dự án |
| CHECK.cmd | Kiểm thử ứng dụng và công cụ dữ liệu/model |

Model học sinh là checkpoint tự train 110M hiện có. Teacher mặc định là
`nvidia/nemotron-3-ultra-550b-a55b:free`; đã có response thật chi phí 0.
Kết quả teacher chưa vượt kiểm tra hoặc API lỗi được ghi rõ, có trích nguồn
làm phương án dự phòng. Dịch vụ miễn phí có thể bị giới hạn tần suất.

Cặp viết/sửa được lưu tự động. Cập nhật trọng số chỉ dùng mẫu đủ chất lượng,
có quyền dùng nguồn và output provider, tách nhóm train/evaluation qua nhiều
vòng học. Đã kiểm chứng cập nhật/đánh giá/kích hoạt adapter bằng dữ liệu hư cấu;
chưa có bằng chứng chất lượng model tin tức tốt hoặc học từ báo thật khi thiếu quyền.

- [Operations and configuration](docs/OPERATING.md)
- [Chưng cất từ prompt và Google Trends](docs/DISTILLATION.md)
- [Media and audio/video](docs/media.md)

## Structure

`newsroom/` contains the local API, Google Trends workflow, RAG retriever and
model distillation. `configs/` contains bounded runtime settings. `scripts/`
contains source collectors and the distillation command. `runs/` contains local
model, adapters, SQLite state and generated media, and is excluded from Git.

The base model and tokenizer are pinned by the export manifest in
`runs/hf_model_eval/AgentContentVietnamese-110m`. Keep API keys in `.env` only.
