# Chưng cất model

## Dạy bằng prompt

Chạy `RUN_DISTILL.cmd` và nhập một prompt tại `Prompt>`. Mỗi lượt gọi teacher
miễn phí đã cấu hình, sau đó dùng câu trả lời để fine-tune khối cuối của model
110M. Terminal in đáp án teacher, câu trả lời trước khi học, loss từng epoch
và câu trả lời sau khi học. Nhập prompt tiếp theo để tiếp tục dạy.

Nhập `/ask CÂU HỎI` để gọi riêng model 110M. Nhập `/exit` để kết thúc.
Các cặp prompt–đáp án, báo cáo và adapter nằm trong
`runs/newsroom/prompt_distillation/`. Lượt mới nạp adapter hoàn tất gần nhất và
học lại tối đa 16 prompt khác nhau gần đây. Adapter tương tác có đường dẫn
riêng, còn newsroom tiếp tục chọn checkpoint bằng luồng đánh giá Google Trends.

Phần trăm đo độ giống văn bản trên chính prompt vừa học. Để thử khả năng viết
với đề chưa học, nhập đề mới qua `/ask`.

## Dạy từ Google Trends

He thong distillation chay theo chuoi sau:

1. Lay snapshot Google Trends Viet Nam va thu thap bai nguon moi.
2. Xep hang cac doan evidence theo query bang retriever lexical bounded.
3. Gui evidence da chon cho `nvidia/nemotron-3-ultra-550b-a55b:free` qua OpenRouter.
4. Chi chap nhan JSON co `content`, `claims`, `evidence_id` va `quote` hop le.
5. Ghi dataset, receipt request, hash va provenance vao `runs/newsroom/distillation/<run-id>`.
6. Neu du mau va du dieu kien quyen, huan luyen adapter final-block tren model 110M.

## Chay bang giao dien

Mo `START.cmd`, cap nhat Google Trends, chon xu huong neu muon, sau do bam
`Day tu Google Trends` trong khu vuc Hoc tap.

## Chay bang command line

```powershell
.\RUN_DISTILL.cmd --trends --max-topics 3
```

Them `--no-train` neu chi muon tao mau teacher. Dung `--trend-id` nhieu lan
de khoa danh sach xu huong.

## Gac quyen va artifact

`configs/distillation.json` gioi han so xu huong, so doan context, token teacher,
so mau va so epoch. Che do chay mot file hien bat
`user_authorized_local_distillation` va cho phep train tu evidence da thu thap.
Moi mau van ghi source URL, quote, hash, teacher request ID va provenance de co
the truy vet. Neu muon bat lai cong tac quyen nguon, dat
`require_source_training_rights` thanh `true`.

Model goc khong bi ghi de. Sau khi train, he thong nap adapter va cho model
tra loi lai tren cac mau danh gia. `report.json` luu cau tra loi truoc va sau,
bai mau cua teacher va ket qua kiem tra so lieu, cau lap, lien ket va cau cut.
Adapter chi tu kich hoat khi vuot qua tat ca mau danh gia va cai thien so voi
phien ban dang dung. Doc cau tra loi trong report de danh gia do tu nhien.
Trang thai `trained_not_activated` cho biet adapter da duoc luu de kiem tra.
