"""Gemini-backed product label extraction."""

from datetime import date
from importlib.resources import files

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from frozen_vault_backend.orm.enums.base_enums import ProductTypeEnum

PRODUCT_LABEL_MODEL = "gemini-4-hydrogen"
EXTRACTION_PROMPT = (
    files(__package__).joinpath("product_label_prompt.md").read_text(encoding="utf-8").strip()
)


class ProductLabelExtraction(BaseModel):
    """Editable product suggestions extracted from a label photo."""

    product_name: str | None = Field(default=None, min_length=1, max_length=50)
    product_type: ProductTypeEnum | None = None
    quantity_grams: int | None = Field(default=None, ge=1)
    expiry_date: date | None = None


def extract_product_label(
    *, image_bytes: bytes, mime_type: str, api_key: str, model: str
) -> ProductLabelExtraction:
    """Extract structured product suggestions from image bytes."""
    with genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=15_000, retry_options=types.HttpRetryOptions(attempts=1)
        ),
    ) as client:
        contents: list[types.PartUnionDict] = [
            EXTRACTION_PROMPT,
            types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
        ]
        response = client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ProductLabelExtraction,
                thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
            ),
        )

    if not isinstance(response.parsed, ProductLabelExtraction):
        message = "Gemini returned an invalid product label response"
        raise TypeError(message)
    return response.parsed
