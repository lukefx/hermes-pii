"""The native installer command must work from language-only settings before NLP provisioning."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hermes_pii import register
from test_plugin import PluginContext


class BootstrapContext(PluginContext):
    def __init__(self, config=None):
        super().__init__()
        self.commands = {}
        self._config = dict(config or {})

    def get_config(self, key, default=None):
        return self._config.get(key, default)

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, **kwargs):
        self.commands[name] = (setup_fn, handler_fn)


class CliTests(unittest.TestCase):
    def test_strict_host_without_abort_still_exposes_install_command_and_force_flag(self):
        context = BootstrapContext()
        with patch("hermes_pii.plugin._require_abort_support", side_effect=RuntimeError("unsupported")):
            register(context)
        setup, handler = context.commands["pii"]
        parser = argparse.ArgumentParser()
        setup(parser)
        parsed = parser.parse_args(["install", "--force"])
        self.assertEqual(parsed.pii_command, "install")
        self.assertTrue(parsed.force)
        self.assertTrue(callable(handler))
        self.assertEqual(context.hooks, {})
        self.assertEqual(context.middleware, {})

    def test_native_registration_uses_private_runtime_without_eager_start(self):
        context = BootstrapContext({"error_policy": "permissive", "language": "it"})
        client = Mock()
        client.redact.side_effect = lambda text: text.replace("hermes-pii-check@example.com", "<EMAIL_ADDRESS>")
        with patch("hermes_pii.cli.make_runtime", return_value=client) as factory:
            register(context)
            factory.assert_not_called()
            context.hooks["pre_llm_call"]()
            factory.assert_called_once()
            settings = factory.call_args.args[0]
            self.assertEqual(settings["language"], "it")
            self.assertNotIn("model_name", settings)
        self.assertIn("pii", context.commands)
        self.assertIn("llm_execution", context.middleware)

    def test_legacy_model_name_is_ignored_with_one_safe_deprecation_warning(self):
        context = BootstrapContext({
            "error_policy": "permissive",
            "language": "fr",
            "model_name": "/Users/private-user/secret-model",
        })
        with self.assertLogs("hermes_pii.plugin", level="WARNING") as logs:
            register(context)
        joined = "\n".join(logs.output)
        self.assertIn("model_name", joined)
        self.assertNotIn("private-user", joined)
        self.assertNotIn("secret-model", joined)

    def test_unsupported_language_at_runtime_applies_error_policy_without_fallback_to_en(self):
        from hermes_pii.plugin import PiiPlugin

        for policy in ("strict", "permissive"):
            with self.subTest(policy=policy):
                plugin = PiiPlugin(language="pt", error_policy=policy)
                request = {"messages": [{"role": "user", "content": "Email private@example.com"}]}
                with self.assertLogs("hermes_pii.plugin", level="WARNING"):
                    result = plugin.llm_request(request)["request"]
                if policy == "strict":
                    self.assertEqual(result, {"_hermes_pii_blocked": True})
                else:
                    self.assertEqual(result["messages"][0]["content"], "Email private@example.com")

    def test_status_reports_license_legacy_flag_and_informational_ocr_without_failing_exit(self):
        from hermes_pii.cli import print_status

        settings = {"language": "it", "score_threshold": 0.4,
                    "error_policy": "strict", "legacy_model_name_ignored": True}
        receipt = {
            "python": "/synthetic-private-python", "language": "it",
            "model_name": "it_core_news_sm", "model_license": "CC BY-NC-SA 3.0",
        }
        client = Mock()
        client.redact.return_value = "<EMAIL_ADDRESS>"
        output = io.StringIO()
        ocr = {"ocr_available": False, "ocr_language": "ita", "ocr_language_installed": False}
        with patch("hermes_pii.setup_runtime.is_provisioning", return_value=False), \
             patch("hermes_pii.setup_runtime.inspect_runtime", return_value=receipt) as inspect, \
             patch("hermes_pii.setup_runtime.inspect_ocr", return_value=ocr), \
             patch("hermes_pii.runtime_client.RuntimeClient", return_value=client) as factory, \
             patch("hermes_pii.plugin._require_abort_support", side_effect=RuntimeError("unsupported")), \
             contextlib.redirect_stdout(output):
            result = print_status(settings)
        self.assertEqual(result, 0)
        payload = json.loads(output.getvalue())
        self.assertTrue(payload["ready"])
        self.assertFalse(payload["provisioning"])
        self.assertEqual(payload["model_name"], "it_core_news_sm")
        self.assertEqual(payload["model_license"], "CC BY-NC-SA 3.0")
        self.assertTrue(payload["legacy_model_name_ignored"])
        self.assertFalse(payload["compatible"])
        self.assertEqual(payload["ocr_language"], "ita")
        self.assertFalse(payload["ocr_available"])
        self.assertFalse(payload["ocr_language_installed"])
        inspect.assert_called_once()
        factory.assert_called_once_with("/synthetic-private-python", "it", "it_core_news_sm", score_threshold=0.4)
        client.close.assert_called_once_with()

    def test_status_reports_provisioning_without_inspecting_runtime(self):
        from hermes_pii.cli import print_status

        settings = {"language": "de", "score_threshold": 0.4,
                    "error_policy": "strict", "legacy_model_name_ignored": False}
        output = io.StringIO()
        ocr = {"ocr_available": True, "ocr_language": "deu", "ocr_language_installed": True}
        with patch("hermes_pii.setup_runtime.is_provisioning", return_value=True), \
             patch("hermes_pii.setup_runtime.inspect_runtime") as inspect, \
             patch("hermes_pii.setup_runtime.inspect_ocr", return_value=ocr), \
             patch("hermes_pii.plugin._require_abort_support", side_effect=RuntimeError("unsupported")), \
             contextlib.redirect_stdout(output):
            result = print_status(settings)
        self.assertEqual(result, 1)
        payload = json.loads(output.getvalue())
        self.assertFalse(payload["ready"])
        self.assertTrue(payload["provisioning"])
        self.assertEqual(payload["model_license"], "MIT")
        inspect.assert_not_called()

    def test_install_passes_language_and_force_and_outputs_license(self):
        from hermes_pii.cli import make_handler

        settings = {"language": "es", "score_threshold": 0.4,
                    "error_policy": "strict", "legacy_model_name_ignored": False}
        installer = Mock(return_value={
            "ready": True, "language": "es",
            "model_name": "es_core_news_sm", "model_license": "GNU GPL 3.0",
        })
        module = SimpleNamespace(install_runtime=installer)
        stdout = io.StringIO()
        with patch.dict(sys.modules, {"hermes_pii.setup_runtime": module}), \
             patch("hermes_pii.cli.runtime_directory", return_value=Path("/synthetic-runtime")), \
             contextlib.redirect_stdout(stdout):
            result = make_handler(lambda: settings)(argparse.Namespace(pii_command="install", force=True))
        self.assertEqual(result, 0)
        installer.assert_called_once_with(Path("/synthetic-runtime"), "es", 0.4, force=True)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["model_name"], "es_core_news_sm")
        self.assertEqual(payload["model_license"], "GNU GPL 3.0")

    def test_cli_rejects_unsupported_language_listing_valid_codes_without_echoing_input(self):
        from hermes_pii.cli import make_handler

        settings = {"language": "secret@example.com", "score_threshold": 0.4,
                    "error_policy": "strict", "legacy_model_name_ignored": False}
        for cmd in ("install", "status"):
            with self.subTest(cmd=cmd):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    result = make_handler(lambda: settings)(argparse.Namespace(pii_command=cmd, force=False))
                self.assertEqual(result, 1)
                self.assertIn("en, it, de, fr, es", stderr.getvalue())
                self.assertNotIn("secret@example.com", stderr.getvalue())

    def test_install_failure_prints_only_exception_class(self):
        from hermes_pii.cli import make_handler

        settings = {"language": "en", "score_threshold": 0.4,
                    "error_policy": "strict", "legacy_model_name_ignored": False}
        installer = Mock(side_effect=RuntimeError("private@example.com"))
        module = SimpleNamespace(install_runtime=installer)
        output = io.StringIO()
        with patch.dict(sys.modules, {"hermes_pii.setup_runtime": module}), \
             patch("hermes_pii.cli.runtime_directory", return_value=Path("/synthetic-runtime")), \
             contextlib.redirect_stderr(output):
            result = make_handler(lambda: settings)(argparse.Namespace(pii_command="install", force=False))
        self.assertEqual(result, 1)
        self.assertIn("RuntimeError", output.getvalue())
        self.assertNotIn("private@example.com", output.getvalue())


if __name__ == "__main__":
    unittest.main()
