"""Operator CLI custody/refusals only; no SQL, provider or native execution."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app import database
from app.domains.credits import reconciliation as expense
from scripts import native_expense_schema27 as native
from scripts import reconcile_security_mail_wake_schema27 as operator

BACKEND = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND / "scripts/reconcile_security_mail_wake_schema27.py"
RESERVATION = "mailwakefund_" + "1" * 32
PRIVATE_ERROR = "synthetic-private-database-password-must-not-leak"
NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def private(tmp_path):
    directory = (tmp_path / "private").resolve()
    directory.mkdir(mode=0o700)
    return directory


def save(directory, name, value):
    path = directory / name
    path.write_bytes(value if isinstance(value, bytes) else canonical(value))
    path.chmod(0o600)
    return path


@pytest.fixture(autouse=True)
def no_database_or_provider(monkeypatch):
    from google.cloud import tasks_v2

    sessions = MagicMock(side_effect=RuntimeError(PRIVATE_ERROR))
    tasks = MagicMock(side_effect=AssertionError("No task client belongs in operator CLI tests"))
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(tasks_v2, "CloudTasksClient", tasks)
    yield sessions
    tasks.assert_not_called()


def invoke(monkeypatch, capsys, *arguments):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *map(str, arguments)])
    status = operator.main()
    captured = capsys.readouterr()
    assert PRIVATE_ERROR not in captured.out + captured.err
    assert not captured.err
    result = json.loads(captured.out)
    assert set(result) == {"status", "code", "database_outcome_known", "replay_authorized"}
    assert result["status"] == "security_mail_wake_stopped_reconcile_same_plan"
    assert result["database_outcome_known"] is True and result["replay_authorized"] is False
    assert status == 1
    return result


def terminal_value():
    return {
        "version": "reviewed-native-terminal-v1", "provenance": "operator_reviewed_native_execution",
        "kind": "free_core", "target_id": RESERVATION, "financial_group_id": None,
        "reservation_id": RESERVATION, "execution_readback_sha256": ["c" * 64, "d" * 64],
        "work_state": "completed", "all_native_attempts_terminal": True, "no_future_native_work": True,
        "terminal_at": NOW.isoformat(), "observed_at": (NOW + timedelta(seconds=1)).isoformat(),
    }


def freeze_value():
    return {
        "version": operator.FREEZE_PLAN_VERSION, "nonce": "a" * 32, "database_sha256": "b" * 64,
        "reservation_id": RESERVATION, "target_sha256": "e" * 64,
        "pre_freeze_snapshot_sha256": "c" * 64, "operator_email": "operator@example.invalid",
        "operator_native_identity_sha256": "f" * 64,
        "created_at": (NOW + timedelta(seconds=2)).isoformat(),
        "expires_at": (NOW + timedelta(hours=1)).isoformat(),
    }


def closure_value(artifact_sha256):
    value = freeze_value()
    value["version"] = operator.CLOSURE_PLAN_VERSION
    value["pre_closure_snapshot_sha256"] = value.pop("pre_freeze_snapshot_sha256")
    return value | {"terminal": terminal_value(), "artifact_sha256": artifact_sha256}


def closure_files(private):
    completion = save(private, "closure-evidence.json", terminal_value())
    value = closure_value(sha(completion.read_bytes()))
    plan = save(private, "closure-plan.json", {"plan": value, "completion_path": str(completion)})
    return plan, completion, value


def receipt_files(private):
    source = save(private, "measured-cost.json", {"synthetic_metered_minor": 9})
    completion = save(private, "completion.json", terminal_value())
    receipt = {
        "kind": "free_core", "target_id": RESERVATION, "provenance": "measured_usage", "actual_minor": 9,
        "currency": "INR", "source_sha256": sha(source.read_bytes()),
        "completion_sha256": sha(completion.read_bytes()), "allocation": "direct_operation_metering",
        "work_state": "completed", "window_start": (NOW - timedelta(seconds=1)).isoformat(),
        "window_end": (NOW + timedelta(seconds=2)).isoformat(), "terminal_at": NOW.isoformat(),
        "reviewed_at": (NOW + timedelta(seconds=3)).isoformat(),
    }
    review = save(private, "review.json", {"receipt": receipt, "operator_email": "operator@example.invalid",
        "operator_native_identity_sha256": "f" * 64, "source_path": str(source), "completion_path": str(completion)})
    return review, source, completion, receipt


@pytest.mark.parametrize("phase", ["freeze-dry-run", "freeze-apply", "closure-dry-run", "closure-apply", "dry-run", "apply"])
def test_missing_explicit_apply_acceptance_or_hash_refuses_before_artifacts_or_sql(
    monkeypatch, capsys, private, no_database_or_provider, phase,
):
    invoke(monkeypatch, capsys, phase, "--plan", private / "does-not-exist.json")
    no_database_or_provider.assert_not_called()


@pytest.mark.parametrize(("phase", "flag"), [
    ("inspect", "--accepted-reviewed-native-expense"),
    ("freeze-capture", "--accepted-reviewed-wake-freeze"),
    ("freeze-dry-run", "--accepted-reviewed-wake-freeze"),
    ("freeze-apply", "--accepted-reviewed-native-expense"),
    ("closure-capture", "--accepted-reviewed-native-closure"),
    ("closure-dry-run", "--accepted-reviewed-native-closure"),
    ("closure-apply", "--accepted-reviewed-wake-freeze"),
    ("capture", "--accepted-reviewed-native-expense"),
    ("dry-run", "--accepted-reviewed-native-closure"),
    ("apply", "--accepted-reviewed-native-closure"),
])
def test_acceptance_flags_cannot_cross_phases(monkeypatch, capsys, no_database_or_provider, phase, flag):
    result = invoke(monkeypatch, capsys, phase, flag)
    assert result["code"] == "explicit_purpose_acceptance_required"
    no_database_or_provider.assert_not_called()


@pytest.mark.parametrize("mutation", ["directory_mode", "file_mode", "file_symlink", "parent_symlink", "directory_file"])
def test_private_plan_custody_refuses_public_symlink_or_nonregular_paths(
    monkeypatch, capsys, private, no_database_or_provider, mutation,
):
    path = save(private, "freeze.json", freeze_value())
    expected = sha(path.read_bytes())
    if mutation == "directory_mode":
        private.chmod(0o755)
    elif mutation == "file_mode":
        path.chmod(0o644)
    elif mutation == "file_symlink":
        alias = private / "link.json"
        alias.symlink_to(path)
        path = alias
    elif mutation == "parent_symlink":
        alias = private.parent / "directory-link"
        alias.symlink_to(private, target_is_directory=True)
        path = alias / path.name
    else:
        path = private
    invoke(monkeypatch, capsys, "freeze-dry-run", "--plan", path, "--plan-sha256", expected)
    no_database_or_provider.assert_not_called()


@pytest.mark.parametrize("lane", ["freeze", "closure"])
def test_duplicate_json_plan_keys_are_rejected_before_sql(monkeypatch, capsys, private, no_database_or_provider, lane):
    path = save(private, "duplicate.json", b'{"plan":{},"plan":{}}\n')
    result = invoke(monkeypatch, capsys, lane + "-dry-run", "--plan", path, "--plan-sha256", sha(path.read_bytes()))
    assert result["code"] == "ambiguous_plan_json"
    no_database_or_provider.assert_not_called()


@pytest.mark.parametrize("lane", ["freeze", "closure"])
def test_foreign_control_plan_version_cannot_cross_lane(monkeypatch, capsys, private, no_database_or_provider, lane):
    if lane == "freeze":
        value = freeze_value() | {"version": operator.CLOSURE_PLAN_VERSION}
    else:
        evidence = save(private, "evidence.json", terminal_value())
        value = {"plan": closure_value(sha(evidence.read_bytes())) | {"version": operator.FREEZE_PLAN_VERSION},
            "completion_path": str(evidence)}
    path = save(private, "foreign.json", value)
    invoke(monkeypatch, capsys, lane + "-dry-run", "--plan", path, "--plan-sha256", sha(path.read_bytes()))
    no_database_or_provider.assert_not_called()


def test_changed_plan_bytes_refused_before_decoding_or_sql(monkeypatch, capsys, private, no_database_or_provider):
    path = save(private, "freeze.json", freeze_value())
    expected = sha(path.read_bytes())
    path.write_bytes(path.read_bytes() + b" ")
    result = invoke(monkeypatch, capsys, "freeze-dry-run", "--plan", path, "--plan-sha256", expected)
    assert result["code"] == "native_plan_changed"
    no_database_or_provider.assert_not_called()


@pytest.mark.parametrize(("field", "value"), [("kind", "paid_native"), ("target_id", "fcr_foreign"), ("actual_minor", 0), ("actual_minor", True)])
def test_wrong_receipt_purpose_or_nonpositive_amount_never_opens_sql(
    monkeypatch, capsys, private, no_database_or_provider, field, value,
):
    review, _, _, _ = receipt_files(private)
    content = json.loads(review.read_bytes())
    content["receipt"][field] = value
    review.write_bytes(canonical(content))
    result = invoke(monkeypatch, capsys, "capture", "--receipt-review", review, "--plan", private / "output.json")
    if field in {"kind", "target_id"}:
        assert result["code"] == "wake_expense_purpose_required"
    no_database_or_provider.assert_not_called()


@pytest.mark.parametrize("artifact", ["source", "completion"])
def test_receipt_artifact_byte_changes_are_refused(monkeypatch, capsys, private, no_database_or_provider, artifact):
    review, source, completion, _ = receipt_files(private)
    path = source if artifact == "source" else completion
    path.write_bytes(path.read_bytes() + b"\n")
    result = invoke(monkeypatch, capsys, "capture", "--receipt-review", review, "--plan", private / "output.json")
    assert result["code"] == "native_evidence_artifact_changed"
    no_database_or_provider.assert_not_called()


@pytest.mark.parametrize("mutation", ["byte_hash", "terminal_model", "file_mode", "missing", "duplicate_json"])
def test_closure_plan_requires_original_complete_private_terminal_artifact(
    monkeypatch, capsys, private, no_database_or_provider, mutation,
):
    path, completion, value = closure_files(private)
    if mutation == "byte_hash":
        completion.write_bytes(completion.read_bytes() + b" ")
    elif mutation == "terminal_model":
        terminal = terminal_value() | {"work_state": "failed"}
        completion.write_bytes(canonical(terminal))
        value["artifact_sha256"] = sha(completion.read_bytes())
        path.write_bytes(canonical({"plan": value, "completion_path": str(completion)}))
    elif mutation == "file_mode":
        completion.chmod(0o644)
    elif mutation == "missing":
        completion.unlink()
    else:
        completion.write_bytes(b'{"kind":"free_core","kind":"paid_native"}\n')
    invoke(monkeypatch, capsys, "closure-dry-run", "--plan", path, "--plan-sha256", sha(path.read_bytes()))
    no_database_or_provider.assert_not_called()


@pytest.mark.parametrize("lane", ["freeze", "closure", "receipt"])
def test_complete_private_inputs_reach_only_closed_startup_boundary_and_redact_failure(
    monkeypatch, capsys, private, no_database_or_provider, lane,
):
    if lane == "freeze":
        path = save(private, "freeze.json", freeze_value())
        args = ("freeze-dry-run", "--plan", path, "--plan-sha256", sha(path.read_bytes()))
    elif lane == "closure":
        path, _, _ = closure_files(private)
        args = ("closure-dry-run", "--plan", path, "--plan-sha256", sha(path.read_bytes()))
    else:
        review, _, _, _ = receipt_files(private)
        args = ("capture", "--receipt-review", review, "--plan", private / "new-plan.json")
    result = invoke(monkeypatch, capsys, *args)
    assert result["code"] == "security_mail_wake_reconciliation_unavailable"
    no_database_or_provider.assert_called_once_with()
    # Factory raises before a session, connection, TLS or schema check.


@pytest.mark.parametrize("field", ["all_native_attempts_terminal", "no_future_native_work"])
def test_copied_native_closure_false_fact_is_revalidated_from_raw_fields(field):
    terminal = expense.TerminalWorkEvidence.model_validate(terminal_value())
    plan = operator._closure_model().model_validate(closure_value("a" * 64))
    malformed = plan.model_copy(update={"terminal": terminal.model_copy(update={field: 1})})
    with pytest.raises(ValueError):
        operator._checked_closure(malformed)


def test_copied_positive_receipt_bool_cannot_survive_checked_plan_or_purpose_boundary():
    terminal = expense.TerminalWorkEvidence.model_validate(terminal_value())
    receipt = expense.NativeExpenseReceipt.model_validate({
        "kind": "free_core", "target_id": RESERVATION, "provenance": "measured_usage", "actual_minor": 9,
        "source_sha256": "a" * 64, "completion_sha256": "b" * 64,
        "allocation": "direct_operation_metering", "work_state": "completed",
        "window_start": NOW - timedelta(seconds=1), "window_end": NOW + timedelta(seconds=2),
        "terminal_at": NOW, "reviewed_at": NOW + timedelta(seconds=3),
    })
    plan = native.ReconciliationPlan(nonce="a" * 32, database_sha256="b" * 64, target_sha256="c" * 64,
        receipt=receipt, terminal=terminal, operator_email="operator@example.invalid",
        operator_native_identity_sha256="f" * 64, created_at=NOW + timedelta(seconds=4), expires_at=NOW + timedelta(hours=1))
    copied = receipt.model_copy(update={"actual_minor": True})
    with pytest.raises(ValueError):
        native._checked_plan(plan.model_copy(update={"receipt": copied}))
    with pytest.raises(expense.ReconciliationDenied, match="positive_measured"):
        operator._wake_receipt(copied, terminal)


@pytest.mark.parametrize("help_only", [True, False])
def test_real_cli_help_is_inert_and_invalid_startup_never_exposes_secret_url(private, help_only):
    secret = "private-invalid-database-url-must-never-appear"
    env = os.environ.copy()
    env["DATABASE_URL"] = secret
    args = [sys.executable, str(SCRIPT)]
    args += ["--help"] if help_only else ["inspect", "--reservation-id", RESERVATION, "--snapshot", str(private / "unused.json")]
    result = subprocess.run(args, cwd=BACKEND, env=env, capture_output=True, text=True, timeout=20, check=False)
    assert secret not in result.stdout + result.stderr
    assert not result.stderr
    assert not (private / "unused.json").exists()
    if help_only:
        assert result.returncode == 0 and "closure-apply" in result.stdout and "--completion-evidence" in result.stdout
    else:
        assert result.returncode == 1
        assert json.loads(result.stdout) == {"status": "security_mail_wake_stopped_reconcile_same_plan",
            "code": "security_mail_wake_reconciliation_unavailable", "database_outcome_known": True, "replay_authorized": False}

