"""Publishing. LocalExport works today; TikTokPublisher plugs in once API credentials exist.

A Publisher takes a finished video package and returns a status dict. Modes from the profile:
  export: write the upload-ready package only
  draft:  send to the creator's TikTok inbox/drafts (Content Posting API, scope video.upload)
  auto:   publish directly (scope video.publish; unaudited apps can only post privately)
"""

from pathlib import Path
import shutil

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


class TikTokPublisher:
    """Placeholder for the TikTok Content Posting API (OAuth token + FILE_UPLOAD flow)."""
    name = "tiktok"

    def __init__(self, access_token=None, mode="draft"):
        self.access_token = access_token
        self.mode = mode

    def publish(self, workspace, package):
        if not self.access_token:
            raise ToolError("Chưa cấu hình TikTok API (TIKTOK_ACCESS_TOKEN). Video đã được xuất ra thư mục export.")
        raise ToolError("TikTokPublisher chưa được triển khai.")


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


def publish_package(workspace, package, mode, token=None):
    """Always export locally; additionally push to TikTok when the mode asks for it."""
    result = {"mode": mode, "export": LocalExport().publish(workspace, package)}
    if mode in {"draft", "auto"}:
        try:
            result["tiktok"] = TikTokPublisher(token, mode).publish(workspace, package)
        except ToolError as exc:
            result["tiktok"] = {"status": "skipped", "reason": str(exc)}
    return result


def publish_tiktok(ctx, mode="draft"):
    import os
    from agentcontent.tools.research import source_store
    data = ctx.workspace.read_json("verified.json") or {}
    if not data.get("script") or not Path(ctx.workspace.path("video.mp4")).exists():
        raise ToolError("Chưa có video và kịch bản đã kiểm chứng trong run này")
    package = build_package(ctx.workspace, data["script"], source_store(ctx).all())
    result = publish_package(ctx.workspace, package, mode, os.environ.get("TIKTOK_ACCESS_TOKEN"))
    return ToolResult(True, f"Kết quả đăng: {result}", data=result)


def register(registry):
    registry.tool("publish_tiktok", "Đăng video của run lên TikTok (draft: gửi vào hộp nháp, auto: đăng luôn). "
                  "Luôn xuất kèm bản local.", {"type": "object", "properties": {
                      "mode": {"type": "string", "enum": ["draft", "auto"], "default": "draft"}}},
                  side_effect="external")(publish_tiktok)
