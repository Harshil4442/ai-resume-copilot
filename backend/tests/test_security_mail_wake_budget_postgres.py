"""Owned local PostgreSQL concurrency; no provider clients or native execution."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from backend.app.database import Base
from backend.app.domains.common import utcnow
from backend.app.domains.free_core.models import FreeCoreReservation
from backend.app.domains.notifications import wake, wake_budget
from backend.app.models import NotificationOutbox, PasswordResetToken, User
from backend.tests.security_wake_funding_fixture import configure_wake_funding
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def funded_postgres(monkeypatch):
    raw = os.getenv("SECURITY_MAIL_WAKE_TEST_DATABASE_URL", "")
    if not raw:
        pytest.skip("Set the dedicated owned local mail-wake PostgreSQL URL")
    parsed = make_url(raw)
    assert parsed.host == "127.0.0.1" and parsed.database == "hirewiz_mail_wake_test"
    assert parsed.drivername == "postgresql+psycopg" and parsed.port is not None
    admin = create_engine(raw, hide_parameters=True)
    schema = "mailwake_" + uuid4().hex
    with admin.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    engine = create_engine(raw, hide_parameters=True, connect_args={"options": f"-csearch_path={schema}"})
    now = utcnow()
    configure_wake_funding(monkeypatch, now, allocation=66)
    for module in (wake, wake_budget):
        monkeypatch.setattr(module, "utcnow", lambda: now)
    monkeypatch.setenv("SECURITY_MAIL_TASK_WAKE_ENABLED", "true")
    monkeypatch.setattr(wake, "_target", lambda: (
        "projects/synthetic-project/locations/us-central1/queues/hirewiz-security-mail-wake",
        "https://hirewiz-security-mail-worker-synthetic.us-central1.run.app"))
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add_all([User(id=i, email=f"synthetic-{i}@example.invalid", password_hash="synthetic-unusable") for i in (1, 2)])
        db.commit()
    try:
        yield now, factory
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        admin.dispose()


@pytest.mark.parametrize("same_owner", [True, False])
def test_concurrent_precreates_cannot_double_spend_global_work_allowance(funded_postgres, monkeypatch, same_owner):
    now, factory = funded_postgres
    creates = []
    def unknown(*args):
        creates.append(args[2])
        return False
    monkeypatch.setattr(wake, "_confirm", unknown)
    barrier = Barrier(2)
    def attempt(index):
        with factory() as db:
            barrier.wait(timeout=5)
            with pytest.raises(wake.LinkWakeUnavailable):
                wake.acknowledge_link_wake(db, "ntf_" + str(index) * 32,
                    now + timedelta(minutes=15), user_id=1 if same_owner else index)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(attempt, (1, 2)))
    assert len(creates) == 1
    with factory() as db:
        hold = db.query(FreeCoreReservation).one()
        assert hold.reserved_minor == 66 and hold.state == "reserved"
        assert db.query(NotificationOutbox).count() == db.query(PasswordResetToken).count() == 0


def test_unknown_prior_period_hold_still_consumes_new_global_allocation(funded_postgres, monkeypatch):
    now, factory = funded_postgres
    monkeypatch.setattr(wake, "_confirm", lambda *_: False)
    with factory() as db, pytest.raises(wake.LinkWakeUnavailable):
        wake.acknowledge_link_wake(db, "ntf_" + "1" * 32, now + timedelta(minutes=15), user_id=1)
    future = now + timedelta(days=32)
    configure_wake_funding(monkeypatch, future, allocation=66)
    for module in (wake, wake_budget):
        monkeypatch.setattr(module, "utcnow", lambda: future)
    with factory() as db, pytest.raises(wake.LinkWakeUnavailable):
        wake.acknowledge_link_wake(db, "ntf_" + "2" * 32, future + timedelta(minutes=15), user_id=2)
    with factory() as db:
        hold = db.query(FreeCoreReservation).one()
        assert hold.reserved_minor == 66 and hold.state == "reserved"


def test_orphan_hold_survives_owner_deletion(funded_postgres, monkeypatch):
    now, factory = funded_postgres
    monkeypatch.setattr(wake, "_confirm", lambda *_: False)
    with factory() as db, pytest.raises(wake.LinkWakeUnavailable):
        wake.acknowledge_link_wake(db, "ntf_" + "1" * 32, now + timedelta(minutes=15), user_id=1)
    with factory() as db:
        db.delete(db.get(User, 1))
        db.commit()
    with factory() as db:
        hold = db.query(FreeCoreReservation).one()
        assert hold.user_id is None and hold.state == "reserved" and hold.reserved_minor == 66
        assert wake_budget.funded_wake_work(db, "ntf_" + "1" * 32,
            int((now + timedelta(minutes=15)).timestamp() * 1000))


def test_parallel_duplicate_worker_callbacks_cannot_exceed_durable_attempt_cap(funded_postgres, monkeypatch):
    from backend.app.models import AdminAuditEvent
    now, factory = funded_postgres
    identity = "ntf_" + "1" * 32
    expiry_ms = int((now + timedelta(minutes=15)).timestamp() * 1000)
    monkeypatch.setattr(wake, "_confirm", lambda *_: False)
    with factory() as db, pytest.raises(wake.LinkWakeUnavailable):
        wake.acknowledge_link_wake(db, identity, now + timedelta(minutes=15), user_id=1)
    def begin(_index):
        with factory() as db:
            return wake_budget.begin_wake_attempt(db, identity, expiry_ms)
    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(begin, range(70)))
    assert outcomes.count("admitted") == 64 and outcomes.count("exhausted") == 6
    with factory() as db:
        assert db.query(AdminAuditEvent).filter_by(action=wake_budget.ATTEMPT_ACTION).count() == 64
        assert db.query(AdminAuditEvent).filter_by(action=wake_budget.EXHAUSTED_ACTION).count() == 1
        assert db.query(FreeCoreReservation).one().state == "reserved"


def test_funding_policy_expiry_after_actual_money_lock_wait_refuses_create(funded_postgres, monkeypatch):
    from threading import Event

    from backend.app.domains.credits import admission
    now, factory = funded_postgres
    clock = [now]
    reached = Event()
    calls = []
    original = admission.lock_money
    def lock(db):
        reached.set()
        original(db)
    monkeypatch.setattr(admission, "lock_money", lock)
    monkeypatch.setattr(wake_budget, "utcnow", lambda: clock[0])
    monkeypatch.setattr(wake, "_confirm", lambda *_: calls.append(True))
    with factory() as blocker, ThreadPoolExecutor(max_workers=1) as pool:
        original(blocker)
        def attempt():
            with factory() as db, pytest.raises(wake.LinkWakeUnavailable):
                wake.acknowledge_link_wake(db, "ntf_" + "1" * 32, now + timedelta(minutes=15), user_id=1)
        future = pool.submit(attempt)
        assert reached.wait(timeout=5)
        clock[0] = now + timedelta(days=2)
        blocker.rollback()
        future.result(timeout=5)
    assert calls == []
    with factory() as db:
        assert db.query(FreeCoreReservation).count() == 0
