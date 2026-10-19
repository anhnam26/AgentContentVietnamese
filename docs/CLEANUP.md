# Kiểm kê dọn dẹp — 20/10/2026

Đã bỏ hai tài liệu tác vụ cũ `tasks/plan.md`, `tasks/todo.md`. Chúng mô tả
luồng duyệt tay và tách training khỏi vận hành, trái yêu cầu mới. Kế hoạch
chính là file TXT ở thư mục gốc; lịch sử hai tài liệu vẫn nằm trong Git.

Nhóm tệp dư thừa đã kiểm kê nhưng **chưa xóa**:

| Nhóm | Dung lượng kiểm kê | Lý do |
| --- | ---: | --- |
| 148 log trong `.crawler_trash/20260907-152307-322181/` | 143.305.255 byte | Log crawler cũ, không được runtime dùng |
| `tools/espeak-ng.msi` | 12.765.862 byte | Trùng SHA-256 với bản trong `tools/espeak-ng/` |
| Cache Python ở newsroom/scripts/tests và crawler archive | 1.049.142 byte | Có thể sinh lại |

Tổng kiểm kê: 157.120.259 byte (149,84 MiB). Lệnh xóa nhóm này đã bị bộ kiểm
soát thực thi từ chối với `blocked by policy`; không có bằng chứng xóa thành
công và không dùng công cụ khác để vượt lệnh chặn. Cache có thể thay đổi sau test.

Giữ `.env`, `.git`, `DataRaw`, `DataProcessed`, dữ liệu/tokenizer/checkpoint,
runtime eSpeak NG, manifest và bằng chứng chạy thật. Không xóa toàn bộ
`.crawler_trash`: còn mã nguồn crawler lưu trữ và restore manifest. `plan_action`
chứa lịch sử nghiên cứu; `runs/hf_handoff` có dữ liệu/model lớn, không phải rác
chỉ vì là staging. Bản kế hoạch cũ được giữ tại
`runs/maintenance/2026-10-20/plan-v1.txt`.
