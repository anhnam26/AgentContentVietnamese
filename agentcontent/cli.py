"""Implementations of the command line subcommands."""

from agentcontent.config import load_agent_config


def _todo(name):
    print(f"Lệnh '{name}' chưa được triển khai.")
    return 2


def run(args):
    from agentcontent.llm import ModelError
    from agentcontent.session import open_session
    from agentcontent.workflow import Workflow
    try:
        session = open_session(args.run_id)
    except ModelError as exc:
        print(f"Lỗi model: {exc}")
        return 1
    print(f"Model: {session.model.name} · Kênh: {session.profile.channel.name} · Run: {session.workspace.dir}")
    try:
        results = Workflow(session, topic=args.topic).run(args.start, args.until)
    except Exception as exc:  # report phase failures plainly instead of a traceback
        session.log("error", message=f"{type(exc).__name__}: {exc}")
        print(f"\nDừng: {exc}\nChạy tiếp: python -m agentcontent run --run-id {session.workspace.run_id}")
        return 1
    print("\nKết quả:")
    for item in results:
        print(f"- {item['topic']}: {item['status']} {item.get('dir') or item.get('error', '')}")
    print(f"Xem lại từng bước: python -m agentcontent replay {session.workspace.run_id}")
    return 0 if results and all(item["status"] == "ok" for item in results) else 1


def chat(args):
    from agentcontent import playbooks
    from agentcontent.llm import ModelError
    from agentcontent.session import open_session
    try:
        session = open_session(prefix="chat-")
    except ModelError as exc:
        print(f"Lỗi model: {exc}")
        return 1
    agent = session.agent()
    print(f"Model: {session.model.name} · Run: {session.workspace.dir}")
    print("Gõ câu hỏi. /exit để thoát, /new để bắt đầu cuộc trò chuyện mới.\n")
    history = []
    while True:
        try:
            text = input("Bạn> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text in {"/exit", "/quit"}:
            return 0
        if text == "/new":
            history = []
            print("(đã xóa ngữ cảnh)")
            continue
        system = playbooks.load("chat", session.profile)
        result = agent.run(system, text, require_finish=False, messages=history)
        history = result.messages
        print(f"\nAgent> {result.output or '(không có câu trả lời: ' + (result.error or result.status) + ')'}")
        print(f"  [{result.steps} bước · {result.tool_calls} lệnh gọi công cụ · "
              f"{result.prompt_tokens}+{result.completion_tokens} token · {result.seconds:.0f}s]\n")


def replay(args):
    from agentcontent.harness.transcript import format_event, read_events
    path = load_agent_config().paths.resolve("runs") / args.run_id / "transcript.jsonl"
    if not path.exists():
        print(f"Không tìm thấy {path}")
        return 1
    for event in read_events(path):
        print(format_event(event))
    return 0


def index_archive(args):
    import time
    from agentcontent import archive
    config = load_agent_config()
    db_path = config.paths.resolve("archive_db")
    source = args.source or archive.HF_DATASET
    try:
        files = archive.local_parquet_files(source)
        if not files:
            shards = max(1, -(-args.limit // 46_000))  # each cleaned shard holds about 46k articles
            print(f"Tải {shards} tệp corpus từ Hugging Face: {source}")
            files = archive.download_hf_files(source, shards, db_path.parent / "hf")
        print(f"Đánh chỉ mục tối đa {args.limit:,} bài từ {len(files)} tệp → {db_path}")
        started = time.monotonic()
        count = archive.build_index(archive.iter_parquet_rows(files), db_path, args.limit)
    except archive.ArchiveError as exc:
        print(f"Lỗi: {exc}")
        return 1
    size = db_path.stat().st_size / 1e6
    print(f"Xong: {count:,} bài, {size:.0f} MB, {time.monotonic() - started:.0f}s. "
          "Tool search_archive sẽ tự bật ở lần chạy sau.")
    return 0


def evaluate(args):
    return _todo("eval")
