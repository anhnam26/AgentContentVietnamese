"""Background jobs for the web UI: one at a time (a single 8 GB GPU), with publish approval in the browser.

A job runs in a thread. When the agent wants an external tool (publish_tiktok), the job's approver puts a
request in `pending` and blocks until the browser answers or the request times out (then it is denied).
"""

from dataclasses import replace
import itertools
import json
import threading
import time
import traceback

APPROVAL_TIMEOUT_SECONDS = 600
MAX_TOPICS_PER_RUN = 3


class Busy(RuntimeError):
    pass


class Approvals:
    """Requests for consent waiting on the user; approve/deny comes from the browser."""

    def __init__(self, timeout=APPROVAL_TIMEOUT_SECONDS):
        self.timeout = timeout
        self._lock = threading.Lock()
        self._pending = {}
        self._ids = itertools.count(1)

    def ask(self, tool, arguments):
        request_id = str(next(self._ids))
        done = threading.Event()
        entry = {"id": request_id, "tool": tool.name, "description": tool.description,
                 "arguments": json.loads(json.dumps(arguments, ensure_ascii=False, default=str)),
                 "event": done, "allowed": False}
        with self._lock:
            self._pending[request_id] = entry
        try:
            done.wait(self.timeout)
            return entry["allowed"]
        finally:
            with self._lock:
                self._pending.pop(request_id, None)

    def answer(self, request_id, allowed):
        with self._lock:
            entry = self._pending.get(str(request_id))
        if entry is None:
            return False
        entry["allowed"] = bool(allowed)
        entry["event"].set()
        return True

    def pending(self):
        with self._lock:
            return [{k: v for k, v in entry.items() if k not in {"event", "allowed"}}
                    for entry in self._pending.values()]


class Jobs:
    """Runs one job at a time and remembers the last one so the page can show its outcome."""

    def __init__(self, open_session=None, workflow=None):
        if open_session is None:
            from agentcontent.session import open_session
        if workflow is None:
            from agentcontent.workflow import Workflow as workflow
        self.open_session = open_session
        self.workflow = workflow
        self.approvals = Approvals()
        self._lock = threading.Lock()
        self._job = None
        self._ids = itertools.count(1)
        self._chat = None  # (session, agent, history) of the current conversation

    # -- state ----------------------------------------------------------------------------------
    def current(self):
        with self._lock:
            return dict(self._job) if self._job else None

    def busy(self):
        job = self.current()
        return bool(job and job["status"] == "running")

    def _start(self, kind, label, work):
        with self._lock:
            if self._job and self._job["status"] == "running":
                raise Busy(f"Đang chạy: {self._job['label']}. Đợi xong rồi thử lại.")
            job = {"id": next(self._ids), "kind": kind, "label": label, "status": "running",
                   "started": time.time(), "finished": None, "run_id": None, "result": None, "error": None}
            self._job = job
        thread = threading.Thread(target=self._execute, args=(job, work), daemon=True, name=f"job-{job['id']}")
        thread.start()
        return dict(job)

    def _execute(self, job, work):
        try:
            result = work(job)
            status, error = "done", None
        except Exception as exc:  # noqa: BLE001 - every failure must reach the page, not die in the thread
            traceback.print_exc()
            result, status, error = None, "failed", f"{type(exc).__name__}: {exc}"
        with self._lock:
            job.update(status=status, result=result, error=error, finished=time.time())

    def _session(self, job, run_id=None, **kwargs):
        session = self.open_session(run_id, approver=self.approvals.ask, **kwargs)
        with self._lock:
            job["run_id"] = session.workspace.run_id
        return session

    # -- jobs -------------------------------------------------------------------------------------
    def start_run(self, topic=None, count=1, until=None, run_id=None, start=None):
        count = max(1, min(MAX_TOPICS_PER_RUN, int(count or 1)))
        label = f"Chạy quy trình: {topic or f'{count} chủ đề từ trend'}"

        def work(job):
            session = self._session(job, run_id, ensure_model=start not in {"produce", "publish"})
            if not topic and count != session.profile.content.topics_per_run:
                session.profile = replace(session.profile,
                                          content=replace(session.profile.content, topics_per_run=count))
            results = self.workflow(session, topic=topic or None).run(start or None, until or None)
            return {"topics": results, "ok": bool(results) and all(r["status"] == "ok" for r in results)}

        return self._start("run", label, work)

    def start_publish(self, run_id, index):
        def work(job):
            session = self._session(job, run_id, ensure_model=False)
            return self.workflow(session).run_topic_phase(int(index), "publish")

        return self._start("publish", f"Đăng video topic-{index} của {run_id}", work)

    def start_chat(self, message, new=False):
        from agentcontent import playbooks

        def work(job):
            if new or self._chat is None:
                session = self._session(job, prefix="chat-")
                self._chat = (session, session.agent(), [])
            session, agent, history = self._chat
            with self._lock:
                job["run_id"] = session.workspace.run_id
            result = agent.run(playbooks.load("chat", session.profile), message, require_finish=False,
                               messages=history)
            self._chat = (session, agent, result.messages)
            return {"answer": result.output or "", "status": result.status, "error": result.error,
                    "steps": result.steps, "tool_calls": result.tool_calls, "seconds": round(result.seconds, 1),
                    "tokens": result.prompt_tokens + result.completion_tokens}

        return self._start("chat", f"Trò chuyện: {message[:60]}", work)

    def start_tiktok_login(self):
        def work(job):
            from agentcontent import tiktok_auth
            token = tiktok_auth.login()
            return {"name": tiktok_auth.display_name(token["access_token"]), "scope": token.get("scope", "")}

        return self._start("tiktok_login", "Đăng nhập TikTok", work)
