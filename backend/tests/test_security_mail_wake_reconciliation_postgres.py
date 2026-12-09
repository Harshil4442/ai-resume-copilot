"""Actual PG locks with synthetic receipt/identity ports; no native/TLS proof."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from backend.tests.security_wake_funding_fixture import configure_wake_funding
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from test_security_mail_wake_reconciliation import ACTOR, ORIGIN, PARENT, evidence

from app.database import Base
from app.domains.common import utcnow
from app.domains.notifications import wake, wake_budget
from app.domains.notifications import wake_reconciliation as controls
from app.models import AdminAuditEvent, User
from scripts import native_expense_schema27 as native
from scripts import reconcile_security_mail_wake_schema27 as operator


@pytest.fixture
def case(monkeypatch):
    import os
    from uuid import uuid4

    raw = os.getenv("SECURITY_MAIL_WAKE_TEST_DATABASE_URL", "")
    if not raw:
        pytest.skip("Dedicated owned local mail-wake PostgreSQL URL required")
    parsed = make_url(raw)
    assert parsed.host == "127.0.0.1" and parsed.database == "hirewiz_mail_wake_test"
    assert parsed.drivername == "postgresql+psycopg" and parsed.port is not None
    admin = create_engine(raw, hide_parameters=True)
    schema = "wake_reconcile_" + uuid4().hex
    with admin.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    engine = create_engine(raw, hide_parameters=True,
        connect_args={"options":f"-csearch_path={schema} -clock_timeout=5000 -cstatement_timeout=15000"})
    now = utcnow().replace(microsecond=0)
    configure_wake_funding(monkeypatch, now)
    for module in (wake, wake_budget):
        monkeypatch.setattr(module,"utcnow",lambda:now)
    # Identity/receipts are explicitly synthetic. Real target/catalog/TLS
    # verification remains mandatory in the unpatched operator implementation.
    monkeypatch.setattr(native,"database_identity",lambda _db:"c"*64)
    monkeypatch.setenv("SECURITY_MAIL_TASK_WAKE_ENABLED","true")
    monkeypatch.setattr(wake,"_target",lambda:(PARENT,ORIGIN))
    monkeypatch.setattr(wake,"_confirm",lambda *_:False)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    identity = "ntf_" + "1"*32
    reservation = wake_budget._funding_id(identity)
    expiry = int((now+timedelta(minutes=15)).timestamp()*1000)
    try:
        with factory() as db:
            db.add(User(id=1,email="synthetic-wake-pg@example.invalid",password_hash="synthetic-unusable"))
            db.commit()
            with pytest.raises(wake.LinkWakeUnavailable):
                wake.acknowledge_link_wake(db,identity,now+timedelta(minutes=15),user_id=1)
        yield now,factory,identity,reservation,expiry
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        admin.dispose()


def freeze_plan(case):
    now,factory,_,reservation,_ = case
    with factory() as db:
        row = controls.target(db,reservation)
        return operator.capture_freeze(db,reservation_id=reservation,
            expected_snapshot_sha256=controls.snapshot_sha256(db,row),actor=ACTOR,nonce="a"*32,
            now=now+timedelta(seconds=10))


def settled_plan(case,*,amount=9,nonce="b"*32):
    now,factory,_,reservation,_ = case
    with factory() as db:
        row = controls.target(db,reservation)
        bill,terminal = evidence(db,row,now,amount=amount)
        return native.capture(db,receipt=bill,terminal=terminal,actor=ACTOR,nonce=nonce,now=now+timedelta(seconds=70))


def frozen_case(case):
    plan = freeze_plan(case)
    with case[1]() as db:
        operator.apply_freeze(db,plan=plan,now=case[0]+timedelta(seconds=10))
        db.commit()


@pytest.mark.parametrize("conflicting",[False,True])
def test_parallel_same_or_conflicting_cost_receipts_never_double_settle(case,conflicting):
    now,factory,_,reservation,_ = case
    frozen_case(case)
    first = settled_plan(case)
    second = settled_plan(case,amount=11,nonce="d"*32) if conflicting else first
    barrier = Barrier(2)
    def apply(plan):
        with factory() as db:
            barrier.wait(timeout=5)
            try:
                result = native.apply(db,plan=plan,now=now+timedelta(seconds=71))
                db.commit()
                return result["status"]
            except native.expense.ReconciliationDenied:
                db.rollback()
                return "conflict"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(apply,[first,second]))
    assert sorted(results) == sorted(["native_expense_reconciled","conflict" if conflicting else "already_reconciled"])
    with factory() as db:
        row = controls.target(db,reservation)
        assert row.state == "settled" and row.settled_minor in ({9,11} if conflicting else {9})
        assert db.query(AdminAuditEvent).filter_by(action=native.ACTION).count() == 1


def test_owner_deletion_parallel_with_settlement_preserves_exact_replay(case):
    now,factory,_,reservation,_ = case
    frozen_case(case)
    plan = settled_plan(case)
    barrier = Barrier(2)
    def erase():
        with factory() as db:
            barrier.wait(timeout=5)
            db.delete(db.get(User,1))
            db.commit()
    def apply():
        with factory() as db:
            barrier.wait(timeout=5)
            result = native.apply(db,plan=plan,now=now+timedelta(seconds=71))
            db.commit()
            return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        erasure = pool.submit(erase)
        settlement = pool.submit(apply)
        erasure.result(timeout=10)
        assert settlement.result(timeout=10)["status"] == "native_expense_reconciled"
    with factory() as db:
        row = controls.target(db,reservation)
        assert row.user_id is None and row.settled_minor == 9
        assert native.dry_run(db,plan=plan,now=now+timedelta(days=2))["status"] == "already_reconciled"


def test_freeze_serializes_with_racing_worker_begin_without_accepting_stale_plan(case):
    now,factory,identity,reservation,expiry = case
    plan = freeze_plan(case)
    barrier = Barrier(2)
    def worker():
        with factory() as db:
            barrier.wait(timeout=5)
            return wake_budget.begin_wake_attempt(db,identity,expiry)
    def freeze():
        with factory() as db:
            barrier.wait(timeout=5)
            try:
                result = operator.apply_freeze(db,plan=plan,now=now+timedelta(seconds=10))
                db.commit()
                return result["status"]
            except native.expense.ReconciliationDenied:
                db.rollback()
                return "changed"
    with ThreadPoolExecutor(max_workers=2) as pool:
        processing = pool.submit(worker)
        freezing = pool.submit(freeze)
        observed = (processing.result(timeout=10),freezing.result(timeout=10))
    assert observed in {("admitted","changed"),("frozen","frozen")}
    with factory() as db:
        assert controls.target(db,reservation).state == "reserved"
        assert db.query(AdminAuditEvent).filter_by(action=native.ACTION).count() == 0


def test_rollback_keeps_hold_and_same_complete_plan_ready(case):
    now,factory,_,reservation,_ = case
    frozen_case(case)
    plan = settled_plan(case)
    with factory() as db:
        native.apply(db,plan=plan,now=now+timedelta(seconds=71))
        db.rollback()
    with factory() as db:
        assert controls.target(db,reservation).state == "reserved"
        assert native.dry_run(db,plan=plan,now=now+timedelta(seconds=72))["status"] == "ready_for_operator_review"
        assert db.query(AdminAuditEvent).filter_by(action=native.ACTION).count() == 0


@pytest.mark.parametrize("closure",[False,True])
def test_new_operator_write_rechecks_expiry_after_actual_money_lock_wait(case,monkeypatch,closure):
    from threading import Event

    now,factory,identity,reservation,expiry = case
    if closure:
        with factory() as db:
            assert wake_budget.begin_wake_attempt(db,identity,expiry) == "admitted"
        frozen_case(case)
        with factory() as db:
            row = controls.target(db,reservation)
            _,terminal = evidence(db,row,now)
            plan = operator.capture_native_closure(db,reservation_id=reservation,
                expected_snapshot_sha256=controls.snapshot_sha256(db,row),terminal=terminal,
                artifact_sha256="e"*64,actor=ACTOR,nonce="d"*32,now=now+timedelta(seconds=45))
        apply = operator.apply_native_closure
        action = controls.NATIVE_CLOSURE_ACTION
    else:
        plan = freeze_plan(case)
        apply = operator.apply_freeze
        action = wake_budget.FREEZE_ACTION
    clock = [plan.expires_at-timedelta(seconds=1)]
    reached = Event()
    stamp = native.expense.service._stamp
    original = native.expense.admission.lock_money
    monkeypatch.setattr(native.expense.service,"_stamp",lambda value=None:stamp(value) if value is not None else clock[0])
    def wait(db):
        reached.set()
        original(db)
    monkeypatch.setattr(native.expense.admission,"lock_money",wait)
    with factory() as blocker, ThreadPoolExecutor(max_workers=1) as pool:
        original(blocker)
        def attempt():
            with factory() as db:
                with pytest.raises(native.expense.ReconciliationDenied,match="expired"):
                    apply(db,plan=plan)
                db.rollback()
        future = pool.submit(attempt)
        assert reached.wait(timeout=5)
        clock[0] = plan.expires_at+timedelta(seconds=1)
        blocker.rollback()
        future.result(timeout=5)
    with factory() as db:
        assert db.query(AdminAuditEvent).filter_by(action=action).count() == 0
        assert controls.target(db,reservation).state == "reserved"


def test_final_ack_serializes_with_freeze_and_invalidates_stale_freeze_plan(case,monkeypatch):
    now,factory,_,_,_ = case
    later = now+timedelta(seconds=61)
    for module in (wake,wake_budget):
        monkeypatch.setattr(module,"utcnow",lambda:later)
    monkeypatch.setattr(wake,"_confirm",lambda *_:True)
    identity = "ntf_"+"2"*32
    reservation = wake_budget._funding_id(identity)
    with factory() as db:
        proof = wake.acknowledge_link_wake(db,identity,later+timedelta(minutes=15),user_id=1)
        assert proof is not None
        row = controls.target(db,reservation)
        plan = operator.capture_freeze(db,reservation_id=reservation,
            expected_snapshot_sha256=controls.snapshot_sha256(db,row),actor=ACTOR,nonce="e"*32,
            now=later+timedelta(seconds=10))
    barrier = Barrier(2)
    def acknowledge():
        with factory() as db:
            barrier.wait(timeout=5)
            try:
                wake.record_link_wake(db,proof,identity,later+timedelta(minutes=15))
                db.commit()
                return "acknowledged"
            except wake.LinkWakeUnavailable:
                db.rollback()
                return "refused"
    def freeze():
        with factory() as db:
            barrier.wait(timeout=5)
            try:
                result = operator.apply_freeze(db,plan=plan,now=later+timedelta(seconds=10))
                db.commit()
                return result["status"]
            except native.expense.ReconciliationDenied:
                db.rollback()
                return "changed"
    with ThreadPoolExecutor(max_workers=2) as pool:
        ack = pool.submit(acknowledge)
        frozen = pool.submit(freeze)
        observed = (ack.result(timeout=10),frozen.result(timeout=10))
    assert observed in {("acknowledged","changed"),("refused","frozen")}
    with factory() as db:
        assert (db.get(AdminAuditEvent,wake._proof_id(identity)) is not None) == (observed[0]=="acknowledged")
        assert (db.get(AdminAuditEvent,wake_budget.control_id(identity,"freeze")) is not None) == (observed[1]=="frozen")
        assert controls.target(db,reservation).state == "reserved"
        assert db.query(AdminAuditEvent).filter_by(action=native.ACTION).count() == 0
