"""Publishing. LocalExport works today; TikTokPublisher plugs in once API credentials exist.

A Publisher takes a finished video package and returns a status dict. Modes from the profile:
  export: write the upload-ready package only
  draft:  send to the creator's TikTok inbox/drafts (Content Posting API, scope video.upload)
  auto:   publish directly (scope video.publish; unaudited apps can only post privately)
"""

from dataclasses import asdict, is_dataclass
from pathlib import Path
import shutil
import time

import httpx

from agentcontent.harness import ToolError, ToolResult


class LocalExport:
    name = "local_export"

    def publish(self, workspace, package):
        export = workspace.path("export/placeholder").parent
        video = workspace.path(package["video"])
        shutil.copy2(video, export / "video.mp4")
        caption = package["caption"].strip()
        tags = " ".join(package["hashtags"])
        (export / "caption.txt").write_text(f"{caption}\n\n{tags}\n", encoding="utf-8")
        lines = [f"# {package['title']}", ""] + [f"- {s['title']} — {s['url']}" for s in package["sources"]]
        (export / "sources.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"status": "exported", "publisher": self.name, "folder": str(export)}


TIKTOK_API = "https://open.tiktokapis.com"
MB = 1_000_000


def upload_plan(size, chunk_size=10 * MB):
    """Chunks for TikTok FILE_UPLOAD: whole file when ≤ 64 MB, otherwise fixed chunks with the trailing
    bytes merged into the last one. Returns (chunk_size, [(first_byte, last_byte), ...])."""
    if size <= 0:
        raise ToolError("Video rỗng (0 byte), không thể tải lên TikTok")
    if size <= 64 * MB:
        return size, [(0, size - 1)]
    count = size // chunk_size
    ranges = [(i * chunk_size, (i + 1) * chunk_size - 1) for i in range(count)]
    ranges[-1] = (ranges[-1][0], size - 1)
    return chunk_size, ranges


class TikTokPublisher:
    """TikTok Content Posting API with FILE_UPLOAD.

    draft: upload to the creator's inbox (scope video.upload); they finish posting in the app.
    auto:  direct post (scope video.publish) with the privacy level from the profile.
    """
    name = "tiktok"

    def __init__(self, access_token=None, mode="draft", settings=None, client=None, poll_seconds=3.0):
        self.access_token = access_token
        self.mode = mode
        self.settings = settings or {}
        self.client = client
        self.poll_seconds = poll_seconds

    def _http(self):
        if self.client is None:
            self.client = httpx.Client(timeout=120, trust_env=False)
        return self.client

    def _api(self, path, body=None):
        try:
            response = self._http().post(TIKTOK_API + path, json=body, headers={
                "Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json; charset=UTF-8"})
        except httpx.HTTPError as exc:
            raise ToolError(f"TikTok API {path} lỗi kết nối: {exc}") from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        error = payload.get("error") or {}
        if response.status_code != 200 or error.get("code", "ok") != "ok":
            raise ToolError(f"TikTok API {path} lỗi {response.status_code}: {error.get('code', '')} "
                            f"{error.get('message', '')} (log_id {error.get('log_id', '?')})".strip())
        return payload.get("data") or {}

    def _upload(self, url, video, size, ranges):
        with open(video, "rb") as handle:
            for first, last in ranges:
                handle.seek(first)
                try:
                    response = self._http().put(url, content=handle.read(last - first + 1), headers={
                        "Content-Type": "video/mp4", "Content-Length": str(last - first + 1),
                        "Content-Range": f"bytes {first}-{last}/{size}"})
                except httpx.HTTPError as exc:
                    raise ToolError(f"Tải video lên TikTok lỗi kết nối ở đoạn {first}-{last}: {exc}") from exc
                if response.status_code not in (201, 206):
                    raise ToolError(f"Tải video lên TikTok lỗi HTTP {response.status_code} ở đoạn {first}-{last}")

    def _wait(self, publish_id, attempts=20):
        status = {}
        for _ in range(attempts):
            status = self._api("/v2/post/publish/status/fetch/", {"publish_id": publish_id})
            if status.get("status") in {"SEND_TO_USER_INBOX", "PUBLISH_COMPLETE", "FAILED"}:
                break
            time.sleep(self.poll_seconds)
        return status

    def publish(self, workspace, package):
        if not self.access_token:
            raise ToolError("Chưa đăng nhập TikTok (chạy: python -m agentcontent tiktok-login). "
                            "Video đã được xuất ra thư mục export.")
        video = Path(workspace.path(package["video"]))
        size = video.stat().st_size
        chunk_size, ranges = upload_plan(size)
        source = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk_size,
                  "total_chunk_count": len(ranges)}
        if self.mode == "auto":
            creator = self._api("/v2/post/publish/creator_info/query/")
            privacy = self.settings.get("privacy_level", "SELF_ONLY")
            options = creator.get("privacy_level_options") or []
            if options and privacy not in options:
                raise ToolError(f"Tài khoản không cho phép quyền riêng tư {privacy}; chọn một trong {options}")
            seconds = package.get("seconds")
            limit = creator.get("max_video_post_duration_sec")
            if seconds and limit and seconds > limit:
                raise ToolError(f"Video dài {seconds:.0f}s, tài khoản chỉ cho đăng tối đa {limit}s")
            caption = (package["caption"].strip() + " " + " ".join(package["hashtags"])).strip()
            post_info = {"title": caption[:2200], "privacy_level": privacy,
                         "disable_comment": bool(self.settings.get("disable_comment") or creator.get("comment_disabled")),
                         "disable_duet": bool(self.settings.get("disable_duet") or creator.get("duet_disabled")),
                         "disable_stitch": bool(self.settings.get("disable_stitch") or creator.get("stitch_disabled")),
                         "is_aigc": bool(self.settings.get("ai_generated_label", True))}
            init = self._api("/v2/post/publish/video/init/", {"post_info": post_info, "source_info": source})
        else:
            init = self._api("/v2/post/publish/inbox/video/init/", {"source_info": source})
        self._upload(init["upload_url"], video, size, ranges)
        status = self._wait(init["publish_id"])
        if status.get("status") == "FAILED":
            raise ToolError(f"TikTok từ chối video: {status.get('fail_reason', 'không rõ')}")
        return {"status": status.get("status", "PROCESSING"), "publisher": self.name, "mode": self.mode,
                "publish_id": init["publish_id"], "post_ids": status.get("publicaly_available_post_id", [])}


def build_package(workspace, script, sources):
    """sources: SourceStore records; only those cited by the script are listed."""
    from agentcontent.tools.verify import script_lines
    cited = {pid.split("-", 1)[0] for line in script_lines(script) for pid in line["sources"]}
    sources = [s for s in sources if s["id"] in cited]
    hashtags = []
    for tag in script.get("hashtags", []):
        tag = "#" + tag.strip().lstrip("#").replace(" ", "")
        if len(tag) > 1 and tag.casefold() not in {h.casefold() for h in hashtags}:
            hashtags.append(tag)
    return {"title": script["title"], "caption": script.get("caption", ""), "hashtags": hashtags,
            "video": "video.mp4", "sources": [{"title": s["title"], "url": s["url"]} for s in sources]}


def publish_package(workspace, package, mode, token=None, settings=None, client=None):
    """Always export locally; additionally push to TikTok when the mode asks for it.
    settings: the profile's [publish] section (privacy level, comment/duet/stitch, AI label)."""
    if is_dataclass(settings):
        settings = asdict(settings)
    result = {"mode": mode, "export": LocalExport().publish(workspace, package)}
    if mode in {"draft", "auto"}:
        try:
            result["tiktok"] = TikTokPublisher(token, mode, settings, client).publish(workspace, package)
        except ToolError as exc:
            result["tiktok"] = {"status": "skipped", "reason": str(exc)}
    return result


def tiktok_token():
    """Saved TikTok access token (refreshed if needed), or None when not signed in or refresh failed."""
    from agentcontent.tiktok_auth import TikTokAuthError, access_token
    try:
        return access_token()
    except TikTokAuthError:
        return None


def publish_tiktok(ctx, mode="draft"):
    from agentcontent.tools.research import source_store
    data = ctx.workspace.read_json("verified.json") or {}
    if not data.get("script") or not Path(ctx.workspace.path("video.mp4")).exists():
        raise ToolError("Chưa có video và kịch bản đã kiểm chứng trong run này")
    package = build_package(ctx.workspace, data["script"], source_store(ctx).all())
    package["seconds"] = (ctx.workspace.read_json("produce.json") or {}).get("seconds")
    settings = getattr(ctx.profile, "publish", None)
    result = publish_package(ctx.workspace, package, mode, tiktok_token(), settings)
    return ToolResult(True, f"Kết quả đăng: {result}", data=result)


def register(registry):
    registry.tool("publish_tiktok", "Đăng video của run lên TikTok (draft: gửi vào hộp nháp, auto: đăng luôn). "
                  "Luôn xuất kèm bản local.", {"type": "object", "properties": {
                      "mode": {"type": "string", "enum": ["draft", "auto"], "default": "draft"}}},
                  side_effect="external")(publish_tiktok)
