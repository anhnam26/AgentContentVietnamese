# Distillation tu Google Trends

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
& 'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe' -B -X utf8 scripts/distill_newsroom.py --max-topics 3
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

Model goc khong bi ghi de. Adapter duoc luu trong run va chi duoc kich hoat sau
khi train xong. File `report.json` phan biet `collected`,
`insufficient_eligible_data`, `trained_not_activated` va `activated`.
