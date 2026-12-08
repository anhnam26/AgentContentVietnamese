# AgentContentVietnamese: agent làm video tin tức chạy trên máy cá nhân

Một **agent harness** (vòng lặp agent + hệ thống tool) giống cách Claude Code, Codex hay Gemini CLI vận hành, nhưng dựng quanh một LLM mã nguồn mở đủ nhỏ để chạy trên máy cá nhân. Mặc định là `qwen3:4b-instruct` qua Ollama, chạy được trên RTX 4060 8GB.

Bài toán: giúp nhà sáng tạo nội dung làm trọn một video TikTok tin tức theo hồ sơ kênh của họ:

1. Lấy xu hướng Google Trends và chọn chủ đề hợp với kênh.
2. Tự tìm báo, đọc bài, ghi chú có trích dẫn tới từng đoạn nguồn.
3. Viết kịch bản lời đọc; mọi câu phải có mã đoạn nguồn.
4. Kiểm chứng từng câu với nguồn, viết lại hoặc bỏ câu sai.
5. Đọc bằng giọng tiếng Việt, làm phụ đề và dựng video dọc 1080×1920.
6. Xuất gói đăng bài, hoặc đăng TikTok qua Content Posting API.

Không fine-tune, không gọi API trả phí: model dùng nguyên bản và đổi được bằng một dòng cấu hình.

## Cài đặt

1. Cài [Ollama](https://ollama.com) rồi tải model: `ollama pull qwen3:4b-instruct`.
2. Cài thư viện Python 3.11 trở lên: `pip install -r requirements.txt`.
   - ffmpeg đi kèm gói `imageio-ffmpeg`, không cần cài riêng.
   - Giọng đọc dùng Microsoft Edge TTS miễn phí, cần Internet.
3. Kiểm tra: `CHECK.cmd`, hoặc `python -m unittest discover -s tests -t .`. Test dùng model và mạng giả nên không cần GPU.

## Sử dụng

| Lệnh | Việc làm |
|---|---|
| `UI.cmd` hoặc `python -m agentcontent ui` | Bật giao diện web local (http://127.0.0.1:8765); đã bật sẵn thì chỉ mở trình duyệt |
| `UI_STOP.cmd` hoặc `python -m agentcontent ui --stop [--force]` | Tắt giao diện; `--force` tắt cả khi agent đang chạy |
| `RUN.cmd` hoặc `python -m agentcontent run` | Chạy trọn quy trình theo `configs/profile.toml` |
| `python -m agentcontent run --topic "giá vàng"` | Bỏ qua bước chọn trend, làm luôn chủ đề này |
| `python -m agentcontent run --run-id <id>` | Chạy tiếp một run bị dừng: phase nào xong rồi thì bỏ qua |
| `python -m agentcontent run --run-id <id> --from write` | Làm lại từ một phase |
| `python -m agentcontent run --until verify` | Dừng sau một phase |
| `python -m agentcontent chat` | Trò chuyện tự do với agent và toàn bộ tool |
| `python -m agentcontent replay <id>` | Xem lại từng bước model và tool của một run |
| `python -m agentcontent index-archive` | Tạo kho báo offline cho tool `search_archive` |
| `python -m agentcontent eval` | So sánh các model trên cùng bằng chứng |

Kết quả mỗi run nằm trong `runs/agent/<run-id>/`:

- `transcript.jsonl`: mọi lượt model, tool call, token và độ trễ;
- `topics.json`: các chủ đề đã chọn;
- `topic-N/`: `sources.json`, `notes.json`, `research.json`, `script.json`, `verified.json`, `voice.mp3`, `subtitles.srt`, `video.mp4`;
- `topic-N/export/`: `video.mp4`, `caption.txt` và `sources.md`, sẵn để đăng.

## Giao diện web

`UI.cmd` (hoặc `python -m agentcontent ui [--port 8765] [--no-browser]`) mở một trang web chỉ phục vụ máy này:

- **Bảng điều khiển**: trạng thái model, kết nối TikTok, kho báo và hồ sơ kênh; ô chạy agent (chủ đề, số chủ đề, dừng sau phase); thanh tiến độ 6 phase và nhật ký trực tiếp của agent.
- **Kết quả**: từng lượt chạy và từng chủ đề, gồm video, caption, hashtag, kịch bản đã kiểm chứng (bấm mã nguồn để xem đoạn báo gốc), các lỗi mà bước kiểm chứng đã sửa, tóm tắt nghiên cứu, ghi chú, danh sách nguồn, transcript từng bước và nút đăng TikTok.
- **Xin phép trước khi đăng**: khi agent muốn gọi `publish_tiktok`, trang hiện hộp thoại với đầy đủ tham số. Bấm "Từ chối", hoặc không trả lời trong 10 phút, thì agent chỉ xuất file.
- **Trò chuyện** với agent, **Đánh giá** (bảng và biểu đồ của các lần `eval`), **Cấu hình** (sửa `profile.toml`; nội dung được kiểm tra hợp lệ trước khi lưu).

**Bật/tắt**: bật bằng `UI.cmd`. Tắt bằng nút **⏻ Tắt** ở góc phải trang, `UI_STOP.cmd`, Ctrl+C hoặc đóng cửa sổ của `UI.cmd`. Nếu agent đang chạy, trang hỏi lại trước khi tắt; các phase đã xong vẫn được lưu và chạy tiếp được bằng `run --run-id`.

Mỗi lần chỉ chạy một việc vì cả hệ thống dùng chung một GPU. Máy chủ chỉ nhận yêu cầu có Host là `127.0.0.1` hoặc `localhost`. Yêu cầu thay đổi dữ liệu phải có header riêng và nội dung JSON, nên trang web khác không điều khiển được agent qua trình duyệt.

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

## Tùy chỉnh

- **Hồ sơ kênh** (`configs/profile.toml`): ngách, chủ đề cấm, giọng văn, thời lượng, số nguồn tối thiểu, giọng đọc, chế độ đăng.
- **Đổi model** (`configs/agent.toml`): sửa `[model] name`, ví dụ `qwen3:1.7b` hoặc `qwen3:8b`. Với llama.cpp server hoặc LM Studio thì đặt `provider = "openai"` và `base_url`. Model không có tool calling native thì đặt `tool_mode = "prompt"`.
- **Thêm tool**: viết hàm `fn(ctx, ...)` trong `agentcontent/tools/`, đăng ký bằng `registry.tool(name, mô tả, json_schema, side_effect=...)` trong hàm `register`, rồi gọi `register` trong `tools/__init__.py`.

## Kho báo offline (`search_archive`)

Corpus báo chí nhóm đã thu thập để huấn luyện model 110M (Hugging Face `anhnam26/AgentContentVietnamese-data`) được dùng lại làm kho tri thức offline.

```
python -m agentcontent index-archive              # tải 2 shard (khoảng 92.000 bài), tạo data/archive.sqlite
python -m agentcontent index-archive --limit 46000 # 1 shard, khoảng 280 MB, mất khoảng 15 giây
python -m agentcontent index-archive --source D:\du-lieu\parquet
```

Kho dùng SQLite FTS5 và tìm được khi gõ không dấu, kể cả `đ` gõ thành `d`. Khi có file chỉ mục, tool `search_archive` tự bật. Bài trong kho là bài cũ, không có ngày đăng, nên agent chỉ dùng chúng cho bối cảnh, không dùng làm tin mới.

## Đăng TikTok

`[publish] mode` trong profile:

- `export`: chỉ xuất `topic-N/export/`.
- `draft` (mặc định): tải video vào hộp nháp TikTok của tài khoản (scope `video.upload`). Chủ tài khoản bấm thông báo trong app để đăng. Mỗi lần gửi đều cần người dùng cho phép, qua hộp thoại trên giao diện web hoặc câu hỏi `y/N` trong terminal. Lần chạy không có người trả lời sẽ chỉ xuất file.
- `auto`: đăng trực tiếp (scope `video.publish`). Quyền riêng tư lấy từ `privacy_level`, mặc định `SELF_ONLY`. Ứng dụng TikTok chưa qua audit chỉ được đăng ở chế độ riêng tư. Video được gắn nhãn nội dung do AI tạo (`ai_generated_label = true`).

Kết nối kênh một lần:

1. Trên developers.tiktok.com, app cần có Login Kit và Content Posting API (bật Direct Post nếu dùng `auto`), các scope `user.info.basic`, `video.upload`, `video.publish`, và Redirect URI kiểu Desktop `http://127.0.0.1:3455/callback/`. App chưa audit thì dùng Sandbox và thêm tài khoản TikTok của mình vào Target users.
2. Ghi `Client_key = ...` và `Client secret = ...` vào `.env` (hoặc đặt `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`).
3. Chạy `python -m agentcontent tiktok-login`, bấm Authorize trong trình duyệt.

Token lưu ở `~/.agentcontent/tiktok_token.json`, ngoài repo. Access token sống 2 giờ và được làm mới tự động trước mỗi lần đăng; refresh token sống lâu hơn nhiều (TikTok hiện cấp 365 ngày), hết hạn thì chạy lại lệnh trên. Biến môi trường `TIKTOK_ACCESS_TOKEN` (nếu có) được ưu tiên. Thiếu token hoặc API báo lỗi thì video vẫn được xuất local và lý do được ghi vào `publish.json`.

## Đánh giá

```
python -m agentcontent eval --snapshot <run-id>         # lưu chủ đề đã nghiên cứu thành task (data/eval_tasks/)
python -m agentcontent eval --models qwen3:4b-instruct qwen3:1.7b --baseline
```

- Mỗi model chạy write + verify trên cùng bằng chứng đã đóng băng, không có mạng, lần lượt từng model để vừa GPU 8GB.
- Sau khi tất cả chạy xong, một model giám khảo chung chấm mọi kịch bản.
- Bảng kết quả ghi vào `runs/eval/<id>/report.md` và `report.json`, gồm:
  - tỉ lệ hoàn thành;
  - số bước, số output sai định dạng, token, thời gian;
  - số lỗi ở bản nháp đầu;
  - tỉ lệ câu qua kiểm tra tĩnh và tỉ lệ câu được giám khảo xác nhận.

Model 110M (`models/agentcontent-110m`) là model nền tảng nhóm tự huấn luyện. Nó không làm theo chỉ dẫn và không gọi tool được. Trong đánh giá, nó viết tiếp một đoạn mở đầu dạng bản tin dựng từ cùng ghi chú; mỗi câu nó viết được gắn với đoạn nguồn khớp nhất rồi chấm bằng cùng tiêu chí. Đây là cơ sở để so sánh hướng "tự huấn luyện model" với hướng "harness quanh model mở".

Task chứa trích đoạn bài báo nên được để trong `data/` và không đưa lên git.

## Báo cáo và demo

- Báo cáo: [docs/BaoCao_AgentContent.docx](docs/BaoCao_AgentContent.docx) (bản PDF: [docs/BaoCao_AgentContent.pdf](docs/BaoCao_AgentContent.pdf)). Hình minh họa nằm trong `docs/images/`. Trang bìa còn các ô `[...]` (trường, khoa, giảng viên, thành viên) cần điền.
- Kịch bản demo khoảng 10 phút:
  1. Mở Ollama, chạy `UI.cmd`.
  2. Ở tab Bảng điều khiển, chỉ ra trạng thái model, TikTok và kho báo.
  3. Nhập một chủ đề, ví dụ "giá vàng hôm nay", rồi bấm Chạy. Trong lúc chờ, theo dõi nhật ký: agent tự gọi `web_search`, `fetch_url`, `save_note`.
  4. Ở tab Kết quả, mở một run đã xong. Xem video, bấm mã nguồn trên từng câu để đối chiếu đoạn báo gốc, mở phần "Kiểm chứng đã phát hiện và sửa".
  5. Bấm "Đăng lên TikTok…": hộp xin phép hiện ra. Cho phép thì video vào hộp nháp TikTok.
  6. Ở tab Đánh giá, so sánh Qwen 4B, Qwen 1.7B và model 110M tự huấn luyện.
  7. Ở tab Trò chuyện, hỏi agent một câu cần tra cứu.
