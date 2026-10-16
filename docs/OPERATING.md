# Vận hành Bàn Tin tại máy

## Mở và chạy

1. Chạy `START.cmd`, mở http://127.0.0.1:8765.
2. Bấm **Tạo bản tin tự động** để lấy Trends Việt Nam, tải nguồn theo robots,
   trích xuất, chọn ba chủ đề mới có nội dung tiếng Việt, gọi học sinh/giáo viên
   và dựng bản xem trước. Có thể chạy `RUN_DAILY.cmd` với cùng chức năng.
3. Hoặc chọn 3–5 chủ đề, đọc từng đoạn nguồn, ghi nhận quyết định duyệt, tạo bản
   nháp, sửa lời đọc và dựng video. Mở phần phản biện để xem giáo viên đã trả lời
   hay hệ thống đang dùng phương án trích nguồn.
4. Duyệt kịch bản và video riêng. Sửa kịch bản hoặc thay đổi nguồn thu hồi hiệu
   lực duyệt cũ. Mỗi lần dựng tạo một thư mục phiên bản mới; không ghi đè video cũ.
5. `STOP.cmd` dừng đúng tiến trình đã ghi nhận của dự án và các tiến trình con.
   Lệnh không dừng theo tên chương trình/cổng. Chạy START/STOP nhiều lần an toàn.

Không có thao tác đăng TikTok hoặc nền tảng khác. Lịch trong ứng dụng chỉ chuẩn
bị bản nháp, mặc định tắt. Khi bật, ứng dụng phải đang chạy và máy không ngủ.
Múi giờ lịch là UTC+7; khung giờ mặc định 19:00. Không tự bù nhiều ngày đã bỏ lỡ.
`RUN_DAILY.cmd --reuse-sources` dùng dữ liệu hiện có nhưng vẫn kiểm tra độ mới.

## Model và giới hạn miễn phí

Khóa lấy từ `.env`: ưu tiên `OPENROUTER_API_KEY`, hỗ trợ tên `API` đang có trên
máy này. Không đưa khóa vào giao diện, log request hoặc Git. Không cần sửa `.env`
để chạy. Model mặc định nằm trong `configs/newsroom.json`:
`nvidia/nemotron-3.5-lightning:free`. Mỗi request kiểm tra danh mục live, giá
prompt/completion bằng 0 và đặt `provider.max_price` bằng 0. Không có fallback
sang model trả phí. Tối đa 30 request/ngày theo ngân sách nội bộ mặc định.

Model miễn phí có thể bị giới hạn hoặc ngừng cung cấp. Nếu bị từ chối, ứng dụng
giữ bản nháp trích nguồn và hiển thị lỗi giáo viên. Khi timeout/5xx hoặc process
dừng giữa request, nhật ký đánh dấu `ambiguous`; cùng request không được tự gửi
lại. Xem `provider_requests` trong `runs/newsroom/newsroom.sqlite` để đối soát ID,
intent và trạng thái trước khi quyết định thao tác tiếp. Không sửa DB chỉ để né
chặn gửi lặp. Response thành công được cache theo nội dung và cấu hình request.

Học sinh dùng bản export 110M đã kiểm chứng SHA-256, ưu tiên CUDA nếu có. Đây là
base model chưa đạt instruction; bản nháp không phải bằng chứng. Giáo viên chỉ
đề xuất/nhận xét, không cấp quyền duyệt. Lời đọc tự động hiện phải là trích đoạn
liên tục có mã đoạn nguồn; tiêu đề giữ theo nguồn, lời dẫn/kết dùng mẫu trung
tính. Kiểm tra này chứng minh liên kết văn bản, không chứng minh bài báo đúng.

## Nguồn, dữ liệu và quyền training

Google Trends chỉ là tín hiệu quan tâm. Collector không vượt robots, paywall,
CAPTCHA hoặc trang đăng nhập. Các nguồn bị chặn vẫn được ghi trạng thái. Bài có
ngày mâu thuẫn/không có múi giờ, nội dung cũ hoặc thiếu đối chứng được cảnh báo.
Luồng tự động chỉ chọn bài có ngày đăng/lần tải trong 72 giờ và nội dung tiếng Việt.
Nguồn tiếng nước ngoài cần bản dịch được duyệt; không đem nguyên văn đọc bằng giọng Việt.

`configs/source_policies.json` mặc định rỗng: mọi nguồn báo chưa đủ điều kiện
training. Chỉ gắn `training_eligible:true` khi có giấy phép/điều khoản cụ thể và
`rights_evidence`. Duyệt tin để biên tập không tự cấp quyền training. Đầu ra giáo
viên cũng chưa mặc định có quyền dùng để train. Công cụ supervised tuning mặc
định chỉ dùng dữ liệu hư cấu do dự án tạo; xem `docs/training.md`.

Corpus cũ có train/validation, chưa có test chia theo thời gian/sự kiện và chưa
có hồ sơ quyền từng bài như kế hoạch đầy đủ. Không tự đưa corpus đó vào thí
nghiệm mới. Nhánh CPT model nền chưa được thực hiện.

## Giọng đọc, hình và tệp xuất

Chuỗi giọng miễn phí: Edge HoaiMy → Google tiếng Việt → eSpeak NG tiếng Việt
tại máy. Manifest ghi provider thực sự được dùng. Dịch vụ ngoài có thể lỗi;
eSpeak vẫn chạy khi mất mạng nhưng giọng máy cần nghe duyệt. Không thay bằng
âm thanh im lặng. Phụ đề bám thời lượng đo của từng đoạn và chia theo số từ,
chưa phải forced alignment từng từ. Xem `docs/media.md`.

Danh mục OpenRouter miễn phí hiện chỉ có đầu ra văn bản. Video dùng đồ họa chữ
gốc, ghi rõ minh họa và bản chưa duyệt; chưa tạo ảnh AI qua API. Video H.264
1080×1920, audio AAC; đi kèm WAV, PNG, SRT/ASS và manifest SHA-256. Các tệp nằm
trong `runs/newsroom/assets/<briefing_id>/<generation>/`. Tệp đã sai checksum
sẽ không được API phục vụ. URL/tệp nguồn đầy đủ xem trong hồ sơ ứng dụng.

## Trạng thái và xử lý lỗi

- **Không đủ ba chủ đề mới:** xem báo cáo `runs/trending_daily/source_reports`
  và `article_reports`, thử thu thập lại ở lượt sau hoặc chọn nguồn hợp lệ khác.
  Không dùng tin cũ để giả lập bản tin mới.
- **Giáo viên lỗi/rate limit:** xem phần phản biện, tiếp tục kiểm tra bản trích
  nguồn; request không rõ kết quả bị khóa gửi lặp.
- **Dựng lỗi:** video cũ vẫn giữ nguyên; xem lỗi tác vụ. Kiểm tra speech provider,
  dung lượng ổ đĩa và manifest; chạy lại tạo một generation mới.
- **Tác vụ interrupted sau restart:** không tự chạy lại API. Kiểm tra kết quả
  cũ trước, rồi tạo tác vụ mới có chủ đích.
- **Cổng 8765 đang được chương trình khác dùng:** xem `service.log`; không kill
  chương trình đó theo cổng. Chỉ STOP phiên đã xác thực của dự án.

Sao lưu online SQLite qua nút **Sao lưu dữ liệu**, receipt có SHA-256. Sao lưu
cả `runs/newsroom` và `runs/trending_daily` khi cần giữ assets/HTML/lịch sử;
backup SQLite riêng không bao gồm video hoặc corpus. `runs/`, `artifacts/`,
runtime tải về và `.env` không được commit.

## Kiểm tra lại

Chạy `CHECK.cmd` để kiểm tra nghiệp vụ mới và regression cũ. Browser:

```powershell
& 'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe' -B -X utf8 tests/browser_newsroom.py --url http://127.0.0.1:8765
```

Tất cả lệnh dùng đúng Microsoft Store Python 3.13 hiện có, không tạo môi trường
mới. Dependency tại `scripts/requirements-newsroom.txt`; chỉ cài bằng executable
trên khi thiếu thư viện, không cài lại PyTorch/CUDA. `GET /docs` có OpenAPI,
`POST /api/student/generate` chạy thử học sinh; training/benchmark là lệnh riêng.

Kiểm thử kỹ thuật, một lượt end-to-end và benchmark tổng hợp không thay cho
pilot nhiều ngày hay duyệt biên tập của người dùng. Phần chưa đạt được ghi trong
`docs/ACCEPTANCE.md`; không có tuyên bố đã hoàn tất toàn bộ đề án nghiên cứu.
