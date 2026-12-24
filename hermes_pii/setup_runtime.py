"""Standard-library-only installer for shared private NLP runtime generations.

Installation never changes the host interpreter. One private Python 3.12 venv
generation serves the active requirements lock, while pinned spaCy 3.8.0 wheels
are added on demand per language and published atomically after offline checks.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import time
import uuid

from .languages import LanguageSpec, resolve_language, wheel_url

PACKAGE_DIR = Path(__file__).resolve().parent
REQUIREMENTS = PACKAGE_DIR / "runtime-requirements.txt"
_INITIAL_PROVISION_TIMEOUT = 180
_ADD_LANGUAGE_TIMEOUT = 60
_HEALTH_CHECK_TIMEOUT = 120


def _requirements_sha256() -> str:
    return hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()


def _clean_env() -> dict[str, str]:
    blocked = {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__"}
    return {key: value for key, value in os.environ.items()
            if key not in blocked and not key.startswith(("UV_", "PIP_"))}


def _run(command, *, timeout: float = _INITIAL_PROVISION_TIMEOUT):
    if timeout <= 0:
        raise RuntimeError("Private runtime setup timed out; the previous installation is unchanged")
    try:
        return subprocess.run(command, env=_clean_env(), check=True,
                              capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        # Never surface subprocess output, arbitrary paths, or environment secrets.
        raise RuntimeError("Private runtime setup or health check failed; the previous installation is unchanged") from None


def _uv() -> list[str]:
    executable = shutil.which("uv")
    if not executable:
        raise RuntimeError("uv is required to install the private runtime")
    return [executable, "--system-certs", "--no-config"]


def _acquire_file_lock(handle, *, blocking: bool) -> None:
    if os.name == "nt":  # pragma: no cover - Windows only
        import msvcrt
        mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
        handle.seek(0)
        msvcrt.locking(handle.fileno(), mode, 1)
        return
    import fcntl
    flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
    fcntl.flock(handle.fileno(), flags)


def _release_file_lock(handle) -> None:
    if os.name == "nt":  # pragma: no cover - Windows only
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def _provision_lock(runtime_dir: Path):
    runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = runtime_dir / ".install.lock"
    with lock_path.open("a+b") as handle:
        _acquire_file_lock(handle, blocking=True)
        try:
            yield
        finally:
            _release_file_lock(handle)


def is_provisioning(runtime_dir: str | Path) -> bool:
    """Return True if another process currently holds the provisioning lock."""
    lock_path = Path(runtime_dir).resolve() / ".install.lock"
    if not lock_path.is_file():
        return False
    try:
        with lock_path.open("r+b") as handle:
            _acquire_file_lock(handle, blocking=False)
            _release_file_lock(handle)
            return False
    except (BlockingIOError, OSError):
        return True


def _install_model(uv: list[str], python: str, generation: Path, spec: LanguageSpec,
                   *, timeout: float = _ADD_LANGUAGE_TIMEOUT) -> str:
    url = wheel_url(spec.model_name)
    model_lock = generation / f"model-{spec.language}-requirements.txt"
    model_lock.write_text(f"{spec.model_name} @ {url} --hash=sha256:{spec.sha256}\n", encoding="utf-8")
    _run([*uv, "pip", "install", "--python", python, "--no-deps", "--require-hashes",
          "--only-binary", ":all:", "-r", str(model_lock)], timeout=timeout)
    return spec.model_name


def _create_generation(generation: Path, spec: LanguageSpec) -> str:
    deadline = time.monotonic() + _INITIAL_PROVISION_TIMEOUT
    uv = _uv()
    venv = generation / "venv"
    _run([*uv, "venv", "--python", "3.12", str(venv)], timeout=deadline - time.monotonic())
    python = str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
    _run([*uv, "pip", "sync", "--python", python, "--require-hashes", "--only-binary", ":all:",
          "--index-url", "https://pypi.org/simple", str(REQUIREMENTS)],
         timeout=deadline - time.monotonic())
    _install_model(uv, python, generation, spec, timeout=deadline - time.monotonic())
    return python


HEALTH_SCRIPT = r'''
import socket, sys, types
assert sys.version_info[:2] == (3, 12)
assert sys.prefix != sys.base_prefix

def deny_network(*args, **kwargs):
    raise RuntimeError("Network is disabled during runtime health checks")

for attr in ("connect", "connect_ex", "bind", "sendto", "sendmsg"):
    if hasattr(socket.socket, attr):
        setattr(socket.socket, attr, deny_network)
for attr in ("create_connection", "create_server", "getaddrinfo"):
    setattr(socket, attr, deny_network)

import spacy, PIL, pytesseract
model, language, root, threshold, phrase, person, email = sys.argv[1:]
nlp = spacy.load(model)
assert nlp.lang == language, "Language/model mismatch"
package = types.ModuleType("hermes_pii")
package.__path__ = [root]
sys.modules["hermes_pii"] = package
from hermes_pii.redactor import PresidioRedactor
redactor = PresidioRedactor(language, model, float(threshold))
result = redactor.redact(phrase)
assert person not in result and email not in result
assert "<PERSON>" in result and "<EMAIL_ADDRESS>" in result
'''


def _health_check(python: str, spec: LanguageSpec, score_threshold: float) -> None:
    _run([python, "-I", "-c", HEALTH_SCRIPT, spec.model_name, spec.language,
          str(PACKAGE_DIR), str(score_threshold), spec.health_phrase,
          spec.health_person, spec.health_email], timeout=_HEALTH_CHECK_TIMEOUT)


def _validate_threshold(score_threshold) -> None:
    if type(score_threshold) not in (int, float) or not math.isfinite(score_threshold) or not 0 <= score_threshold <= 1:
        raise ValueError("score_threshold must be between zero and one")


def _valid_python_in_runtime(python_str: object, runtime_dir: Path) -> bool:
    if not isinstance(python_str, str) or not python_str:
        return False
    python = Path(python_str)
    if not python.is_absolute() or not python.is_file():
        return False
    venv = python.parent.parent
    generation = venv.parent
    if generation.resolve().parent != (runtime_dir / "generations").resolve():
        return False
    if venv.resolve().parent != generation.resolve():
        return False
    return (venv / "pyvenv.cfg").is_file()


def _load_valid_base(runtime_dir: Path) -> dict | None:
    try:
        receipt = json.loads((runtime_dir / "current.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(receipt, dict):
        return None
    if receipt.get("schema") != 2 or receipt.get("ready") is not True:
        return None
    if receipt.get("requirements_sha256") != _requirements_sha256():
        return None
    if not isinstance(receipt.get("languages"), dict):
        return None
    if not _valid_python_in_runtime(receipt.get("python"), runtime_dir):
        return None
    return receipt


def _entry_matches(entry: object, spec: LanguageSpec) -> bool:
    if not isinstance(entry, dict):
        return False
    try:
        _validate_threshold(entry.get("score_threshold"))
    except ValueError:
        return False
    return (entry.get("model_name") == spec.model_name
            and entry.get("model_sha256") == spec.sha256
            and entry.get("model_license") == spec.license)


def _language_view(base: dict, language: str) -> dict:
    entry = base["languages"][language]
    return {
        "schema": 2,
        "ready": True,
        "language": language,
        "model_name": entry["model_name"],
        "model_sha256": entry["model_sha256"],
        "model_license": entry["model_license"],
        "score_threshold": entry["score_threshold"],
        "python": base["python"],
        "requirements_sha256": base["requirements_sha256"],
        "languages": dict(base["languages"]),
    }


def _language_entry(spec: LanguageSpec, score_threshold: float) -> dict:
    return {
        "model_name": spec.model_name,
        "model_sha256": spec.sha256,
        "model_license": spec.license,
        "score_threshold": score_threshold,
    }


def inspect_runtime(runtime_dir: str | Path, language: str) -> dict | None:
    """Return a matching, healthy language receipt, or None without installing anything."""
    runtime_path = Path(runtime_dir).resolve()
    try:
        spec = resolve_language(language)
        base = _load_valid_base(runtime_path)
        if base is None:
            return None
        entry = base["languages"].get(spec.language)
        if not _entry_matches(entry, spec):
            return None
        _health_check(base["python"], spec, entry["score_threshold"])
        return _language_view(base, spec.language)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def inspect_ocr(language: str) -> dict[str, object]:
    """Read-only probe for Tesseract binary and configured ISO-639-2 language pack."""
    spec = resolve_language(language)
    tesseract = shutil.which("tesseract")
    if not tesseract:
        return {"ocr_available": False, "ocr_language": spec.ocr_language, "ocr_language_installed": False}
    try:
        result = subprocess.run([tesseract, "--list-langs"], capture_output=True, text=True,
                                timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return {"ocr_available": False, "ocr_language": spec.ocr_language, "ocr_language_installed": False}
    if result.returncode != 0:
        return {"ocr_available": False, "ocr_language": spec.ocr_language, "ocr_language_installed": False}
    installed = {line.strip() for line in result.stdout.splitlines()[1:] if line.strip()}
    return {
        "ocr_available": True,
        "ocr_language": spec.ocr_language,
        "ocr_language_installed": spec.ocr_language in installed,
    }


def _publish(runtime_dir: Path, receipt: dict) -> None:
    temporary = runtime_dir / f".current-{uuid.uuid4().hex}.json"
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(receipt, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, runtime_dir / "current.json")
    finally:
        temporary.unlink(missing_ok=True)


def _add_language_to_base(runtime_dir: Path, base: dict, spec: LanguageSpec, score_threshold: float) -> dict:
    python = base["python"]
    generation = Path(python).parent.parent.parent
    _install_model(_uv(), python, generation, spec, timeout=_ADD_LANGUAGE_TIMEOUT)
    _health_check(python, spec, score_threshold)
    languages = dict(base["languages"])
    languages[spec.language] = _language_entry(spec, score_threshold)
    updated = {**base, "languages": languages}
    _publish(runtime_dir, updated)
    return _language_view(updated, spec.language)


def install_runtime(runtime_dir: str | Path, language: str, score_threshold: float = 0.4,
                    *, force: bool = False) -> dict:
    """Install or update the private Python 3.12 runtime for *language* atomically."""
    spec = resolve_language(language)
    _validate_threshold(score_threshold)
    runtime_path = Path(runtime_dir).resolve()
    with _provision_lock(runtime_path):
        if not force:
            existing = inspect_runtime(runtime_path, spec.language)
            if existing is not None and existing["score_threshold"] == score_threshold:
                return existing
            base = _load_valid_base(runtime_path)
            if base is not None:
                return _add_language_to_base(runtime_path, base, spec, score_threshold)
        generation = runtime_path / "generations" / uuid.uuid4().hex
        generation.mkdir(parents=True, mode=0o700)
        try:
            python = _create_generation(generation, spec)
            _health_check(python, spec, score_threshold)
            receipt = {
                "schema": 2, "ready": True, "python": python,
                "requirements_sha256": _requirements_sha256(),
                "languages": {spec.language: _language_entry(spec, score_threshold)},
            }
            _publish(runtime_path, receipt)
            return _language_view(receipt, spec.language)
        except BaseException:
            shutil.rmtree(generation, ignore_errors=True)
            raise
