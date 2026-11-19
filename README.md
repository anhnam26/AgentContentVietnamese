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
| RUN_DISTILL.cmd | Tạo dữ liệu teacher từ Google Trends và huấn luyện adapter |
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

- [Operations and configuration](docs/OPERATING.md)
- [Distillation from Google Trends](docs/DISTILLATION.md)
- [?m thanh/video](docs/media.md)
