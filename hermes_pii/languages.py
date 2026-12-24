"""Stdlib-only language catalog pinning spaCy 3.8.0 wheels, licenses, and OCR codes."""
from __future__ import annotations

from dataclasses import dataclass

SPACY_MODEL_VERSION = "3.8.0"
SUPPORTED_LANGUAGES = ("en", "it", "de", "fr", "es")
PHONE_REGIONS = ("IT", "CH", "DE", "FR", "ES", "AT", "BE", "GB", "US")


@dataclass(frozen=True)
class LanguageSpec:
    language: str
    model_name: str
    sha256: str
    license: str
    ocr_language: str
    health_phrase: str
    health_person: str
    health_email: str


LANGUAGE_SPECS: dict[str, LanguageSpec] = {
    "en": LanguageSpec(
        language="en",
        model_name="en_core_web_sm",
        sha256="1932429db727d4bff3deed6b34cfc05df17794f4a52eeb26cf8928f7c1a0fb85",
        license="MIT",
        ocr_language="eng",
        health_phrase="John Smith lives in London. Contact john.smith@example.com.",
        health_person="John Smith",
        health_email="john.smith@example.com",
    ),
    "it": LanguageSpec(
        language="it",
        model_name="it_core_news_sm",
        sha256="3f617bf9a8ae0418953cf1fbf014e10272684c4229e882a7fd748b637d0100bf",
        license="CC BY-NC-SA 3.0",
        ocr_language="ita",
        health_phrase="Mario Rossi abita a Roma. Scrivi a mario.rossi@example.com.",
        health_person="Mario Rossi",
        health_email="mario.rossi@example.com",
    ),
    "de": LanguageSpec(
        language="de",
        model_name="de_core_news_sm",
        sha256="fec69fec52b1780f2d269d5af7582a5e28028738bd3190532459aeb473bfa3e7",
        license="MIT",
        ocr_language="deu",
        health_phrase="Max Mustermann wohnt in Berlin. Kontakt max.mustermann@example.com.",
        health_person="Max Mustermann",
        health_email="max.mustermann@example.com",
    ),
    "fr": LanguageSpec(
        language="fr",
        model_name="fr_core_news_sm",
        sha256="7d6ad14cd5078e53147bfbf70fb9d433c6a3865b695fda2657140bbc59a27e29",
        license="LGPL-LR",
        ocr_language="fra",
        health_phrase="Jean Dupont habite a Paris. Contact jean.dupont@example.com.",
        health_person="Jean Dupont",
        health_email="jean.dupont@example.com",
    ),
    "es": LanguageSpec(
        language="es",
        model_name="es_core_news_sm",
        sha256="e451a83d6df79b87e9eed0cb553f03e99e36a3bab18a7b79f0dcfd1fdf875e12",
        license="GNU GPL 3.0",
        ocr_language="spa",
        health_phrase="Carlos Garcia vive en Madrid. Contacto carlos.garcia@example.com.",
        health_person="Carlos Garcia",
        health_email="carlos.garcia@example.com",
    ),
}


def resolve_language(language) -> LanguageSpec:
    """Return the pinned spec for *language*, without echoing untrusted values."""
    if not isinstance(language, str) or language not in LANGUAGE_SPECS:
        supported = ", ".join(SUPPORTED_LANGUAGES)
        raise ValueError(f"Unsupported language; choose one of: {supported}")
    return LANGUAGE_SPECS[language]


def wheel_url(model_name: str) -> str:
    """Return the fixed official Explosion GitHub release URL for a 3.8.0 wheel."""
    wheel = f"{model_name}-{SPACY_MODEL_VERSION}-py3-none-any.whl"
    return f"https://github.com/explosion/spacy-models/releases/download/{model_name}-{SPACY_MODEL_VERSION}/{wheel}"


def ocr_language_for(language: str) -> str:
    """Return the single ISO-639-2 Tesseract code for a supported language."""
    spec = LANGUAGE_SPECS.get(language)
    return spec.ocr_language if spec is not None else language
