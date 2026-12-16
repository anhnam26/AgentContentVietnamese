# AgentContent · Tài liệu kiểm tra bản bảo vệ nhóm 22

## Xem ngay, không cần chạy mô hình

1. Đọc `docs/Huong_dan_bao_ve.pdf`, sau đó mở `docs/Group22_PoseAI_Report.pdf` hoặc bản tiếng Việt cùng tên có hậu tố `_VI`. Hai bản đánh số mục giống nhau.
2. Mở `evidence/Explorer.html` trực tiếp bằng Chrome hoặc Edge. Tệp tự chứa dữ liệu để tra câu, đoạn nguồn, kịch bản, chi phí, thử lỗi có đối chứng, corpus và loss. Dữ liệu có lỗi cố ý. Chỉ dùng các câu trong ngữ cảnh thực nghiệm.
3. Dùng `evidence/results/` để đối chiếu bảng, `runs/` để xem từng đầu vào, lượt gọi và ứng viên. Ba video lưu từ đợt trước nằm trong `runs/agent/`. Không cần chạy SETUP, không cần tài khoản hoặc cấp quyền đăng.
4. Giữ riêng các phiếu đánh giá cho tới khi người chấm nộp kết quả. Không cho người chấm xem Explorer, đáp án, bảng nhãn AI hoặc kết quả của nhau trước lúc khóa phiếu.

Gói phục vụ kiểm tra nội bộ. Bài báo, ảnh và trích đoạn thuộc các chủ thể tương ứng. Việc đọc được tài liệu trên mạng chưa xác lập quyền phân phối lại. Xem mục 3.7 trước khi sử dụng bên ngoài lớp. ZIP có kho SQLite đã nộp, mô hình 110M, tokenizer và nhật ký. Corpus đầy đủ, môi trường Python, trọng số Ollama, khóa dịch vụ và phiên đăng nhập không nằm trong gói.

## Kiểm tra gói phát hành

Giải nén đủ cây thư mục vào đường dẫn ngắn. Vào thư mục có `REVISION.json`. Dùng Python 3.11+ trên bản sạch, trước khi tạo môi trường hoặc kết quả trong thư mục này.

```powershell
python -m research.check_release --strict
```

Lệnh chỉ dùng thư viện chuẩn. `SHA256SUMS.txt` trong ZIP đối chiếu từng tệp, kể cả dữ liệu, mã dựng báo cáo và hồ sơ phiên bản. Tệp kiểm tra ngoài ZIP cho phép đối chiếu cả ZIP. Đây là kiểm tra toàn vẹn, không có chữ ký số. Sau khi đã thêm tệp, bỏ `--strict` để chỉ kiểm tra các tệp có tên trong danh sách. `commit` và `tree` chỉ định cây mã cục bộ, còn tệp lớn và báo cáo được quản lý bằng SHA-256 riêng. Bản mã gốc đã nộp gần với `696d8b4`. Nền của phần chỉnh sửa là `2fb0da7`. Không lấy nhánh mặc định trên mạng để suy ra phiên bản thực nghiệm.

## Tái tính từ các lượt đã lưu

Dùng môi trường có `requirements.txt`. Nếu có `ffprobe` trong PATH, dùng lệnh đầu. Nếu thiếu, lệnh thứ hai bỏ riêng phép đọc container MP4. Chỉ chọn một lệnh. Thư mục đầu ra phải mới.

```powershell
python -m research.recompute --out ../review-run
python -m research.recompute --out ../review-without-video --skip-media
```

Mở `reproduction.json` ở đầu ra. `identical` chỉ trùng từng byte. `equal JSON` và `equal text` cho phép khác biểu diễn tương đương. Lệnh kiểm tổng chéo nguồn × chuyên mục × tập, shard, nhật ký, mã huấn luyện, trọng số, bảng đối chứng, kết quả chấm đã lưu, phiếu trống và trang tra cứu. Explorer được dựng từ dữ liệu tham chiếu. Lệnh này không huấn luyện, không gọi lại bộ chấm, không kiểm lại mọi byte của corpus ngoài gói và không tái tạo phép đo thời gian hay GPU.

| Câu hỏi | Tệp trong gói | Cách đọc |
|---|---|---|
| Dữ liệu có bao nhiêu bài và token? | `evidence/corpus/{source,category,source_category}.csv`, `audit.json`, `binary_check.json` | Gồm EOS, trừ padding. Tách train và validation. Nhãn chuyên mục gốc có thể giao về ý nghĩa. |
| Đồ thị có phải từ log? | `evidence/training/metrics.jsonl`, `loss_events.csv`, `export_check.json`, `revalidation.json` | Số dòng gốc, step, tập nhanh, tập đầy đủ và kết quả chạy lại trọng số. |
| Chấm cũ khác gì chấm mới? | `evidence/historical.json`, `runs/eval/`, `evidence/ratings/` | Dữ liệu gốc và chấm lại cùng câu có giao thức khác nhau. |
| Cổng Research có ích không? | `evidence/results/gate.csv`, `gate_explained.csv`, `runs/research_gate/` | Tách đề nghị kết thúc đầu tiên, số lần gọi và kết quả cuối. |
| So sánh viết, bỏ câu, viết lại | `runs/defense/design.json`, `evidence/results/arms.csv`, `pairs.json`, `summary.json` | W là nháp Write được nhận. D suy từ vòng đầu, chỉ bỏ câu lỗi. V chạy Verify/Rewrite từ đúng W. |
| Câu nào được giữ hoặc mất? | `transitions.json`, `qualified_retention.csv`, `policy.csv` trong `evidence/results/` | Tách khớp từ, trùng đúng đoạn, mức hỗ trợ và trạng thái có được Judge chấm. |
| Thử có đáp án biết trước | `evidence/challenge.json`, `evidence/results/slots.csv`, `note_control.csv`, `binding.csv`, `abstain.csv` | Tách phát hiện, sửa đúng, còn lỗi, mất câu và bị chặn. Nhiều điều kiện dùng chung bài. |
| Chi phí và độ dài | `evidence/results/arms.csv`, `media.json`, `memory.json`, `runs/note_control/device.csv` | Tách giây xử lý, token, giây lời đọc ước tính, thời lượng MP4 cũ và mức sử dụng GPU toàn máy lấy mẫu. |

**Đơn vị phân tích.** Bốn đề gốc chạy ba seed. Hai mươi bài lưu và mười lăm biến thể ghi chú lỗi dùng một seed. Phải báo riêng ba nhóm. Nêu số lượt thử, số nháp W và số đầu ra từng nhánh trước khi so chất lượng trên những cặp còn lại. Đọc tỷ lệ F kèm tử số, mẫu số, số ý quan trọng và số câu có đủ bằng chứng trên mỗi lượt thử. Thời gian D không đo như một lần chạy độc lập. Các ca B là một can thiệp khác, không cộng vào 47 lượt.

## Nhãn người thật

Mỗi thư mục `evidence/human/`, `original/`, `archive/` và `stress/` tương ứng một bộ phiếu độc lập. Chọn bộ gốc lịch sử để rà lại lời nhận xét 72,2% và bộ `original/` để đánh giá cặp mới trên bốn đề. Hai người nhận riêng `Phieu_A.html` và `Phieu_B.html` cùng bộ. Đọc tiêu đề và các đoạn đã trích, chấm mọi vế, nêu căn cứ rồi xuất JSON. C ưu tiên khi có mâu thuẫn rõ. F cần đủ mọi vế. P là hỗ trợ một phần, U là thiếu căn cứ cho ý chính.

Người tổng hợp mở `Doi_chieu.html` đúng bộ, nhập hai JSON đã khóa và lưu thống kê **trước phân xử**. Ghi căn cứ cho từng bất đồng khi lập nhãn chung. Có thể tính lại phần trước phân xử bằng Python.

```powershell
python -m research.review --score Nhan_A.json Nhan_B.json --out ../review-old
python -m research.review --group original --score Nhan_original_A.json Nhan_original_B.json --out ../review-original
```

Xem `agreement.json`. Tính tỷ lệ đồng thuận và Cohen’s κ trên cặp câu – bằng chứng duy nhất. Thống kê từng nhánh tính theo lượt xuất hiện. Nếu mẫu số κ bằng 0 thì để trống. Một đợt chấm mới phải mang ngày và danh tính vai trò riêng. Không dùng phiếu mới để khẳng định đã tìm thấy kết quả cũ. Chưa có hai phiếu gốc nên chưa thể suy ra độ đồng thuận từ 72,2%.

## Sinh lại đầu ra trên một bản làm việc riêng

Chỉ thực hiện khi đã có đúng hai mô hình cục bộ. Các mô-đun dưới đây không cần đăng bài hay tổng hợp giọng nói. Qwen3 4B Instruct Q4_K_M và Llama 3.2 3B Q4_K_M đã chạy trên Ollama 0.30.5. SHA đầy đủ ở `runs/defense/design.json` và `evidence/ratings/llama.json`. Dùng đúng seed, giới hạn ngữ cảnh, thời gian giả lập trong prompt, tắt hai cờ thử nghiệm trong `configs/agent.toml` như bản giao. Thay địa chỉ loopback cho phù hợp. Trên GPU 8 GB, phục vụ lần lượt từng mô hình. Phần cứng, máy chủ và lỗi truyền có thể thay đổi kết quả dù dùng cùng seed.

```powershell
$u = "http://127.0.0.1:11434"
$x = "../new-study"
python -m research.experiment --out "$x/main" --url $u
python -m research.prompt_control --trials "$x/main" --out "$x/cue" --url $u
python -m research.replay --trials "$x/main" --out "$x/echo" --url $u
python -m research.score --mode qwen --trials "$x/main" --cue-dir "$x/cue" --echo-dir "$x/echo" --out "$x/ratings" --url $u
python -m research.score --mode llama --trials "$x/main" --cue-dir "$x/cue" --echo-dir "$x/echo" --out "$x/ratings" --url $u
python -m research.results --trials "$x/main" --cue-dir "$x/cue" --echo-dir "$x/echo" --ratings "$x/ratings" --out "$x/results"
```

`research/audit_notes.tsv` chỉ mô tả lượt đã lưu, do AI rà lại sau thực nghiệm và biết nhánh. Với đầu ra khác phải chấm lại từ đầu. `research.score` giấu tên nhánh và kết quả trước đó, tái sử dụng một nhãn cho cùng đơn vị câu và tài liệu. Llama độc lập về họ mô hình nhưng vẫn là bộ chấm máy. Chỉ tiêu khớp nguyên câu và mã đoạn ở bộ B độc lập với cả hai bộ chấm. Câu tương đương cách diễn đạt có thể bị tính thiếu.

Các thử phụ dưới đây dùng cùng biến `$u`, `$x`. Thư mục `results` đã tạo ở bước trên. Dùng `--plan` khi muốn xem thiết kế trước với các lệnh sinh cổng, bộ B và phép che số.

```powershell
python -m research.research_gate --url $u --out "$x/gate"
python -m research.gate_results --trials "$x/gate" --out "$x/results"
python -m research.research_gate --explain --url $u --out "$x/explained"
python -m research.gate_results --explain --trials "$x/explained" --out "$x/results"
python -m research.slots --url $u --out "$x/slots"
python -m research.slot_results --trials "$x/slots" --out "$x/results"
python -m research.note_control --url $u --out "$x/notes"
python -m research.note_results --base "$x/slots" --followup "$x/notes" --out "$x/results"
python -m research.binding --run --url $u --folder "$x/binding"
python -m research.binding --folder "$x/binding" --out "$x/results"
python -m research.abstain --run --url $u --folder "$x/abstain"
python -m research.abstain --folder "$x/abstain" --out "$x/results"
```

Nếu đo thêm bộ nhớ, từ cửa sổ khác khi Qwen đã nạp và kế hoạch note_control đã được tạo, chạy `python -m research.device --port 11434 --interval 3 --seconds 4500 --folder ../new-study/notes`. Cần NVIDIA SMI, đọc GPU 0 và lưu vào tệp mới. Đợi ghi xong trước khi tổng hợp. Không diễn giải mẫu toàn thiết bị thành năng lượng hay đỉnh bộ nhớ riêng của mô hình.

## Kiểm tra riêng mô hình 110M và corpus

Không cần corpus đầy đủ để đối chiếu 14.411 bước train, 50 lượt validation nhanh và 8 lượt validation đầy đủ với bản xuất.

```powershell
python -m research.training --metrics evidence/training/metrics.jsonl --contract evidence/training/run.json --out ../check-training
```

Khi đã có quyền truy cập bản dữ liệu đúng revision tại `evidence/corpus/audit.json`, đặt `$data` trỏ tới `pretrain_ready` gồm các thư mục clean, binary, reports và manifest gốc. Cần thêm thư viện trong `requirements-optional.txt`. Chạy lại full validation cần CUDA hỗ trợ BF16. Chi tiết huấn luyện và môi trường tách riêng nằm ở `pretraining/scripts/`.

```powershell
python -m research.corpus $data --out ../check-corpus
python -m research.binary_check $data --out ../check-corpus/binary_check.json
python -m research.revalidate $data --out ../check-training/revalidation.json
```

## Kiểm thử và dựng lại tài liệu

Các lệnh kiểm thử có trong `evidence/tests/tests.json` kèm phiên bản môi trường, bộ ứng dụng và bộ tiền huấn luyện được báo riêng. Với ứng dụng cần PyArrow để không bỏ qua ca đọc Parquet. Độ phủ chỉ tính câu lệnh của `agentcontent`. Với 110M xem `pretraining/scripts/requirements-pretrain.txt` cùng PyTorch phù hợp. Tùy hệ thống có thể cần môi trường khác cho tiền huấn luyện.

```powershell
python -m coverage run --source=agentcontent -m unittest discover -s tests -t . -v
python -m coverage report --fail-under=70
python -m ruff check --select E4,E7,E9,F agentcontent tests research
node --check agentcontent/ui/static/app.js
python -m unittest discover -s pretraining/scripts -p "test*.py" -v
```

Tài liệu có sẵn ở `docs/`. Mã trong `build/` dùng Python với python-docx và Pillow. Hình đã dựng sẵn, có thể vẽ lại các hình số liệu bằng `figures.py`, `morefigs.py`, `controls.py` với phông Arial trên Windows. Bản Word dùng Times New Roman, Arial và Consolas. Khi cần xuất PDF như bản nộp, dùng Microsoft Word desktop trên Windows từ PowerShell. Đầu ra nằm ở `build/preview/`. Đối chiếu mục lục và số trang sau khi thay phông, phiên bản Word hoặc nội dung.

```powershell
python build/make.py --lang both
python build/guide.py
& ./build/render.ps1 -Names @("Group22_PoseAI_Report","Group22_PoseAI_Report_VI","Huong_dan_bao_ve")
```

`build/readpdf.py` dùng pdftotext, pypdf và pdfplumber để hỗ trợ rà bố cục. Mã dựng chứa cả diễn giải gắn với bộ số liệu đã lưu. Thay dữ liệu cần rà lại nội dung, chú thích và bảng liên quan.
