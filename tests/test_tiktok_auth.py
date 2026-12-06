import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from agentcontent import tiktok_auth as auth


class Response:
    def __init__(self, status, payload):
        self.status_code = status
        self.payload = payload
        self.text = str(payload)

    def json(self):
        return self.payload


class FakeTokenServer:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, data=None, headers=None):
        self.calls.append((url, data))
        return self.responses.pop(0)


def token_payload(access="a1", refresh="r1"):
    return {"access_token": access, "refresh_token": refresh, "expires_in": 7200,
            "refresh_expires_in": 15552000, "open_id": "o", "scope": "video.upload", "token_type": "Bearer"}


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_reads_hand_written_env_names(self):
        env = self.dir / ".env"
        env.write_text('API = sk-x\nClient_key = abc123\nClient secret = "s3cret"\n', encoding="utf-8")
        self.assertEqual(auth.client_credentials({}, env), ("abc123", "s3cret"))

    def test_environment_overrides_file_and_missing_values_fail(self):
        env = self.dir / ".env"
        env.write_text("Client_key = file\nClient secret = file\n", encoding="utf-8")
        self.assertEqual(auth.client_credentials({"TIKTOK_CLIENT_KEY": "env"}, env), ("env", "file"))
        with self.assertRaises(auth.TikTokAuthError):
            auth.client_credentials({}, self.dir / "missing.env")

    def test_pkce_and_authorize_url(self):
        verifier, challenge = auth.pkce_pair()
        self.assertTrue(43 <= len(verifier) <= 128)
        self.assertEqual(challenge, hashlib.sha256(verifier.encode()).hexdigest())  # hex, per TikTok desktop docs
        query = parse_qs(urlsplit(auth.authorize_url("ck", "st", challenge)).query)
        self.assertEqual(query["redirect_uri"], [auth.REDIRECT_URI])
        self.assertEqual(query["scope"], ["user.info.basic,video.upload,video.publish"])
        self.assertEqual((query["code_challenge_method"], query["state"]), (["S256"], ["st"]))


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "token.json"

    def test_exchange_sends_pkce_verifier_and_rejects_errors(self):
        server = FakeTokenServer(Response(200, token_payload()))
        token = auth.exchange_code("c", "v", "ck", "cs", server, now=lambda: 100)
        self.assertEqual((token["access_token"], token["obtained_at"]), ("a1", 100))
        form = server.calls[0][1]
        self.assertEqual((form["grant_type"], form["code_verifier"], form["redirect_uri"]),
                         ("authorization_code", "v", auth.REDIRECT_URI))
        bad = FakeTokenServer(Response(400, {"error": "invalid_grant", "error_description": "code expired"}))
        with self.assertRaisesRegex(auth.TikTokAuthError, "code expired"):
            auth.exchange_code("c", "v", "ck", "cs", bad)

    def test_access_token_refreshes_near_expiry_and_saves_rotated_token(self):
        auth.save_token({**token_payload(), "obtained_at": 0}, self.path)
        self.assertEqual(auth.access_token(self.path, {}, now=lambda: 3600), "a1")
        server = FakeTokenServer(Response(200, token_payload("a2", "r2")))
        token = auth.access_token(self.path, {}, server, now=lambda: 7000, credentials=("ck", "cs"))
        self.assertEqual(token, "a2")
        self.assertEqual(server.calls[0][1]["refresh_token"], "r1")
        self.assertEqual(auth.load_token(self.path)["refresh_token"], "r2")

    def test_access_token_prefers_env_and_handles_missing_or_dead_sessions(self):
        self.assertEqual(auth.access_token(self.path, {"TIKTOK_ACCESS_TOKEN": "env"}), "env")
        self.assertIsNone(auth.access_token(self.path, {}))
        auth.save_token({**token_payload(), "obtained_at": 0}, self.path)
        with self.assertRaisesRegex(auth.TikTokAuthError, "tiktok-login"):
            auth.access_token(self.path, {}, now=lambda: 16_000_000, credentials=("ck", "cs"))

    def test_login_checks_state_and_saves_token(self):
        opened = []

        def callback():
            time.sleep(0.05)  # the browser opens before TikTok redirects back
            return {"code": "c", "state": parse_qs(urlsplit(opened[0]).query)["state"][0]}
        server = FakeTokenServer(Response(200, token_payload()))
        with mock.patch.object(auth, "client_credentials", return_value=("ck", "cs")):
            token = auth.login(open_browser=opened.append, client=server, path=self.path, log=lambda *_: None,
                               wait=callback)
            self.assertEqual(token["access_token"], "a1")
            self.assertTrue(self.path.exists())
            with self.assertRaisesRegex(auth.TikTokAuthError, "state"):
                auth.login(open_browser=lambda url: None, client=server, path=self.path, log=lambda *_: None,
                           wait=lambda: {"code": "c", "state": "forged"})

    def test_login_reports_listener_timeout_instead_of_state_error(self):
        def timeout():
            raise auth.TikTokAuthError("Không nhận được phản hồi từ TikTok sau 300 giây")
        with mock.patch.object(auth, "client_credentials", return_value=("ck", "cs")):
            with self.assertRaisesRegex(auth.TikTokAuthError, "300 giây"):
                auth.login(open_browser=lambda url: None, client=FakeTokenServer(), path=self.path,
                           log=lambda *_: None, wait=timeout)


if __name__ == "__main__":
    unittest.main()
