"""Real PostgreSQL host authority; only the explicit disposable loopback fixture."""
from __future__ import annotations

import multiprocessing
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from queue import Empty
from threading import Barrier
from uuid import uuid4

import pytest
from backend.app.domains.employer import host_pacing
from backend.app.domains.employer import postgres_host_pacing as pg
from backend.app.domains.employer.models import EmployerHostPacing
from backend.tests.test_employer_admissions_postgres import _migrate
from backend.tests.test_employer_admissions_postgres import pg_engine as pg_engine
from sqlalchemy import create_engine, delete, inspect, select, text, update
from sqlalchemy.exc import IntegrityError

HOST = 'api.lever.co'
OTHER = 'api.eu.lever.co'


@pytest.fixture
def gate(pg_engine):
    EmployerHostPacing.__table__.create(pg_engine)
    return pg.PostgresCoordinator(pg_engine, lease_seconds=.3, request_seconds=.03,
                                  close_seconds=.01, cooldown_seconds=.03,
                                  recovery_seconds=.32, wait_seconds=3)


def acquire(gate):
    return gate.acquire(HOST, time.monotonic() + 3)


def record(gate):
    with gate.engine.connect() as connection:
        return connection.execute(select(EmployerHostPacing.__table__).where(
            EmployerHostPacing.host == HOST)).mappings().one()


def change(gate, **values):
    with gate.engine.begin() as connection:
        connection.execute(update(EmployerHostPacing).where(
            EmployerHostPacing.host == HOST).values(**values))


def test_production_bounds_and_nonpostgres_refusal(pg_engine):
    gate = pg.PostgresCoordinator(pg_engine)
    assert gate.lease == 30 and gate.recovery == 32 and gate.wait > 32
    sqlite = create_engine('sqlite://')
    try:
        with pytest.raises(host_pacing.PacingError, match='configuration_invalid'):
            pg.PostgresCoordinator(sqlite)
    finally:
        sqlite.dispose()


def test_actual_cold_state_quarantine_and_normal_cooldown(gate):
    started = time.monotonic()
    first = acquire(gate)
    assert time.monotonic() - started >= .32
    gate.verify(first)
    gate.release(first)
    started = time.monotonic()
    second = acquire(gate)
    assert time.monotonic() - started >= .03
    assert second.token != first.token and second.authority == first.authority
    gate.release(second)


def test_actual_independent_workers_serialize_shared_host(gate):
    gate.release(acquire(gate))
    barrier = Barrier(3)

    def worker(_):
        independent = pg.PostgresCoordinator(gate.engine, lease_seconds=.3, request_seconds=.03,
                                             close_seconds=.01, cooldown_seconds=.03,
                                             recovery_seconds=.32, wait_seconds=3)
        barrier.wait(timeout=2)
        permit = acquire(independent)
        independent.verify(permit)
        started = time.monotonic()
        time.sleep(.025)
        ended = time.monotonic()
        independent.release(permit)
        return started, ended

    with ThreadPoolExecutor(max_workers=3) as pool:
        intervals = sorted(pool.map(worker, range(3)))
    assert all(after[0] - before[1] >= .03
               for before, after in zip(intervals, intervals[1:], strict=False))


def test_other_host_does_not_wait_for_held_host(gate):
    first = acquire(gate)
    second = gate.acquire(OTHER, time.monotonic() + 3)
    # The other host's cold quarantine has elapsed, so first has expired; its
    # ownership did not prevent the other host from receiving its own permit.
    gate.verify(second)
    with gate.engine.connect() as connection:
        assert set(connection.execute(select(EmployerHostPacing.host)).scalars()) == {HOST, OTHER}
    gate.release(second)
    assert first.token != second.token


_PROCESS_STARTUP_SECONDS = 30
_PROCESS_RESULT_SECONDS = 12
_PROCESS_JOIN_SECONDS = 3
_PROCESS_STAGES = frozenset({'startup', 'await_start', 'acquire', 'verify', 'request', 'release', 'cleanup'})


def _process_worker(url, schema, output, start):
    engine = None
    stage = 'startup'
    result = None
    pid = os.getpid()
    try:
        engine = create_engine(url, connect_args={
            'options': f'-csearch_path={schema}', 'connect_timeout': 5})
        gate = pg.PostgresCoordinator(engine, lease_seconds=3, request_seconds=.1,
                                      close_seconds=.1, cooldown_seconds=1,
                                      recovery_seconds=3.2, wait_seconds=8)
        # Import/connection startup is separate from the unchanged pacing budget.
        # This read establishes the owned schema without initializing host state.
        with engine.connect() as connection:
            assert connection.execute(text('SELECT current_schema()')).scalar_one() == schema
        output.put(('ready', pid))
        stage = 'await_start'
        if not start.wait(timeout=_PROCESS_STARTUP_SECONDS):
            raise TimeoutError
        stage = 'acquire'
        acquire_started = time.monotonic()
        permit = gate.acquire(HOST, time.monotonic() + 8)
        acquire_finished = time.monotonic()
        stage = 'verify'
        gate.verify(permit)
        stage = 'request'
        started = time.monotonic()
        time.sleep(.025)
        ended = time.monotonic()
        stage = 'release'
        gate.release(permit)
        result = ('result', pid, (started, ended, acquire_started, acquire_finished))
    except BaseException as error:
        result = ('error', pid, stage, type(error).__name__)
    finally:
        if engine is not None:
            try:
                engine.dispose()
            except BaseException as error:
                result = ('error', pid, 'cleanup', type(error).__name__)
    # Never send raw exception messages, URLs or a credential-bearing traceback.
    try:
        output.put(result)
    except BaseException:
        raise SystemExit(1) from None
    if result[0] == 'error':
        raise SystemExit(1)


def _process_messages(output, workers, kind, deadline):
    expected = {worker.pid for worker in workers}
    received = {}
    while len(received) < len(expected):
        remaining = deadline - time.monotonic()
        state = [(worker.pid, worker.exitcode) for worker in workers]
        assert remaining > 0, f'pacing_harness_{kind}_timeout children={state}'
        try:
            message = output.get(timeout=min(.25, remaining))
        except Empty:
            assert not any(code is not None and pid not in received for pid, code in state), (
                f'pacing_harness_{kind}_child_exited children={state}')
            continue
        assert isinstance(message, tuple) and len(message) >= 2, 'pacing_harness_invalid_message'
        tag, pid, *payload = message
        assert pid in expected, 'pacing_harness_unknown_child'
        if tag == 'error':
            assert len(payload) == 2 and payload[0] in _PROCESS_STAGES
            assert isinstance(payload[1], str) and payload[1].isidentifier() and len(payload[1]) <= 100
            pytest.fail(f'pacing_harness_child_error pid={pid} stage={payload[0]} error_type={payload[1]}')
        assert tag == kind and pid not in received, 'pacing_harness_unexpected_message'
        assert len(payload) == (0 if kind == 'ready' else 1), 'pacing_harness_invalid_payload'
        received[pid] = payload[0] if payload else None
    return list(received.values())


def _stop_process_workers(workers):
    unreaped = []
    for worker in workers:
        if worker.pid is None:
            continue
        if worker.is_alive():
            worker.terminate()
            worker.join(timeout=_PROCESS_JOIN_SECONDS)
        if worker.is_alive():
            worker.kill()
            worker.join(timeout=_PROCESS_JOIN_SECONDS)
        if worker.is_alive():
            unreaped.append(worker.pid)
        else:
            worker.join(timeout=_PROCESS_JOIN_SECONDS)
            worker.close()
    assert not unreaped, f'pacing_harness_cleanup_failed children={unreaped}'


def test_actual_spawned_processes_share_production_one_second_cooldown(pg_engine):
    # Let these actual worker coordinators initialize cold state. A separate
    # compressed fixture permit does not establish their recovery/cooldown.
    EmployerHostPacing.__table__.create(pg_engine)
    with pg_engine.connect() as connection:
        schema = connection.execute(text('SELECT current_schema()')).scalar_one()
    context = multiprocessing.get_context('spawn')
    output = context.Queue()
    start = context.Event()
    workers = [context.Process(target=_process_worker, args=(
        pg_engine.url.render_as_string(hide_password=False), schema, output, start)) for _ in range(3)]
    try:
        startup_deadline = time.monotonic() + _PROCESS_STARTUP_SECONDS
        for worker in workers:
            worker.start()
        _process_messages(output, workers, 'ready', startup_deadline)
        result_deadline = time.monotonic() + _PROCESS_RESULT_SECONDS
        start.set()
        intervals = sorted(_process_messages(output, workers, 'result', result_deadline))
        for worker in workers:
            worker.join(timeout=_PROCESS_JOIN_SECONDS)
            assert worker.exitcode == 0
        assert intervals[0][3] - intervals[0][2] >= 3.2
        assert all(after[0] - before[1] >= 1
                   for before, after in zip(intervals, intervals[1:], strict=False))
    finally:
        try:
            _stop_process_workers(workers)
        finally:
            output.cancel_join_thread()
            output.close()


def test_process_worker_reports_only_safe_startup_stage_and_class(monkeypatch):
    private = 'private-database-url-must-not-be-reported'
    disposed = []
    messages = []

    class Engine:
        dialect = type('Dialect', (), {'name': 'postgresql'})()

        def connect(self):
            raise RuntimeError(private)

        def dispose(self):
            disposed.append(True)

    class Output:
        put = staticmethod(messages.append)

    monkeypatch.setitem(globals(), 'create_engine', lambda *a, **k: Engine())
    with pytest.raises(SystemExit) as error:
        _process_worker('owned-synthetic-url', 'owned_schema', Output(), None)
    assert error.value.code == 1 and disposed == [True]
    assert messages == [('error', os.getpid(), 'startup', 'RuntimeError')]
    assert private not in str(messages)


@pytest.mark.parametrize('kind', ['ready', 'result'])
def test_process_message_deadline_is_finite_without_reading_queue(kind):
    class Worker:
        pid, exitcode = 1, None

    class Output:
        def get(self, **kwargs):
            pytest.fail('expired phase read the queue')

    with pytest.raises(AssertionError, match=f'pacing_harness_{kind}_timeout'):
        _process_messages(Output(), [Worker()], kind, time.monotonic() - 1)


def test_process_cleanup_attempts_every_child_before_reporting_failure():
    events = []

    class Worker:
        def __init__(self, pid):
            self.pid = pid

        def is_alive(self):
            return True

        def terminate(self):
            events.append((self.pid, 'terminate'))

        def kill(self):
            events.append((self.pid, 'kill'))

        def join(self, timeout):
            assert timeout == _PROCESS_JOIN_SECONDS
            events.append((self.pid, 'join'))

    with pytest.raises(AssertionError, match=r'pacing_harness_cleanup_failed children=\[1, 2\]'):
        _stop_process_workers([Worker(1), Worker(2)])
    assert events == [(pid, action) for pid in (1, 2)
                      for action in ('terminate', 'join', 'kill', 'join')]


@pytest.mark.parametrize('failure', ['deleted', 'server_changed', 'expired'])
def test_actual_state_loss_restart_and_expiry_reject_old_permit(gate, failure):
    permit = acquire(gate)
    if failure == 'deleted':
        with gate.engine.begin() as connection:
            connection.execute(delete(EmployerHostPacing).where(EmployerHostPacing.host == HOST))
    elif failure == 'server_changed':
        change(gate, server_started_at=permit.server_started_at - timedelta(seconds=1))
    else:
        change(gate, lease_until=record(gate)['last_observed_db_time'] - timedelta(seconds=1))
    with pytest.raises(host_pacing.PacingError, match='ownership_lost'):
        gate.verify(permit)
    started = time.monotonic()
    replacement = acquire(gate)
    assert time.monotonic() - started >= .32
    assert replacement.authority != permit.authority
    with pytest.raises(host_pacing.PacingError, match='ownership_lost'):
        gate.release(permit)
    gate.verify(replacement)
    gate.release(replacement)


def test_db_clock_rollback_persists_invalidation_and_never_grants(gate):
    permit = acquire(gate)
    future = record(gate)['last_observed_db_time'] + timedelta(seconds=5)
    change(gate, last_observed_db_time=future)
    with pytest.raises(host_pacing.PacingError, match='ownership_lost'):
        gate.verify(permit)
    row = record(gate)
    assert row['owner_token'] is None and row['recovery_required'] is True
    assert row['last_observed_db_time'] == future and row['authority'] != permit.authority
    with pytest.raises(host_pacing.PacingError, match='clock_rollback'):
        acquire(gate)


def test_delayed_verify_response_cannot_authorize_dispatch(gate, monkeypatch):
    permit = acquire(gate)
    step = gate._step

    def delayed(*args, **kwargs):
        result = step(*args, **kwargs)
        if args[1] == 'verify':
            time.sleep(.24)
        return result

    monkeypatch.setattr(gate, '_step', delayed)
    with pytest.raises(host_pacing.PacingError, match='ownership_lost'):
        gate.verify(permit)


def test_monotonic_expiry_refuses_before_sql_even_with_live_db_lease(gate, monkeypatch):
    permit = acquire(gate)
    expired = replace(permit, latest_dispatch=time.monotonic() - 1)
    monkeypatch.setattr(gate, '_step', lambda *a, **k: pytest.fail('expired permit queried SQL'))
    with pytest.raises(host_pacing.PacingError, match='ownership_lost'):
        gate.verify(expired)


def test_expired_waiting_claim_requires_full_new_recovery(gate):
    token = uuid4().hex
    assert gate._step(HOST, 'claim', token)[0] == 'waiting'
    change(gate, pending_until=record(gate)['last_observed_db_time'] - timedelta(seconds=1))
    started = time.monotonic()
    permit = acquire(gate)
    assert time.monotonic() - started >= .32 and permit.token != token
    gate.release(permit)


def test_full_cold_wait_never_shortened_for_caller_deadline(gate):
    started = time.monotonic()
    with pytest.raises(host_pacing.PacingError, match='wait_timeout'):
        gate.acquire(HOST, started + .02)
    assert time.monotonic() - started < .2
    assert record(gate)['phase'] == 'waiting'


def test_lock_timeout_is_bounded_without_fallback(gate):
    gate.release(acquire(gate))
    with gate.engine.begin() as connection:
        connection.execute(select(EmployerHostPacing.host).where(
            EmployerHostPacing.host == HOST).with_for_update())
        started = time.monotonic()
        with pytest.raises(host_pacing.PacingError, match='unavailable'):
            acquire(gate)
        assert time.monotonic() - started < .8


def test_no_connection_is_held_by_returned_permit(gate):
    permit = acquire(gate)
    gate.verify(permit)
    assert gate.engine.pool.checkedout() == 0
    gate.release(permit)
    gate.close()
    assert gate.engine.pool.checkedout() == 0


def test_wrong_host_and_foreign_permit_never_dispatch(gate):
    with pytest.raises(host_pacing.PacingError, match='invalid_host'):
        gate.acquire('jobs.lever.co', time.monotonic() + 1)
    with pytest.raises(host_pacing.PacingError, match='ownership_lost'):
        gate.verify(host_pacing.Permit(HOST, uuid4().hex))


def test_migration18_roundtrip_and_populated_downgrade_refusal(pg_engine):
    _migrate(pg_engine, '20261015_0018')
    columns = {row['name']: row for row in inspect(pg_engine).get_columns('employer_host_pacing')}
    assert set(columns) == {column.name for column in EmployerHostPacing.__table__.columns}
    gate = pg.PostgresCoordinator(pg_engine, lease_seconds=.3, request_seconds=.03,
                                  close_seconds=.01, cooldown_seconds=.03,
                                  recovery_seconds=.32, wait_seconds=3)
    gate.release(acquire(gate))
    with pytest.raises(RuntimeError, match='populated'):
        _migrate(pg_engine, '20261014_0017', 'downgrade')
    with pg_engine.begin() as connection:
        connection.execute(delete(EmployerHostPacing))
    _migrate(pg_engine, '20261014_0017', 'downgrade')
    assert 'employer_host_pacing' not in inspect(pg_engine).get_table_names()
    _migrate(pg_engine, '20261015_0018')


def test_table_rejects_unbounded_host_and_invalid_state(gate):
    with pytest.raises(IntegrityError), gate.engine.begin() as connection:
        connection.execute(text("""INSERT INTO employer_host_pacing
            (host,authority,server_started_at,phase,last_observed_db_time,recovery_required)
            VALUES ('unreviewed.example', :token, pg_postmaster_start_time(), 'idle', clock_timestamp(),true)"""),
                           {'token': uuid4().hex})
