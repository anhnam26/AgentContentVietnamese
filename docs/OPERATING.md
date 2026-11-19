# Vận hành Bàn Tin

## Sử dụng

Chạy `START.cmd`, mở http://127.0.0.1:8765. Bấm **Cập nhật xu hướng**, chọn
1–5 mục rồi bấm **Bắt đầu quá trình**. Nút cập nhật chỉ lấy RSS Google Trends;
nút bắt đầu mới tải bài, cho học sinh viết, teacher sửa và dựng kết quả.
Không chọn mục nào thì hệ thống thử các xu hướng đầu và chọn tối đa ba chủ đề
có nguồn tiếng Việt mới. Có thể tạo bản ngắn một chủ đề.

Tiến trình hiển thị bước, phần trăm, thời gian và các sự kiện gần nhất. Reload
trang vẫn xem được tác vụ đã lưu. Bấm lặp không tạo hai tác vụ giống nhau đang
chạy. Kết quả gồm văn bản cuối, video, nguồn, so sánh bản học sinh/teacher và
nút tải. Không có bước duyệt thủ công, cũng không có tính năng đăng nền tảng.

`RUN_DAILY.cmd` gọi cùng pipeline. `STOP.cmd` dừng tiến trình dự án được xác
thực bằng PID, thời điểm khởi động, executable và command line; không dừng
chương trình khác theo cổng/tên. Lịch nền mặc định tắt, có thể cấu hình qua
`/docs` → `PUT /api/scheduler`; máy phải mở và ứng dụng chạy tại giờ đã đặt.

## API miễn phí

`.env` dùng `OPENROUTER_API_KEY` (hỗ trợ tên cũ `API`). Key chỉ ở backend,
không hiển thị trên UI hoặc commit. Không cần sửa key để dùng giao diện mới.

`configs/newsroom.json` chọn `nvidia/nemotron-3-super-120b-a12b:free`.
Mỗi POST mới kiểm tra catalog live: ID phải có `:free`, prompt/completion và
mọi chiều giá được công bố đều bằng 0. Request đặt `provider.max_price=0`.
Không có trả phí dự phòng; giới hạn nội bộ mặc định 30 request/ngày UTC+7.
Catalog không xác minh được thì dừng gọi API. Receipt phân biệt giá catalog
và chi phí response; thiếu trường cost không được coi là đã đo chi phí 0.

Teacher đọc nguồn và bản viết học sinh, trả các câu sửa gắn với trích dẫn.
Kiểm tra tự động đối chiếu câu, ID nguồn, số và tên; một phản hồi hoàn tất nhưng
sai có thể được yêu cầu sửa thêm một lượt. Timeout/5xx/process chết giữa request
được đánh dấu `ambiguous`, không tự gửi lại. Request hoàn tất được cache.
Lỗi HTTP/JSON/kiểm tra nguồn có trạng thái riêng; bản tin dùng nguồn dự phòng
được ghi nhãn trên UI. Kiểm tra này không bảo đảm bài báo là đúng tuyệt đối.

TTS chỉ dùng Edge/Google endpoint miễn phí không gắn tài khoản thanh toán,
hoặc eSpeak NG tại máy. Ảnh là đồ họa biên tập gốc, FFmpeg chạy tại máy.
Không gọi API ảnh trả phí. Dịch vụ miễn phí không có cam kết sẵn sàng liên tục.

## Model và vòng học

Để tạo dữ liệu teacher trực tiếp từ Google Trends, chạy `RUN_DISTILL.cmd` hoặc
gọi `POST /api/distill`. Endpoint dùng cùng job queue, receipt OpenRouter và
model miễn phí đã cấu hình. Kết quả được ghi riêng trong
`runs/newsroom/distillation/`; nó không trộn vào bản tin production cho tới khi
được kiểm tra nguồn.

Model 110M/tokenizer gốc được kiểm SHA-256, không ghi đè. Prompt training và
inference đã được thống nhất. Bản viết học sinh có thể lặp/sai; teacher sửa
trên nguồn chứ không dựa vào bản học sinh làm bằng chứng.

Sau mỗi lần tạo kết quả, hệ thống tự lưu các cặp viết/sửa và kiểm tra điều kiện
training. Xem **Học sinh học được gì?** để biết số mẫu đã lưu, phù hợp, đã học,
lý do loại, epoch và kết quả trước/sau. Lưu mẫu không có nghĩa là đã train.

`configs/source_policies.json`: chính sách theo host, gồm `training_eligible`,
`license`, `rights_evidence`. `configs/provider_policies.json`: chính sách theo
model ID, gồm `permission`, `model`, `provider`, `reference`, `verified_at`;
permission phải là `explicit_training_permission`, provider phải khớp response.
Chỉ ghi cho phép khi có tài liệu quyền tương ứng. Cả hai mặc định rỗng; không
suy giấy phép output API từ giấy phép weights. Thiếu quyền không chặn video,
nhưng không đưa mẫu tin đó vào trọng số. Không có nút yêu cầu duyệt tin.

`configs/learning.json` giới hạn 10–64 mẫu, hai epoch mặc định và kiểm tra sinh
văn bản trước/sau. Nhóm sự kiện/nguồn được gán train hoặc evaluation bền vững
qua các vòng; không trộn lại để lấy điểm cao. Adapter mới chỉ kích hoạt nếu
vượt kiểm tra cải thiện/không suy giảm; loss một mình không đủ. Giữ model gốc
và các adapter có hash. Xem `docs/training.md` cho cách chạy nghiên cứu riêng.

## Dữ liệu và kết quả

- `runs/trending_daily/`: RSS, nguồn, bài trích xuất và SQLite collector.
- `runs/newsroom/newsroom.sqlite`: chủ đề, bản tin, job/events, API receipt, học tập.
- `runs/newsroom/assets/<briefing>/<generation>/`: MP4/WAV/SRT/ASS/PNG và manifest.
- `runs/newsroom/learning/`: dataset và adapter của vòng học tự động.
- `runs/newsroom/verification/`: kiểm thử, screenshot và receipt.

Nguồn phải có ngày đăng/lần tải trong 72 giờ và nội dung tiếng Việt. Không vượt
robots/paywall/CAPTCHA. Xu hướng có tin tiếng nước ngoài vẫn xuất hiện trong
Google Trends; bước sản xuất chỉ dùng nguồn đủ điều kiện. Các bài báo trùng
không tự được tính là đối chứng độc lập. Subtitle hiện chia theo thời lượng
âm thanh từng đoạn/số từ, chưa có forced alignment từng từ.

## Khi gặp lỗi

- Không có nguồn phù hợp: chọn xu hướng khác hoặc cập nhật lại; không dùng tin cũ giả mới.
- Teacher giới hạn tần suất: đọc trạng thái phản biện; bản trích nguồn vẫn có thể xuất.
- Video lỗi: văn bản vẫn lưu; kiểm tra lỗi tác vụ, dung lượng và TTS.
- Vòng học lỗi: video/văn bản vẫn trả; lỗi nằm ở phần học tập, không mất kết quả.
- Restart: tác vụ cũ gián đoạn được ghi đúng; không giả hoàn tất hay tự gọi lặp API.
- Cổng 8765 bị chương trình khác dùng: xem `runs/newsroom/service.log`; không kill theo cổng.

Backup online SQLite qua `POST /api/backup` trong `/docs`; trả checksum. Sao lưu
cả `runs/newsroom` và `runs/trending_daily` nếu cần giữ video/HTML/lịch sử.
Không chia sẻ `.env`, API intent, corpus hoặc checkpoint nếu chưa kiểm tra quyền.

## Kiểm thử

`CHECK.cmd` chạy toàn bộ unit/integration. Browser UI mô phỏng API (không gọi model):

```powershell
& 'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe' -B -X utf8 tests/browser_workflow.py
```

Browser với API thật khi ứng dụng đang mở (không tự tạo bản tin):

```powershell
& 'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe' -B -X utf8 tests/browser_newsroom.py --url http://127.0.0.1:8765
```

Mọi lệnh dùng đúng Store Python 3.13; không tạo venv/interpreter khác, không
cài lại CUDA/PyTorch. Bằng chứng và phần chưa đạt nằm ở `docs/ACCEPTANCE.md`.
