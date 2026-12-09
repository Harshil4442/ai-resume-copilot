"""Local crash points only: intercepted task client, SQLite, no provider IO."""
import json
import os
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from backend.app.database import Base
from backend.app.domains.candidate_accounts import email_reset
from backend.app.domains.common import utcnow
from backend.app.domains.free_core.models import FreeCoreReservation
from backend.app.domains.notifications import (
    mail_budget,
    password_reset,
    service,
    wake,
    wake_budget,
)
from backend.app.models import AdminAuditEvent, NotificationOutbox, PasswordResetToken, User
from backend.tests.security_wake_funding_fixture import configure_wake_funding
from google.api_core.exceptions import AlreadyExists, DeadlineExceeded
from google.cloud import tasks_v2
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

IDENTIFIER = "ntf_" + "2" * 32
ORIGIN = "https://hirewiz-security-mail-worker-example.us-central1.run.app"
PARENT = "projects/synthetic-project/locations/us-central1/queues/hirewiz-security-mail-wake"
EMAIL = "synthetic@example.invalid"


@pytest.fixture
def task_client(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "synthetic-project")
    monkeypatch.setenv("SECURITY_MAIL_TASK_LOCATION", "us-central1")
    monkeypatch.setenv("SECURITY_MAIL_TASK_QUEUE", "hirewiz-security-mail-wake")
    monkeypatch.setenv("SECURITY_MAIL_WORKER_AUDIENCE", ORIGIN)
    monkeypatch.setenv("SECURITY_MAIL_TASK_WAKE_ENABLED", "true")
    constructor = MagicMock()
    monkeypatch.setattr(tasks_v2, "CloudTasksClient", constructor)
    client = constructor.return_value.__enter__.return_value
    client.create_task.side_effect = lambda *, request, **_: tasks_v2.Task(name=request.task.name)
    return constructor, client


@pytest.fixture
def admission(tmp_path, monkeypatch):
    now = utcnow()
    for module in (wake, email_reset, mail_budget, password_reset, service):
        monkeypatch.setattr(module, "utcnow", lambda: now)
    monkeypatch.setattr(wake_budget, "utcnow", lambda: now)
    configure_wake_funding(monkeypatch, now)
    monkeypatch.setenv("RESEND_API_KEY", "synthetic-no-provider-call")
    monkeypatch.setenv("EMAIL_FROM", "security@example.invalid")
    engine = create_engine(f"sqlite:///{tmp_path / 'wake.sqlite'}", hide_parameters=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add(User(id=1, email=EMAIL, password_hash="synthetic-unusable-hash"))
        db.commit()
    yield now, factory
    engine.dispose()


def empty_admission(factory):
    with factory() as db:
        assert db.query(NotificationOutbox).count() == db.query(PasswordResetToken).count() == 0
        assert db.query(AdminAuditEvent).filter_by(action=wake.ACK_ACTION).count() == 0


def test_fresh_task_ack_precedes_atomic_funded_admission(task_client, admission):
    now, factory = admission
    _, client = task_client
    with factory() as db:
        def confirmed(*, request, retry, timeout):
            assert not db.in_transaction()
            empty_admission(factory)
            with factory() as funded_db:
                hold = funded_db.query(FreeCoreReservation).one()
                assert hold.state == "reserved" and hold.reserved_minor == 66
                assert funded_db.query(AdminAuditEvent).filter_by(action=wake_budget.ACTION).count() == 1
            assert request.parent == PARENT and request.response_view == tasks_v2.Task.View.BASIC
            assert retry is None and timeout == 2
            return tasks_v2.Task(name=request.task.name)
        client.create_task.side_effect = confirmed
        identity = email_reset.request_reset(db, EMAIL)
        assert not db.in_transaction()
    with factory() as db:
        item = db.get(NotificationOutbox, identity)
        expiry_ms = item.payload["expires_at_ms"]
        assert wake.acknowledged_link_wake(db, identity, expiry_ms)
        assert set(item.payload) == {"reset_id", "expires_at_ms", "ciphertext"}
        funded = db.query(AdminAuditEvent).filter_by(action=mail_budget.RESERVATION).all()
        assert len(funded) == 2 and sum(row.after_state["units"] for row in funded) == 6
        assert db.query(PasswordResetToken).one().expires_at == (now + timedelta(minutes=15)).replace(tzinfo=None)
    task = client.create_task.call_args.kwargs["request"].task
    assert task.name == f"{PARENT}/tasks/security-mail-{identity}"
    assert task.schedule_time == now + timedelta(seconds=30)
    assert task.dispatch_deadline == timedelta(seconds=60)
    assert task.http_request.url == f"{ORIGIN}{wake.PATH}/{identity}/{expiry_ms}"
    assert task.http_request.http_method == tasks_v2.HttpMethod.POST
    assert not task.http_request.body and not task.http_request.headers
    assert not task.http_request.oidc_token and not task.http_request.oauth_token
    client.get_task.assert_not_called()


@pytest.mark.parametrize("outcome", [AlreadyExists, DeadlineExceeded, RuntimeError, None])
def test_unknown_duplicate_or_wrong_provider_response_cannot_admit_sql(task_client, admission, outcome):
    _, factory = admission
    _, client = task_client
    client.create_task.side_effect = outcome("synthetic") if outcome else None
    client.create_task.return_value = tasks_v2.Task(name="wrong-name")
    with factory() as db, pytest.raises(email_reset.ResetUnavailable):
        email_reset.request_reset(db, EMAIL)
        pytest.fail("Unacknowledged create admitted a token")
    empty_admission(factory)
    assert client.create_task.call_count == 1
    client.get_task.assert_not_called()


def test_ack_lost_after_early_delivery_stays_missing_and_duplicate_create_is_not_proof(task_client, admission):
    now, factory = admission
    _, client = task_client
    published = []
    with factory() as db:
        def lost(*, request, **_):
            assert not db.in_transaction()
            identity = request.task.name.rsplit("security-mail-", 1)[1]
            expiry_ms = int(request.task.http_request.url.rsplit("/", 1)[1])
            published.append((identity, expiry_ms))
            with factory() as worker_db:
                assert service.retry_security_email(worker_db, identity, link_only=True,
                    wake_expires_at_ms=expiry_ms).status == "retry"
            raise DeadlineExceeded("Synthetic durable task with lost ACK")
        client.create_task.side_effect = lost
        with pytest.raises(email_reset.ResetUnavailable):
            email_reset.request_reset(db, EMAIL)
        identity, expiry_ms = published[0]
        client.create_task.side_effect = AlreadyExists("Same uncertain name")
        with pytest.raises(wake.LinkWakeUnavailable):
            wake.acknowledge_link_wake(db, identity, now + timedelta(minutes=15), user_id=1)
    empty_admission(factory)
    with factory() as db:
        assert service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=expiry_ms).status == "retry"


@pytest.mark.parametrize("committed", [False, True])
def test_task_survives_sql_rollback_or_lost_commit_ack(task_client, admission, monkeypatch, committed):
    _, factory = admission
    _, client = task_client
    with factory() as db:
        commit = db.commit
        def crash():
            # Infrastructure and logical-control commits contain no reset token.
            # Fail only the final funded token/outbox transaction, even if its
            # INSERT was already autoflushed by a proof read.
            if db.query(PasswordResetToken.id).first() is None:
                return commit()
            if committed:
                commit()
            raise RuntimeError("Synthetic crash at SQL commit acknowledgement")
        monkeypatch.setattr(db, "commit", crash)
        with pytest.raises(RuntimeError):
            email_reset.request_reset(db, EMAIL)
    task = client.create_task.call_args.kwargs["request"].task
    identity, expiry_ms = task.http_request.url.rsplit("/", 2)[1:]
    with factory() as db:
        assert db.query(FreeCoreReservation).one().state == "reserved"
        assert (db.get(NotificationOutbox, identity) is not None) == committed
        assert wake.acknowledged_link_wake(db, identity, int(expiry_ms)) == committed
        monkeypatch.setattr(password_reset, "configured", lambda: False)
        result = service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=int(expiry_ms))
        assert result.status == ("unavailable" if committed else "retry")


def test_early_delivery_retries_then_duplicate_delivery_sends_only_once(task_client, admission, monkeypatch):
    _, factory = admission
    _, client = task_client
    with factory() as db:
        def confirmed(*, request, **_):
            identity, expiry_ms = request.task.http_request.url.rsplit("/", 2)[1:]
            with factory() as worker_db:
                assert service.retry_security_email(worker_db, identity, link_only=True,
                    wake_expires_at_ms=int(expiry_ms)).status == "retry"
            return tasks_v2.Task(name=request.task.name)
        client.create_task.side_effect = confirmed
        identity = email_reset.request_reset(db, EMAIL)
    sends = []
    def send(outgoing):
        assert not db.in_transaction()
        sends.append(outgoing.idempotency_key)
    monkeypatch.setattr(service, "_send", send)
    with factory() as db:
        expiry_ms = db.get(NotificationOutbox, identity).payload["expires_at_ms"]
        db.rollback()
        assert service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=expiry_ms).status == "sent"
        assert service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=expiry_ms).status == "finished"
        assert db.get(NotificationOutbox, identity).attempt_count == 1
    assert len(sends) == 1 and client.create_task.call_count == 1


def test_funded_daily_limit_rejects_sql_after_task_ack(task_client, admission):
    _, factory = admission
    with factory() as db:
        for start in range(0, 32, 10):
            mail_budget.reserve_messages(db, [f"seed-{i}" for i in range(start, min(start + 10, 32))], category="password_reset")
        db.commit()
    with factory() as db, pytest.raises(mail_budget.MailBudgetError):
        email_reset.request_reset(db, EMAIL)
    empty_admission(factory)
    assert task_client[1].create_task.call_count == 1
    with factory() as db:
        funded = db.query(AdminAuditEvent).filter_by(action=mail_budget.RESERVATION).all()
        assert sum(row.after_state["units"] for row in funded) == 96


def test_expired_missing_task_finishes_without_sql_and_never_extends_expiry(admission, monkeypatch):
    now, _ = admission
    db = MagicMock()
    expiry_ms = int(now.timestamp() * 1000)
    assert service.retry_security_email(db, IDENTIFIER, link_only=True, wake_expires_at_ms=expiry_ms).status == "finished"
    db.query.assert_not_called()
    db.get.assert_not_called()


@pytest.mark.parametrize("mutation", ["task_name", "notification_id", "expires_at_ms", "missing"])
def test_task_receipt_must_bind_exact_notification_and_fixed_expiry(task_client, admission, monkeypatch, mutation):
    _, factory = admission
    with factory() as db:
        identity = email_reset.request_reset(db, EMAIL)
        expiry_ms = db.get(NotificationOutbox, identity).payload["expires_at_ms"]
        receipt = db.query(AdminAuditEvent).filter_by(action=wake.ACK_ACTION).one()
        if mutation == "missing":
            db.delete(receipt)
        else:
            value = dict(receipt.after_state)
            value[mutation] = value[mutation] + 1 if mutation == "expires_at_ms" else "different"
            receipt.after_state = value
        db.commit()
        monkeypatch.setattr(password_reset, "deliver", lambda *_: pytest.fail("Mismatched proof cannot send"))
        assert service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=expiry_ms).status == "unavailable"


@pytest.mark.parametrize(("status", "age", "outcome", "retained"), [
    ("processing", 1, "retry", "processing"),
    ("processing", 16, "finished", "mail_unknown"),
    ("mail_unknown", 1, "finished", "mail_unknown"),
])
def test_wake_preserves_send_lease_and_unknown_outcome(task_client, admission, monkeypatch, status, age, outcome, retained):
    now, factory = admission
    with factory() as db:
        identity = email_reset.request_reset(db, EMAIL)
        item = db.get(NotificationOutbox, identity)
        expiry_ms = item.payload["expires_at_ms"]
        item.status, item.claimed_at, item.attempt_count = status, now - timedelta(minutes=age), 1
        db.commit()
        monkeypatch.setattr(password_reset, "deliver", lambda *_: pytest.fail("In-flight or unknown send cannot replay"))
        assert service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=expiry_ms).status == outcome
        assert db.get(NotificationOutbox, identity).status == retained
        assert db.get(NotificationOutbox, identity).attempt_count == 1


@pytest.mark.parametrize(("name", "value"), [
    ("SECURITY_MAIL_TASK_WAKE_ENABLED", "false"),
    ("SECURITY_MAIL_TASK_WAKE_ENABLED", "TRUE"),
    ("SECURITY_MAIL_TASK_QUEUE", "hirewiz-resume-wake"),
    ("SECURITY_MAIL_WORKER_AUDIENCE", ORIGIN + "/wrong"),
    ("SECURITY_MAIL_WORKER_AUDIENCE", "https://hirewiz-security-mail-worker---other-origin.run.app"),
])
def test_disabled_or_misbound_creation_uses_no_database_or_provider(task_client, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    db = MagicMock()
    db.in_transaction.return_value = False
    if name == "SECURITY_MAIL_TASK_WAKE_ENABLED":
        assert wake.acknowledge_link_wake(db, IDENTIFIER, utcnow() + timedelta(minutes=10)) is None
    else:
        with pytest.raises(wake.LinkWakeUnavailable):
            wake.acknowledge_link_wake(db, IDENTIFIER, utcnow() + timedelta(minutes=10))
    db.query.assert_not_called()
    task_client[0].assert_not_called()


def test_open_sql_transaction_never_crosses_task_creation(task_client):
    db = MagicMock()
    db.in_transaction.return_value = True
    with pytest.raises(wake.LinkWakeUnavailable):
        wake.acknowledge_link_wake(db, IDENTIFIER, utcnow() + timedelta(minutes=10))
    db.rollback.assert_not_called()
    task_client[0].assert_not_called()


@pytest.mark.parametrize(("category", "pending", "cancelled"), [
    ("password_reset", "pending", "cancelled"), ("privacy_erasure", "erasure_pending", "erasure_cancelled"),
])
def test_legacy_expired_pending_link_cancels_and_clears_payload(admission, monkeypatch, category, pending, cancelled):
    now, factory = admission
    with factory() as db:
        db.add(NotificationOutbox(id=IDENTIFIER, notification_type=category, status=pending, channel="email",
            available_at=now + timedelta(minutes=1), recipient=EMAIL, idempotency_key="synthetic-proof",
            payload={"expires_at_ms": int((now - timedelta(seconds=1)).timestamp() * 1000)}))
        db.commit()
        monkeypatch.setattr(service, "_send", lambda *_: pytest.fail("Expired mail cannot send"))
        assert service.retry_security_email(db, IDENTIFIER, link_only=True).status == "finished"
        item = db.get(NotificationOutbox, IDENTIFIER)
        assert item.status == cancelled and item.payload == {} and item.attempt_count == 0


def test_default_off_admits_existing_mail_contract_without_task_or_receipt(task_client, admission, monkeypatch):
    _, factory = admission
    monkeypatch.delenv("SECURITY_MAIL_TASK_WAKE_ENABLED")
    with factory() as db:
        identity = email_reset.request_reset(db, EMAIL)
        item = db.get(NotificationOutbox, identity)
        assert set(item.payload) == {"reset_id", "expires_at_ms", "ciphertext"}
        assert item.status == "pending" and item.attempt_count == 0
        assert db.query(AdminAuditEvent).filter_by(action=wake.ACK_ACTION).count() == 0
        assert db.query(AdminAuditEvent).filter_by(action=mail_budget.RESERVATION).count() == 2
    task_client[0].assert_not_called()


@pytest.mark.parametrize("invalid", ["missing", "expired", "authority", "period", "underfunded", "shared_expired"])
def test_missing_stale_or_unfunded_work_policy_closes_before_create(task_client, admission, monkeypatch, invalid):
    now, factory = admission
    envelope = json.loads(os.environ["SECURITY_MAIL_WAKE_ENVELOPE_JSON"])
    if invalid == "missing":
        monkeypatch.delenv("SECURITY_MAIL_WAKE_ENVELOPE_JSON")
    elif invalid == "shared_expired":
        shared = json.loads(os.environ["FREE_CORE_POLICY_JSON"])
        shared["expires_at"] = (now - timedelta(seconds=1)).isoformat()
        monkeypatch.setenv("FREE_CORE_POLICY_JSON", json.dumps(shared))
    else:
        if invalid == "expired":
            envelope["expires_at"] = (now - timedelta(seconds=1)).isoformat()
        elif invalid == "authority":
            envelope["shared_policy_sha256"] = "c" * 64
        elif invalid == "period":
            envelope["funding_period_id"] = "unfunded-other-period"
        else:
            envelope["reserved_minor"] = 65
        monkeypatch.setenv("SECURITY_MAIL_WAKE_ENVELOPE_JSON", json.dumps(envelope))
    with factory() as db, pytest.raises(email_reset.ResetUnavailable):
        email_reset.request_reset(db, EMAIL)
    empty_admission(factory)
    with factory() as db:
        assert db.query(FreeCoreReservation).count() == 0
    task_client[0].assert_not_called()


def test_unknown_funding_commit_never_creates_task_but_retains_detached_hold(task_client, admission, monkeypatch):
    _, factory = admission
    with factory() as db:
        commit = db.commit
        def unknown():
            commit()
            raise RuntimeError("Synthetic funding commit ACK lost")
        monkeypatch.setattr(db, "commit", unknown)
        with pytest.raises(email_reset.ResetUnavailable):
            email_reset.request_reset(db, EMAIL)
    empty_admission(factory)
    with factory() as db:
        assert db.query(FreeCoreReservation).one().state == "reserved"
        assert db.query(AdminAuditEvent).filter_by(action=wake_budget.ACTION).count() == 1
    task_client[0].assert_not_called()


def test_failed_create_hold_prevents_new_id_cooldown_bypass(task_client, admission):
    _, factory = admission
    task_client[1].create_task.side_effect = DeadlineExceeded("Synthetic unknown create")
    for _ in range(2):
        with factory() as db, pytest.raises(email_reset.ResetUnavailable):
            email_reset.request_reset(db, EMAIL)
    assert task_client[1].create_task.call_count == 1
    with factory() as db:
        assert db.query(FreeCoreReservation).one().reserved_minor == 66
    empty_admission(factory)


def test_common_global_money_guard_counts_orphan_wake_holds(task_client, admission, monkeypatch):
    from backend.app.domains.common import payload_fingerprint
    now, factory = admission
    task_client[1].create_task.side_effect = DeadlineExceeded("Synthetic unknown create")
    with factory() as db, pytest.raises(email_reset.ResetUnavailable):
        email_reset.request_reset(db, EMAIL)
    shared = json.loads(os.environ["FREE_CORE_POLICY_JSON"])
    shared["execution_budgets"]["daily_global_minor"] = 100
    envelope = json.loads(os.environ["SECURITY_MAIL_WAKE_ENVELOPE_JSON"])
    envelope["shared_policy_sha256"] = payload_fingerprint(shared)
    monkeypatch.setenv("FREE_CORE_POLICY_JSON", json.dumps(shared))
    monkeypatch.setenv("SECURITY_MAIL_WAKE_ENVELOPE_JSON", json.dumps(envelope))
    with factory() as db:
        db.add(User(id=2, email="second@example.invalid", password_hash="synthetic-unusable"))
        db.commit()
    with factory() as db, pytest.raises(email_reset.ResetUnavailable):
        email_reset.request_reset(db, "second@example.invalid")
    assert task_client[1].create_task.call_count == 1
    with factory() as db:
        assert db.query(FreeCoreReservation).one().reserved_minor == 66
        assert wake_budget.admission._hold_usage(db, start=now.replace(hour=0, minute=0, second=0, microsecond=0)) == 66


def test_delivery_requires_exact_held_work_intent(task_client, admission, monkeypatch):
    _, factory = admission
    with factory() as db:
        identity = email_reset.request_reset(db, EMAIL)
        expiry_ms = db.get(NotificationOutbox, identity).payload["expires_at_ms"]
        receipt = db.query(AdminAuditEvent).filter_by(action=wake_budget.ACTION).one()
        value = dict(receipt.after_state)
        value["envelope"] = {**value["envelope"], "reserved_minor": 67}
        receipt.after_state = value
        db.commit()
        monkeypatch.setattr(password_reset, "deliver", lambda *_: pytest.fail("Unfunded intent cannot send"))
        assert service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=expiry_ms).status == "unavailable"


def test_settled_zero_hold_cannot_fund_new_worker_processing(task_client, admission, monkeypatch):
    _, factory = admission
    with factory() as db:
        identity = email_reset.request_reset(db, EMAIL)
        expiry_ms = db.get(NotificationOutbox, identity).payload["expires_at_ms"]
        hold = db.query(FreeCoreReservation).one()
        hold.state, hold.settled_minor = "settled", 0
        db.commit()
        monkeypatch.setattr(password_reset, "deliver", lambda *_: pytest.fail("Released funding cannot send"))
        assert not wake_budget.funded_wake_work(db, identity, expiry_ms)
        assert service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=expiry_ms).status == "unavailable"
        assert db.query(AdminAuditEvent).filter_by(action=wake_budget.ATTEMPT_ACTION).count() == 0


def test_duplicate_missing_callbacks_have_only_64_durable_processing_attempts(task_client, admission, monkeypatch):
    _, factory = admission
    task_client[1].create_task.side_effect = DeadlineExceeded("Synthetic task ACK lost")
    with factory() as db, pytest.raises(email_reset.ResetUnavailable):
        email_reset.request_reset(db, EMAIL)
    task = task_client[1].create_task.call_args.kwargs["request"].task
    identity, expiry_ms = task.http_request.url.rsplit("/", 2)[1:]
    reads = []
    original = service._security_email_row
    def read(db, notification_id, **kwargs):
        assert not db.in_transaction(), "Processing BEGIN must commit before outbox work"
        reads.append(notification_id)
        return original(db, notification_id, **kwargs)
    monkeypatch.setattr(service, "_security_email_row", read)
    for index in range(66):
        with factory() as db:
            outcome = service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=int(expiry_ms))
            assert outcome.status == ("retry" if index < 64 else "finished")
    assert len(reads) == 64
    with factory() as db:
        assert db.query(AdminAuditEvent).filter_by(action=wake_budget.ATTEMPT_ACTION).count() == 64
        assert db.query(AdminAuditEvent).filter_by(action=wake_budget.EXHAUSTED_ACTION).count() == 1
        assert db.query(FreeCoreReservation).one().state == "reserved"


def test_lost_worker_begin_commit_ack_consumes_attempt_without_processing(task_client, admission, monkeypatch):
    _, factory = admission
    task_client[1].create_task.side_effect = DeadlineExceeded("Synthetic task ACK lost")
    with factory() as db, pytest.raises(email_reset.ResetUnavailable):
        email_reset.request_reset(db, EMAIL)
    task = task_client[1].create_task.call_args.kwargs["request"].task
    identity, expiry_ms = task.http_request.url.rsplit("/", 2)[1:]
    with factory() as db:
        commit = db.commit
        def unknown():
            commit()
            raise RuntimeError("Synthetic worker BEGIN commit ACK lost")
        monkeypatch.setattr(db, "commit", unknown)
        result = service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=int(expiry_ms))
        assert result.status == "unavailable"
    with factory() as db:
        assert db.query(AdminAuditEvent).filter_by(action=wake_budget.ATTEMPT_ACTION).count() == 1
        db.rollback()
        assert service.retry_security_email(db, identity, link_only=True, wake_expires_at_ms=int(expiry_ms)).status == "retry"
        assert db.query(AdminAuditEvent).filter_by(action=wake_budget.ATTEMPT_ACTION).count() == 2


@pytest.mark.parametrize("current_version", [True, False])
def test_overrun_breaker_applies_to_current_review_while_old_costs_remain_counted(task_client, admission, current_version):
    now, factory = admission
    with factory() as db:
        db.add(FreeCoreReservation(id="synthetic-settled-overrun", user_id=1, operation=wake_budget.OPERATION,
            route_id=wake_budget.ROUTE, policy_version="synthetic-mail-wake-v1" if current_version else "old-reviewed-wake-v0",
            funding_period_id="synthetic-shared-mail-period", reserved_minor=66, settled_minor=100,
            state="settled", created_at=now - timedelta(minutes=2)))
        db.commit()
    if current_version:
        with factory() as db, pytest.raises(email_reset.ResetUnavailable):
            email_reset.request_reset(db, EMAIL)
        task_client[0].assert_not_called()
    else:
        with factory() as db:
            assert email_reset.request_reset(db, EMAIL)
            assert wake_budget.admission._hold_usage(db, start=now.replace(hour=0, minute=0, second=0, microsecond=0)) == 166
        assert task_client[1].create_task.call_count == 1


def test_replaced_owner_cannot_spend_preflight_owners_wake_allowance(task_client, admission):
    _, factory = admission
    with factory() as db:
        def replace_owner(*, request, **_):
            assert not db.in_transaction()
            with factory() as competing:
                competing.delete(competing.get(User, 1))
                competing.commit()
                competing.add(User(id=2, email=EMAIL, password_hash="synthetic-replacement-owner"))
                competing.commit()
            return tasks_v2.Task(name=request.task.name)
        task_client[1].create_task.side_effect = replace_owner
        assert email_reset.request_reset(db, EMAIL) is None
    empty_admission(factory)
    with factory() as db:
        assert db.query(FreeCoreReservation).one().state == "reserved"
    assert task_client[1].create_task.call_count == 1
