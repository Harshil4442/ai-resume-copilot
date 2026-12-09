"""Expected Job absence through the real mixed-client read boundary; no SDK/auth."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from backend.tests.test_document_failed_v4_inventory_recovery import (
    observed as observed,  # noqa: F401
)
from infra.gcp import document_refresh_probe as probe
from infra.gcp import document_refresh_recovery as recovery
from infra.gcp import schema27_forward_diagnostics as diagnostics
from infra.gcp import schema27_mixed_document_proof as mixed

from scripts import document_refresh as refresh

JOB = probe.PARENT + "/jobs/hirewiz-doc-six-1836f3de1d39"


class HttpError(Exception):
    def __init__(self, status):
        self.status_code = status


class HttpNotFoundError(HttpError):
    pass


def mixed_reader(monkeypatch, read):
    # Bypass only credential-bearing construction. job() and ReadBudget are real.
    client = object.__new__(mixed.Clients)
    client.errors = SimpleNamespace(HttpError=HttpError)
    client.read_budget = diagnostics.ReadBudget()
    monkeypatch.setattr(probe.Clients, "job", lambda self, name: read(name))
    monkeypatch.setattr(diagnostics.time, "sleep", lambda _: None)
    return client


def require_absent(client):
    recovery._require_job_absent(client, JOB, refresh,
        unverified="absence_unverified", exists="existing_job_reconcile_only")


@pytest.mark.parametrize("wrapped", [False, True])
def test_native_404_proves_only_expected_absence(monkeypatch, wrapped):
    calls = []

    def read(name):
        calls.append(name)
        raise HttpNotFoundError(404)

    client = (mixed_reader(monkeypatch, read) if wrapped else
              SimpleNamespace(job=read, errors=SimpleNamespace(HttpError=HttpError)))
    require_absent(client)
    assert calls == [JOB]
    # The same real mixed reader must still fail when a caller requires a Job.
    if wrapped:
        with pytest.raises(diagnostics.ForwardDenied) as failed:
            client.job(JOB)
        assert failed.value.operation == "run_job_read" and failed.value.http_status == 404
        assert failed.value.exception_class == "HttpNotFoundError"


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("status", [403, 429, 500, 502, 503, 504, "404", None])
def test_non404_or_unknown_status_never_proves_absence(monkeypatch, wrapped, status):
    calls = []

    def read(name):
        calls.append(name)
        raise HttpNotFoundError(status)

    client = (mixed_reader(monkeypatch, read) if wrapped else
              SimpleNamespace(job=read, errors=SimpleNamespace(HttpError=HttpError)))
    with pytest.raises(diagnostics.ForwardDenied if wrapped else refresh.RefreshDenied):
        require_absent(client)
    assert calls == [JOB] * (3 if wrapped and status in {429, 502, 503, 504} else 1)


@pytest.mark.parametrize("wrapped", [False, True])
def test_existing_job_and_unknown_transport_failure_remain_fatal(monkeypatch, wrapped):
    def reader(read):
        return (mixed_reader(monkeypatch, read) if wrapped else
                SimpleNamespace(job=read, errors=SimpleNamespace(HttpError=HttpError)))

    with pytest.raises(refresh.RefreshDenied, match="existing_job_reconcile_only"):
        require_absent(reader(lambda name: {"name": name}))
    failure = TimeoutError("synthetic transport failure")

    def read(name):
        assert name == JOB
        raise failure

    with pytest.raises(diagnostics.ForwardDenied if wrapped else TimeoutError) as failed:
        require_absent(reader(read))
    if wrapped:
        assert failed.value.exception_class == "TimeoutError" and failed.value.http_status is None
    else:
        assert failed.value is failure


@pytest.mark.parametrize("changed", ["code", "operation", "class", "status", "subclass"])
def test_only_exact_typed_job_not_found_is_accepted(changed):
    error = diagnostics.ForwardDenied("schema27_forward_read_failed", "run_job_read", HttpNotFoundError(404))
    if changed == "code":
        error.code = "schema27_forward_read_transient_exhausted"
    elif changed == "operation":
        error.operation = "run_execution_read"
    elif changed == "class":
        error.exception_class = "HttpForbiddenError"
    elif changed == "status":
        error.http_status = "404"
    else:
        class OtherDenied(diagnostics.ForwardDenied):
            pass
        error = OtherDenied(error.code, error.operation, HttpNotFoundError(404))

    def read(name):
        assert name == JOB
        raise error

    client = SimpleNamespace(job=read, errors=SimpleNamespace(HttpError=HttpError))
    with pytest.raises(diagnostics.ForwardDenied) as failed:
        require_absent(client)
    assert failed.value is error


def test_failed_v4_history_composes_with_real_mixed_job_reader(observed, monkeypatch):
    files, original, *_ = observed
    calls = []

    def read(name):
        calls.append(name)
        try:
            return original.job(name)
        except original.errors.HttpError as error:
            raise HttpNotFoundError(error.status_code) from None

    client = mixed_reader(monkeypatch, read)
    client.operation, client.execution = original.operation, original.execution
    result = recovery.verify_failed_v4(files, client, probe, refresh)
    inventory = probe.PARENT + "/jobs/" + recovery.FAILED_V4_JOB
    assert calls == [inventory, JOB, inventory]
    assert result["corpus_absent"] is True
    assert result["native_acceptance"] is False and result["failed_job_replayed"] is False


def test_failed_v4_missing_required_inventory_still_propagates(observed, monkeypatch):
    files, original, *_ = observed
    calls = []

    def read(name):
        calls.append(name)
        raise HttpNotFoundError(404)

    client = mixed_reader(monkeypatch, read)
    client.operation, client.execution = original.operation, original.execution
    with pytest.raises(diagnostics.ForwardDenied) as failed:
        recovery.verify_failed_v4(files, client, probe, refresh)
    assert calls == [probe.PARENT + "/jobs/" + recovery.FAILED_V4_JOB]
    assert failed.value.exception_class == "HttpNotFoundError" and failed.value.http_status == 404
