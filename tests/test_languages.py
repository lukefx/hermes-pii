"""Characterization and contract tests for the 5-language dropdown catalog."""
from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]

EXPECTED_MODELS = {
    "en": ("en_core_web_sm", "1932429db727d4bff3deed6b34cfc05df17794f4a52eeb26cf8928f7c1a0fb85", "MIT", "eng"),
    "it": ("it_core_news_sm", "3f617bf9a8ae0418953cf1fbf014e10272684c4229e882a7fd748b637d0100bf", "CC BY-NC-SA 3.0", "ita"),
    "de": ("de_core_news_sm", "fec69fec52b1780f2d269d5af7582a5e28028738bd3190532459aeb473bfa3e7", "MIT", "deu"),
    "fr": ("fr_core_news_sm", "7d6ad14cd5078e53147bfbf70fb9d433c6a3865b695fda2657140bbc59a27e29", "LGPL-LR", "fra"),
    "es": ("es_core_news_sm", "e451a83d6df79b87e9eed0cb553f03e99e36a3bab18a7b79f0dcfd1fdf875e12", "GNU GPL 3.0", "spa"),
}


class LanguageCatalogTests(unittest.TestCase):
    def test_catalog_pins_five_eu_models_licenses_and_ocr_codes(self):
        from hermes_pii.languages import SUPPORTED_LANGUAGES, resolve_language, wheel_url

        self.assertEqual(SUPPORTED_LANGUAGES, ("en", "it", "de", "fr", "es"))
        for code, (model, digest, license_name, ocr) in EXPECTED_MODELS.items():
            with self.subTest(language=code):
                spec = resolve_language(code)
                self.assertEqual(spec.language, code)
                self.assertEqual(spec.model_name, model)
                self.assertEqual(spec.sha256, digest)
                self.assertEqual(spec.license, license_name)
                self.assertEqual(spec.ocr_language, ocr)
                self.assertIn(f"/{model}-3.8.0/{model}-3.8.0-py3-none-any.whl", wheel_url(model))
                self.assertIn(spec.health_person, spec.health_phrase)
                self.assertIn(spec.health_email, spec.health_phrase)

    def test_unsupported_language_rejected_without_echoing_untrusted_input(self):
        from hermes_pii.languages import resolve_language

        for bad in ("pt", "ita", "", None, "secret-token@example.com"):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as raised:
                resolve_language(bad)
            self.assertIn("en, it, de, fr, es", str(raised.exception))
            self.assertNotIn("secret-token@example.com", str(raised.exception))

    def test_plugin_manifest_exposes_language_and_error_policy_dropdowns_without_model_name(self):
        manifest = yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
        schema = manifest["config_schema"]
        self.assertNotIn("model_name", schema)
        self.assertEqual(schema["language"]["type"], "str")
        self.assertEqual(schema["language"]["choices"], ["en", "it", "de", "fr", "es"])
        self.assertEqual(schema["language"]["default"], "en")
        for license_hint in ("MIT", "CC BY-NC-SA 3.0", "LGPL-LR", "GNU GPL 3.0"):
            self.assertIn(license_hint, schema["language"]["description"])
        self.assertEqual(schema["error_policy"]["type"], "str")
        self.assertEqual(schema["error_policy"]["choices"], ["strict", "permissive"])
        self.assertEqual(schema["error_policy"]["default"], "strict")
        self.assertEqual(schema["score_threshold"]["type"], "float")
        self.assertEqual(schema["score_threshold"]["default"], 0.4)

    def test_phone_recognizer_uses_unified_european_regions(self):
        from hermes_pii.languages import PHONE_REGIONS
        from hermes_pii.redactor import PresidioRedactor

        expected = ("IT", "CH", "DE", "FR", "ES", "AT", "BE", "GB", "US")
        self.assertEqual(PHONE_REGIONS, expected)
        redactor = PresidioRedactor("en")
        phone = next(r for r in redactor._analyzer.registry.recognizers if type(r).__name__ == "PhoneRecognizer")
        self.assertEqual(tuple(getattr(phone, "supported_regions")), expected)


if __name__ == "__main__":
    unittest.main()
