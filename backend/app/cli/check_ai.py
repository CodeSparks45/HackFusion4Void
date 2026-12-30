"""One-command check of the live AI path used by citizen auto-fill.

Usage (from backend/):  GRS_DB_MODE=sqlite python -m app.cli.check_ai ["complaint text"]
Prints the real reason when the AI call fails (no secrets). Calls the configured provider once.
"""

from __future__ import annotations

import sys

from app.ai.errors import sanitize_error_message
from app.config import settings
from app.db.session import create_db_engine, create_session_factory, require_database_url
from app.services.auto_triage_service import AutoTriageRequest, run_auto_triage
from app.services.intake_service import get_llm_gateway


def main() -> int:
    text = " ".join(sys.argv[1:]).strip() or "mere ghar mein paani nhi aa raha"
    print(f"AI provider={settings.ai_provider} model={settings.ai_default_model}")
    print(f"GEMINI_API_KEY set: {'yes' if (settings.gemini_api_key or '').strip() else 'NO'}")
    print(f"Complaint: {text}")
    gateway = get_llm_gateway()
    engine = create_db_engine(require_database_url())
    try:
        with create_session_factory(engine)() as db:
            result = run_auto_triage(
                db, payload=AutoTriageRequest(complaint_text=text), llm_gateway=gateway
            )
        print(
            f"source={result.source} auto_filled={result.auto_filled} category={result.category_id} "
            f"dept={result.department_code} confidence={result.confidence} reason={result.fallback_reason}"
        )
        if result.fallback_reason in {"ai_provider_unavailable", "invalid_ai_output"}:
            from app.ai import AIRequest, AgentExecutionMetadata
            from app.models.audit_log import AuditAgentName
            from app.services.auto_triage_service import AutoTriageModelOutput

            try:
                gateway.execute_structured(
                    AIRequest(
                        system_instruction="Reply with JSON only.",
                        user_content=f"Classify: {text}. Use category_id C004.",
                        output_schema=AutoTriageModelOutput,
                        execution=AgentExecutionMetadata(
                            agent_name=AuditAgentName.CLASSIFICATION_AGENT.value,
                            prompt_id="citizen_auto_triage",
                            prompt_version="1.0",
                        ),
                        temperature=0.0,
                        max_output_tokens=256,
                        timeout_seconds=20.0,
                    )
                )
            except Exception as exc:  # report, never hide
                print(f"AI error type: {type(exc).__name__}")
                print(f"AI error: {sanitize_error_message(str(exc))}")
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
