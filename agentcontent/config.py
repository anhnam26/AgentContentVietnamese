"""Typed settings loaded from configs/agent.toml and configs/profile.toml."""

from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class ModelConfig:
    provider: str = "ollama"  # ollama | openai (any OpenAI-compatible server)
    name: str = "qwen3:4b-instruct"
    base_url: str = "http://127.0.0.1:11434"
    api_key: str = ""
    num_ctx: int = 16384
    temperature: float = 0.3
    max_tokens: int = 2048
    think: bool = False
    tool_mode: str = "native"  # native | prompt (fallback <tool_call> parsing)
    timeout_seconds: float = 300.0


@dataclass
class HarnessConfig:
    max_steps: int = 24
    max_observation_chars: int = 4000
    keep_recent_tool_results: int = 6
    time_budget_seconds: float = 1200.0
    max_retries: int = 2
    strip_citation_echo: bool = False
    explicit_script_types: bool = False


@dataclass
class PathConfig:
    runs: str = "runs/agent"
    archive_db: str = "data/archive.sqlite"
    baseline_model: str = "models/agentcontent-110m"
    eval_tasks: str = "data/eval_tasks"   # frozen evidence snapshots (news text: kept out of git)
    eval_runs: str = "runs/eval"

    def resolve(self, name):
        path = Path(getattr(self, name))
        return path if path.is_absolute() else ROOT / path


@dataclass
class AgentConfig:
    model: ModelConfig = field(default_factory=ModelConfig)
    harness: HarnessConfig = field(default_factory=HarnessConfig)
    paths: PathConfig = field(default_factory=PathConfig)


@dataclass
class ChannelProfile:
    name: str = "Kênh của tôi"
    audience: str = "người xem TikTok Việt Nam 18-35 tuổi"


@dataclass
class ContentProfile:
    geo: str = "VN"
    niches: list = field(default_factory=lambda: ["thời sự", "công nghệ", "thể thao", "giải trí"])
    keywords: list = field(default_factory=list)
    banned_topics: list = field(default_factory=list)
    tone: str = "trẻ trung, rõ ràng, khách quan"
    topics_per_run: int = 1
    min_seconds: int = 45
    max_seconds: int = 90
    min_sources: int = 3
    min_domains: int = 2
    extra_instructions: str = ""


@dataclass
class VoiceProfile:
    engine: str = "edge"
    voice: str = "vi-VN-HoaiMyNeural"
    rate: str = "+0%"


@dataclass
class VideoProfile:
    width: int = 1080
    height: int = 1920
    fps: int = 30
    font: str = ""  # empty = auto-detect a font with Vietnamese glyphs
    background_music: str = ""


@dataclass
class PublishProfile:
    mode: str = "export"  # export | draft | auto
    hashtags: list = field(default_factory=lambda: ["#tintuc", "#xuhuong"])
    privacy_level: str = "SELF_ONLY"  # auto mode; unaudited TikTok apps may only post privately
    disable_comment: bool = False
    disable_duet: bool = False
    disable_stitch: bool = False
    ai_generated_label: bool = True   # TikTok "AI-generated" label: the narration and script are AI-made


@dataclass
class CreatorProfile:
    channel: ChannelProfile = field(default_factory=ChannelProfile)
    content: ContentProfile = field(default_factory=ContentProfile)
    voice: VoiceProfile = field(default_factory=VoiceProfile)
    video: VideoProfile = field(default_factory=VideoProfile)
    publish: PublishProfile = field(default_factory=PublishProfile)


def build(cls, data):
    """Create a dataclass from nested dicts and reject unknown keys so typos surface early."""
    data = data or {}
    known = {item.name: item for item in fields(cls)}
    unknown = set(data) - set(known)
    if unknown:
        raise ValueError(f"{cls.__name__}: khóa không hợp lệ {sorted(unknown)}")
    values = {}
    for name, value in data.items():
        default = known[name].default_factory() if callable(known[name].default_factory) else None
        values[name] = build(type(default), value) if is_dataclass(default) else value
    return cls(**values)


def _read(path):
    path = Path(path)
    if not path.exists():
        return {}
    with path.open("rb") as handle:
        return tomllib.load(handle)


def load_agent_config(path=ROOT / "configs/agent.toml"):
    config = build(AgentConfig, _read(path))
    if config.model.provider not in {"ollama", "openai"}:
        raise ValueError("model.provider phải là 'ollama' hoặc 'openai'")
    if config.model.tool_mode not in {"native", "prompt"}:
        raise ValueError("model.tool_mode phải là 'native' hoặc 'prompt'")
    if not isinstance(config.harness.strip_citation_echo, bool):
        raise ValueError("harness.strip_citation_echo phải là true hoặc false")
    if not isinstance(config.harness.explicit_script_types, bool):
        raise ValueError("harness.explicit_script_types phải là true hoặc false")
    return config


def load_profile(path=ROOT / "configs/profile.toml"):
    profile = build(CreatorProfile, _read(path))
    if profile.publish.mode not in {"export", "draft", "auto"}:
        raise ValueError("publish.mode phải là export, draft hoặc auto")
    if not 10 <= profile.content.min_seconds <= profile.content.max_seconds <= 600:
        raise ValueError("Thời lượng video không hợp lệ")
    return profile
