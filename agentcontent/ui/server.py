"""HTTP server for the web UI (stdlib only). Binds to 127.0.0.1 and refuses requests that could come from
another site: the Host header must be local, and state-changing requests need a custom header plus a JSON
body, which a cross-site form or image tag cannot send without a CORS preflight that this server never grants.
"""

from http import HTTPStatus
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import os
import re
import socket
import tempfile
import threading
from urllib.parse import parse_qs, unquote, urlparse

from agentcontent.config import ROOT, load_agent_config, load_profile
from agentcontent.ui import data
from agentcontent.ui.jobs import Busy, Jobs

STATIC = Path(__file__).parent / "static"
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "agentcontent"
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
CSP = ("default-src 'self'; img-src 'self' data:; media-src 'self'; object-src 'none'; "
       "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
MAX_BODY_BYTES = 256 * 1024
CHUNK = 256 * 1024
RUN_ID = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}$")


class App:
    """Everything the handlers need; tests build one with temporary folders and fake jobs."""

    def __init__(self, config=None, jobs=None, profile_path=ROOT / "configs/profile.toml",
                 agent_path=ROOT / "configs/agent.toml"):
        self.config = config or load_agent_config()
        self.jobs = jobs or Jobs()
        self.profile_path = Path(profile_path)
        self.agent_path = Path(agent_path)
        self.runs_root = self.config.paths.resolve("runs")
        self.eval_root = self.config.paths.resolve("eval_runs")

    def status(self):
        profile = load_profile(self.profile_path)
        return {"model": data.model_status(self.config), "tiktok": data.tiktok_status(),
                "archive": data.archive_status(self.config.paths.resolve("archive_db")),
                "profile": {"channel": profile.channel.name, "mode": profile.publish.mode,
                            "niches": profile.content.niches, "topics_per_run": profile.content.topics_per_run,
                            "seconds": [profile.content.min_seconds, profile.content.max_seconds],
                            "voice": profile.voice.voice},
                "job": self.jobs.current(), "approvals": self.jobs.approvals.pending()}

    def save_profile(self, text):
        """Validate the TOML with the real loader before replacing the file; return an error or None."""
        with tempfile.TemporaryDirectory() as folder:
            trial = Path(folder) / "profile.toml"
            trial.write_text(text, encoding="utf-8")
            try:
                load_profile(trial)
            except Exception as exc:  # noqa: BLE001 - any parse/validation error is shown to the user
                return f"{type(exc).__name__}: {exc}"
        self.profile_path.write_text(text, encoding="utf-8")
        return None


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentContentUI/1.0"
    app: App = None  # set by make_server

    # -- plumbing ---------------------------------------------------------------------------------
    def log_message(self, fmt, *args):  # keep the console for the agent's own log
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return host in LOCAL_HOSTS

    def _send(self, status, body, content_type="application/json; charset=utf-8", extra=None):
        payload = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _error(self, status, message):
        self._send(status, {"error": message})

    def _json_body(self):
        if self.headers.get(CSRF_HEADER) != CSRF_VALUE:
            raise PermissionError("Thiếu header chống CSRF")
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            raise PermissionError("Chỉ nhận JSON")
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("Nội dung quá lớn hoặc Content-Length không hợp lệ")
        return json.loads(self.rfile.read(length) or b"{}")

    # -- routing ----------------------------------------------------------------------------------
    def do_GET(self):
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "Chỉ phục vụ localhost")
        url = urlparse(self.path)
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        parts = [unquote(p) for p in url.path.split("/") if p]
        try:
            if not parts or parts[0] == "static":
                return self._static(parts[1:] if parts else ["index.html"])
            if parts[0] == "files":
                return self._file("/".join(parts[1:]))
            if parts[0] == "api":
                return self._api_get(parts[1:], query)
        except Exception as exc:  # noqa: BLE001 - report instead of dropping the connection
            return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"{type(exc).__name__}: {exc}")
        return self._error(HTTPStatus.NOT_FOUND, "Không có trang này")

    do_HEAD = do_GET

    def _api_get(self, parts, query):
        app = self.app
        if parts == ["status"]:
            return self._send(HTTPStatus.OK, app.status())
        if parts == ["runs"]:
            return self._send(HTTPStatus.OK, data.list_runs(app.runs_root))
        if len(parts) >= 2 and parts[0] == "runs":
            if not RUN_ID.match(parts[1]):
                return self._error(HTTPStatus.BAD_REQUEST, "run id không hợp lệ")
            if len(parts) == 2:
                detail = data.run_detail(app.runs_root, parts[1])
                return self._send(HTTPStatus.OK, detail) if detail else self._error(HTTPStatus.NOT_FOUND, "Không có run")
            if parts[2:] == ["events"]:
                try:
                    after = max(0, int(query.get("after", 0)))
                except ValueError:
                    return self._error(HTTPStatus.BAD_REQUEST, "Tham số after không hợp lệ")
                return self._send(HTTPStatus.OK, data.run_events(app.runs_root, parts[1], after))
        if parts == ["eval"]:
            return self._send(HTTPStatus.OK, data.eval_reports(app.eval_root))
        if parts == ["config"]:
            return self._send(HTTPStatus.OK, {
                "profile": app.profile_path.read_text(encoding="utf-8") if app.profile_path.exists() else "",
                "agent": app.agent_path.read_text(encoding="utf-8") if app.agent_path.exists() else ""})
        return self._error(HTTPStatus.NOT_FOUND, "Không có API này")

    def do_POST(self):
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "Chỉ phục vụ localhost")
        try:
            body = self._json_body()
        except PermissionError as exc:
            return self._error(HTTPStatus.FORBIDDEN, str(exc))
        except ValueError as exc:
            return self._error(HTTPStatus.BAD_REQUEST, str(exc))
        parts = [p for p in urlparse(self.path).path.split("/") if p]
        try:
            return self._api_post(parts[1:] if parts[:1] == ["api"] else [], body)
        except Busy as exc:
            return self._error(HTTPStatus.CONFLICT, str(exc))
        except (ValueError, TypeError, KeyError) as exc:
            return self._error(HTTPStatus.BAD_REQUEST, f"Dữ liệu không hợp lệ: {exc}")

    def _api_post(self, parts, body):
        jobs = self.app.jobs
        if parts == ["run"]:
            run_id = body.get("run_id") or None
            if run_id and not RUN_ID.match(run_id):
                raise ValueError("run id")
            job = jobs.start_run(topic=(body.get("topic") or "").strip() or None, count=body.get("count", 1),
                                 until=body.get("until") or None, run_id=run_id, start=body.get("start") or None)
            return self._send(HTTPStatus.ACCEPTED, job)
        if parts == ["publish"]:
            if not RUN_ID.match(str(body["run_id"])):
                raise ValueError("run id")
            topic = int(body["topic"])
            if topic < 1:
                raise ValueError("topic")
            return self._send(HTTPStatus.ACCEPTED, jobs.start_publish(body["run_id"], topic))
        if parts == ["chat"]:
            message = str(body.get("message", "")).strip()
            if not message:
                raise ValueError("Câu hỏi trống")
            return self._send(HTTPStatus.ACCEPTED, jobs.start_chat(message, new=bool(body.get("new"))))
        if parts == ["approve"]:
            found = jobs.approvals.answer(body["id"], bool(body.get("allowed")))
            return self._send(HTTPStatus.OK if found else HTTPStatus.NOT_FOUND, {"ok": found})
        if parts == ["tiktok-login"]:
            return self._send(HTTPStatus.ACCEPTED, jobs.start_tiktok_login())
        if parts == ["shutdown"]:
            if jobs.busy() and not body.get("force"):
                raise Busy("Agent đang chạy; tắt bây giờ sẽ dừng việc đó giữa chừng")
            for request in jobs.approvals.pending():  # nobody will be left to answer them
                jobs.approvals.answer(request["id"], False)
            self._send(HTTPStatus.ACCEPTED, {"ok": True})
            # shutdown() waits for serve_forever() to return, so it cannot run on this request's thread
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return None
        if parts == ["config", "profile"]:
            if jobs.busy():
                raise Busy("Không sửa hồ sơ khi agent đang chạy")
            error = self.app.save_profile(str(body.get("text", "")))
            return self._send(HTTPStatus.BAD_REQUEST if error else HTTPStatus.OK, {"ok": not error, "error": error})
        return self._error(HTTPStatus.NOT_FOUND, "Không có API này")

    # -- files ------------------------------------------------------------------------------------
    def _static(self, parts):
        target = (STATIC / "/".join(parts)).resolve()
        if not target.is_relative_to(STATIC.resolve()) or not target.is_file() or target.suffix not in STATIC_TYPES:
            return self._error(HTTPStatus.NOT_FOUND, "Không có tệp")
        self._send(HTTPStatus.OK, target.read_bytes(), STATIC_TYPES[target.suffix])

    def _file(self, relative):
        target = data.resolve_file(self.app.runs_root, relative)
        if target is None:
            return self._error(HTTPStatus.NOT_FOUND, "Không có tệp")
        size = target.stat().st_size
        start, end = 0, size - 1
        match = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
        status = HTTPStatus.OK
        if match and (match.group(1) or match.group(2)):
            if match.group(1):
                start = int(match.group(1))
                end = min(int(match.group(2)), size - 1) if match.group(2) else size - 1
            else:  # suffix range: the last N bytes
                start = max(0, size - int(match.group(2)))
            if start > end or start >= size:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            status = HTTPStatus.PARTIAL_CONTENT
        self.send_response(status)
        self.send_header("Content-Type", data.SERVED_SUFFIXES[target.suffix.lower()])
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("X-Content-Type-Options", "nosniff")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with target.open("rb") as handle:
            handle.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = handle.read(min(CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (ConnectionResetError, BrokenPipeError):  # the player seeks by dropping connections
                pass


class UIServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second process bind a port that is already in use, so a second launch
    # would silently start another server; take the port exclusively there instead.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(app=None, host="127.0.0.1", port=8765):
    handler = type("BoundHandler", (Handler,), {"app": app or App()})
    return UIServer((host, port), handler)


def _post_local(port, path, body):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("POST", path, json.dumps(body), {CSRF_HEADER: CSRF_VALUE, "Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, json.loads(response.read() or b"{}")
    finally:
        conn.close()


def is_running(port):
    """True when this UI (not some other program) already answers on the port.
    Checks the Server header, not /api/status: that one waits for Ollama, which may be off."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("HEAD", "/")
        return (conn.getresponse().getheader("Server") or "").startswith(Handler.server_version)
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def stop(port=8765, force=False):
    """Turn off a running UI through its own shutdown API; returns a process exit code."""
    try:
        status, payload = _post_local(port, "/api/shutdown", {"force": force})
    except OSError:
        print(f"Giao diện không chạy ở cổng {port}.")
        return 0
    if status == HTTPStatus.ACCEPTED:
        print("Đã tắt giao diện.")
        return 0
    print(f"Chưa tắt: {payload.get('error', status)}"
          + (". Thêm --force để tắt luôn." if status == HTTPStatus.CONFLICT else ""))
    return 1


def serve(port=8765, open_browser=True):
    import webbrowser
    try:
        server = make_server(port=port)
    except OSError:
        if not is_running(port):
            raise
        url = f"http://127.0.0.1:{port}/"
        print(f"Giao diện đã bật sẵn: {url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        return 0
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Giao diện AgentContent: {url}  (tắt: nút Tắt trên trang, UI_STOP.cmd hoặc Ctrl+C)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
        print("Đã tắt giao diện.")
    except KeyboardInterrupt:
        print("\nĐã tắt giao diện.")
    finally:
        server.server_close()
    return 0
