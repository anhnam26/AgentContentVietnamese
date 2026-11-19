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
| STOP.cmd | Dừng đúng tiến trình dự án |
| CHECK.cmd | Kiểm thử ứng dụng và công cụ dữ liệu/model |

Model học sinh là checkpoint tự train 110M hiện có. Teacher mặc định là
`nvidia/nemotron-3-super-120b-a12b:free`; đã có response thật chi phí 0.
Kết quả teacher chưa vượt kiểm tra hoặc API lỗi được ghi rõ, có trích nguồn
làm phương án dự phòng. Dịch vụ miễn phí có thể bị giới hạn tần suất.

Cặp viết/sửa được lưu tự động. Cập nhật trọng số chỉ dùng mẫu đủ chất lượng,
có quyền dùng nguồn và output provider, tách nhóm train/evaluation qua nhiều
vòng học. Đã kiểm chứng cập nhật/đánh giá/kích hoạt adapter bằng dữ liệu hư cấu;
chưa có bằng chứng chất lượng model tin tức tốt hoặc học từ báo thật khi thiếu quyền.

- [Vận hành và cấu hình](docs/OPERATING.md)
- [Bằng chứng và giới hạn](docs/ACCEPTANCE.md)
- [Training và checkpoint](docs/training.md)
- [Distillation từ Google Trends](docs/DISTILLATION.md)
- [Âm thanh/video](docs/media.md)
- [Dọn dẹp](docs/CLEANUP.md)
- Kế hoạch chính: `Ke_hoach_AI_Tieng_Viet_Google_Trends_TikTok_07-09_den_14-12-2026.txt`

## Cấu trúc

`newsroom/`: ứng dụng, pipeline, dữ liệu học và giao diện.
`configs/`: model miễn phí, nguồn, điều khoản training và giới hạn tài nguyên.
`scripts/`: collector, corpus, pretraining, inference, benchmark và bàn giao.
`tests/`: nghiệp vụ và browser. `runs/`: dữ liệu vận hành, video, checkpoint,
log và bằng chứng tại máy; không commit. `.env` chỉ đọc tại backend.

Chỉ dùng Microsoft Store Python 3.13 đã chọn. Không cần tạo venv hoặc cài lại
PyTorch/CUDA. Xem `scripts/requirements-newsroom.txt` khi thiếu dependency.

## Nghiên cứu và dữ liệu hiện có

Giữ nguyên corpus, tokenizer, checkpoint và công cụ training/evaluation.
Hướng dẫn: [pretraining](scripts/PRETRAIN.md), [chuẩn hóa](scripts/NORMALIZE.md),
[thu thập](scripts/TRENDING.md), [nguồn tin](scripts/TREND_SOURCES.md).
Snapshot bàn giao lịch sử `handoff-20261002` tại dataset
`anhnam26/AgentContentVietnamese-data` được mô tả trong cấu hình `configs/handoff.json`
và công cụ `scripts/hf_handoff.py`. Không cần tải lại để chạy ứng dụng trên máy này.
Dữ liệu công khai không tự đồng nghĩa được quyền tái huấn luyện; nghiên cứu
CPT/SFT tin tức quy mô lớn được nghiệm thu riêng.

Đường distillation mới dùng retriever RAG giới hạn, teacher
`nvidia/nemotron-3-super-120b-a12b:free` và adapter final-block cho model 110M.
Chạy `RUN_DISTILL.cmd` hoặc nút `Dạy từ Google Trends` sau khi cấu hình
`OPENROUTER_API_KEY` trong `.env`.
