"""TikTok sign-in for the publish step (Login Kit for Desktop, OAuth 2 with PKCE).

`python -m agentcontent tiktok-login` opens the consent page in the default browser once. TikTok sends the
code back to a small server on 127.0.0.1, the code is exchanged for tokens, and the tokens are saved
outside the repository. An access token lasts about 2 hours; it is refreshed automatically with the refresh
token (about a year, rotated on every refresh).

Client key and secret come from the environment (TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET) or from `.env`
(`Client_key = ...`, `Client secret = ...` are accepted as written by hand).
"""

import hashlib
import json
import os
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from agentcontent.config import ROOT

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
USER_INFO_URL = "https://open.tiktokapis.com/v2/user/info/?fields=open_id,display_name"
SCOPES = ("user.info.basic", "video.upload", "video.publish")
REDIRECT_PORT = 3455
REDIRECT_URI = f"http://127.0.0.1:{REDIRECT_PORT}/callback/"
TOKEN_FILE = Path.home() / ".agentcontent" / "tiktok_token.json"
REFRESH_MARGIN_SECONDS = 300
LOGIN_TIMEOUT_SECONDS = 300

KEY_NAMES = ("tiktok_client_key", "client_key")
SECRET_NAMES = ("tiktok_client_secret", "client_secret")


class TikTokAuthError(RuntimeError):
    pass


def _normalise(name: str) -> str:
    return "_".join(name.strip().lower().replace("-", " ").split())


def read_env_file(path: Path) -> dict:
    """Parse a hand-written .env: `NAME=value` or `Name with spaces = value`, optional quotes and comments."""
    values = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        values[_normalise(name)] = value.strip().strip("'\"")
    return values


def client_credentials(environ=None, env_file: Path = ROOT / ".env") -> tuple:
    environ = os.environ if environ is None else environ
    found = {_normalise(k): v for k, v in read_env_file(env_file).items()}
    found.update({_normalise(k): v for k, v in environ.items() if _normalise(k) in KEY_NAMES + SECRET_NAMES})
    key = next((found[n] for n in KEY_NAMES if found.get(n)), None)
    secret = next((found[n] for n in SECRET_NAMES if found.get(n)), None)
    if not key or not secret:
        raise TikTokAuthError("Thiếu Client key hoặc Client secret của app TikTok (đặt TIKTOK_CLIENT_KEY và "
                              "TIKTOK_CLIENT_SECRET, hoặc ghi vào .env)")
    return key, secret


def pkce_pair() -> tuple:
    """TikTok's desktop flow wants the hex SHA-256 of the verifier (not base64url as in RFC 7636)."""
    verifier = secrets.token_urlsafe(72)[:96]  # 96 chars from [A-Za-z0-9-_], inside TikTok's 43–128 range
    return verifier, hashlib.sha256(verifier.encode("ascii")).hexdigest()


def authorize_url(client_key: str, state: str, challenge: str, redirect_uri: str = REDIRECT_URI,
                  scopes=SCOPES) -> str:
    return AUTH_URL + "?" + urlencode({
        "client_key": client_key, "response_type": "code", "scope": ",".join(scopes),
        "redirect_uri": redirect_uri, "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256"})


def _http(client):
    if client is not None:
        return client
    import httpx
    return httpx.Client(timeout=30, trust_env=False)


def _token_request(client, form: dict, now: float) -> dict:
    response = _http(client).post(TOKEN_URL, data=form,
                                  headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code != 200 or not payload.get("access_token"):
        reason = payload.get("error_description") or payload.get("error") or response.text[:200]
        raise TikTokAuthError(f"TikTok từ chối cấp token (HTTP {response.status_code}): {reason}")
    return {**payload, "obtained_at": now}


def exchange_code(code: str, verifier: str, client_key: str, client_secret: str, client=None,
                  redirect_uri: str = REDIRECT_URI, now=time.time) -> dict:
    return _token_request(client, {
        "client_key": client_key, "client_secret": client_secret, "code": code,
        "grant_type": "authorization_code", "redirect_uri": redirect_uri, "code_verifier": verifier}, now())


def refresh(token: dict, client_key: str, client_secret: str, client=None, now=time.time) -> dict:
    return _token_request(client, {
        "client_key": client_key, "client_secret": client_secret, "grant_type": "refresh_token",
        "refresh_token": token["refresh_token"]}, now())


def save_token(token: dict, path: Path = TOKEN_FILE) -> None:
    """Owner-only file (0600 on POSIX; on Windows the user profile ACL already limits access)."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(token, ensure_ascii=False, indent=1))
    os.replace(temp, path)


def load_token(path: Path = TOKEN_FILE):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def expires_at(token: dict, field: str = "expires_in") -> float:
    return token.get("obtained_at", 0) + token.get(field, 0)


def access_token(path: Path = TOKEN_FILE, environ=None, client=None, now=time.time, credentials=None):
    """A usable access token: TIKTOK_ACCESS_TOKEN if set, else the saved one (refreshed when close to
    expiry). Returns None when the user has never signed in."""
    environ = os.environ if environ is None else environ
    if environ.get("TIKTOK_ACCESS_TOKEN"):
        return environ["TIKTOK_ACCESS_TOKEN"]
    token = load_token(path)
    if not token:
        return None
    if now() < expires_at(token) - REFRESH_MARGIN_SECONDS:
        return token["access_token"]
    if now() >= expires_at(token, "refresh_expires_in"):
        raise TikTokAuthError("Phiên đăng nhập TikTok đã hết hạn; chạy lại: python -m agentcontent tiktok-login")
    key, secret = credentials or client_credentials(environ)
    token = refresh(token, key, secret, client, now)
    save_token(token, path)
    return token["access_token"]


class _CallbackServer(HTTPServer):
    result: dict


class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (http.server naming)
        url = urlsplit(self.path)
        if url.path.rstrip("/") != "/callback":
            self.send_error(404)
            return
        self.server.result = {k: v[0] for k, v in parse_qs(url.query).items()}
        ok = "code" in self.server.result
        body = ("<h2>Đã kết nối TikTok. Quay lại cửa sổ terminal.</h2>" if ok else
                "<h2>TikTok không cấp quyền. Xem thông báo ở terminal.</h2>")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(f"<html><body style='font-family:sans-serif'>{body}</body></html>".encode("utf-8"))

    def log_message(self, *args):
        pass


def wait_for_callback(port: int = REDIRECT_PORT, timeout: float = LOGIN_TIMEOUT_SECONDS) -> dict:
    server = _CallbackServer(("127.0.0.1", port), _CallbackHandler)
    server.result = {}
    server.timeout = 1
    deadline = time.monotonic() + timeout
    try:
        while not server.result and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if not server.result:
        raise TikTokAuthError(f"Không nhận được phản hồi từ TikTok sau {timeout:.0f} giây")
    return server.result


def login(open_browser=webbrowser.open, client=None, path: Path = TOKEN_FILE, log=print,
          wait=wait_for_callback) -> dict:
    """Full consent flow. Returns the saved token (the caller must not print it)."""
    key, secret = client_credentials()
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    url = authorize_url(key, state, challenge)
    result, failure = {}, []

    def listen():
        try:
            result.update(wait())
        except TikTokAuthError as exc:  # e.g. timeout: report it instead of a misleading state error
            failure.append(exc)

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    log("Mở trang cấp quyền TikTok trong trình duyệt. Nếu trình duyệt không tự mở, dán link này vào Chrome:")
    log(url)
    open_browser(url)
    listener.join()
    if failure:
        raise failure[0]
    if result.get("state") != state:
        raise TikTokAuthError("Phản hồi TikTok sai mã state; hãy chạy lại lệnh")
    if "code" not in result:
        raise TikTokAuthError(f"TikTok báo lỗi: {result.get('error_description') or result.get('error')}")
    token = exchange_code(result["code"], verifier, key, secret, client)
    save_token(token, path)
    return token


def display_name(token: str, client=None) -> str:
    response = _http(client).get(USER_INFO_URL, headers={"Authorization": f"Bearer {token}"})
    try:
        return response.json()["data"]["user"].get("display_name", "?")
    except (ValueError, KeyError, TypeError):
        return "?"
