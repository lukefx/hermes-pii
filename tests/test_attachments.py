"""Synthetic image and opaque-media tests for the outgoing provider boundary."""
import base64
from copy import deepcopy
from io import BytesIO
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from hermes_pii.plugin import PiiPlugin


class FakeRedactor:
    def detect_spans(self, text):
        return [(0, len(text), "EMAIL_ADDRESS")]


def white_png():
    output = BytesIO()
    Image.new("RGB", (120, 60), "white").save(output, format="PNG")
    return output.getvalue()


class AttachmentTests(unittest.TestCase):
    def test_data_image_is_redacted_without_mutating_original_request(self):
        from hermes_pii.attachments import OCRWord

        encoded = base64.b64encode(white_png()).decode("ascii")
        request = {
            "model": "local-test",
            "messages": [{
                "role": "user",
                "content": [{
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{encoded}"},
                    "detail": "high",
                }],
            }],
        }
        original = deepcopy(request)
        plugin = PiiPlugin()
        with (
            patch.object(plugin, "_get_redactor", return_value=FakeRedactor()),
            patch(
                "hermes_pii.attachments._ocr_words",
                return_value=("alice@example.com", [OCRWord(0, 17, 10, 10, 100, 30)]),
            ),
        ):
            sent = plugin.llm_request(request=request)["request"]

        sent_part = sent["messages"][0]["content"][0]
        self.assertEqual(sent_part["type"], "image_url")
        self.assertEqual(sent_part["detail"], "high")
        self.assertTrue(sent_part["image_url"]["url"].startswith("data:image/png;base64,"))
        sanitized = base64.b64decode(sent_part["image_url"]["url"].split(",", 1)[1])
        with Image.open(BytesIO(sanitized)) as image:
            self.assertEqual(image.getpixel((50, 20)), (0, 0, 0))
            self.assertEqual(image.getpixel((110, 50)), (255, 255, 255))
        self.assertEqual(request, original)
        self.assertNotIn(encoded, repr(sent))

    def test_uninspectable_images_and_opaque_media_are_omitted(self):
        plugin = PiiPlugin()
        request = {"input": [{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": "https://files.example/private.png"},
                {"type": "input_file", "file_id": "secret-file-id"},
                {"type": "input_audio", "data": "private-audio-payload"},
            ],
        }]}

        sent = plugin.llm_request(request=request)["request"]
        parts = sent["input"][0]["content"]
        self.assertEqual([part["type"] for part in parts], ["text", "input_text", "text"])
        self.assertNotIn("files.example", repr(sent))
        self.assertNotIn("secret-file-id", repr(sent))
        self.assertNotIn("private-audio-payload", repr(sent))

    def test_instruction_and_assistant_attachments_are_preserved_without_inspection(self):
        plugin = PiiPlugin()
        messages = [
            {"role": role, "content": [{"type": "input_image", "image_url": "opaque"}]}
            for role in ("system", "developer", "assistant")
        ] + [{"content": [{"type": "input_file", "file_id": "opaque"}]}]
        for field in ("messages", "input"):
            with self.subTest(field=field):
                with patch("hermes_pii.plugin.sanitize_content_part") as sanitize:
                    sent = plugin.llm_request({field: messages})["request"]
                sanitize.assert_not_called()
                self.assertEqual(sent[field], messages)

    def test_tool_result_media_passes_through_attachment_sanitization(self):
        for field, message, key in (
            ("messages", {"role": "tool", "tool_call_id": "pdf-read"}, "content"),
            ("input", {"type": "function_call_output", "call_id": "pdf-read"}, "output"),
        ):
            request = {field: [{**message, key: [
                {"type": "input_image", "image_url": "https://files.example/private.png"},
            ]}]}
            original = deepcopy(request)
            sent = PiiPlugin().llm_request(request)["request"][field][0]
            self.assertIn("Attachment omitted", sent[key][0]["text"])
            self.assertNotIn("files.example", repr(sent))
            self.assertEqual(request, original)
            for name, value in message.items():
                self.assertEqual(sent[name], value)

    def test_detector_initialization_error_omits_image_even_in_permissive_mode(self):
        from hermes_pii.attachments import OCRWord

        encoded = base64.b64encode(white_png()).decode("ascii")
        request = {"messages": [{"role": "user", "content": [{
            "type": "input_image",
            "image_url": f"data:image/png;base64,{encoded}",
        }]}]}
        plugin = PiiPlugin(error_policy="permissive")
        with (
            patch.object(plugin, "_get_redactor", side_effect=RuntimeError("synthetic failure")),
            patch(
                "hermes_pii.attachments._ocr_words",
                return_value=("alice@example.com", [OCRWord(0, 17, 10, 10, 100, 30)]),
            ),
        ):
            sent = plugin.llm_request(request=request)["request"]

        part = sent["messages"][0]["content"][0]
        self.assertEqual(part["type"], "text")
        self.assertIn("could not inspect it locally", part["text"])
        self.assertNotIn(encoded, repr(sent))

    def test_missing_tesseract_language_pack_omits_image_without_eng_fallback_or_strict_abort(self):
        import pytesseract

        encoded = base64.b64encode(white_png()).decode("ascii")
        request = {"messages": [{"role": "user", "content": [{
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{encoded}"},
        }]}]}
        plugin = PiiPlugin(language="de", error_policy="strict")
        with patch.object(plugin, "_get_redactor", return_value=Mock(detect_spans=Mock(return_value=[]))), \
             patch("pytesseract.image_to_data",
                   side_effect=pytesseract.TesseractError(1, "Error opening data file deu.traineddata")) as ocr, \
             self.assertLogs("hermes_pii.attachments", level="WARNING") as logs:
            sent = plugin.llm_request(request=request)["request"]

        self.assertNotIn("_hermes_pii_blocked", sent)
        ocr.assert_called_once()
        self.assertEqual(ocr.call_args.kwargs["lang"], "deu")
        part = sent["messages"][0]["content"][0]
        self.assertEqual(part["type"], "text")
        self.assertIn("Attachment omitted", part["text"])
        self.assertNotIn(encoded, repr(sent))
        self.assertIn("TesseractError", "\n".join(logs.output))
        self.assertNotIn("Error opening data file", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
