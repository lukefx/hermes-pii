"""Dependency-light native commands for explicit local PII provisioning."""
from __future__ import annotations

import json
from pathlib import Path
import sys

from .languages import resolve_language


def runtime_directory() -> Path:
    from hermes_constants import get_hermes_home
    return Path(get_hermes_home()) / "plugin-data" / "hermes-pii" / "runtime"


def read_settings(ctx) -> dict:
    if hasattr(ctx, "get_config"):
        get_setting = ctx.get_config
    else:
        # Hermes 0.19 exposes plugin settings through the profile config.
        from hermes_cli.config import load_config
        config = load_config() or {}
        entries = config.get("plugins", {}).get("entries", {})
        get_setting = entries.get("hermes-pii", {}).get("settings", {}).get
    defaults = {"language": "en", "score_threshold": 0.4, "error_policy": "strict"}
    settings = {key: get_setting(key, default) for key, default in defaults.items()}
    settings["legacy_model_name_ignored"] = get_setting("model_name", None) is not None
    return settings


def setup_parser(parser) -> None:
    commands = parser.add_subparsers(dest="pii_command", required=True)
    install = commands.add_parser("install", help="Build an isolated runtime and provision the configured language model")
    install.add_argument("--force", action="store_true", help="Rebuild the isolated runtime and reinstall the model")
    commands.add_parser("status", help="Report runtime readiness, OCR packs, and strict-host compatibility")


def _safe_language_spec(settings: dict):
    try:
        return resolve_language(settings.get("language"))
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return None


def make_handler(settings_provider):
    def handle(args) -> int:
        try:
            settings = settings_provider()
            spec = _safe_language_spec(settings)
            if spec is None:
                return 1
            if args.pii_command == "status":
                return print_status(settings)
            from .setup_runtime import install_runtime
            force = bool(getattr(args, "force", False))
            receipt = install_runtime(runtime_directory(), spec.language, settings["score_threshold"], force=force)
            print(json.dumps({
                "ready": receipt["ready"],
                "language": receipt["language"],
                "model_name": receipt["model_name"],
                "model_license": receipt["model_license"],
                "legacy_model_name_ignored": bool(settings.get("legacy_model_name_ignored", False)),
            }))
            return 0
        except Exception as error:
            print(f"PII command failed ({type(error).__name__})", file=sys.stderr)
            return 1
    return handle


def _probe_runtime(settings: dict, receipt: dict) -> bool:
    client = _runtime_from_receipt(settings, receipt)
    try:
        probe = client.redact("Contact hermes-pii-check@example.com.")
        return "hermes-pii-check@example.com" not in probe and "<EMAIL_ADDRESS>" in probe
    except Exception:
        return False
    finally:
        client.close()


def _abort_supported() -> bool:
    from .plugin import _require_abort_support
    try:
        _require_abort_support()
        return True
    except RuntimeError:
        return False


def print_status(settings: dict) -> int:
    from .setup_runtime import inspect_ocr, inspect_runtime, is_provisioning

    spec = _safe_language_spec(settings)
    if spec is None:
        return 1
    runtime_dir = runtime_directory()
    provisioning = is_provisioning(runtime_dir)
    receipt = None if provisioning else inspect_runtime(runtime_dir, spec.language)
    supported = _abort_supported()
    ready = False if receipt is None else _probe_runtime(settings, receipt)
    ocr = inspect_ocr(spec.language)
    print(json.dumps({
        "ready": ready,
        "provisioning": provisioning,
        "language": spec.language,
        "model_name": spec.model_name,
        "model_license": spec.license,
        "error_policy": settings["error_policy"],
        "abort_supported": supported,
        "compatible": settings["error_policy"] == "permissive" or supported,
        "legacy_model_name_ignored": bool(settings.get("legacy_model_name_ignored", False)),
        **ocr,
    }))
    return 0 if ready else 1


def make_runtime(settings: dict):
    from .setup_runtime import inspect_runtime
    spec = resolve_language(settings.get("language"))
    receipt = inspect_runtime(runtime_directory(), spec.language)
    if receipt is None:
        raise RuntimeError("PII runtime is not provisioned for this language; run hermes pii install")
    return _runtime_from_receipt(settings, receipt)


def _runtime_from_receipt(settings: dict, receipt: dict):
    from .runtime_client import RuntimeClient
    return RuntimeClient(receipt["python"], settings["language"], receipt["model_name"],
                         score_threshold=settings["score_threshold"])


def register_command(ctx) -> None:
    ctx.register_cli_command(name="pii", help="Install and inspect the isolated local PII runtime",
                             setup_fn=setup_parser, handler_fn=make_handler(lambda: read_settings(ctx)))
