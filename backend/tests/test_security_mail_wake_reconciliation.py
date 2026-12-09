"""Synthetic operator evidence and real local SQL; no native billing proof."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from backend.tests.security_wake_funding_fixture import configure_wake_funding
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.domains.candidate_accounts import email_reset
from app.domains.credits import reconciliation as expense
from app.domains.employer.testing_promotion import Operator
from app.domains.free_core.models import FreeCoreRequest, FreeCoreReservation
from app.domains.notifications import mail_budget, password_reset, service, wake, wake_budget
from app.domains.notifications import wake_reconciliation as controls
from app.models import AdminAuditEvent, NotificationOutbox, PasswordResetToken, User
from scripts import native_expense_schema27 as native
from scripts import reconcile_security_mail_wake_schema27 as operator

ACTOR = Operator("operator@example.invalid", "f" * 64)
EMAIL = "synthetic-wake-owner@example.invalid"
PARENT = "projects/synthetic-project/locations/us-central1/queues/hirewiz-security-mail-wake"
ORIGIN = "https://hirewiz-security-mail-worker-synthetic.us-central1.run.app"


@pytest.fixture
def case(tmp_path, monkeypatch, request):
    now = datetime.now(UTC).replace(microsecond=0)
    configure_wake_funding(monkeypatch, now)
    for module in (email_reset, mail_budget, password_reset, service, wake, wake_budget):
        monkeypatch.setattr(module, "utcnow", lambda: now)
    monkeypatch.setenv("SECURITY_MAIL_TASK_WAKE_ENABLED", "true")
    monkeypatch.setenv("RESEND_API_KEY", "synthetic-no-provider-call")
    monkeypatch.setenv("EMAIL_FROM", "security@example.invalid")
    monkeypatch.setattr(wake, "_target", lambda: (PARENT, ORIGIN))
    monkeypatch.setattr(wake, "_confirm", lambda *_: True)
    monkeypatch.setattr(native, "database_identity", lambda _db: "c" * 64)
    unknown_create = getattr(request, "param", None) == "create_unclosed"
    if unknown_create:
        monkeypatch.setattr(wake_budget, "finish_create_call", lambda *_args, **_kwargs: False)
    engine = create_engine(f"sqlite:///{tmp_path/'wake-reconciliation.sqlite'}", hide_parameters=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add(User(id=1, email=EMAIL, password_hash="synthetic-unusable-hash"))
        db.commit()
        if unknown_create:
            with pytest.raises(email_reset.ResetUnavailable):
                email_reset.request_reset(db, EMAIL)
            reservation = db.query(FreeCoreReservation).one().id
            identity = "ntf_" + reservation.removeprefix("mailwakefund_")
            expiry = db.get(AdminAuditEvent, wake_budget._audit_id(identity)).after_state["expires_at_ms"]
        else:
            identity = email_reset.request_reset(db, EMAIL)
            reservation = wake_budget._funding_id(identity)
            expiry = db.get(NotificationOutbox, identity).payload["expires_at_ms"]
    yield now, factory, identity, reservation, expiry
    engine.dispose()


def freeze(case):
    now, factory, _, reservation, _ = case
    with factory() as db:
        row = controls.target(db, reservation)
        before = controls.snapshot_sha256(db, row)
        plan = operator.capture_freeze(db, reservation_id=reservation, expected_snapshot_sha256=before,
            actor=ACTOR, nonce="a" * 32, now=now+timedelta(seconds=10))
        assert operator.dry_run_freeze(db, plan=plan, now=now+timedelta(seconds=10))["status"] == "ready_for_operator_review"
        assert not db.new and not db.dirty
        assert operator.apply_freeze(db, plan=plan, now=now+timedelta(seconds=10))["status"] == "frozen"
        db.commit()
    return plan


def evidence(db, row, now, *, amount=9, digest_override=None):
    # These explicit hashes represent inert, independently reviewed native
    # fixture bytes. No assertion here claims actual provider termination/cost.
    terminal = expense.TerminalWorkEvidence.model_validate({
        "provenance": "operator_reviewed_native_execution", "kind": "free_core", "target_id": row.id,
        "financial_group_id": None, "reservation_id": row.id,
        "execution_readback_sha256": [digest_override or controls.snapshot_sha256(db, row), "d" * 64],
        "work_state": "completed", "all_native_attempts_terminal": True, "no_future_native_work": True,
        "terminal_at": now+timedelta(seconds=30), "observed_at": now+timedelta(seconds=40)})
    raw = json.dumps(terminal.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()+b"\n"
    receipt = expense.NativeExpenseReceipt.model_validate({
        "kind": "free_core", "target_id": row.id, "provenance": "measured_usage", "actual_minor": amount,
        "source_sha256": "e" * 64, "completion_sha256": hashlib.sha256(raw).hexdigest(),
        "allocation": "direct_operation_metering", "work_state": "completed",
        "window_start": now-timedelta(seconds=1), "window_end": now+timedelta(seconds=50),
        "terminal_at": terminal.terminal_at, "reviewed_at": now+timedelta(seconds=60)})
    return receipt, terminal


def capture(case, *, amount=9):
    now, factory, _, reservation, _ = case
    with factory() as db:
        row = controls.target(db, reservation)
        receipt, terminal = evidence(db, row, now, amount=amount)
        return native.capture(db, receipt=receipt, terminal=terminal, actor=ACTOR,
            nonce="b" * 32, now=now+timedelta(seconds=70))


@pytest.mark.parametrize("erased", [False, True])
def test_frozen_closed_wake_reconciles_through_existing_engine_and_replays_after_erasure(case, erased):
    now, factory, identity, reservation, _ = case
    freeze_plan = freeze(case)
    plan = capture(case)
    with factory() as db:
        row = controls.target(db, reservation)
        before = controls.snapshot_sha256(db, row)
        if erased:
            db.query(NotificationOutbox).delete()
            db.query(PasswordResetToken).delete()
            row.user_id = None  # Model PostgreSQL's detached ON DELETE SET NULL.
            db.delete(db.get(User, 1))
            db.commit()
        assert controls.snapshot_sha256(db, row) == before
        assert native.dry_run(db, plan=plan, now=now+timedelta(seconds=70))["status"] == "ready_for_operator_review"
        assert native.apply(db, plan=plan, now=now+timedelta(seconds=70))["status"] == "native_expense_reconciled"
        db.commit()
        assert (row.state, row.settled_minor) == ("settled", 9)
        assert controls.snapshot_sha256(db, row) == before
        assert native.dry_run(db, plan=plan, now=now+timedelta(days=2))["status"] == "already_reconciled"
        assert native.apply(db, plan=plan, now=now+timedelta(seconds=71))["status"] == "already_reconciled"
        assert db.query(AdminAuditEvent).filter_by(action=native.ACTION).count() == 1
        assert db.query(FreeCoreRequest).count() == 0
        assert operator.dry_run_freeze(db, plan=freeze_plan, now=now+timedelta(days=2))["status"] == "already_frozen"
        assert wake_budget.begin_wake_attempt(db, identity, case[4]) == "unavailable"


def test_freeze_blocks_worker_create_and_final_ack_but_releases_no_funds(case):
    now, factory, identity, reservation, expiry = case
    freeze_plan = freeze(case)
    with factory() as db:
        assert wake_budget.begin_wake_attempt(db, identity, expiry) == "frozen"
        assert not wake_budget.claim_create_call(db, identity, expiry)
        proof = wake.LinkWakeProof(identity, expiry, f"{PARENT}/tasks/security-mail-{identity}", int(now.timestamp()*1000))
        with pytest.raises(wake.LinkWakeUnavailable):
            wake.record_link_wake(db, proof, identity, now+timedelta(minutes=15))
        db.rollback()
        assert controls.target(db, reservation).state == "reserved"
        assert operator.apply_freeze(db, plan=freeze_plan, now=now+timedelta(seconds=11))["status"] == "already_frozen"
        db.commit()
        assert db.query(AdminAuditEvent).filter_by(action=native.ACTION).count() == 0


def test_no_freeze_no_complete_native_proof_no_settlement(case):
    now, factory, _, reservation, _ = case
    with factory() as db:
        row = controls.target(db, reservation)
        receipt, terminal = evidence(db, row, now)
        with pytest.raises(expense.ReconciliationDenied, match="not_frozen"):
            native.capture(db, receipt=receipt, terminal=terminal, actor=ACTOR, nonce="b"*32, now=now+timedelta(seconds=70))
    freeze(case)
    with factory() as db:
        row = controls.target(db, reservation)
        receipt, terminal = evidence(db, row, now)
        for readbacks in (("d"*64,), ("d"*64, "e"*64)):
            malformed = terminal.model_copy(update={"execution_readback_sha256": readbacks})
            with pytest.raises(expense.ReconciliationDenied, match="snapshot_changed"):
                native.capture(db, receipt=receipt, terminal=malformed, actor=ACTOR, nonce="b"*32, now=now+timedelta(seconds=70))
        assert row.settled_minor is None


@pytest.mark.parametrize("component", ["intent", "ack", "create_begin", "create_finish", "freeze"])
def test_changed_control_audits_invalidate_captured_plan(case, component):
    now, factory, identity, reservation, _ = case
    freeze(case)
    plan = capture(case)
    ids = {"intent": wake_budget._audit_id(identity), "ack": wake._proof_id(identity),
        "create_begin": wake_budget.control_id(identity,"create_begin"),
        "create_finish": wake_budget.control_id(identity,"create_finish"), "freeze": wake_budget.control_id(identity,"freeze")}
    with factory() as db:
        row = db.get(AdminAuditEvent, ids[component])
        row.reason += " altered"
        db.commit()
        with pytest.raises(expense.ReconciliationDenied, match="snapshot_changed"):
            native.apply(db, plan=plan, now=now+timedelta(seconds=71))
        db.rollback()
        assert controls.target(db, reservation).settled_minor is None


@pytest.mark.parametrize("erased", [False, True])
@pytest.mark.parametrize("corrupt", ["operation", "route", "prefix"])
def test_partial_mail_purpose_cannot_fall_through_generic_erased_owner_rule(case, erased, corrupt):
    now, factory, _, reservation, _ = case
    freeze(case)
    with factory() as db:
        row = controls.target(db, reservation)
        receipt, terminal = evidence(db, row, now)
        if erased:
            row.user_id = None
        if corrupt == "operation":
            row.operation = "resume_parse"
        elif corrupt == "route":
            row.route_id = "ordinary.free.route"
        else:
            row.id = "fcr_corrupt_mail_identity"
            receipt = receipt.model_copy(update={"target_id": row.id})
            terminal = terminal.model_copy(update={"target_id": row.id,"reservation_id":row.id})
        db.commit()
        with pytest.raises(expense.ReconciliationDenied, match="purpose_mismatch"):
            native.capture(db, receipt=receipt, terminal=terminal, actor=ACTOR, nonce="b"*32, now=now+timedelta(seconds=70))
        assert row.settled_minor is None


def test_logical_worker_finish_is_recorded_and_missing_finish_stays_held(case, monkeypatch):
    now, factory, identity, reservation, expiry = case
    monkeypatch.setattr(service,"_send",lambda _item: None)
    with factory() as db:
        assert service.retry_security_email(db,identity,link_only=True,wake_expires_at_ms=expiry).status == "sent"
        assert db.query(AdminAuditEvent).filter_by(action=wake_budget.FINISH_ACTION).count() == 1
    freeze(case)
    plan = capture(case)
    with factory() as db:
        db.delete(db.query(AdminAuditEvent).filter_by(action=wake_budget.FINISH_ACTION).one())
        db.commit()
        with pytest.raises(expense.ReconciliationDenied,match="worker_outcome_unresolved"):
            native.apply(db,plan=plan,now=now+timedelta(seconds=71))
        assert controls.target(db,reservation).settled_minor is None


@pytest.mark.parametrize("amount", [0, True, -1])
def test_zero_bool_or_negative_expense_remains_refused(case, amount):
    freeze(case)
    with pytest.raises(ValueError):
        capture(case, amount=amount)


def test_expired_or_copied_receipt_plan_refused_and_known_commit_observed_same_plan(case):
    now, factory, _, reservation, _ = case
    freeze(case)
    plan = capture(case)
    with factory() as db:
        with pytest.raises(expense.ReconciliationDenied,match="expired"):
            native.apply(db,plan=plan,now=now+timedelta(days=2))
        malformed = plan.model_copy(update={"receipt":plan.receipt.model_copy(update={"actual_minor":True})})
        with pytest.raises(ValueError):
            native.apply(db,plan=malformed,now=now+timedelta(seconds=71))
        native.apply(db,plan=plan,now=now+timedelta(seconds=71))
        db.commit()  # Model a committed settlement whose acknowledgement was lost.
    with factory() as db:
        assert native.dry_run(db,plan=plan,now=now+timedelta(days=2))["status"] == "already_reconciled"
        assert controls.target(db,reservation).settled_minor == 9



@pytest.mark.parametrize("case", [None, "create_unclosed"], indirect=True)
def test_genuine_reviewed_native_closure_resolves_unknown_history_without_fake_finish(case):
    now, factory, identity, reservation, expiry = case
    with factory() as db:
        row = controls.target(db, reservation)
        has_create_finish = db.get(AdminAuditEvent, wake_budget.control_id(identity,"create_finish")) is not None
        db.rollback()
        if has_create_finish:
            assert wake_budget.begin_wake_attempt(db,identity,expiry) == "admitted"
            # Crash before logical FINISH; the original BEGIN remains unknown.
    freeze(case)
    with factory() as db:
        row = controls.target(db,reservation)
        receipt, terminal = evidence(db,row,now)
        with pytest.raises(expense.ReconciliationDenied,match="outcome_unresolved"):
            native.capture(db,receipt=receipt,terminal=terminal,actor=ACTOR,nonce="b"*32,now=now+timedelta(seconds=70))
        before = controls.snapshot_sha256(db,row)
        native_terminal = terminal
        artifact_sha = hashlib.sha256(json.dumps(native_terminal.model_dump(mode="json"),sort_keys=True).encode()).hexdigest()
        closure = operator.capture_native_closure(db,reservation_id=reservation,expected_snapshot_sha256=before,
            terminal=native_terminal,artifact_sha256=artifact_sha,actor=ACTOR,nonce="c"*32,now=now+timedelta(seconds=45))
        assert operator.dry_run_native_closure(db,plan=closure,now=now+timedelta(seconds=45))["status"] == "ready_for_operator_review"
        assert operator.apply_native_closure(db,plan=closure,now=now+timedelta(seconds=45))["status"] == "native_closure_recorded"
        db.commit()
        assert row.state == "reserved" and row.settled_minor is None
        assert db.query(AdminAuditEvent).filter_by(action=wake_budget.FINISH_ACTION).count() == 0
        assert db.query(AdminAuditEvent).filter_by(action=controls.NATIVE_CLOSURE_ACTION).count() == 1
        # A new cost review binds the entire ledger including native resolution.
        terminal = terminal.model_copy(update={"execution_readback_sha256":(controls.snapshot_sha256(db,row),"d"*64),
            "terminal_at":now+timedelta(seconds=80),"observed_at":now+timedelta(seconds=90)})
        raw = json.dumps(terminal.model_dump(mode="json"),sort_keys=True,separators=(",", ":")).encode()+b"\n"
        receipt = receipt.model_copy(update={"completion_sha256":hashlib.sha256(raw).hexdigest(),
            "terminal_at":terminal.terminal_at,"window_end":now+timedelta(seconds=95),"reviewed_at":now+timedelta(seconds=100)})
        plan = native.capture(db,receipt=receipt,terminal=terminal,actor=ACTOR,nonce="d"*32,now=now+timedelta(seconds=110))
        assert native.apply(db,plan=plan,now=now+timedelta(seconds=111))["status"] == "native_expense_reconciled"
        db.commit()
        assert row.settled_minor == 9
        assert native.dry_run(db,plan=plan,now=now+timedelta(days=2))["status"] == "already_reconciled"
        assert operator.dry_run_native_closure(db,plan=closure,now=now+timedelta(days=2))["status"] == "already_native_closed"


def test_stale_freeze_plan_and_changed_native_snapshot_remain_closed(case):
    now,factory,identity,reservation,expiry = case
    with factory() as db:
        row = controls.target(db,reservation)
        before = controls.snapshot_sha256(db,row)
        plan = operator.capture_freeze(db,reservation_id=reservation,expected_snapshot_sha256=before,
            actor=ACTOR,nonce="a"*32,now=now+timedelta(seconds=10))
        db.rollback()
        assert wake_budget.begin_wake_attempt(db,identity,expiry) == "admitted"
        assert wake_budget.finish_wake_attempt(db,identity,expiry,outcome="retry")
        with pytest.raises(expense.ReconciliationDenied,match="snapshot_changed"):
            operator.apply_freeze(db,plan=plan,now=now+timedelta(seconds=11))
        db.rollback()
        assert controls.snapshot(db,controls.target(db,reservation))["freeze"] is None


@pytest.mark.parametrize("after_capture",[False,True])
def test_extra_noncanonical_begin_is_refused_before_or_after_capture(case,after_capture):
    now,factory,identity,reservation,expiry = case
    freeze(case)
    plan = capture(case) if after_capture else None
    with factory() as db:
        db.add(AdminAuditEvent(id="synthetic-noncanonical-begin",actor_user_id=None,
            actor_email="security-mail-wake@system.invalid",action=wake_budget.ATTEMPT_ACTION,
            target_type="notification_outbox",target_id=identity,reason="Synthetic conflicting ledger entry",
            before_state={},after_state={"notification_id":identity,"expires_at_ms":expiry,"ordinal":1},created_at=now))
        db.commit()
        with pytest.raises(expense.ReconciliationDenied,match="attempt_census_invalid"):
            if plan is not None:
                native.apply(db,plan=plan,now=now+timedelta(seconds=71))
            else:
                row = controls.target(db,reservation)
                evidence(db,row,now)
        db.rollback()
        assert controls.target(db,reservation).settled_minor is None
        assert db.query(AdminAuditEvent).filter_by(action=native.ACTION).count() == 0


@pytest.mark.parametrize("field",["action","target_id"])
def test_canonical_begin_census_cannot_be_hidden_by_changing_action_or_target(case,monkeypatch,field):
    now,factory,identity,reservation,expiry = case
    monkeypatch.setattr(service,"_send",lambda _item:None)
    with factory() as db:
        assert service.retry_security_email(db,identity,link_only=True,wake_expires_at_ms=expiry).status == "sent"
    freeze(case)
    plan = capture(case)
    with factory() as db:
        begin = db.get(AdminAuditEvent,wake_budget._attempt_id(identity,1))
        setattr(begin,field,"synthetic-hidden-begin")
        db.commit()
        with pytest.raises(expense.ReconciliationDenied,match="attempt_begin_invalid"):
            native.apply(db,plan=plan,now=now+timedelta(seconds=71))
        assert controls.target(db,reservation).settled_minor is None
