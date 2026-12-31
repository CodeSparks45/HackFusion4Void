"""The public OpenAPI document must never embed configuration or secret values."""

import json

from app.config import settings
from app.main import app


def _fresh_spec_text() -> str:
    app.openapi_schema = None
    return json.dumps(app.openapi())


def test_openapi_has_no_settings_schema():
    spec = _fresh_spec_text()
    assert '"Settings"' not in spec
    for name in ("jwt_secret_key", "mfa_encryption_key", "database_url", "resend_api_key", "gemini_api_key"):
        assert f'"{name}"' not in spec


def test_openapi_does_not_contain_secret_values():
    spec = _fresh_spec_text()
    for name in ("jwt_secret_key", "mfa_encryption_key", "database_url", "resend_api_key", "gemini_api_key"):
        value = getattr(settings, name, None)
        if isinstance(value, str) and len(value) >= 8:
            assert value not in spec
