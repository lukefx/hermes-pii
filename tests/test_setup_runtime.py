"""Private shared-venv runtime installation tests for language-only setup."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

from hermes_pii import setup_runtime as setup
from hermes_pii.languages import LANGUAGE_SPECS, SUPPORTED_LANGUAGES


def fake_generation(generation, spec):
    python = generation / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.touch()
    (python.parent.parent / "pyvenv.cfg").write_text("include-system-site-packages = false")
    return str(python)


class RuntimeSetupTests(unittest.TestCase):
    def test_unsupported_language_and_invalid_threshold_rejected_before_creating_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            invalid: list[tuple[Any, Any]] = [
                ("pt", 0.4), ("ita", 0.4), ("", 0.4), (None, 0.4),
                ("en", float("nan")), ("en", True), ("en", -0.1), ("en", 1.5),
            ]
            for language, threshold in invalid:
                with self.subTest(language=language, threshold=threshold), self.assertRaises(ValueError):
                    setup.install_runtime(runtime, language, threshold)
            self.assertFalse(runtime.exists())

    def test_publishes_shared_venv_reuses_healthy_install_and_adds_second_language_on_demand(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            with patch.object(setup, "_create_generation", side_effect=fake_generation) as create, \
                 patch.object(setup, "_install_model", return_value="ok") as add_model, \
                 patch.object(setup, "_health_check", return_value=None):
                en_receipt = setup.install_runtime(runtime, "en")
                self.assertTrue(en_receipt["ready"])
                self.assertEqual(en_receipt["schema"], 2)
                self.assertEqual(en_receipt["language"], "en")
                self.assertEqual(en_receipt["model_name"], "en_core_web_sm")
                self.assertEqual(en_receipt["model_license"], "MIT")
                self.assertTrue(Path(en_receipt["python"]).is_relative_to(runtime.resolve()))
                self.assertEqual(setup.inspect_runtime(runtime, "en"), en_receipt)
                self.assertEqual(setup.install_runtime(runtime, "en"), en_receipt)
                self.assertEqual(create.call_count, 1)
                self.assertEqual(add_model.call_count, 0)
                self.assertIsNone(setup.inspect_runtime(runtime, "it"))

                it_receipt = setup.install_runtime(runtime, "it")
                self.assertEqual(create.call_count, 1)
                self.assertEqual(add_model.call_count, 1)
                self.assertEqual(it_receipt["python"], en_receipt["python"])
                self.assertEqual(it_receipt["model_name"], "it_core_news_sm")
                self.assertEqual(it_receipt["model_license"], "CC BY-NC-SA 3.0")
                self.assertEqual(set(it_receipt["languages"]), {"en", "it"})
                en_inspected = setup.inspect_runtime(runtime, "en")
                it_inspected = setup.inspect_runtime(runtime, "it")
                assert en_inspected is not None and it_inspected is not None
                self.assertEqual(en_inspected["model_name"], "en_core_web_sm")
                self.assertEqual(it_inspected["model_name"], "it_core_news_sm")
                self.assertEqual(len(list((runtime / "generations").iterdir())), 1)

    def test_failed_second_language_install_or_health_keeps_existing_language_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            with patch.object(setup, "_create_generation", side_effect=fake_generation), \
                 patch.object(setup, "_health_check", return_value=None):
                en_receipt = setup.install_runtime(runtime, "en")
                saved_before = (runtime / "current.json").read_text(encoding="utf-8")

            with patch.object(setup, "_install_model", side_effect=RuntimeError("network down")):
                with self.assertRaises(RuntimeError):
                    setup.install_runtime(runtime, "de")
            self.assertEqual((runtime / "current.json").read_text(encoding="utf-8"), saved_before)

            with patch.object(setup, "_install_model", return_value="ok"), \
                 patch.object(setup, "_health_check", side_effect=RuntimeError("bad health")):
                with self.assertRaises(RuntimeError):
                    setup.install_runtime(runtime, "de")
            self.assertEqual((runtime / "current.json").read_text(encoding="utf-8"), saved_before)
            with patch.object(setup, "_health_check", return_value=None):
                self.assertEqual(setup.inspect_runtime(runtime, "en"), en_receipt)
                self.assertIsNone(setup.inspect_runtime(runtime, "de"))

    def test_lock_change_and_force_rebuild_fresh_generation_and_rollback_on_publish_error(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            lock = Path(directory) / "requirements.txt"
            lock.write_text("first lock", encoding="utf-8")
            with patch.object(setup, "REQUIREMENTS", lock), \
                 patch.object(setup, "_create_generation", side_effect=fake_generation) as create, \
                 patch.object(setup, "_health_check", return_value=None):
                first = setup.install_runtime(runtime, "en")
                self.assertEqual(first["requirements_sha256"], hashlib.sha256(b"first lock").hexdigest())

                rebuilt = setup.install_runtime(runtime, "en", force=True)
                self.assertEqual(create.call_count, 2)
                self.assertNotEqual(rebuilt["python"], first["python"])

                lock.write_text("changed lock", encoding="utf-8")
                self.assertIsNone(setup.inspect_runtime(runtime, "en"))
                before_fail = json.loads((runtime / "current.json").read_text(encoding="utf-8"))
                generations_before = set((runtime / "generations").iterdir())
                with patch.object(setup.os, "replace", side_effect=OSError("publish failed")):
                    with self.assertRaises(OSError):
                        setup.install_runtime(runtime, "en")
                self.assertEqual(json.loads((runtime / "current.json").read_text(encoding="utf-8")), before_fail)
                self.assertEqual(set((runtime / "generations").iterdir()), generations_before)
                self.assertEqual(list(runtime.glob(".current-*.json")), [])

    def test_receipt_rejects_symlink_outside_runtime_and_invalid_threshold(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / "runtime"
            external = root / "outside"
            python = external / "venv/bin/python"
            python.parent.mkdir(parents=True)
            python.touch()
            (python.parent.parent / "pyvenv.cfg").touch()
            generations = runtime / "generations"
            generations.mkdir(parents=True)
            (generations / "unsafe").symlink_to(external, target_is_directory=True)
            spec = LANGUAGE_SPECS["en"]
            base = {
                "schema": 2, "ready": True,
                "python": str(generations / "unsafe/venv/bin/python"),
                "requirements_sha256": setup._requirements_sha256(),
                "languages": {"en": {
                    "model_name": spec.model_name, "model_sha256": spec.sha256,
                    "model_license": spec.license, "score_threshold": 0.4,
                }},
            }
            (runtime / "current.json").write_text(json.dumps(base), encoding="utf-8")
            with patch.object(setup, "_health_check", return_value=None):
                self.assertIsNone(setup.inspect_runtime(runtime, "en"))

            safe_gen = generations / "safe"
            safe_py = fake_generation(safe_gen, spec)
            base["python"] = safe_py
            base["languages"]["en"]["score_threshold"] = float("nan")
            (runtime / "current.json").write_text(json.dumps(base), encoding="utf-8")
            with patch.object(setup, "_health_check", return_value=None):
                self.assertIsNone(setup.inspect_runtime(runtime, "en"))

    def test_health_failure_or_missing_interpreter_invalidates_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            with patch.object(setup, "_create_generation", side_effect=fake_generation):
                with patch.object(setup, "_health_check", return_value=None):
                    receipt = setup.install_runtime(runtime, "en")
                with patch.object(setup, "_health_check", side_effect=RuntimeError("broken")):
                    self.assertIsNone(setup.inspect_runtime(runtime, "en"))
                Path(receipt["python"]).unlink()
                with patch.object(setup, "_health_check", return_value=None) as health:
                    self.assertIsNone(setup.inspect_runtime(runtime, "en"))
                    health.assert_not_called()

    def test_all_five_wheels_use_fixed_url_hash_no_deps_and_60s_add_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            generation = Path(directory)
            for code in SUPPORTED_LANGUAGES:
                spec = LANGUAGE_SPECS[code]
                with self.subTest(language=code), patch.object(setup, "_run") as run:
                    setup._install_model(["uv"], "/private/python", generation, spec, timeout=60)
                    lock = (generation / f"model-{code}-requirements.txt").read_text(encoding="utf-8")
                    self.assertIn(f"{spec.model_name}-3.8.0/{spec.model_name}-3.8.0-py3-none-any.whl", lock)
                    self.assertIn(f"--hash=sha256:{spec.sha256}", lock)
                    command = run.call_args.args[0]
                    self.assertEqual(run.call_args.kwargs.get("timeout"), 60)
                    self.assertIn("--require-hashes", command)
                    self.assertIn("--no-deps", command)
                    self.assertEqual(command[command.index("--python") + 1], "/private/python")

    def test_cross_process_lock_reports_provisioning_while_held(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            self.assertFalse(setup.is_provisioning(runtime))
            with setup._provision_lock(runtime):
                self.assertTrue(setup.is_provisioning(runtime))
            self.assertFalse(setup.is_provisioning(runtime))

    def test_inspect_ocr_reports_missing_binary_missing_pack_and_installed_pack(self):
        with patch.object(setup.shutil, "which", return_value=None):
            self.assertEqual(
                setup.inspect_ocr("it"),
                {"ocr_available": False, "ocr_language": "ita", "ocr_language_installed": False},
            )
        completed = subprocess.CompletedProcess(["tesseract", "--list-langs"], 0,
                                                stdout="List of available languages (2):\neng\nita\n", stderr="")
        with patch.object(setup.shutil, "which", return_value="/usr/bin/tesseract"), \
             patch.object(setup.subprocess, "run", return_value=completed):
            self.assertEqual(
                setup.inspect_ocr("it"),
                {"ocr_available": True, "ocr_language": "ita", "ocr_language_installed": True},
            )
            self.assertEqual(
                setup.inspect_ocr("de"),
                {"ocr_available": True, "ocr_language": "deu", "ocr_language_installed": False},
            )

    def test_real_subprocess_errors_never_expose_captured_output(self):
        with self.assertRaises(RuntimeError) as caught:
            setup._run([sys.executable, "-I", "-c", "import sys; print('sensitive-input'); sys.exit(1)"])
        self.assertNotIn("sensitive-input", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_missing_and_malformed_or_v1_receipts_are_not_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            self.assertIsNone(setup.inspect_runtime(runtime, "en"))
            for content in ("invalid json", "[]", "{}", '{"ready":true}', '{"schema":1,"ready":true}'):
                with self.subTest(content=content):
                    (runtime / "current.json").write_text(content, encoding="utf-8")
                    self.assertIsNone(setup.inspect_runtime(runtime, "en"))

    def test_subprocesses_do_not_inherit_python_or_install_target_settings(self):
        with patch.dict("os.environ", {"PYTHONPATH": "secret", "PYTHONHOME": "secret",
                                       "VIRTUAL_ENV": "secret", "PIP_TARGET": "secret",
                                       "UV_PROJECT_ENVIRONMENT": "secret"}):
            environment = setup._clean_env()
        for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PIP_TARGET", "UV_PROJECT_ENVIRONMENT"):
            self.assertNotIn(key, environment)


if __name__ == "__main__":
    unittest.main()
