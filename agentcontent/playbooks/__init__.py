"""Playbooks: phase system prompts stored as editable markdown files (like SKILL.md)."""

from datetime import datetime
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent
WEEKDAYS = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"]


class _Defaults(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def profile_vars(profile):
    if profile is None:
        return {}
    content = profile.content
    return {
        "channel": profile.channel.name, "audience": profile.channel.audience,
        "niches": ", ".join(content.niches) or "mọi chủ đề", "keywords": ", ".join(content.keywords) or "không có",
        "banned": ", ".join(content.banned_topics) or "không có", "tone": content.tone,
        "min_seconds": content.min_seconds, "max_seconds": content.max_seconds,
        "min_sources": content.min_sources, "min_domains": content.min_domains,
        "extra": content.extra_instructions or "không có", "hashtags": " ".join(profile.publish.hashtags),
    }


def load(name, profile=None, **variables):
    now = datetime.now()
    values = _Defaults(today=f"{WEEKDAYS[now.weekday()]}, {now:%d/%m/%Y %H:%M}", **profile_vars(profile))
    values.update(variables)
    text = (DIRECTORY / f"{name}.md").read_text(encoding="utf-8")
    return text.format_map(values).strip()
