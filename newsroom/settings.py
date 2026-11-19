"""Project-local settings. Credentials are never serialized or returned to browsers."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = Path(r'C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe')


def read_env(path):
    values = {}
    if Path(path).is_file():
        for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
            if '=' not in line or line.lstrip().startswith('#'):
                continue
            key, value = line.removeprefix('export ').split('=', 1)
            values[key.strip()] = value.strip().strip('\"\'')
    return values


@dataclass
class Settings:
    root: Path = ROOT
    output: Path | None = None
    selected_model: str = 'nvidia/nemotron-3-ultra-550b-a55b:free'
    api_key: str = field(default='', repr=False)
    max_daily_requests: int = 30
    max_article_age_hours: int = 72
    max_topics: int = 5

    def __post_init__(self):
        self.root = Path(self.root).resolve()
        self.output = Path(self.output or self.root / 'runs/newsroom').resolve()
        if not self.output.is_relative_to(self.root):
            raise ValueError('Newsroom output must stay inside the project')
        if not self.selected_model.endswith(':free'):
            raise ValueError('Only explicit :free OpenRouter models are allowed')
        if not 1 <= self.max_daily_requests <= 100:
            raise ValueError('Daily request budget must be 1..100')

    @property
    def database(self):
        return self.output / 'newsroom.sqlite'

    @property
    def collector(self):
        return self.root / 'runs/trending_daily'


def load_settings(root=ROOT):
    root = Path(root)
    path = root / 'configs/newsroom.json'
    values = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    allowed = {'selected_model', 'max_daily_requests', 'max_article_age_hours', 'max_topics'}
    if set(values) - allowed:
        raise ValueError('Unknown newsroom configuration keys')
    env = read_env(root / '.env')
    key = os.environ.get('OPENROUTER_API_KEY') or env.get('OPENROUTER_API_KEY') or env.get('API', '')
    return Settings(root=root, api_key=key, **values)
