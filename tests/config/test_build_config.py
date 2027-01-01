"""Check provider activation and the resulting LiteLLM configuration."""

import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BUILD_CONFIG = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "litellm/build-config.py")
)
ENCODER_PROVIDER = "llamacpp-cuda"
ENCODER_MODEL = "local-llamacpp-cuda-qwen3-8b"


class DecidealotEncoderActivationTest(unittest.TestCase):
    def test_generated_ollama_configuration_keeps_phi_cpu_only(self):
        repository = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            litellm = workspace / "litellm"
            shutil.copytree(repository / "litellm/config", litellm / "config")
            shutil.copyfile(
                repository / "litellm/build-config.py", litellm / "build-config.py"
            )
            (workspace / ".env").write_text(
                "OLLAMA=1\nOLLAMA_CUDA=1\n", encoding="utf-8"
            )
            subprocess.run(
                [sys.executable, str(litellm / "build-config.py")],
                check=True,
                capture_output=True,
                text=True,
            )
            generated = (litellm / "config.yaml").read_text(encoding="utf-8")
            models = BUILD_CONFIG["extract_model_names"](generated)
            self.assertIn("local-ollama-cpu-dolphin-phi", models)
            self.assertIn("local-ollama-cuda-qwen3-abliterated-16b", models)
            self.assertNotIn("local-ollama-cuda-dolphin-phi", generated)
            self.assertNotIn("ollama-cuda-f16", generated)

    def test_generated_configuration_includes_default_encoder(self):
        repository = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            litellm = workspace / "litellm"
            shutil.copytree(repository / "litellm/config", litellm / "config")
            shutil.copyfile(
                repository / "litellm/build-config.py", litellm / "build-config.py"
            )
            (workspace / ".env").write_text("DECIDEALOT=1\n", encoding="utf-8")
            subprocess.run(
                [sys.executable, str(litellm / "build-config.py")],
                check=True,
                capture_output=True,
                text=True,
            )
            generated = (litellm / "config.yaml").read_text(encoding="utf-8")
            self.assertIn(ENCODER_MODEL, BUILD_CONFIG["extract_model_names"](generated))

    def test_encoder_follows_default_and_explicit_provider_selection(self):
        cases = [
            ({}, False),
            ({"DECIDEALOT": "1"}, True),
            ({"DECIDEALOT_CUDA": "1"}, True),
            ({"DECIDEALOT": "1", "DECIDEALOT_CLM_ENABLED": ""}, True),
            ({"DECIDEALOT": "1", "DECIDEALOT_CLM_ENABLED": "true"}, True),
            ({"DECIDEALOT": "1", "DECIDEALOT_CLM_ENABLED": "false"}, False),
            ({"DECIDEALOT_CUDA": "1", "DECIDEALOT_CLM_ENABLED": "false"}, False),
            ({"DECIDEALOT": "0", "DECIDEALOT_CLM_ENABLED": "true"}, False),
            ({"LLAMACPP_CUDA": "1", "DECIDEALOT_CLM_ENABLED": "false"}, True),
        ]
        for environment, expected in cases:
            with self.subTest(environment=environment):
                providers = BUILD_CONFIG["active_providers"](environment)
                self.assertEqual(ENCODER_PROVIDER in providers, expected)
                self.assertEqual(providers.count(ENCODER_PROVIDER), int(expected))


class ImagiesActivationTest(unittest.TestCase):
    def test_generated_config_activates_each_imagies_profile(self):
        repository = Path(__file__).resolve().parents[2]
        cases = (
            ("IMAGIES=1\n", {"cpu"}),
            ("IMAGIES_CUDA=1\n", {"cuda"}),
            ("IMAGIES=1\nIMAGIES_CUDA=1\n", {"cpu", "cuda"}),
        )
        for flags, enabled in cases:
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as directory:
                workspace = Path(directory)
                litellm = workspace / "litellm"
                shutil.copytree(repository / "litellm/config", litellm / "config")
                shutil.copyfile(
                    repository / "litellm/build-config.py", litellm / "build-config.py"
                )
                (workspace / ".env").write_text(flags, encoding="utf-8")
                subprocess.run(
                    [sys.executable, str(litellm / "build-config.py")],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                generated = (litellm / "config.yaml").read_text(encoding="utf-8")
                models = BUILD_CONFIG["extract_model_names"](generated)
                self.assertEqual(
                    {
                        device
                        for device in ("cpu", "cuda")
                        if f"local-imagies-{device}-sd-turbo" in models
                    },
                    enabled,
                )
                for device, service in (("cpu", "imagies"), ("cuda", "imagies-cuda")):
                    self.assertEqual(f"http://{service}:7234/v1" in generated, device in enabled)
                self.assertNotIn("local-sdcpp-", generated)


class MediaOriginTest(unittest.TestCase):
    def generate_config(self, settings, overrides=None):
        repository = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            litellm = workspace / "litellm"
            shutil.copytree(repository / "litellm/config", litellm / "config")
            shutil.copyfile(
                repository / "litellm/build-config.py", litellm / "build-config.py"
            )
            (workspace / ".env").write_text(settings, encoding="utf-8")
            env = dict(os.environ)
            for flag in BUILD_CONFIG["MEDIA_FLAGS"]:
                for key in (flag, f"{flag}_URL", f"{flag}_AUTH_TOKEN"):
                    env.pop(key, None)
            env.update(overrides or {})
            result = subprocess.run(
                [sys.executable, str(litellm / "build-config.py")],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            output = litellm / "config.yaml"
            return result, output.read_text(encoding="utf-8") if output.exists() else ""

    def test_external_cpu_and_local_cuda_use_independent_origins(self):
        result, config = self.generate_config(
            "TALKIES_URL=http://ignored.example:8000\nTALKIES_CUDA=1\n",
            {"TALKIES_URL": "https://speech.example"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('api_base: "https://speech.example/v1"', config)
        self.assertIn("api_base: http://talkies-cuda:8000/v1", config)
        self.assertNotIn("api_base: http://talkies:8000/v1", config)
        self.assertNotIn("ignored.example", config)

    def test_external_cuda_enables_mcp_and_preserves_cpu_opt_out(self):
        result, config = self.generate_config(
            "TALKIES_CUDA_URL=http://speech-cuda.example:8000\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('api_base: "http://speech-cuda.example:8000/v1"', config)
        self.assertIn("mcp_servers:", config)
        self.assertNotIn("api_base: http://talkies:8000/v1", config)

    def test_external_media_keeps_local_variants_and_rewrites_mcp_origins(self):
        result, config = self.generate_config(
            "IMAGIES=1\n"
            "IMAGIES_CUDA_URL=https://images.example\n"
            "IMAGIES_CUDA_AUTH_TOKEN=example-test-token\n"
            "AUDIOLLA_URL=http://audio.example:8000\n"
            "AUDIOLLA_CUDA=1\n"
            "FLICKIES_CUDA_URL=https://video.example\n"
            "FLICKIES=1\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("api_base: http://imagies:7234/v1", config)
        self.assertIn('api_base: "https://images.example/v1"', config)
        self.assertIn("api_key: os.environ/IMAGIES_CUDA_AUTH_TOKEN", config)
        self.assertNotIn("example-test-token", config)
        for origin in (
            "http://audio.example:8000", "http://audiolla-cuda:8000",
            "https://video.example", "http://flickies:8000",
        ):
            self.assertIn(f'url: "{origin}/v1/mcp/"', config)

    def test_flickies_url_alone_enables_native_mcp_and_operator_endpoints(self):
        result, config = self.generate_config("FLICKIES_URL=http://video.example:8000\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('url: "http://video.example:8000/v1/mcp/"', config)
        self.assertIn("mcp_tools:", config)
        self.assertNotIn("flickies_cuda:", config)

    def test_invalid_origins_fail_without_echoing_credentials(self):
        for origin in (
            "ftp://speech.example",
            "https://speech.example/v1",
            "https://speech.example/",
            "https://speech.example:65536",
            "https://user:example-password@speech.example",
        ):
            with self.subTest(origin=origin):
                result, config = self.generate_config(f"TALKIES_URL={origin}\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("TALKIES_URL must be an HTTP(S) origin", result.stderr)
                self.assertNotIn(origin, result.stderr)
                self.assertEqual(config, "")


if __name__ == "__main__":
    unittest.main()
