from pathlib import Path
import tempfile
import unittest

from agentcontent.config import ROOT, load_agent_config, load_profile


class ConfigTests(unittest.TestCase):
    def test_repository_configs_load(self):
        config = load_agent_config()
        profile = load_profile()
        self.assertEqual(config.model.provider, "ollama")
        self.assertTrue(profile.content.niches)
        self.assertEqual(config.paths.resolve("runs"), ROOT / "runs/agent")

    def test_missing_file_uses_defaults(self):
        config = load_agent_config(Path("does-not-exist.toml"))
        self.assertEqual(config.model.name, "qwen3:4b-instruct")

    def test_unknown_key_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agent.toml"
            path.write_text('[model]\nnmae = "x"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_agent_config(path)

    def test_invalid_publish_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.toml"
            path.write_text('[publish]\nmode = "spam"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_profile(path)


if __name__ == "__main__":
    unittest.main()
