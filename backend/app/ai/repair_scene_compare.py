"""Extension 4: compare a BEFORE and an AFTER photo against the complaint and describe what changed.

The model only describes and compares; it never decides that a repair happened. When the model is
unavailable the result says so and a human compares the photos.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import logging
from typing import Literal, Protocol

from google.genai import types as genai_types
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.ai.config import AIConfig, build_ai_config, require_approved_model
from app.ai.contracts import AIProviderName
from app.ai.errors import sanitize_error_message
from app.ai.providers.gemini import ClientFactory, _default_client_factory, build_gemini_response_schema

logger = logging.getLogger(__name__)

_MAX_DIM = 1024


@dataclass(frozen=True)
class SceneComparison:
    available: bool
    same_place: Literal["SAME", "DIFFERENT", "UNSURE"] = "UNSURE"
    repair_visible: Literal["YES", "NO", "UNSURE"] = "UNSURE"
    change_summary: str | None = None
    confidence: float | None = None
    model_name: str | None = None
    note: str | None = None


class SceneComparisonProvider(Protocol):
    def compare(
        self,
        *,
        complaint_text: str,
        before: tuple[bytes, str] | None,
        after: tuple[bytes, str],
    ) -> SceneComparison: ...


class _GeminiSceneSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    same_place: Literal["SAME", "DIFFERENT", "UNSURE"]
    repair_visible: Literal["YES", "NO", "UNSURE"]
    change_summary: str = Field(max_length=400)
    confidence: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)


def _unavailable(note: str) -> SceneComparison:
    return SceneComparison(available=False, note=note)


class GeminiSceneComparisonProvider:
    def __init__(self, *, ai_config: AIConfig | None = None, client_factory: ClientFactory | None = None) -> None:
        self._config = ai_config or build_ai_config()
        self._client_factory = client_factory or _default_client_factory

    @staticmethod
    def _shrink(data: bytes, mime: str) -> tuple[bytes, str]:
        with Image.open(BytesIO(data)) as img:
            if max(img.size) <= _MAX_DIM:
                return data, mime
            small = img.copy()
            small.thumbnail((_MAX_DIM, _MAX_DIM))
            out = BytesIO()
            if small.mode not in ("RGB", "L"):
                small = small.convert("RGB")
            small.save(out, format="JPEG", quality=88)
            return out.getvalue(), "image/jpeg"

    def compare(
        self,
        *,
        complaint_text: str,
        before: tuple[bytes, str] | None,
        after: tuple[bytes, str],
    ) -> SceneComparison:
        if self._config.provider == AIProviderName.MOCK:
            return _unavailable("Automatic comparison is turned off in this environment.")
        try:
            model = require_approved_model(
                self._config.default_model, self._config, provider=AIProviderName.GEMINI.value
            )
            key = self._config.gemini_api_key.get_secret_value().strip() if self._config.gemini_api_key else ""
            if not key or key == "replace-with-gemini-api-key":
                return _unavailable("Automatic comparison is not set up (no API key).")
            timeout_ms = max(100, int(round(self._config.request_timeout_seconds * 1000)))
            parts: list = []
            prompt = (
                "A citizen reported this civic problem: "
                f"\"{complaint_text[:500]}\". An officer says it was repaired. "
                + ("The first image is BEFORE and the second is AFTER. " if before else "The image is the AFTER photo. ")
                + "Say whether the images show the same place, whether a repair is visible, and describe in one or "
                "two plain sentences what appears to have changed. Describe only what you can see. If unsure, "
                "answer UNSURE. Never claim certainty. Return JSON only."
            )
            parts.append(prompt)
            for blob in ([before] if before else []) + [after]:
                data, mime = self._shrink(*blob)
                parts.append(genai_types.Part.from_bytes(data=data, mime_type=mime))
            client = self._client_factory(api_key=key, timeout_ms=timeout_ms)
            response = client.models.generate_content(
                model=model,
                contents=parts,
                config=genai_types.GenerateContentConfig(
                    system_instruction=(
                        "You compare civic repair photos. You describe and compare only. You never confirm "
                        "that work was done. Use UNSURE when the images do not clearly show it."
                    ),
                    temperature=0.0,
                    max_output_tokens=400,
                    response_mime_type="application/json",
                    response_schema=build_gemini_response_schema(_GeminiSceneSchema),
                    http_options=genai_types.HttpOptions(timeout=timeout_ms),
                ),
            )
            parsed = _GeminiSceneSchema.model_validate_json(getattr(response, "text", None) or "")
        except (ValidationError, ValueError):
            return _unavailable("The comparison came back in an unreadable form.")
        except Exception as exc:
            logger.warning("repair scene comparison unavailable: %s", sanitize_error_message(str(exc)))
            return _unavailable("Automatic comparison was not available.")
        return SceneComparison(
            available=True,
            same_place=parsed.same_place,
            repair_visible=parsed.repair_visible,
            change_summary=parsed.change_summary.strip() or None,
            confidence=round(parsed.confidence, 3),
            model_name=model,
        )
