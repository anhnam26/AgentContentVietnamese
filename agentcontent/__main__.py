"""Command line: python -m agentcontent <command>."""

import argparse
import sys


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="agentcontent", description="Local Content Agent cho nhà sáng tạo nội dung.")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="Chạy trọn quy trình: trend → research → viết → kiểm → giọng đọc → video → đăng")
    run.add_argument("--from", dest="start", help="Chạy tiếp từ phase này (dùng lại kết quả trước đó)")
    run.add_argument("--until", help="Dừng sau phase này, ví dụ verify")
    run.add_argument("--run-id", help="Thư mục run có sẵn để chạy tiếp")
    run.add_argument("--topic", help="Bỏ qua Discover và dùng chủ đề này")

    commands.add_parser("chat", help="Trò chuyện tự do với agent và toàn bộ tool")

    replay = commands.add_parser("replay", help="Xem lại transcript của một run")
    replay.add_argument("run_id")

    index = commands.add_parser("index-archive", help="Tạo chỉ mục tìm kiếm cho kho báo chí local")
    index.add_argument("--source", help="Thư mục/tệp dữ liệu hoặc tên dataset Hugging Face")
    index.add_argument("--limit", type=int, default=50_000, help="Số bài tối đa (mặc định 50.000)")

    evaluate = commands.add_parser("eval", help="So sánh các model trên bộ task cố định")
    evaluate.add_argument("--models", nargs="*", help="Danh sách model Ollama, ví dụ qwen3:4b qwen3:1.7b")
    evaluate.add_argument("--baseline", action="store_true", help="Thêm model 110M tự train làm baseline")
    evaluate.add_argument("--ablation", action="store_true",
                          help="So sánh Write với Verify/Rewrite trên chính bản nháp đó, đo cả chi phí giám khảo")
    evaluate.add_argument("--judge", help="Model giám khảo chung cho mọi model (mặc định: model trong agent.toml)")
    evaluate.add_argument("--adversarial", metavar="EVAL_ID",
                          help="Biến đổi các câu đã qua kiểm chứng của một lần eval (phủ định, thực thể, số liệu, "
                               "thời gian) rồi kiểm tra lại bằng hai tầng kiểm chứng")
    evaluate.add_argument("--snapshot", metavar="RUN_ID", help="Lưu các chủ đề đã nghiên cứu của một run thành task")

    commands.add_parser("tiktok-login", help="Đăng nhập TikTok một lần để agent đăng video (token tự làm mới)")

    ui = commands.add_parser("ui", help="Mở giao diện web local: chạy agent, duyệt đăng, xem kết quả và đánh giá")
    ui.add_argument("--port", type=int, default=8765, help="Cổng trên 127.0.0.1 (mặc định 8765)")
    ui.add_argument("--no-browser", action="store_true", help="Không tự mở trình duyệt")
    ui.add_argument("--stop", action="store_true", help="Tắt giao diện đang chạy")
    ui.add_argument("--force", action="store_true", help="Cùng --stop: tắt cả khi agent đang chạy")

    args = parser.parse_args(argv)
    from agentcontent import cli
    handlers = {"run": cli.run, "chat": cli.chat, "replay": cli.replay,
                "index-archive": cli.index_archive, "eval": cli.evaluate,
                "tiktok-login": cli.tiktok_login, "ui": cli.ui}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
