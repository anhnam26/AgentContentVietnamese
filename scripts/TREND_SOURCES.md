# Thu thập nguồn — checkpoint A

Collector này nhận URL từ báo cáo Google Trends hoặc danh sách người dùng bổ
sung; không có editorial domain allowlist, không crawl liên kết bên trong trang.
Chỉ Python stdlib, dùng interpreter hiện có; không gọi model hay xuất bản.

**`html_fetched` không phải bài đã trích xuất, dữ kiện đã xác minh hay nội dung
đã được bạn duyệt.** Trang đăng nhập, JavaScript/challenge hoặc paywall có thể
trả HTTP 200: cần kiểm tra/trích xuất ở checkpoint B. Không tự vượt hạn chế đó.

## Chạy

```powershell
python -B -X utf8 "D:\AgentContentVietnamese\scripts\collect_trend_sources.py" collect --report "D:\AgentContentVietnamese\runs\trending_daily\daily\2026-10-07_VN_1800.json"
python -B -X utf8 "D:\AgentContentVietnamese\scripts\collect_trend_sources.py" status
```

Đổi ngày/tên report theo artifact thật. Có thể thêm `--output` (đường dẫn khác),
`--config`, `--max-urls 8` để chạy giới hạn. Mặc định 50 URL/lượt; phần vượt giới
hạn vẫn là `pending`, tiếp tục bằng lệnh `collect` không cần import lại.
Khi có `--report`/`--urls`, chỉ xử lý URL thuộc input đó; khi không có input,
xử lý hàng đợi toàn bộ database.

URL bổ sung: file JSON UTF-8 **list of strings**, ví dụ
`["https://example.com/news"]`, truyền `--urls "D:\AgentContentVietnamese\runs\trending_daily\extra_urls.json"`.
Có thể truyền cả `--report` và `--urls`. URL cấu trúc không hợp lệ vẫn xuất
trong báo cáo trạng thái; JSON sai schema sẽ fail trước khi tạo DB.

- Mặc định bỏ qua URL đã thành công hoặc lỗi, không tự lặp request mỗi lần chạy.
- `--retry-failed`: thử lại lỗi (trừ URL unsafe), giữ lịch sử; không vượt robots.
- `--refetch`: tải lại URL `html_fetched`, tạo lần fetch mới và lưu hash phiên bản.
- `status`: không truy cập mạng, không import; đọc DB read-only và xuất report.
- Exit 0: lượt đã xử lý và lưu báo cáo, **không phải mọi URL đều thành công**.
  Exit 2: config/input/storage/runtime failure; argparse usage error cũng exit 2.

## Artifacts (Git-ignored)

- `D:\AgentContentVietnamese\runs\trending_daily\sources.sqlite`: schema version 1
  riêng, không sửa `trends.sqlite`. URL queue, input/query associations, mọi lần
  fetch, HTTP status/redirect/request trace, robots policy, throttle/cooldown.
  Reject schema version chưa hỗ trợ; migration mới chỉ thêm khi cần ở bước B/C.
- `D:\AgentContentVietnamese\runs\trending_daily\raw_sources\<sha256>.html`:
  payload bytes sau giải nén, chưa decode/normalize text. Hash cùng nội dung
  được dùng chung file. Không tải ảnh/video/attachments. HTML chỉ lưu nội bộ;
  không commit/công khai toàn văn, cần xem điều kiện sử dụng và quyền tác giả.
- `D:\AgentContentVietnamese\runs\trending_daily\source_reports\latest.json`
  và `.md`: snapshot trạng thái, overwrite mỗi collect/status. JSON gồm nguồn
  URL, metadata RSS unverified, input hash, retrieval timestamp, final URL,
  selective headers, raw hash, bytes, lịch sử count, lỗi và robots provenance.
  Mọi lần fetch vẫn giữ trong SQLite; hai report atomic riêng, không transaction
  chung (chạy `status` để tái tạo nếu bị gián đoạn).

Thời điểm tải **không** phải ngày đăng/cập nhật, không chứng minh nội dung đã
tồn tại lúc cutoff report Trends. Không gán `published_at` từ RSS hoặc URL.

## Truy cập an toàn

- Chỉ HTTP(S), không credentials, chỉ port 80/443. Strip fragments/default ports;
  giữ query parameters/thứ tự/path để tránh gộp nhầm URL. Không tự tin canonical tag.
  Dot path segments (kể cả percent-encoded) bị từ chối để tránh lệch robots/path.
- Validate mọi DNS answer là IP global, chặn private/loopback/link-local,
  multicast/IPv6 transition; ghim socket vào numeric IP, kiểm tra peer IP.
  TLS dùng CA mặc định và hostname gốc/SNI; không tắt certificate validation.
- Không dùng proxy môi trường, cookies, token, đăng nhập hoặc đổi IP né chặn.
- Redirect thủ công tối đa 5, kiểm tra robots cho từng article target; không
  downgrade HTTPS → HTTP. Robots redirect cũng validate/pin mọi đích.
- Robots kiểm tra theo origin, cache 1 giờ trong lượt chạy (không dùng cache cũ
  giữa process); `404/410` là policy absent, `401/403` denied, network/5xx/
  malformed/HTML/unsupported policy là unknown và **không tải article**.
- Parser robots bảo thủ: agent-specific groups hợp nhất, longest matching rule,
  Allow thắng tie, `*` và `$`, percent-encoding, Crawl-delay. Request-rate và path
  không bắt đầu `/` chưa hỗ trợ: unknown, không đoán. Robots không thay giấy phép.
- Một request tại một thời điểm, tối thiểu 2 giây theo hostname (không phân biệt
  port/scheme); crawl-delay lớn hơn được giữ qua process trong DB. Các subdomain
  có gate riêng. Output OS lock dùng lại của collector; không chạy song song
  bằng nhiều output directory nếu muốn giữ một domain budget chung.
- Timeout socket 25s + elapsed budget đọc, tối đa 3 attempts; retry 408/429/
  500/502/503/504 và network failures; tôn trọng Retry-After (seconds/HTTP date).
  Cooldown persist SQLite; vượt 120s budget thì hoãn, không retry sớm.
- Body tối đa 5MB (robots 512KB), cả trước/sau gzip; reject encoding khác.
  Không đọc error/redirect body; không lưu Set-Cookie. DNS resolver OS không có
  total deadline riêng; socket timeout không bảo đảm wall-clock toàn lượt.
  Một attempt dùng IP public đầu tiên, retries resolve/check lại; chưa fallback
  qua tất cả IPv6/IPv4 answers nếu endpoint đầu không kết nối được.

## Trạng thái

`pending`, `html_fetched`, `unsafe_url`, `robots_denied`, `robots_unknown`,
`rate_limited`, `access_denied`, `network_error`, `http_error`, `redirect_error`,
`response_too_large`, `unsupported_encoding`, `unsupported_content`, `empty_response`.
Lỗi một nguồn không dừng lượt; lỗi storage dừng rõ ràng, không giả làm lỗi nguồn.
Process bị ngắt: URL chưa save vẫn pending và chạy lại tiếp tục; raw orphan
có thể còn nếu interruption xảy ra giữa atomic raw write và DB transaction.

## Kiểm tra

```powershell
python -B -X utf8 -m unittest discover -s "D:\AgentContentVietnamese\scripts" -p test_trend_sources.py -v
python -B -X utf8 -m unittest discover -s "D:\AgentContentVietnamese\scripts" -p test_collect_trends.py -v
```

Smoke ngày 2026-10-07 trên 32 URL/20 hostname: 18 HTML từ 13 hostname;
12 robots_unknown, 2 article HTTP 403. Mọi URL có trạng thái, không pending.
Chạy lại mặc định: 0 request. Đây không phải phép đo extraction accuracy hoặc
collector coverage nhiều ngày. Chưa chạy pilot 2–3 ngày/scheduled task.

## Tiếp theo

Checkpoint B: xác định main article text/title/authors/publication/update dates,
phát hiện challenge/login/JS/poor extraction, chia đoạn có source-version IDs.
Checkpoint C: đề xuất nhóm sự kiện + evidence packages, người dùng duyệt mọi
hồ sơ với audit history; chỉ gói đã duyệt mới đi vào bước viết. Chưa triển khai
hai checkpoint đó, chưa tự động approve, chưa train SFT hay publish.