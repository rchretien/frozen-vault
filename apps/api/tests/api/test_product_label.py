"""Tests for Gemini product label extraction."""

# ruff: noqa: INP001

import json
from datetime import date
from pathlib import Path

import httpx
import pytest
from google.genai import types

from frozen_vault_backend.api import product_label
from frozen_vault_backend.orm.enums.base_enums import ProductTypeEnum


def test_extraction_prompt_is_loaded_from_french_aware_markdown() -> None:
    """The deployed prompt should be editable and cover common French label terms."""
    prompt_file = Path(product_label.__file__).with_name("product_label_prompt.md")

    assert prompt_file.is_file()
    assert prompt_file.read_text(encoding="utf-8").strip() == product_label.EXTRACTION_PROMPT
    for phrase in (
        "À consommer jusqu'au",
        "À consommer de préférence avant",
        "Poids net",
        "Fabriqué le",
        "Conditionné le",
        "Return exactly one object matching the provided response schema.",
    ):
        assert phrase in product_label.EXTRACTION_PROMPT


def test_extract_product_label_uses_image_and_structured_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Gemini request should send image bytes and return validated suggestions."""
    expected = product_label.ProductLabelExtraction(
        product_name="Steaks hachés pur bœuf",
        product_type=ProductTypeEnum.BEEF,
        quantity_grams=800,
        expiry_date=date(2011, 4, 26),
    )
    real_client = product_label.genai.Client

    def generate_content(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models/gemini-4-hydrogen:generateContent")
        payload = json.loads(request.content)
        prompt, image = payload["contents"][0]["parts"]
        assert prompt["text"] == product_label.EXTRACTION_PROMPT
        assert image["inlineData"] == {"data": "aW1hZ2UtZGF0YQ==", "mime_type": "image/jpeg"}
        assert payload["generationConfig"]["responseMimeType"] == "application/json"
        assert set(payload["generationConfig"]["responseSchema"]["properties"]) == set(
            product_label.ProductLabelExtraction.model_fields
        )
        return httpx.Response(
            httpx.codes.OK,
            json={"candidates": [{"content": {"parts": [{"text": expected.model_dump_json()}]}}]},
        )

    def mocked_provider(
        *, api_key: str, http_options: types.HttpOptions
    ) -> product_label.genai.Client:
        http_options.httpx_client = httpx.Client(transport=httpx.MockTransport(generate_content))
        return real_client(api_key=api_key, http_options=http_options)

    monkeypatch.setattr(product_label.genai, "Client", mocked_provider)

    result = product_label.extract_product_label(
        image_bytes=b"image-data",
        mime_type="image/jpeg",
        api_key="test-key",
        model=product_label.PRODUCT_LABEL_MODEL,
    )

    assert result == expected
