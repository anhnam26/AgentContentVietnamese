"""Implementations of the command line subcommands."""

from agentcontent.config import load_agent_config


def run(args):
    from agentcontent.llm import ModelError
    from agentcontent.session import open_session
    from agentcontent.workflow import Workflow
    try:
        # produce/publish never call the model: do not require (or download) it to re-publish a finished run
        session = open_session(args.run_id, ensure_model=args.start not in {"produce", "publish"})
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
    from dataclasses import replace
    import json
    from agentcontent import evaluation
    from agentcontent.config import load_profile
    from agentcontent.harness.workspace import new_run_id
    from agentcontent.llm import ModelError, create_model
    config = load_agent_config()
    task_dir = config.paths.resolve("eval_tasks")
    if args.snapshot:
        written = evaluation.snapshot(config.paths.resolve("runs") / args.snapshot, task_dir)
        print(f"Đã lưu {len(written)} task vào {task_dir}" if written else
              "Run này chưa có chủ đề nào xong phase research")
        return 0 if written else 1
    tasks = evaluation.load_tasks(task_dir)
    if not tasks:
        print(f"Chưa có task trong {task_dir}. Tạo từ một run đã xong: python -m agentcontent eval --snapshot <run_id>")
        return 1
    models = args.models or [config.model.name]
    if getattr(args, "adversarial", None):
        return adversarial_check(args, config, tasks, models)
    out_root = config.paths.resolve("eval_runs") / new_run_id()
    rows = []
    print(f"Đánh giá {len(models)} model trên {len(tasks)} task → {out_root}")
    profile = load_profile()
    for name in models:  # one model at a time: an 8 GB GPU cannot hold several
        try:
            if args.ablation:
                from agentcontent.paired import run_paired
                rows += run_paired(name, tasks, config, profile, out_root)
            else:
                rows += evaluation.run_model(name, tasks, config, profile, out_root)
        except ModelError as exc:
            print(f"  Bỏ qua {name}: {exc}")
    if args.baseline:
        try:
            rows += evaluation.run_baseline(config.paths.resolve("baseline_model"), tasks)
        except Exception as exc:  # torch/model problems must not lose the other models' results
            print(f"  Bỏ qua baseline 110M: {type(exc).__name__}: {exc}")
    judge_name = args.judge or config.model.name
    judge = create_model(replace(config.model, name=judge_name))
    try:
        judge.ensure_ready()
        evaluation.add_scores(rows, tasks, judge)
    except ModelError as exc:
        print(f"  Không chấm được bằng giám khảo {judge_name}: {exc}")
        evaluation.add_scores(rows, tasks, None)
    summary = evaluation.summarize(rows)
    table = evaluation.markdown(summary, judge_name)
    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / "report.json").write_text(json.dumps({"judge": judge_name, "paired": args.ablation,
                                                       "summary": summary, "rows": rows}, ensure_ascii=False,
                                                     indent=1), encoding="utf-8")
    (out_root / "report.md").write_text(table + "\n", encoding="utf-8")
    print("\n" + table + f"\n\nChi tiết: {out_root / 'report.json'}")
    return 0


def adversarial_check(args, config, tasks, models):
    """Re-check altered copies of the verified sentences of a finished eval run."""
    from dataclasses import replace
    import json
    from agentcontent import adversarial
    from agentcontent.llm import ModelError, create_model
    run_dir = config.paths.resolve("eval_runs") / args.adversarial
    report = run_dir / "report.json"
    if not report.exists():
        print(f"Không thấy {report}")
        return 1
    rows = [row for row in json.loads(report.read_text(encoding="utf-8"))["rows"] if row["model"] in models]
    judge_name = args.judge or config.model.name
    judge = create_model(replace(config.model, name=judge_name))
    try:
        judge.ensure_ready()
    except ModelError as exc:
        print(f"Không chạy được giám khảo {judge_name}: {exc}")
        return 1
    cases = adversarial.run(rows, tasks, judge)
    summary = adversarial.summarize(cases)
    table = adversarial.markdown(summary, judge_name)
    (run_dir / "adversarial.json").write_text(json.dumps({"judge": judge_name, "models": models,
                                                          "summary": summary, "cases": cases},
                                                         ensure_ascii=False, indent=1), encoding="utf-8")
    (run_dir / "adversarial.md").write_text(table + "\n", encoding="utf-8")
    print("\n" + table + f"\n\nChi tiết: {run_dir / 'adversarial.json'}")
    return 0


def tiktok_login(args):
    from agentcontent import tiktok_auth
    try:
        token = tiktok_auth.login()
    except tiktok_auth.TikTokAuthError as exc:
        print(f"Lỗi: {exc}")
        return 1
    name = tiktok_auth.display_name(token["access_token"])
    print(f"Đã kết nối kênh TikTok: {name}")
    print(f"Quyền được cấp: {token.get('scope', '?')}")
    print(f"Token lưu tại {tiktok_auth.TOKEN_FILE} (ngoài repo); tự làm mới, đăng nhập lại sau khoảng "
          f"{token.get('refresh_expires_in', 0) // 86400} ngày.")
    return 0


def ui(args):
    from agentcontent.ui.server import serve, stop
    if args.stop:
        return stop(port=args.port, force=args.force)
    try:
        return serve(port=args.port, open_browser=not args.no_browser)
    except OSError as exc:
        print(f"Không mở được cổng {args.port}: {exc}. Thử: python -m agentcontent ui --port 8766")
        return 1
