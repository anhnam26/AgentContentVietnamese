# Nghiệm thu kỹ thuật tại máy — 17/10/2026

## Kết luận phạm vi

Luồng sản xuất **bản xem trước tại máy** đã chạy thật từ Google Trends mới tới
nguồn tin, hồ sơ bằng chứng, học sinh/giáo viên, lời đọc tiếng Việt, phụ đề và
video 9:16. Giao diện hỗ trợ duyệt nguồn, sửa kịch bản, duyệt video, tải tệp và
lịch chuẩn bị bản nháp. Chỉ dùng OpenRouter `:free`, không đăng lên nền tảng.

Đây **chưa phải nghiệm thu hoàn tất toàn bộ đề án nghiên cứu trong file kế
hoạch gốc**. Model 110M chưa đạt instruction, CPT chưa chạy, chưa có tập SFT tin
tức được cấp quyền đủ lớn, chưa có AI-image API miễn phí phù hợp hoặc pilot
liên tục nhiều ngày. Những phần này không được đánh dấu đạt chỉ vì pipeline
chạy được hay unit test pass.

## Bằng chứng đã kiểm tra

| Kiểm tra | Kết quả thực tế | Artifact local |
|---|---|---|
| Nghiệp vụ mới | 42 unit/integration tests pass; các sửa cuối có focused checks pass | `tests/test_*.py` |
| Regression cũ | 183 tests pass, gồm parser `article-4` | `scripts/test_*.py` |
| Browser | 320/768/1024/1440 px, không tràn ngang, không lỗi JavaScript | `runs/newsroom/verification/browser/report.json` |
| Phát video trong browser | 1080×1920, phát qua giây đầu, không lỗi decoder; HTTP Range 206/1024 byte; tải SRT | cùng browser report |
| Google TTS | Audio tiếng Việt thực, mọi section ghi provider thực tế; decode toàn bộ trước khi cấp manifest | video manifests |
| Video có teacher trả lời | 96,528 giây; teacher receipt chi phí 0; đề xuất quá ngắn bị loại, dùng trích nguồn đủ độ dài | briefing `c8e445766893453db36d6715d4494699` |
| Một lệnh lấy nguồn mới → video | Hoàn tất 00:40:16–00:44:12 UTC+7, video 72,84 giây; API giáo viên gián đoạn được ghi rõ, trích nguồn dự phòng | `runs/newsroom/verification/fresh_end_to_end.json` |
| Chạy lại sau restart | Tạo tiếp video 72,84 giây; request ambiguous không bị gửi lặp | briefing `391c03ab7de949b684b247e16ca8b1f6` |
| Manifest | 14 tệp của bản 96,528 giây khớp kích thước/SHA-256; 5 khung được xem đối chiếu | `media_integrity.json`, `video-contact.png` trong verification |
| Start/stop | Hai start đồng thời giữ nguyên PID; stop lần hai không tác động tiến trình khác; restart giữ dữ liệu | `lifecycle_start.json` |
| Dữ liệu vận hành | SQLite integrity `ok`, online backup có checksum | `environment_and_backup.json` |
| Môi trường | Đúng Store Python 3.13, `sys.prefix == sys.base_prefix`; giữ PyTorch 2.7.1+cu118 | cùng environment report |

Các số liệu test xác nhận kỹ thuật trong những trường hợp đã chạy, không phải
cam kết dịch vụ ngoài luôn sẵn sàng hoặc nội dung báo chí luôn đúng.

## Các nhánh lỗi và tính toàn vẹn

- Model trả phí/không có giá được chặn trước POST. Request có `max_price=0`.
  Model `google/gemma-4-31b-it:free` thực tế trả 429; cấu hình đã chuyển sang
  `nvidia/nemotron-3.5-lightning:free`, có các response thành công chi phí 0.
- Timeout/5xx/process chết giữa request được giữ `ambiguous`, không tự gửi lại.
  Lượt cuối đã kiểm chứng tạo video bằng trích nguồn khi teacher gián đoạn.
- Nguồn thay đổi, bị từ chối duyệt hoặc script bị sửa làm mất hiệu lực duyệt
  phía sau. Cập nhật review và gắn kết quả render dùng transaction.
- Mỗi render dùng UUID generation riêng. API chỉ phục vụ tệp có trong manifest
  và đúng SHA-256/kích thước. Tác vụ đang chạy được khử trùng theo input.
- Phê duyệt nguồn/script/video thuộc người dùng. Dữ liệu báo thật trong các lượt
  kiểm tra giữ trạng thái chưa duyệt; không tạo quyết định thay người dùng.
- Google Trends không phải bằng chứng sự kiện. RSS/tải nguồn có thể thiếu;
  bài không có ngày chuẩn, quá 72 giờ, không còn trong feed mới hoặc không phải
  tiếng Việt không được tự động chọn vào bản tin.

## Mô hình và dữ liệu huấn luyện

Pretrain 110M hoàn tất một epoch là sản phẩm đã có từ trước. Lần này bổ sung
inference có checksum guards, masked supervised tuning, export feedback có
quyền và benchmark 120 prompt. Feedback phải có nguồn/script đang được duyệt,
quyền training từng nguồn và điều khoản provider có bằng chứng. Export đọc một
SQLite snapshot, các ví dụ chung sự kiện được gom một nhóm trước khi chia tập.

Thí nghiệm mới thực sự chạy GPU, hai epoch, 24 train/6 heldout, chỉ cập nhật
block cuối với 7.079.424 tham số. Heldout loss 1,99728 → 0,01509 trên bài hư cấu
cùng họ template. Đây là smoke/proxy; không chứng minh khái quát hóa. Hai lượt
benchmark base/adapter đều có 120 đầu ra EOS ngay và 0/60 heuristic checks đạt
trong protocol greedy 32 token. Adapter không được tự đưa vào pipeline.
Artifacts: `runs/newsroom_training/synthetic_v2` và `runs/newsroom_benchmark`.
Weights pretrain gốc không thay đổi.

## Phần chưa đạt kế hoạch gốc

| Yêu cầu | Trạng thái / điều kiện còn thiếu |
|---|---|
| Model học sinh viết tin mạch lạc, đúng instruction | Chưa đạt benchmark mới; production draft giữ trích nguồn và duyệt thủ công |
| CPT model nền và so sánh from-scratch/CPT/SFT | Chưa triển khai CPT hoặc so sánh ba nhánh |
| Corpus có quyền, test theo thời gian/sự kiện | Corpus cũ vẫn thiếu hồ sơ quyền từng bài và test độc lập đúng cách chia này; không tự tái sử dụng để train |
| Vòng teacher feedback → student chất lượng cao | Đã có công cụ có gate quyền, chưa có tập feedback được duyệt/cấp quyền và thí nghiệm đủ để chứng minh cải thiện |
| Ảnh AI qua API | Danh mục OpenRouter miễn phí kiểm tra chỉ có output text; hiện dùng đồ họa biên tập gốc được ghi nhãn |
| Chất lượng giọng/phụ đề | Có tiếng nói thực và fallback; chưa chấm mù phát âm, timing hiện theo đoạn/số từ, chưa forced alignment |
| Đối chứng nội dung nhiều nguồn | Có provenance và cảnh báo; chưa xác minh độc lập độ đúng của mọi claim hoặc tính độc lập giữa các báo |
| Pilot 5–7 ngày / KPI 19:00 | Có scheduler và kiểm thử idempotency, chưa có quan sát vận hành liên tục đủ ngày |
| TikTok và nền tảng khác | Đã loại khỏi phạm vi hiện tại theo yêu cầu người dùng |

## Vận hành và bàn giao

`START.cmd` → http://127.0.0.1:8765. `RUN_DAILY.cmd` tạo bản xem trước;
`STOP.cmd` dừng đúng phiên dự án; `CHECK.cmd` chạy kiểm thử. Hướng dẫn lỗi,
backup, model miễn phí và training tại `docs/OPERATING.md`.

Mọi thay đổi được commit local theo đơn vị, trên nhánh hiện tại; không push.
Receipt đầy đủ các commit của lần triển khai nằm tại
`runs/newsroom/verification/commits.txt` sau chốt bàn giao. File kế hoạch người
dùng thêm sẵn vẫn để nguyên, không tự stage/commit. `.env` không nằm trong Git.
