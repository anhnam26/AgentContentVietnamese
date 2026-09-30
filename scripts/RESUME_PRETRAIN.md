# Pipeline tạm dừng

Đã dừng theo yêu cầu người dùng.

- Output: DataProcessed/pretrain_ready
- Hoàn tất: lọc, exact/near dedup, benchmark decontamination, split, Parquet sạch, tokenizer 32K.
- Train: 2.957.076 bài; validation: 14.872 bài.
- Binary đã commit và xác minh checksum: 2/128 shard.
- Còn lại: tokenize, xuất binary và kiểm tra cuối. Chưa sẵn sàng pre-train.
- Trạng thái chi tiết: DataProcessed/pretrain_ready/reports/paused_state.json.

Chạy tiếp từ thư mục dự án:

`powershell
rtk proxy python -B -X utf8 scripts/prepare_pretrain.py --stage finish
`

Không sửa các script pipeline trước khi chạy tiếp vì checkpoint khóa hash code. Các file .tmp chưa commit sẽ được tạo lại; không cần xóa checkpoint.
