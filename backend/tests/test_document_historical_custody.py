"""Portable owned-port checks; only the opted-in macOS case runs a real capsule."""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from infra.gcp import schema27_historical_custody as custody


@pytest.fixture(autouse=True)
def no_cached_proof(monkeypatch):
    monkeypatch.setattr(custody, "_CUSTODY_CACHE", None)


def owned_envelope(mode="custody"):
    # Synthetic framing only; this is never passed off as historical custody.
    services = {"owned-service": {"generation": 1}}
    return custody.envelope(mode, {"final_plan_digest": "a" * 64, "restore_plan_digest": "b" * 64,
        "complete": {"services": services}, "restore_parent": {}, "restore_complete": {},
        "current": services if mode == "observe" else None})


@pytest.mark.parametrize("fault", ["extra", "missing", "source", "digest", "duplicate", "noncanonical",
                                    "truncated", "oversized", "trailing", "current"])
def test_child_framing_refuses_ambiguous_or_unbound_output(fault):
    value = owned_envelope()
    if fault == "extra":
        value["unowned"] = True
    elif fault == "missing":
        del value["restore_complete"]
    elif fault == "source":
        value["source_release"] = "c" * 40
    elif fault == "digest":
        value["sha256"] = "d" * 64
    elif fault == "current":
        value = custody.envelope("custody", {key: item for key, item in value.items()
            if key in {"final_plan_digest", "restore_plan_digest", "complete", "restore_parent", "restore_complete"}}
            | {"current": {"unexpected_native_claim": True}})
    raw = custody.canonical(value) + b"\n"
    if fault == "duplicate":
        raw = b'{"version":1,' + raw[1:]
    elif fault == "noncanonical":
        raw = json.dumps(value, indent=2).encode() + b"\n"
    elif fault == "truncated":
        raw = raw[:-5]
    elif fault == "oversized":
        raw = b" " * (custody.MAX_BYTES + 1)
    elif fault == "trailing":
        raw += b"{}\n"
    with pytest.raises((custody.CustodyDenied, ValueError)):
        custody.parse_result(raw, "custody")


def test_observation_is_bound_to_original_complete_services():
    value = owned_envelope("observe")
    assert custody.parse_result(custody.canonical(value) + b"\n", "observe") == value
    with pytest.raises(custody.CustodyDenied):
        custody.parse_result(custody.canonical(value) + b"\n", "custody")


@pytest.mark.parametrize("field", ["plan", "hash", "journal"])
def test_exact_operator_selection_refuses_before_launch(monkeypatch, field):
    monkeypatch.setattr(custody, "invoke", lambda *_: pytest.fail("must not launch a child"))
    values = [custody.PLAN, custody.PLAN_SHA256, custody.JOURNAL]
    index = {"plan": 0, "hash": 1, "journal": 2}[field]
    values[index] = "f" * 64 if field == "hash" else Path("/unowned")
    with pytest.raises(custody.CustodyDenied, match="selection"):
        custody.ClosedFinalAdmission(*values)


def test_owner_context_consumes_exact_read_only_capsule_without_journal_facade(tmp_path, monkeypatch):
    from infra.gcp import schema27_coordinator_health_finalizer as original
    from infra.gcp import schema27_patched_engine_recovery as recovery

    directory, journal = tmp_path / "output", tmp_path / "closed-journal"
    directory.mkdir(mode=0o700)
    journal.mkdir(mode=0o700)
    monkeypatch.setattr(custody, "PLAN", tmp_path / "plan.json")
    monkeypatch.setattr(custody, "JOURNAL", journal)
    monkeypatch.setattr(custody, "private", lambda *_: b"owned inert plan port")
    monkeypatch.setattr(original, "load", lambda *_: SimpleNamespace(digest="a" * 64))
    calls = []
    def invoke(mode):
        calls.append(mode)
        return owned_envelope(mode)
    monkeypatch.setattr(custody, "invoke", invoke)
    closed = custody.ClosedFinalAdmission(custody.PLAN, custody.PLAN_SHA256, journal)
    context = SimpleNamespace(restored=SimpleNamespace(closed=closed),
                              identity_profile=SimpleNamespace(digest="b" * 64))
    value = recovery.owner_context(directory, context)
    assert not hasattr(closed, "journal")
    assert calls == ["custody", "custody"]
    assert value == {
        "output_root": str(directory), "output_device": directory.stat().st_dev,
        "output_inode": directory.stat().st_ino, "controller_root": str(recovery.identities.ROOT),
        "identity_profile_sha256": "b" * 64,
        "restore_plan_file_sha256": recovery.RESTORE_PLAN_FILE_SHA256,
        "admission_closure_plan_sha256": "a" * 64, "admission_closure_journal": str(journal),
        "admission_closure_journal_device": journal.stat().st_dev,
        "admission_closure_journal_inode": journal.stat().st_ino,
        "combined_execution_authorized": False, "automatic_replay": False}


@pytest.mark.parametrize("kind", ["admission", "completion", "internal", "final"])
def test_owner_context_preserves_stock_closure_journal_and_fields(tmp_path, monkeypatch, kind):
    from infra.gcp import schema27_coordinator_health_finalizer as final
    from infra.gcp import schema27_internal_coordinator_completion as internal
    from infra.gcp import schema27_native_admission_closure as admission
    from infra.gcp import schema27_native_admission_completion as completion
    from infra.gcp import schema27_patched_engine_recovery as recovery

    cls = {"admission": admission.ClosedAdmission, "completion": completion.ClosedAdmissionCompletion,
           "internal": internal.ClosedInternalAdmission, "final": final.ClosedFinalAdmission}[kind]
    journal = tmp_path / "stock-journal"
    journal.mkdir(mode=0o700)
    closed = object.__new__(cls)
    closed.plan = SimpleNamespace(digest="a" * 64)
    closed.journal = SimpleNamespace(directory=journal)
    closed.journal_path = tmp_path / "must-not-select-duck-typed-path"
    calls = []
    monkeypatch.setattr(cls, "verify_custody", lambda self: calls.append(self))
    context = SimpleNamespace(restored=SimpleNamespace(closed=closed),
                              identity_profile=SimpleNamespace(digest="b" * 64))
    value = recovery.owner_context(tmp_path, context)
    assert calls == [closed]
    assert value == {
        "output_root": str(tmp_path), "output_device": tmp_path.stat().st_dev,
        "output_inode": tmp_path.stat().st_ino, "controller_root": str(recovery.identities.ROOT),
        "identity_profile_sha256": "b" * 64,
        "restore_plan_file_sha256": recovery.RESTORE_PLAN_FILE_SHA256,
        "admission_closure_plan_sha256": "a" * 64, "admission_closure_journal": str(journal),
        "admission_closure_journal_device": journal.stat().st_dev,
        "admission_closure_journal_inode": journal.stat().st_ino,
        "combined_execution_authorized": False, "automatic_replay": False}


def test_owner_context_propagates_custody_refusal_before_journal_selection(tmp_path):
    from infra.gcp import schema27_patched_engine_recovery as recovery

    def refused():
        raise custody.CustodyDenied("owned_test_custody_refusal")
    context = SimpleNamespace(restored=SimpleNamespace(closed=SimpleNamespace(verify_custody=refused)))
    with pytest.raises(custody.CustodyDenied, match="owned_test_custody_refusal"):
        recovery.owner_context(tmp_path, context)


def test_sandbox_has_only_exact_existing_lock_data_exceptions():
    locks = {"/owned/private/owner.lock": [1, 2, "a" * 64]}
    profile = custody.sandbox_profile("custody", locks)
    assert "(deny network*)" in profile and "(deny file-write*)" in profile
    assert profile.count("(allow file-write-data") == 2
    assert '(literal "/owned/private/owner.lock")' in profile
    assert "subpath" not in profile and "file-write-create" not in profile
    assert "(deny network*)" not in custody.sandbox_profile("observe", locks)


def test_original_frozen_reader_mutation_ports_remain_unconditional_refusals():
    from infra.gcp import schema27_coordinator_health_finalizer as original

    for cls in (original.ReadOnlyRun, original.NativeBoundary):
        with pytest.raises(original.rolling.RollingDenied, match="mutation_forbidden"):
            cls.patch(object.__new__(cls), "owned-service", {}, "traffic")


@pytest.mark.parametrize("fault", ["head", "tree", "helper", "symlink", "untracked"])
def test_owned_checkout_rejects_identity_and_helper_drift(tmp_path, fault):
    root = tmp_path / "owned-capsule"
    root.mkdir()
    helper = root / "helper.py"
    helper.write_bytes(b"# owned inert source\n")
    def git(*args):
        return subprocess.run(["/usr/bin/git", *args], cwd=root, check=True, capture_output=True).stdout
    git("init", "-q")
    git("add", "helper.py")
    git("-c", "user.name=Owned fixture", "-c", "user.email=fixture@example.invalid", "-c",
        "commit.gpgsign=false", "commit", "-qm", "Owned inert capsule")
    pin = {"release": git("rev-parse", "HEAD").decode().strip(),
           "tree": git("rev-parse", "HEAD^{tree}").decode().strip(),
           "files": {"helper.py": custody.digest(helper.read_bytes())}}
    custody.checkout(root, pin)
    if fault in {"head", "tree"}:
        pin["release" if fault == "head" else "tree"] = "a" * 40
    elif fault == "helper":
        helper.write_bytes(b"# altered source\n")
    elif fault == "symlink":
        helper.unlink()
        helper.symlink_to(tmp_path / "unowned-target")
    else:
        (root / "untracked.py").write_bytes(b"# extra execution authority\n")
    with pytest.raises(custody.CustodyDenied):
        custody.checkout(root, pin)


def test_owned_launch_ports_pin_path_cache_only_custody_and_refuse_drift(monkeypatch):
    # These ports never execute sandbox-exec or a historical/native reader.
    monkeypatch.setattr(custody.sys, "platform", "darwin")
    monkeypatch.setenv("PATH", "/untrusted-first")
    state = {"locks": {}, "files": {"receipt": "a" * 64}}
    monkeypatch.setattr(custody, "snapshot", lambda: copy.deepcopy(state))
    monkeypatch.setattr(custody, "sdk_cache_pins", lambda: {"owned_sdk_cache_port": True})
    launched = []
    def launch(command, **kwargs):
        launched.append((command, kwargs))
        return command[-1]
    monkeypatch.setattr(custody.subprocess, "Popen", launch)
    monkeypatch.setattr(custody, "bounded_result", lambda mode: custody.canonical(owned_envelope(mode)) + b"\n")
    monkeypatch.setattr(custody.Path, "is_file", lambda _: True)
    assert custody.invoke("custody") == custody.invoke("custody")
    assert len(launched) == 1
    for _ in range(2):
        custody.invoke("observe")
    assert len(launched) == 3
    for command, kwargs in launched:
        assert command[:3] == ["/usr/bin/sandbox-exec", "-p", command[2]]
        assert command[4:6] == ["-I", "-B"]
        assert kwargs["env"]["PATH"] == "/usr/bin:/bin"
        assert kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["start_new_session"] is True
    state["files"]["receipt"] = "b" * 64
    with pytest.raises(custody.CustodyDenied, match="cached_inputs_changed"):
        custody.invoke("custody")
    assert len(launched) == 3


@pytest.fixture
def owned_auth_cache(tmp_path, monkeypatch):
    directory = tmp_path / ".config/gcloud"
    directory.mkdir(parents=True, mode=0o700)
    monkeypatch.setattr(custody, "OWNER_HOME", tmp_path)
    monkeypatch.setattr(custody, "AUTH_DIRECTORY", directory)
    monkeypatch.setattr(custody, "SDK_CACHE_CODE", {})
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLOUDSDK_CONFIG", raising=False)
    for name in ("credentials.db", "access_tokens.db"):
        path = directory / name
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE owned_fixture (value TEXT)")
        path.chmod(0o600)
    return directory


def test_owned_auth_cache_allows_token_effects_but_binds_account_store(owned_auth_cache):
    before = custody.sdk_cache_pins()
    with sqlite3.connect(owned_auth_cache / "access_tokens.db") as db:
        db.execute("INSERT INTO owned_fixture VALUES ('owned synthetic token')")
    assert custody.sdk_cache_pins() == before
    with sqlite3.connect(owned_auth_cache / "credentials.db") as db:
        db.execute("INSERT INTO owned_fixture VALUES ('owned synthetic account')")
    assert custody.sdk_cache_pins() != before


def test_normal_owned_sdk_parent_755_is_accepted_without_changing_its_mode(owned_auth_cache):
    owned_auth_cache.chmod(0o755)
    custody.sdk_cache_pins()
    assert owned_auth_cache.stat().st_mode & 0o777 == 0o755
    owned_auth_cache.chmod(0o777)
    with pytest.raises(custody.CustodyDenied, match="sdk_cache_directory"):
        custody.sdk_cache_pins()


@pytest.mark.parametrize("fault", ["mode", "symlink", "hardlink", "sidecar", "wal", "config"])
def test_owned_auth_cache_refuses_unreviewed_paths_and_sqlite_modes(owned_auth_cache, monkeypatch, fault):
    path = owned_auth_cache / "access_tokens.db"
    if fault == "mode":
        path.chmod(0o644)
    elif fault == "symlink":
        linked = owned_auth_cache / "other-owned.db"
        path.rename(linked)
        path.symlink_to(linked)
    elif fault == "hardlink":
        os.link(path, owned_auth_cache / "linked.db")
    elif fault == "sidecar":
        Path(str(path) + "-journal").touch(mode=0o600)
    elif fault == "wal":
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA journal_mode=WAL")
    else:
        monkeypatch.setenv("CLOUDSDK_CONFIG", str(owned_auth_cache.parent))
    with pytest.raises(custody.CustodyDenied):
        custody.sdk_cache_pins()


def test_auth_write_exceptions_are_observe_only_and_exact(owned_auth_cache):
    profile = custody.sandbox_profile("observe", {}, sdk_cache=True)
    credential = json.dumps(str(owned_auth_cache / "credentials.db"))
    token = json.dumps(str(owned_auth_cache / "access_tokens.db"))
    assert "(allow file-write-mode (literal " + credential + "))" in profile
    assert "(allow file-write-data (literal " + credential + "))" not in profile
    assert "(allow file-write-data (literal " + token + "))" in profile
    assert "access_tokens.db-journal" in profile
    assert "subpath" not in profile and "-wal" not in profile and "-shm" not in profile
    with pytest.raises(custody.CustodyDenied, match="observe_only"):
        custody.sandbox_profile("custody", {}, sdk_cache=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="real seatbelt enforcement requires macOS")
def test_owned_macos_sqlite_cache_effects_and_account_store_write_denial(owned_auth_cache):
    before = custody.sdk_cache_pins()
    code = """import os,sqlite3,sys
from pathlib import Path
p=Path(sys.argv[1])
for name in ('credentials.db','access_tokens.db'):os.chmod(p/name,0o600)
with sqlite3.connect(p/'credentials.db') as db:db.execute('SELECT * FROM owned_fixture').fetchall()
with sqlite3.connect(p/'access_tokens.db') as db:db.execute("INSERT INTO owned_fixture VALUES ('owned refresh')")
try:
 with sqlite3.connect(p/'credentials.db') as db:db.execute("INSERT INTO owned_fixture VALUES ('forbidden account')")
except sqlite3.DatabaseError:pass
else:raise SystemExit(2)
for name in ('config_sentinel','other.db','credentials.db-journal','access_tokens.db-wal'):
 try:os.close(os.open(p/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600))
 except PermissionError:pass
 else:raise SystemExit(3)
"""
    result = subprocess.run(["/usr/bin/sandbox-exec", "-p", custody.sandbox_profile("observe", {}, sdk_cache=True),
        sys.executable, "-I", "-B", "-c", code, str(owned_auth_cache)], capture_output=True, timeout=10)
    assert result.returncode == 0, "owned SQLite sandbox refused the exact cache policy"
    assert custody.sdk_cache_pins() == before


@pytest.mark.parametrize("code", ["print('x'*300000)", "import time;time.sleep(10)"])
def test_owned_child_oversize_and_timeout_are_indeterminate_terminal(code):
    process = subprocess.Popen([sys.executable, "-I", "-B", "-c", code], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    with pytest.raises(custody.CustodyDenied, match="child_outcome_unknown"):
        custody.bounded_result(process, seconds=0.3)
    assert process.poll() is not None


def test_owned_child_acknowledged_nonzero_exit_has_safe_fixed_diagnostic():
    error = PermissionError(13, "SECRET_MUST_NEVER_ESCAPE")
    value = custody.failure_frame("observe", "observe_current", error)
    raw = custody.canonical(value) + b"\n"
    process = subprocess.Popen([sys.executable, "-I", "-B", "-c",
        "import sys;sys.stdout.buffer.write(" + repr(raw) + ");raise SystemExit(1)"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    with pytest.raises(custody.ChildRefused, match="child_refused") as caught:
        custody.bounded_result(process)
    assert caught.value.diagnostic == value
    assert caught.value.diagnostic["classes"] == ["PermissionError"]
    assert caught.value.diagnostic["errno"] == [13]
    assert "SECRET" not in json.dumps(caught.value.diagnostic)


@pytest.mark.parametrize("fault", ["mode", "symlink", "hardlink", "hash"])
def test_private_proof_requires_owned_exact_regular_bytes(tmp_path, fault):
    path = tmp_path / "receipt.json"
    path.write_bytes(b"{}")
    path.chmod(0o600)
    stamp = custody.digest(path.read_bytes())
    if fault == "mode":
        path.chmod(0o644)
    elif fault == "symlink":
        selected = tmp_path / "selected"
        selected.symlink_to(path)
        path = selected
    elif fault == "hardlink":
        os.link(path, tmp_path / "linked")
    else:
        stamp = "a" * 64
    with pytest.raises((custody.CustodyDenied, OSError)):
        custody.private(path, stamp)


@pytest.mark.skipif(sys.platform != "darwin" or os.environ.get("HIREWIZ_HISTORICAL_CUSTODY_LOCAL") != "1",
                    reason="explicit macOS operator fixture only; portable CI does not claim native sandbox execution")
def test_real_five_plan_custody_preserves_private_files_and_original_strict_refusal(tmp_path):
    from infra.gcp import schema27_coordinator_health_finalizer as original
    from infra.gcp import schema27_patched_engine_recovery as recovery

    before = custody.snapshot()
    with pytest.raises(original.rolling.RollingDenied, match="source_bytes"):
        original.load_closed_final(plan_path=custody.PLAN, plan_sha256=custody.PLAN_SHA256,
                                   journal_path=custody.JOURNAL)
    closed = recovery.load_internal_admission(plan_path=custody.PLAN, plan_sha256=custody.PLAN_SHA256,
                                             journal_path=custody.JOURNAL)
    plan = recovery.restoration.load(custody.private(custody.RESTORE_PLAN, custody.RESTORE_SHA256),
                                    custody.RESTORE_SHA256)
    restored = recovery.load_historical_restore(plan_path=custody.RESTORE_PLAN, plan_sha256=custody.RESTORE_SHA256,
        journal_path=Path(plan.journal_location["path"]), profile=plan.application.identities, closed=closed)
    value = closed._read("custody")
    assert restored.verify_custody() == value["restore_complete"]
    assert value["current"] is None and value["restore_parent"]["plan_sha256"] == custody.RESTORE_SHA256
    journal_state = closed.journal_path.lstat()
    context = SimpleNamespace(restored=restored, identity_profile=plan.application.identities)
    owner = recovery.owner_context(tmp_path, context)
    assert owner["admission_closure_journal"] == str(custody.JOURNAL)
    assert owner["admission_closure_journal_device"] == journal_state.st_dev
    assert owner["admission_closure_journal_inode"] == journal_state.st_ino
    assert owner["admission_closure_plan_sha256"] == closed.plan.digest
    assert owner["identity_profile_sha256"] == plan.application.identities.digest
    assert owner["output_device"] == tmp_path.lstat().st_dev and owner["output_inode"] == tmp_path.lstat().st_ino
    assert owner["automatic_replay"] is False and owner["combined_execution_authorized"] is False
    assert not hasattr(closed, "journal")
    assert closed.journal_path.lstat() == journal_state
    assert custody.snapshot() == before
    assert custody.invoke("custody") == value
