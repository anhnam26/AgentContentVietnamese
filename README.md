# AgentContentVietnamese: agent làm video tin tức chạy trên máy cá nhân

Một **agent harness** (vòng lặp agent + hệ thống tool) giống cách Claude Code, Codex hay Gemini CLI vận hành, nhưng dựng quanh một LLM mã nguồn mở đủ nhỏ để chạy trên máy cá nhân. Mặc định là `qwen3:4b-instruct` qua Ollama, chạy được trên RTX 4060 8GB.

Chương trình làm trọn một video TikTok tin tức theo hồ sơ kênh của người dùng:

1. Lấy xu hướng Google Trends và chọn chủ đề hợp với kênh.
2. Tự tìm báo, đọc bài, ghi chú có trích dẫn tới từng đoạn nguồn.
3. Viết kịch bản lời đọc; mọi câu phải có mã đoạn nguồn.
4. Kiểm chứng từng câu với nguồn, viết lại hoặc bỏ câu sai.
5. Đọc bằng giọng tiếng Việt, làm phụ đề và dựng video dọc 1080×1920.
6. Xuất gói đăng bài, hoặc gửi lên TikTok qua Content Posting API.

Không fine-tune, không gọi API trả phí. Đổi model bằng một dòng cấu hình.

**Mục lục:** [Chạy nhanh](#chạy-nhanh-trên-máy-mới) · [Trong gói có gì](#trong-gói-có-gì) · [Giao diện web](#giao-diện-web) · [Dòng lệnh](#dòng-lệnh) · [Tùy chỉnh](#tùy-chỉnh) · [Đăng TikTok](#đăng-tiktok) · [Xử lý sự cố](#xử-lý-sự-cố) · [Kiến trúc](#kiến-trúc) · [An toàn & bảo mật](#cơ-chế-an-toàn-và-bảo-mật) · [Đánh giá](#đánh-giá) · [Kho báo](#kho-báo-offline-search_archive) · [Kiểm thử](#kiểm-thử) · [Demo](#báo-cáo-và-demo)

## Chạy nhanh trên máy mới

1. **Giải nén** toàn bộ file zip vào một thư mục. Không chạy trực tiếp từ trong file zip.
2. Mở **`UI.cmd`**. Lần đầu nó tự gọi `SETUP.cmd` để cài đặt, sau đó mở trình duyệt ở http://127.0.0.1:8765.
3. Nhập một chủ đề, ví dụ "giá vàng hôm nay", rồi bấm **Chạy**. Một video mất khoảng 5–15 phút trên RTX 4060. Không muốn chờ thì mở tab **Kết quả** để xem các video mẫu có sẵn.

| File | Việc làm |
|---|---|
| `SETUP.cmd` | Cài đặt. Chạy lại được nhiều lần, ví dụ khi lần trước lỗi mạng |
| `UI.cmd` | Bật giao diện; đã bật sẵn thì chỉ mở lại trình duyệt |
| `UI_STOP.cmd` | Tắt giao diện; `UI_STOP.cmd --force` tắt cả khi agent đang chạy |

`SETUP.cmd` làm 4 việc:

1. Tìm Python 3.11 trở lên. Nếu chưa có, hỏi để cài bằng winget.
2. Tạo môi trường riêng `.venv` trong thư mục dự án và cài `requirements.txt`. Không đụng tới Python chung của máy.
3. Chạy bộ kiểm thử tự động.
4. Tìm Ollama (chưa có thì hỏi để cài) và tải model `qwen3:4b-instruct`, khoảng 2,5 GB.

### Yêu cầu

| | Cần có |
|---|---|
| Hệ điều hành | Windows 10/11 64-bit (đã thử trên Windows 11) |
| GPU | NVIDIA 8 GB VRAM như RTX 4060. Không có GPU thì Ollama chạy bằng CPU, chậm hơn nhiều; nên đổi sang `qwen3:1.7b` |
| Ổ đĩa trống | Khoảng 6 GB, gồm gói này, thư viện, Ollama và model |
| Internet | Cần khi cài đặt, tìm báo, tạo giọng đọc (Microsoft Edge TTS, miễn phí) và đăng TikTok. Xem kết quả có sẵn thì không cần |

Không cần cài ffmpeg riêng: nó đi kèm gói `imageio-ffmpeg`.

### Cài đặt từ Git (cho lập trình viên)

Nếu clone trực tiếp từ repository thay vì dùng file zip bàn giao:

```powershell
git clone https://github.com/anhnam26/AgentContentVietnamese.git
cd AgentContentVietnamese
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m unittest discover -s tests -t .
```

Sau đó cài Ollama và tải model mặc định (`ollama pull qwen3:4b-instruct`), hoặc chạy `SETUP.cmd` để tự động thực hiện các bước trên. Khi chạy từ repo Git (không có sẵn `data/archive.sqlite` và `models/agentcontent-110m/`), hệ thống vẫn hoạt động bình thường với tìm kiếm web trực tuyến.

## Trong gói có gì

| Đường dẫn | Nội dung | Có trên git |
|---|---|---|
| `agentcontent/` | Mã nguồn | Có |
| `configs/` | `profile.toml` (hồ sơ kênh), `agent.toml` (model và harness) | Có |
| `tests/` | Kiểm thử tự động | Có |
| `requirements.txt`, `requirements-optional.txt` | Thư viện bắt buộc; thư viện chỉ cần cho model 110M và tạo lại kho báo | Có |
| `.env.example` | Mẫu khai báo khóa TikTok | Có |
| `runs/` | Kết quả chạy và đánh giá mẫu dùng trong báo cáo | Không |
| `data/archive.sqlite` | Kho báo offline | Không |
| `data/eval_tasks/` | Bộ task đánh giá | Không |
| `models/agentcontent-110m/` | Model 110M nhóm tự huấn luyện, dùng làm baseline | Không |
| `docs/` | Báo cáo cuối kỳ (PDF/Word), hình minh họa (`docs/images/`), slide và kịch bản thuyết trình (`docs/presentation/`) | Không |
| `videos/` | Bản sao các video đã tạo, đặt tên theo ngày và chủ đề để xem nhanh; bản gốc nằm trong `runs/agent/` | Không |
| `dist/` | File zip bàn giao | Không |

Phần "Không" chỉ có trong file zip bàn giao, vì quá lớn hoặc chứa trích đoạn báo. Chương trình vẫn chạy khi thiếu chúng.

Gói không chứa khóa hay token TikTok. Mỗi người dùng tự kết nối tài khoản của mình, xem [Đăng TikTok](#đăng-tiktok).

## Giao diện web

- **Bảng điều khiển**: trạng thái model, kết nối TikTok, kho báo và hồ sơ kênh; ô chạy agent (chủ đề, số chủ đề, dừng sau phase); thanh tiến độ 6 phase và nhật ký trực tiếp của agent.
- **Kết quả**: từng lượt chạy và từng chủ đề, gồm video, caption, hashtag, kịch bản đã kiểm chứng (bấm mã nguồn để xem đoạn báo gốc), các lỗi mà bước kiểm chứng đã sửa, ghi chú, danh sách nguồn, transcript từng bước và nút đăng TikTok.
- **Trò chuyện**: hỏi đáp tự do với agent và các tool.
- **Đánh giá**: bảng và biểu đồ của các lần `eval`.
- **Cấu hình**: sửa `profile.toml`; nội dung được kiểm tra hợp lệ trước khi lưu.

**Xin phép trước khi đăng.** Khi agent muốn gọi `publish_tiktok`, trang hiện hộp thoại với đầy đủ tham số. Bấm "Từ chối", hoặc không trả lời trong 10 phút, thì agent chỉ xuất file.

**Tắt.** Dùng nút **⏻ Tắt** ở góc phải trang, `UI_STOP.cmd`, Ctrl+C hoặc đóng cửa sổ của `UI.cmd`. Nếu agent đang chạy, trang hỏi lại trước khi tắt. Các phase đã xong vẫn được lưu và chạy tiếp được bằng `run --run-id`.

Mỗi lần chỉ chạy một việc vì cả hệ thống dùng chung một GPU. Máy chủ chỉ phục vụ máy này: nó chỉ nhận yêu cầu có Host là `127.0.0.1` hoặc `localhost`. Yêu cầu thay đổi dữ liệu phải có header riêng và nội dung JSON, nên trang web khác không điều khiển được agent qua trình duyệt.

## Dòng lệnh

Mọi việc trên giao diện đều làm được bằng dòng lệnh. Mở terminal trong thư mục dự án và kích hoạt môi trường trước: `.venv\Scripts\activate.bat` (Command Prompt) hoặc `.venv\Scripts\Activate.ps1` (PowerShell).

| Lệnh | Việc làm |
|---|---|
| `python -m agentcontent run` | Chạy trọn quy trình theo `configs/profile.toml` |
| `python -m agentcontent run --topic "giá vàng"` | Bỏ qua bước chọn trend, làm luôn chủ đề này |
| `python -m agentcontent run --run-id <id>` | Chạy tiếp một run bị dừng: phase nào xong rồi thì bỏ qua |
| `python -m agentcontent run --run-id <id> --from write` | Làm lại từ một phase |
| `python -m agentcontent run --until verify` | Dừng sau một phase |
| `python -m agentcontent chat` | Trò chuyện với agent |
| `python -m agentcontent replay <id>` | Xem lại từng bước model và tool của một run |
| `python -m agentcontent tiktok-login` | Kết nối tài khoản TikTok |
| `python -m agentcontent index-archive [--source <path\|hf>] [--limit N]` | Tạo lại kho báo offline (mặc định `--limit 50000`) |
| `python -m agentcontent eval [--models M1 M2] [--judge M] [--baseline]` | So sánh các model trên cùng bằng chứng (mặc định dùng model trong `agent.toml`) |
| `python -m agentcontent eval --snapshot <run-id>` | Đóng băng bằng chứng của một run đã xong research thành task đánh giá |
| `python -m agentcontent ui [--port 8766] [--no-browser]` | Bật giao diện, có thể đổi cổng |
| `python -m agentcontent ui --stop [--force]` | Tắt giao diện |

Các phase theo thứ tự: `discover`, `research`, `write`, `verify`, `produce`, `publish`.

Kết quả mỗi run nằm trong `runs/agent/<run-id>/`:

- `transcript.jsonl`: mọi lượt model, tool call, token và độ trễ;
- `topics.json`, `summary.json`: các chủ đề đã chọn và kết quả từng chủ đề;
- `topic-N/`: `sources.json`, `notes.json`, `research.json`, `script.json`, `verified.json`, `voice.mp3`, `subs.srt`, `video.mp4`, `publish.json`;
- `topic-N/export/`: `video.mp4`, `caption.txt` và `sources.md`, sẵn để đăng.

## Tùy chỉnh

- **Hồ sơ kênh** (`configs/profile.toml`): ngách, chủ đề cấm, giọng văn, thời lượng, số nguồn tối thiểu, giọng đọc, chế độ đăng. Sửa được trong tab Cấu hình.
- **Đổi model** (`configs/agent.toml`): sửa `[model] name`, ví dụ `qwen3:1.7b` (nhẹ hơn) hoặc `qwen3:8b`; model chưa có sẽ tự tải khi chạy. Với llama.cpp server hoặc LM Studio thì đặt `provider = "openai"` và `base_url`. Model không có tool calling native thì đặt `tool_mode = "prompt"`.
- **Lời nhắc của agent**: sửa các file Markdown trong `agentcontent/playbooks/`.
- **Thêm tool**: viết hàm `fn(ctx, ...)` trong `agentcontent/tools/`, đăng ký bằng `registry.tool(name, mô tả, json_schema, side_effect=...)` trong hàm `register`, rồi gọi `register` trong `tools/__init__.py`.

### Tham chiếu cấu hình

Mọi khóa không hợp lệ trong `agent.toml` và `profile.toml` đều bị `agentcontent/config.py` từ chối sớm để tránh gõ nhầm tên khóa.

**`configs/agent.toml`** (khóa chính và giá trị mặc định trong mã nguồn):

| Mục | Khóa | Mặc định | Ý nghĩa |
|---|---|---|---|
| `[model]` | `provider` | `"ollama"` | `ollama` hoặc `openai` (llama.cpp server, LM Studio, vLLM) |
| `[model]` | `name` | `"qwen3:4b-instruct"` | Tên model dùng cho agent và giám khảo mặc định |
| `[model]` | `base_url` | `"http://127.0.0.1:11434"` | Endpoint server model (với `openai`, ví dụ `http://127.0.0.1:8080/v1`) |
| `[model]` | `api_key` | `""` | Khóa API tùy chọn cho server OpenAI-compatible |
| `[model]` | `num_ctx` | `16384` | Kích thước cửa sổ ngữ cảnh (giảm xuống nếu thiếu VRAM) |
| `[model]` | `temperature`, `max_tokens` | `0.3`, `2048` | Độ ngẫu nhiên và giới hạn token sinh ra mỗi lượt |
| `[model]` | `think` | `false` | Bật/tắt chế độ suy luận dài ở các model hỗ trợ thinking |
| `[model]` | `tool_mode` | `"native"` | `native` (tool calling chuẩn) hoặc `prompt` (parse `<tool_call>`) |
| `[model]` | `timeout_seconds` | `300.0` | Thời gian chờ tối đa cho một lượt gọi model |
| `[harness]` | `max_steps` | `24` | Số lượt model tối đa trong một phase |
| `[harness]` | `max_observation_chars` | `4000` | Cắt kết quả tool vượt ngưỡng; bản đầy đủ vẫn lưu trong run |
| `[harness]` | `keep_recent_tool_results` | `6` | Số kết quả tool gần nhất giữ nguyên trước khi nén lịch sử |
| `[harness]` | `time_budget_seconds` | `1200.0` | Ngân sách thời gian tối đa cho một phiên chạy |
| `[harness]` | `max_retries` | `2` | Số lần cho model tự sửa tool call sai schema |
| `[paths]` | `runs`, `archive_db`, `baseline_model`, `eval_tasks`, `eval_runs` | `runs/agent`, `data/archive.sqlite`, `models/agentcontent-110m`, `data/eval_tasks`, `runs/eval` | Đường dẫn tương đối theo thư mục gốc dự án hoặc đường dẫn tuyệt đối |

**`configs/profile.toml`** (một số khóa tùy chọn có giá trị mặc định trong `CreatorProfile` kể cả khi không ghi trong file mẫu):

| Mục | Khóa đáng chú ý | Mặc định / Ràng buộc |
|---|---|---|
| `[content]` | `min_seconds`, `max_seconds` | `45`–`90` (bắt buộc thỏa `10 <= min_seconds <= max_seconds <= 600`) |
| `[content]` | `min_sources`, `min_domains`, `topics_per_run` | `3` nguồn, `2` tên miền báo khác nhau, `1` chủ đề mỗi lượt |
| `[voice]` | `engine`, `voice`, `rate` | `edge`, `vi-VN-HoaiMyNeural` (hoặc `vi-VN-NamMinhNeural`), `+5%` trong file mẫu (`+0%` ở dataclass) |
| `[video]` | `width`, `height`, `fps`, `font`, `background_music` | `1080×1920`, `30` fps; để trống `font` sẽ tự tìm font có dấu tiếng Việt |
| `[publish]` | `mode` | `draft` trong file mẫu (`export` \| `draft` \| `auto`) |
| `[publish]` | `privacy_level`, `ai_generated_label` | `SELF_ONLY`, `true` (dùng khi `mode = "auto"`) |
| `[publish]` | `disable_comment`, `disable_duet`, `disable_stitch` | `false` |

## Đăng TikTok

`[publish] mode` trong profile:

- `export`: chỉ xuất `topic-N/export/`.
- `draft` (mặc định): tải video vào hộp nháp TikTok của tài khoản (scope `video.upload`). Chủ tài khoản bấm thông báo trong app để đăng. Mỗi lần gửi đều cần người dùng cho phép, qua hộp thoại trên giao diện web hoặc câu hỏi `y/N` trong terminal. Lần chạy không có người trả lời sẽ chỉ xuất file.
- `auto`: đăng trực tiếp (scope `video.publish`). Quyền riêng tư lấy từ `privacy_level`, mặc định `SELF_ONLY`. Ứng dụng TikTok chưa qua audit chỉ được đăng ở chế độ riêng tư. Video được gắn nhãn nội dung do AI tạo (`ai_generated_label = true`).

Kết nối kênh một lần:

1. Trên developers.tiktok.com, app cần có Login Kit và Content Posting API (bật Direct Post nếu dùng `auto`), các scope `user.info.basic`, `video.upload`, `video.publish`, và Redirect URI kiểu Desktop `http://127.0.0.1:3455/callback/`. App chưa audit thì dùng Sandbox và thêm tài khoản TikTok của mình vào Target users.
2. Sao chép `.env.example` thành `.env`, ghi `Client_key = ...` và `Client secret = ...` vào đó (hoặc đặt `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`).
3. Bấm kết nối ở thẻ TikTok trên Bảng điều khiển, hoặc chạy `python -m agentcontent tiktok-login`, rồi bấm Authorize trong trình duyệt.

Token lưu ở `~/.agentcontent/tiktok_token.json`, ngoài repo. Access token sống 2 giờ và được làm mới tự động trước mỗi lần đăng; refresh token sống lâu hơn nhiều (TikTok hiện cấp 365 ngày), hết hạn thì chạy lại lệnh trên. Biến môi trường `TIKTOK_ACCESS_TOKEN` (nếu có) được ưu tiên. Thiếu token hoặc API báo lỗi thì video vẫn được xuất local và lý do được ghi vào `publish.json`.

## Xử lý sự cố

| Hiện tượng | Cách xử lý |
|---|---|
| `SETUP.cmd` báo chưa có Python sau khi vừa cài | Đóng cửa sổ, mở lại `SETUP.cmd` |
| `SETUP.cmd` lỗi khi cài thư viện | Kiểm tra Internet hoặc proxy rồi chạy lại. Vẫn lỗi thì xóa thư mục `.venv` và chạy lại |
| Windows SmartScreen chặn file `.cmd` | Bấm "More info" → "Run anyway", hoặc trước khi giải nén: chuột phải file zip → Properties → Unblock |
| Thẻ model báo không kết nối được | Mở ứng dụng Ollama, đợi biểu tượng ở khay hệ thống rồi tải lại trang |
| Thẻ model báo chưa có model | Chạy `SETUP.cmd`, hoặc `ollama pull qwen3:4b-instruct` |
| Cổng 8765 đang bận | `UI.cmd --port 8766`; tắt bằng `UI_STOP.cmd --port 8766` |
| Agent rất chậm hoặc hết thời gian chờ | Máy đang chạy bằng CPU hoặc thiếu VRAM: đổi sang `qwen3:1.7b`, giảm `num_ctx` trong `configs/agent.toml`, đóng ứng dụng dùng GPU |
| Chủ đề dừng ở research | Chủ đề ít báo đưa tin nên không đủ nguồn. Chọn chủ đề khác, hoặc giảm `min_sources`, `min_domains` trong hồ sơ |
| Bước giọng đọc lâu hoặc lỗi | Edge TTS cần Internet và đôi khi chập chờn; chương trình tự thử lại. Nếu vẫn lỗi thì đợi ít phút rồi chạy `run --run-id <id> --from produce` |
| TikTok báo hết hạn hoặc thiếu token | Kết nối lại tài khoản. Video vẫn có sẵn trong `topic-N/export/` |

## Kiến trúc

```
configs/profile.toml (hồ sơ kênh)    configs/agent.toml (model + harness)
            │                                   │
            ▼                                   ▼
  Workflow theo phase ───► Agent loop ───► Model adapter (Ollama / OpenAI-compatible)
  discover → research          │
  → write → verify             ▼
  → produce → publish     Tool registry + kiểm tra schema + permission gate
                          google_trends · web_search · fetch_url · search_archive
                          save_note · read_notes · verify_claims
                          text_to_speech · make_video · publish_tiktok
```

| Thư mục | Nội dung |
|---|---|
| `agentcontent/llm/` | Adapter Ollama (`/api/chat` có `tools`, `format` JSON schema, `think`) và OpenAI-compatible (llama.cpp server, LM Studio, vLLM). Model không có tool calling native thì harness đọc khối `<tool_call>{json}</tool_call>` trong văn bản. |
| `agentcontent/harness/` | Vòng lặp agent, registry tool, kiểm tra và ép kiểu tham số, quyền theo mức tác động (read/write/external), cắt và nén context, transcript. |
| `agentcontent/tools/` | Các tool. Mỗi tool là một hàm Python và một JSON schema. |
| `agentcontent/playbooks/` | System prompt của từng phase dạng Markdown. Sửa playbook không cần sửa code. |
| `agentcontent/workflow.py` | Điều phối phase và điều kiện qua phase. |
| `agentcontent/media/` | TTS, phụ đề và dựng video. |
| `agentcontent/evaluation.py`, `agentcontent/baseline.py` | Đánh giá model và baseline 110M. |
| `agentcontent/ui/` | Giao diện web: máy chủ HTTP thư viện chuẩn, quản lý việc chạy nền, trang HTML/JS/CSS. |

### Những gì harness làm để model 4B chạy ổn

Model nhỏ dễ lạc khi chạy tự do. Các cơ chế dưới đây đều được thêm sau khi chạy thật với Qwen và thấy nó hỏng ở đâu.

- **Chuyển phase do code quyết định.** Trong một phase agent tự chọn tool, nhưng chỉ qua phase khi đầu ra đạt điều kiện, ví dụ research cần đủ ghi chú, đủ số nguồn và số trang báo khác nhau. Lỗi được gửi lại cho model sửa.
- **Bằng chứng có mã đoạn.** Mỗi trang đọc được nhận mã S1, S2…, mỗi đoạn có mã S1-P2. Ghi chú và câu kịch bản phải trích mã đoạn. `save_note` từ chối ghi chú không bám sát đoạn nguồn hoặc có số không có trong nguồn, và chỉ ra đoạn nào chứa con số đó.
- **Kiểm chứng hai lớp.** Lớp đầu kiểm tra tĩnh: trùng từ và số liệu. Lớp sau dùng model làm giám khảo với JSON schema, chấm từng câu một và phải chép nguyên văn cụm từ trong nguồn trước khi kết luận. Khi chấm cả kịch bản trong một lần, model 4B bác cả câu đúng dựa trên "hiểu biết" ngoài nguồn. Câu sai được viết lại tối đa 2 vòng; vòng viết lại chỉ sửa hoặc bỏ câu sai, không được thêm dữ kiện để bù độ dài. Cuối cùng giữ phiên bản còn nhiều lời đọc đã kiểm chứng nhất và bỏ các câu còn sai.
- **Dùng ràng buộc giải mã thay cho lời dặn.** Phase write không dùng vòng tool mà yêu cầu JSON đúng schema kịch bản (`format` của Ollama). Model 4B tuân theo ràng buộc này tốt hơn nhiều so với lời dặn "hãy gọi finish".
- **Chấp nhận JSON in ra thành văn bản.** Nếu model in kết quả cuối ra văn bản thay vì gọi `finish`, harness vẫn nhận khi kết quả qua schema và validator.
- **Tránh lặp vô ích.** URL đã lỗi không được tải lại và được đánh dấu trong kết quả tìm kiếm. Trang chủ không được tính là bài báo. Kết quả tìm kiếm không chứa từ khóa nào của truy vấn bị loại. Ghi chú bị từ chối y hệt lần trước thì nhận lời nhắc chuyển hướng.
- **Tiết kiệm context.** Kết quả tool dài bị cắt, bản đầy đủ lưu trong run. Kết quả tool cũ được nén lại.
- **An toàn khi đọc web.** Chặn IP nội bộ, giới hạn dung lượng và thời gian tải. Nội dung trang web được coi là dữ liệu, không phải mệnh lệnh.
- **Quyền.** Tool có tác động ra ngoài (đăng TikTok) cần người dùng xác nhận, hoặc profile đặt `mode = "auto"`.

## Cơ chế an toàn và bảo mật

Các lớp phòng vệ dưới đây được cài trực tiếp trong mã nguồn thay vì chỉ nhắc trong prompt:

| Lớp | Module | Cơ chế thực thi |
|---|---|---|
| Chống SSRF & đọc web an toàn | `agentcontent/web.py` | Chỉ chấp nhận HTTP/HTTPS cổng chuẩn (`80`/`443`), không cho phép thông tin đăng nhập trong URL; phân giải DNS và chặn IP nội bộ, loopback (`127.0.0.1`, `::1`), link-local (`169.254.169.254`), multicast, IPv4-mapped IPv6 và địa chỉ chuyển tiếp 6to4/Teredo. Tối đa 4 chuyển hướng (5 yêu cầu), chặn hạ cấp HTTPS → HTTP, giới hạn 3 MB / 12 giây, tuân thủ `robots.txt` (từ chối `Crawl-delay > 8s`) và chặn khai báo `<!DOCTYPE` / `<!ENTITY` / byte NUL trong RSS. |
| Cổng phân quyền tool | `agentcontent/harness/permissions.py` | Chia tool thành 3 mức `read`, `write` (chỉ trong thư mục run) và `external`. Tool mức `external` như `publish_tiktok` bị chặn mặc định khi không có người xác nhận hoặc khi chưa bật `mode = "auto"`; `console_approver` in đầy đủ tham số dạng JSON trước khi hỏi `[y/N]`. |
| Bảo vệ giao diện web local | `agentcontent/ui/server.py` | Chỉ lắng nghe trên `127.0.0.1`, kiểm tra header `Host` phải là `127.0.0.1` hoặc `localhost`. Mọi yêu cầu thay đổi trạng thái yêu cầu header `X-Requested-With: agentcontent` cùng thân JSON (giới hạn 256 KB) và phản hồi kèm `Content-Security-Policy` chặt (`frame-ancestors 'none'`, `object-src 'none'`), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`. |
| Bảo vệ thông tin xác thực TikTok | `agentcontent/tiktok_auth.py` | Dùng OAuth 2 kèm PKCE (SHA-256 hex) qua callback local `127.0.0.1:3455`. Khóa app nằm trong `.env` (đã loại khỏi git), còn token lưu tại `~/.agentcontent/tiktok_token.json` ngoài thư mục repo với quyền chỉ chủ sở hữu đọc/ghi. |

## Đánh giá

```
python -m agentcontent eval --snapshot <run-id>         # lưu chủ đề đã nghiên cứu thành task (data/eval_tasks/)
python -m agentcontent eval --models qwen3:4b-instruct qwen3:1.7b --baseline
```

Thêm `--baseline` thì cần cài thư viện phụ trước: `pip install -r requirements-optional.txt`.

- Mỗi model chạy write + verify trên cùng bằng chứng đã đóng băng, không có mạng, lần lượt từng model để vừa GPU 8GB.
- Sau khi tất cả chạy xong, một model giám khảo chung chấm mọi kịch bản.
- Bảng kết quả ghi vào `runs/eval/<id>/report.md` và `report.json`, gồm:
  - tỉ lệ hoàn thành;
  - số bước, số output sai định dạng, token, thời gian;
  - số lỗi ở bản nháp đầu;
  - tỉ lệ câu qua kiểm tra tĩnh và tỉ lệ câu được giám khảo xác nhận.

Model 110M (`models/agentcontent-110m`) là model nền tảng nhóm tự huấn luyện. Nó không làm theo chỉ dẫn và không gọi tool được. Trong đánh giá, nó viết tiếp một đoạn mở đầu dạng bản tin dựng từ cùng ghi chú; mỗi câu nó viết được gắn với đoạn nguồn khớp nhất rồi chấm bằng cùng tiêu chí. Đây là cơ sở để so sánh hướng "tự huấn luyện model" với hướng "harness quanh model mở".

Task chứa trích đoạn bài báo nên được để trong `data/` và không đưa lên git.

## Kho báo offline (`search_archive`)

Corpus báo chí nhóm đã thu thập để huấn luyện model 110M (Hugging Face `anhnam26/AgentContentVietnamese-data`) được dùng lại làm kho tri thức offline.

Gói bàn giao đã có sẵn `data/archive.sqlite`. Chỉ khi muốn tạo lại hoặc dùng dữ liệu khác mới cần `pip install -r requirements-optional.txt` và một trong các lệnh sau:

```
python -m agentcontent index-archive              # tải 2 shard (~92.000 bài), đánh chỉ mục mặc định 50.000 bài vào data/archive.sqlite
python -m agentcontent index-archive --limit 92000 # đánh chỉ mục đủ cả 2 shard (~92.000 bài)
python -m agentcontent index-archive --limit 46000 # 1 shard, khoảng 280 MB, mất khoảng 15 giây
python -m agentcontent index-archive --source D:\du-lieu\parquet
```

Kho dùng SQLite FTS5 và tìm được khi gõ không dấu, kể cả `đ` gõ thành `d`. Khi có file chỉ mục, tool `search_archive` tự bật. Bài trong kho là bài cũ, không có ngày đăng, nên agent chỉ dùng chúng cho bối cảnh, không dùng làm tin mới.

## Kiểm thử

Chạy toàn bộ bộ kiểm thử tự động (dùng model và mạng giả nên không cần GPU, Ollama hay Internet):

```powershell
python -m unittest discover -s tests -t .
```

Đo độ phủ mã nguồn (cần cài `coverage`) và kiểm tra lỗi tĩnh với Ruff (cần cài `ruff`):

```powershell
coverage run --source=agentcontent -m unittest discover -s tests -t .
coverage report --fail-under=70
ruff check --select E4,E7,E9,F agentcontent tests
```

Các nhóm kiểm thử chính trong `tests/`:

- `test_harness.py`, `test_llm.py`, `test_workflow.py`: vòng lặp agent, tool registry, cắt/nén context, parser tool call, điều phối 6 phase và kiểm chứng hai lớp.
- `test_web.py`, `test_research_tools.py`, `test_archive.py`: chặn SSRF, giới hạn redirect/HTTPS downgrade, `robots.txt`, lọc RSS/HTML, tìm kiếm báo và kho FTS5 offline.
- `test_config.py`, `test_cli.py`, `test_evaluation.py`: kiểm tra hợp lệ file TOML, các lệnh CLI và quy trình đánh giá đa model.
- `test_media.py`, `test_publish.py`, `test_tiktok_auth.py`, `test_ui.py`: chia phụ đề, xuất gói đăng bài, OAuth PKCE TikTok và máy chủ web UI local (Host/CSRF/CSP/duyệt đăng).

## Báo cáo và demo

- Báo cáo cuối kỳ (tiếng Anh, bản nộp): `docs/Group22_PoseAI_Report.pdf` và bản Word `docs/Group22_PoseAI_Report.docx`, nộp kèm file zip bàn giao. Thư mục `docs/` (báo cáo, hình minh họa trong `docs/images/`, slide và kịch bản thuyết trình tiếng Anh/tiếng Việt trong `docs/presentation/`) không đưa lên git.
- Kịch bản demo khoảng 10 phút:
  1. Chạy `UI.cmd`.
  2. Ở tab Bảng điều khiển, chỉ ra trạng thái model, TikTok và kho báo.
  3. Nhập một chủ đề, ví dụ "giá vàng hôm nay", chọn dừng sau phase verify cho nhanh, rồi bấm Chạy. Trong lúc chờ, theo dõi nhật ký: agent tự gọi `web_search`, `fetch_url`, `save_note`.
  4. Ở tab Kết quả, mở một run đã xong. Xem video, bấm mã nguồn trên từng câu để đối chiếu đoạn báo gốc, mở phần "Kiểm chứng đã phát hiện và sửa".
  5. Bấm "Đăng lên TikTok…": hộp xin phép hiện ra. Cho phép thì video vào hộp nháp TikTok.
  6. Ở tab Đánh giá, so sánh Qwen 4B, Qwen 1.7B và model 110M tự huấn luyện.
  7. Ở tab Trò chuyện, hỏi agent một câu cần tra cứu.
