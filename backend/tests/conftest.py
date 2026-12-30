"""Shared pytest environment isolation so local `.env` overrides never break tests.

Developers may set `GRS_DB_MODE=sqlite` or a newer `AI_DEFAULT_MODEL` (such as
`gemini-3.5-flash-lite`) in root `.env` for local runs. Historical tests assume
`GRS_DB_MODE=auto` and a mocked `gemini-2.5-flash` allowlist (including in child
subprocesses launched by `test_phase412_workflows.py`).
"""

import os


def pytest_configure() -> None:
    os.environ["GRS_DB_MODE"] = "auto"
    os.environ["AI_DEFAULT_MODEL"] = "gemini-2.5-flash"
    os.environ["AI_APPROVED_MODELS"] = '["gemini-2.5-flash"]'
    os.environ["APPROVED_AUDIT_MODEL_NAMES"] = '["gemini-2.5-flash"]'
    os.environ["SPEECH_MODEL_NAME"] = "gemini-2.5-flash"
    os.environ["MFA_ENFORCE_FOR_STAFF"] = "false"
    os.environ["EMAIL_PROVIDER"] = "mock"
