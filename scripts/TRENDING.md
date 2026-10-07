# Checkpoint 1 — Google Trends Việt Nam

Thu thập RSS chính thức, lưu lịch sử SQLite và xuất **danh sách từ khóa đã quan
sát**, không phải bài tổng hợp đã xác minh. Chưa gọi model, train SFT, lấy toàn văn
bài báo, chọn chủ đề theo nội dung hay tự đăng. Không cần Google Trends API alpha.

## Chạy ngay trên environment hiện có

Chỉ dùng Python standard library, không cài package hoặc tạo environment mới.
PowerShell có thể chạy từ bất kỳ thư mục nào:

```powershell
python -B -X utf8 "D:\AgentContentVietnamese\scripts\collect_trends.py" collect
python -B -X utf8 "D:\AgentContentVietnamese\scripts\collect_trends.py" export
```

Mỗi lệnh kết thúc sau một lượt; không tạo daemon hay lịch chạy. Exit code `0` là
thành công, `2` là lỗi. Dùng `--help` để xem tùy chọn. Cấu hình mặc định tại
`D:\AgentContentVietnamese\configs\trending_daily.json`. Đường dẫn `output` tương
đối trong config được tính từ root dự án; `--output` tương đối tính từ thư mục
shell hiện tại. Có thể chọn đường dẫn tuyệt đối:

```powershell
python -B -X utf8 "D:\AgentContentVietnamese\scripts\collect_trends.py" --output "D:\AgentContentVietnamese\runs\trending_trial" collect
python -B -X utf8 "D:\AgentContentVietnamese\scripts\collect_trends.py" --output "D:\AgentContentVietnamese\runs\trending_trial" --date 2026-10-07 export
```

`export` mặc định chọn ngày hiện tại tại Việt Nam. Cửa sổ `(18:00 ngày trước,
18:00 ngày chọn]`, đúng 24 giờ với UTC+07:00 cố định, không cần `tzdata` trên
Windows. Có thể đổi `cutoff_local` trong config. Trước giờ chốt, báo cáo được
đánh dấu **provisional** và chỉ đọc dữ liệu tới thời điểm xuất; sau giờ chốt,
chỉ đọc dữ liệu tới giờ chốt. Chạy export quá khứ không dùng quan sát tương lai.

## Đầu ra

```text
D:\AgentContentVietnamese\runs\trending_daily\
    .trending.lock
    trends.sqlite
    raw\<sha256>.xml
    daily\2026-10-07_VN_1800.json
    daily\2026-10-07_VN_1800.md
```

- `fetches`: mỗi lần thu thập, thời gian UTC, số lần thử HTTP, hash RSS,
  trạng thái, warning và lỗi. RSS rỗng hợp lệ vẫn là thành công; lỗi không
  xóa dữ liệu cũ. XML lỗi được giữ ở `raw` nếu tải được.
- `trends`: khóa `(geo, normalized_query)` sau NFC/khoảng trắng/casefold;
  giữ dấu tiếng Việt. Đây là khóa từ khóa, **không phải ID sự kiện**. Cùng từ
  khóa có thể chỉ các sự kiện khác nhau, chưa được gom nhóm semantic.
- `observations`: một mục cho mỗi từ khóa mỗi lần lấy; payload thay đổi có
  hash mới. Các lần lấy cùng feed vẫn giữ riêng để biết khoảng thời gian
  quan sát. Replay chính xác cùng timestamp/status/hash không thêm record.
- Query trùng trong cùng feed giữ mục xuất hiện đầu tiên và ghi warning.
  URL tin trùng trong một mục được loại trùng. Metadata optional có thể rỗng;
  ngày feed lỗi không bị thay bằng thời gian hiện tại. `published_at` của
  bài báo vẫn `null` vì RSS không chứng minh thời gian này.
- Raw RSS lưu theo hash, tránh nhân bản file khi nội dung không đổi. Chưa có
  retention tự xóa lịch sử; theo dõi dung lượng nếu chạy lâu dài.
- Mỗi file export được ghi atomic; hai định dạng không phải một giao dịch
  filesystem chung. Nếu gián đoạn giữa hai file, chạy export lại. JSON là
  dữ liệu có cấu trúc để bước tiếp theo đọc. Chạy lại cùng ngày/geo/giờ chốt
  thay thế bản xuất tương ứng, không tạo thêm bản tin trùng.

Thư mục `runs/` và `plan_action/` đã Git-ignored. Không stage artifacts.

## Đọc báo cáo đúng cách

- Xếp từ khóa theo **giá trị ước lượng lớn nhất quan sát được**, rồi tên.
  Đây chỉ là cách duyệt danh sách, không phải chấm mức độ phù hợp biên tập.
- Giữ nguyên `approx_traffic_raw` như `500+`; giá trị số chỉ dùng khi format
  nhận diện được. Format không rõ trả `null`, không tự đoán.
- **Không cộng** giá trị giữa các lần lấy, không coi là search volume chính
  xác của ngày. Search interest không chứng minh sự kiện đúng hoặc ý kiến
  công chúng.
- `first_seen/last_seen` là giờ collector thấy từ khóa, không phải lúc trend
  bắt đầu/kết thúc; báo cáo lịch sử chỉ tính các lần tới `as_of`.
- `stale` là không có lần lấy thành công trong 90 phút trước `as_of` (đổi
  được); không chứng minh từng chủ đề còn mới. Feed có thể chứa tin cũ.
- Khoảng trống lớn hơn 1,5 lần chu kỳ 30 phút được ghi rõ, gồm đầu/cuối
  cửa sổ. Đây là chỉ báo khoảng cách giữa các lần lấy, không phải đo độ phủ
  tất cả trend. RSS có thể chỉ trả một phần danh sách.
- Nguồn tin có thể không phải tiếng Việt, snippet có thể rỗng. URL không an
  toàn bị loại. Code chỉ liên kết đến bài, không tự lấy hay xác minh nội dung.
  Chưa lấy/sử dụng ảnh, chưa xác nhận quyền tái sử dụng nội dung.

## HTTP và vận hành

Timeout 25 giây cho thao tác HTTP, tối đa 2 MB, tối đa 3 lần thử; backoff 2/4
giây cho lỗi mạng và HTTP 408/429/500/502/503/504. `Retry-After` được tôn trọng.
Nếu yêu cầu chờ vượt budget 120 giây, lệnh báo lỗi thay vì retry sớm. Lỗi parse
không retry HTTP ngay; xem raw/warnings trước lượt tiếp theo.

Khóa OS ngăn hai lệnh collect/export ghi cùng output. File lock còn sau khi
thoát là bình thường; OS tự nhả khóa sau process chết. Không xóa lock file khi
lệnh khác đang chạy. SQLite ghi fetch và observations trong cùng transaction.

## Lịch đề xuất: Windows Task Scheduler

**Chưa tạo task tự động.** Sau khi xác nhận đường dẫn Python đang dùng:

```powershell
python -c "import sys; print(sys.executable)"
```

Tạo thủ công hai task ở Task Scheduler (giờ hệ thống nên là giờ Việt Nam):

1. **Collect**: trigger Daily, repeat every 30 minutes, duration Indefinitely.
   - Program: đường dẫn interpreter hiện có từ lệnh trên.
   - Arguments: `-B -X utf8 "D:\AgentContentVietnamese\scripts\collect_trends.py" collect`
   - Start in: `D:\AgentContentVietnamese`.
2. **Export**: mỗi ngày **18:05** để đã qua cutoff 18:00. Có thể export tạm lúc
   khác bằng CLI. Arguments đổi `collect` thành `export`.

Chọn “Do not start a new instance” nếu task đang chạy. Collector không tự bù
được trend đã biến mất khi máy tắt/ngủ; khoảng trống sẽ được báo. Export 18:05
không kéo dài cửa sổ tới 18:05. Vì collect/export dùng chung lock, nên tránh
hai task chạy đúng cùng phút và xem exit code lỗi. Bước triển khai này chưa
kiểm tra task nền thực tế hay hoạt động liên tục 2–3 ngày.

## Test

```powershell
python -B -X utf8 -m unittest discover -s "D:\AgentContentVietnamese\scripts" -p test_collect_trends.py -v
```

Tests dùng fixture/mocks, không cần Internet: RSS/date/Unicode/URL, XML lỗi,
feed rỗng, timeout/retry/Retry-After, SQLite idempotency/rollback, lịch sử,
giờ Việt Nam, window boundaries, stale/provisional, export và lock. Live smoke
test riêng bằng CLI `collect`, rồi `export`. Chạy pilot ít nhất 2–3 ngày trước
khi kết luận độ ổn định vận hành.

## Bước kế tiếp

Chọn nguồn và lấy nội dung được phép, gom nhóm sự kiện, tạo gói bằng chứng và
duyệt. Chỉ sau đó mới chuẩn bị SFT riêng cho model 110M; không lấy RSS titles
làm đủ dữ kiện để model tự viết bài.

Nguồn tham khảo chính thức:
- https://trends.google.com/trending/rss?geo=VN
- https://support.google.com/trends/answer/3076011?hl=en
- https://support.google.com/trends/answer/4365533?hl=en
- https://developers.google.com/search/apis/trends