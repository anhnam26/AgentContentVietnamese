from pathlib import Path
import tempfile
import unittest

from agentcontent.config import PathConfig, ROOT, load_agent_config, load_profile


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

    def test_invalid_provider_and_tool_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_provider = Path(tmp) / "provider.toml"
            bad_provider.write_text('[model]\nprovider = "anthropic"\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "provider"):
                load_agent_config(bad_provider)

            bad_mode = Path(tmp) / "tool_mode.toml"
            bad_mode.write_text('[model]\ntool_mode = "xml"\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "tool_mode"):
                load_agent_config(bad_mode)

    def test_invalid_publish_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.toml"
            path.write_text('[publish]\nmode = "spam"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_profile(path)

    def test_invalid_video_duration_bounds(self):
        cases = [
            "[content]\nmin_seconds = 5\nmax_seconds = 60\n",
            "[content]\nmin_seconds = 90\nmax_seconds = 45\n",
            "[content]\nmin_seconds = 45\nmax_seconds = 900\n",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for idx, body in enumerate(cases):
                path = Path(tmp) / f"profile_{idx}.toml"
                path.write_text(body, encoding="utf-8")
                with self.subTest(idx=idx), self.assertRaisesRegex(ValueError, "Thời lượng"):
                    load_profile(path)

    def test_path_config_resolves_absolute_path_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            abs_dir = Path(tmp).resolve()
            paths = PathConfig(runs=str(abs_dir))
            self.assertEqual(paths.resolve("runs"), abs_dir)


if __name__ == "__main__":
    unittest.main()
