# Thu thập và trích xuất nguồn — checkpoints A/B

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

- `D:\AgentContentVietnamese\runs\trending_daily\sources.sqlite`: schema version 1 hoặc 2
  riêng, không sửa `trends.sqlite`. URL queue, input/query associations, mọi lần
  fetch, HTTP status/redirect/request trace, robots policy, throttle/cooldown.
  Reject schema version chưa hỗ trợ; lệnh extraction migrate lên v2 có backup.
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

## Trích xuất offline — checkpoint B

```powershell
python -B -X utf8 "D:\AgentContentVietnamese\scripts\extract_trend_article.py" extract --max-fetches 50
python -B -X utf8 "D:\AgentContentVietnamese\scripts\extract_trend_article.py" status
python -B -X utf8 -m unittest discover -s "D:\AgentContentVietnamese\scripts" -p test_trend_articles.py -v
```

Chỉ đọc HTML đã lưu; không gọi mạng, API hay model. `--output` phải là thư mục
collector chứa `sources.sqlite` và `raw_sources`. Mặc định 50 successful fetch
records/lượt, `--max-fetches` 1..1000; tiếp tục bằng lệnh `extract`. Xử lý lịch sử
fetch thành công, không chỉ URL hiện đang thành công. Không đụng `trends.sqlite`.

- Lần đầu: SQLite backup tại `D:\AgentContentVietnamese\runs\trending_daily\backups\sources-v1-<id>.sqlite`,
  kiểm integrity trước migration v1→v2 trong transaction. Backup lỗi thì không
  migrate; migration lỗi thì rollback. Collector vẫn đọc/ghi được v2, không hạ
  schema. Không chạy binary collector cũ chỉ hỗ trợ v1 trên DB v2.
- V2 thêm `article_versions`, `article_paragraphs`, `article_extractions`. Mỗi
  extraction record liên kết fetch gốc, lưu thời điểm xử lý/lỗi; không sửa lịch
  sử retrieval. Cùng URL ID/raw SHA-256/content-type/extractor version dùng chung
  article version; content-type là một phần identity vì có thể đổi charset.
  Mọi fetch vẫn có link riêng. Nội dung mới hoặc extractor mới tạo version mới.
- Article IDs hash identity trong DB hiện tại; paragraph IDs `<article-id>-P0001`
  theo ordinal, có DOM path/kind và SHA-256 của **UTF-8 normalized text**. Ordinal
  thay đổi giữa article versions không có nghĩa cùng paragraph. Application không
  sửa version cũ; output khác cùng identity sẽ abort và yêu cầu version bump.
- Parser stdlib bảo thủ chọn vùng `articleBody`, class/ID nội dung rõ hoặc
  `<article>` không phải danh sách cards; không fallback toàn trang/JSON-LD body.
  Bỏ navigation, script, hidden, related widgets, linked teasers và các khối ảnh
  có marker. Bảng giữ từng hàng `cell | cell` (cần đọc header/đơn vị đi kèm).
- Metadata chỉ là candidates: title được chọn có provenance, authors/language,
  publication/update raw values + DOM/JSON-LD provenance, precision, timezone,
  normalized UTC khi biết offset. Giữ conflicts, không đoán timezone hoặc thay
  ngày đăng bằng RSS/retrieval date. Metadata thiếu vẫn là thiếu.
- `article_candidate`: vùng body đủ dài/có paragraph/title, **chưa xác minh, chưa
  duyệt**. `poor_extraction`: body không rõ/ngắn, encoding không chắc hoặc các
  vùng body cạnh tranh. `blocked_content`: tín hiệu challenge/login/paywall hoặc
  JSON-LD article `isAccessibleForFree=false`, không lấy body. `extraction_error`:
  raw missing/corrupt/oversize/parser limit; `no_html`: chưa có successful fetch.
- Mặc định không lặp extraction cũ hoặc lỗi; `--retry-errors` thử lại lỗi sau
  khi khắc phục raw, giữ các attempts cũ. Đổi extractor version tự xử lý lại
  successful fetches và giữ old versions. Không tự retry poor/blocked cùng version.
- Shared OS output lock với collector. Storage errors abort; DB commit rồi report
  fail thì chạy `status` để tái tạo. `status` đọc DB read-only, không migrate.
  JSON/Markdown atomic **riêng từng file**, không phải atomic pair.

Reports nội bộ, Git-ignored:
`D:\AgentContentVietnamese\runs\trending_daily\article_reports\latest.json` và
`D:\AgentContentVietnamese\runs\trending_daily\article_reports\latest.md`.
JSON giữ mọi versions/fetch links, Markdown hiển thị version extractor hiện tại
của latest successful fetch từng nguồn. Source current status vẫn hiển thị riêng:
bài lịch sử không được giả là retrieval mới. Không commit/public toàn văn.

### Giới hạn và kiểm tra thực tế

Smoke offline 2026-10-07 (`article-3`): 18 HTML → **16 candidates, 2 poor_extraction**
(eva.vn không có vùng đủ rõ sau filtering cards). 14 URL không có HTML vẫn giữ
12 robots_unknown/2 access_denied; không bypass. Rerun 0 processing. SQLite
integrity=ok, 77 fetch records và các bảng source cũ khớp backup.

Đối chiếu nội dung/DOM trên hơn 10 bài, hơn 5 hostname; đã loại related widgets
Vietnambiz/24h, ghép fragmented body Vietnam.vn và giữ quan hệ cells của bảng.
Đây là kiểm tra mẫu, **không** benchmark accuracy tổng quát hoặc xác minh claims.

Parser không render JS hay CSS ngoài; heuristics không phát hiện được mọi access
wall hoặc lỗi HTML. Lead ngoài body có thể thiếu. Captions/bylines không có
marker đôi khi còn là paragraph; embedded content không có marker có thể còn
sót. Ví dụ Vietbao còn dòng tên tác giả/caption, Baothanhhoa còn caption và chữ ký;
phải loại/đánh giá khi xây evidence, không coi mọi paragraph là factual claim.
Table row không độc lập khỏi header. Date conflict/invalid JSON-LD vẫn báo rõ.
Không tải video/ảnh, không suy thông tin từ nội dung không trích xuất được.

## Tiếp theo

Checkpoint C chưa triển khai: nhóm sự kiện + evidence packages, người dùng duyệt
mọi hồ sơ với audit history; chỉ gói đã duyệt mới đi vào bước viết. Extraction
không tạo quyết định approve. Chưa gọi API, train SFT, lập lịch hoặc publish.