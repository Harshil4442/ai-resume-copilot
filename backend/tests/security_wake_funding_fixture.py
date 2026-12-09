"""Explicit synthetic shared/wake funding; never a production authority."""
import json
from datetime import timedelta


def configure_wake_funding(monkeypatch, now, *, allocation=10000, per_account=20, global_minor=100000):
    from backend.app.domains.common import payload_fingerprint
    from backend.app.domains.free_core.policy import FreeCorePolicy

    start, end = (now - timedelta(hours=1)).isoformat(), (now + timedelta(days=1)).isoformat()
    operations = {name: {"route_id": f"free.{name}.v1", "reserved_minor": 20,
        "max_input_bytes": 1024, "max_source_records": 100, "max_attempts": 3, "per_account_30_days": limit}
        for name, limit in (("resume_parse", 1), ("basic_match", 10), ("curated_interview", 5), ("skill_roi", 5))}
    shared = {"version": "synthetic-shared-mail-v1", "provenance": "synthetic_test",
        "funding_period_id": "synthetic-shared-mail-period", "evidence_sha256": "f" * 64,
        "valid_from": start, "expires_at": end, "shared_period_funded_minor": allocation,
        "free_allocation_minor": allocation, "global_30_day_operations": 1000,
        "financial_policy": {"version": "synthetic-finance-v1", "provenance": "synthetic_test",
            "evidence_sha256": "e" * 64, "valid_from": start, "expires_at": end},
        "execution_budgets": {"version": "synthetic-money-v1", "evidence_sha256": "a" * 64,
            "valid_from": start, "expires_at": end, "daily_global_minor": global_minor,
            "monthly_global_minor": global_minor, "monthly_account_minor": global_minor,
            "monthly_incident_minor": global_minor,
            "monthly_route_minor": {**{item["route_id"]: global_minor for item in operations.values()}, "security.mail.wake.v1": global_minor},
            "legacy_search_cost_minor": 1, "legacy_application_cost_minor": 1,
            "legacy_preparation_minor": 1, "legacy_provider_attempt_overhead_minor": 1},
        "operations": operations}
    shared = FreeCorePolicy.model_validate(shared).model_dump(mode="json")
    envelope = {"version": "synthetic-mail-wake-v1", "evidence_sha256": "b" * 64,
        "shared_policy_sha256": payload_fingerprint(shared), "funding_period_id": shared["funding_period_id"],
        "valid_from": start, "expires_at": end, "route_id": "security.mail.wake.v1",
        "create_minor": 1, "receiver_attempt_minor": 1, "retained_storage_minor": 1, "reserved_minor": 66,
        "max_create_attempts": 1, "max_worker_attempts": 64, "dispatch_deadline_seconds": 60,
        "max_retry_seconds": 1200, "max_notification_seconds": 900, "per_account_30_days": per_account, "cooldown_seconds": 60}
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("FREE_CORE_POLICY_JSON", json.dumps(shared))
    monkeypatch.setenv("SECURITY_MAIL_WAKE_ENVELOPE_JSON", json.dumps(envelope))
    # Funding is required independently of rollout toggles for other products.
    monkeypatch.setenv("FREE_CORE_ENABLED", "false")
    monkeypatch.setenv("UNIFIED_CREDIT_EXECUTION_ENABLED", "false")
    return shared, envelope
