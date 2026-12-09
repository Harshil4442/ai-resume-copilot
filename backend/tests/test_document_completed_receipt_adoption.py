"""Owned receipt/port fixtures only; never native custody or acceptance evidence."""
from __future__ import annotations

import copy
import hashlib
import json
import plistlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from infra.gcp import schema27_historical_custody as custody
from infra.gcp import schema27_mixed_document_proof as documents
from infra.gcp import schema27_patched_engine_recovery as recovery
from test_schema27_api_identity_operator import controlled as controlled  # noqa: F401
from test_schema27_api_identity_promotion import handoff as handoff  # noqa: F401
from test_schema27_mixed_app_successor import profile as profile  # noqa: F401


def catalogue(device=1):
    snapshot = {"chain": [], "locks": {"/owned/lock": [device, 8, "a" * 64]},
        "private": {"/owned/plan": [device, 9, "b" * 64]},
        "journals": {"/owned/journal": {"device": device, "inode": 10,
            "files": {"complete.json": [device, 11, "c" * 64]}}}}
    return {"kind": custody.ADOPTION_KIND, "diagnosis_sha256": custody.DIAGNOSIS_SHA,
        "snapshot": snapshot, "current_volume_metadata": {"VolumeUUID": "owned-volume", "DeviceIdentifier": "owned-disk"},
        "historical_volume_continuity_claimed": False, "all_historical_file_bytes_unchanged_claimed": False,
        "native_approval": False, "processing_authorized": False, "mutation_authorized": False}


def test_explicit_new_current_device_preserves_content_inodes_and_volume():
    baseline, current = catalogue(), catalogue(7)
    current["current_volume_metadata"]["DeviceIdentifier"] = "new-current-disk-number"
    custody._validate_current_catalogue(current, baseline, current["snapshot"], current["current_volume_metadata"])


@pytest.mark.parametrize("fault", ["inode", "hash", "missing", "extra", "bool_device", "split_mount", "volume", "observed", "authority", "continuity"])
def test_explicit_catalogue_refuses_changed_or_unbound_inputs(fault):
    baseline, current = catalogue(), catalogue(7)
    observed = copy.deepcopy(current["snapshot"])
    volume = copy.deepcopy(current["current_volume_metadata"])
    if fault == "inode":
        current["snapshot"]["journals"]["/owned/journal"]["inode"] += 1
    elif fault == "hash":
        current["snapshot"]["private"]["/owned/plan"][2] = "d" * 64
    elif fault == "missing":
        del current["snapshot"]["journals"]
    elif fault == "extra":
        current["snapshot"]["journals"]["/owned/journal"]["files"]["rollback.started.claim"] = [7, 12, "e" * 64]
    elif fault == "bool_device":
        observed["journals"]["/owned/journal"]["device"] = True
    elif fault == "split_mount":
        observed["private"]["/owned/plan"][0] = 8
    elif fault == "volume":
        current["current_volume_metadata"]["VolumeUUID"] = volume["VolumeUUID"] = "different-volume"
    elif fault == "observed":
        observed["journals"]["/owned/journal"]["files"]["complete.json"][2] = "f" * 64
    elif fault == "authority":
        current["mutation_authorized"] = True
    else:
        current["historical_volume_continuity_claimed"] = True
    with pytest.raises((custody.CustodyDenied, KeyError)):
        custody._validate_current_catalogue(current, baseline, observed, volume)


def test_current_volume_command_uses_mount_not_evidence_subdirectory(tmp_path):
    mount = tmp_path / "owned-mount"
    mount.mkdir()
    evidence = mount / "evidence"
    evidence.mkdir()
    calls = []
    body = {key: "owned" for key in ("APFSVolumeGroupID", "DeviceIdentifier", "DiskUUID", "FilesystemType", "VolumeUUID")}
    body["MountPoint"] = str(mount)
    def read(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=plistlib.dumps(body))
    assert custody._volume_metadata(run=read, platform="darwin", evidence=evidence, mount=mount) == body
    assert calls[0][0] == ["/usr/sbin/diskutil", "info", "-plist", str(mount)]
    assert calls[0][1]["timeout"] == 15
    assert str(evidence) not in calls[0][0]


@pytest.mark.parametrize("fault", ["uid", "mode", "link", "empty", "oversized"])
def test_private_input_metadata_refuses_unowned_or_unsafe_file(tmp_path, fault):
    path = tmp_path / "owned.json"
    path.write_bytes(b"{}")
    path.chmod(0o600)
    actual = path.stat()
    info = SimpleNamespace(**{name: getattr(actual, name) for name in ("st_mode", "st_uid", "st_nlink", "st_size")})
    if fault == "uid":
        info.st_uid += 1
    elif fault == "mode":
        info.st_mode = (info.st_mode & ~0o777) | 0o644
    elif fault == "link":
        info.st_nlink = 2
    elif fault == "empty":
        info.st_size = 0
    else:
        info.st_size = custody.MAX_BYTES + 1
    with pytest.raises(custody.CustodyDenied, match="private_file"):
        custody._private_info(info)


def test_adoption_requires_explicit_readable_matching_catalogue(tmp_path):
    with pytest.raises(TypeError):
        custody.CompletedAdoption()
    with pytest.raises(FileNotFoundError):
        custody.CompletedAdoption(catalogue_path=tmp_path / "missing", catalogue_sha256="a" * 64)
    path = tmp_path / "owned.json"
    path.write_bytes(b"{}")
    path.chmod(0o600)
    with pytest.raises(custody.CustodyDenied, match="private_hash"):
        custody.CompletedAdoption(catalogue_path=path, catalogue_sha256="a" * 64)


def owned_journals(profile):
    result = {"journals": {}}
    for location in (profile.promotion.journal_location, profile.promotion.predecessor.journal_location):
        directory = Path(location["path"])
        state = directory.stat()
        result["journals"][str(directory)] = {"device": state.st_dev, "inode": state.st_ino,
            "files": {path.name: [path.stat().st_dev, path.stat().st_ino, hashlib.sha256(path.read_bytes()).hexdigest()]
                for path in directory.iterdir()}}
    return result


def summaries(profile, tmp_path):
    before = Path(profile.promotion.predecessor.journal_location["path"])
    after = Path(profile.promotion.journal_location["path"])
    values = [{"A_stage": {"checked_receipt_sha256": custody.digest((before / "stage.checked.json").read_bytes()),
        "native_operation": json.loads((before / "stage.ack.json").read_bytes())["name"]}},
        {"checked_receipt_sha256": custody.digest((after / "promote.checked.json").read_bytes()),
         "native_operation": json.loads((after / "promote.ack.json").read_bytes())["name"],
         "status": "identity_promoted_and_stock_readback_verified"}]
    refs = []
    for index, value in enumerate(values):
        path = tmp_path / f"owned-summary-{index}.json"
        path.write_bytes(custody.canonical(value))
        path.chmod(0o600)
        refs.append((path, custody.digest(path.read_bytes())))
    return refs


def test_readonly_identity_revalidates_real_receipt_algorithm_without_writes(profile, tmp_path):
    pin, _ = profile
    selected = owned_journals(pin)
    refs = summaries(pin, tmp_path)
    before = copy.deepcopy(selected)
    receipt = custody._identity_receipts(pin, selected, summary_refs=refs)
    assert custody.digest(custody.canonical(receipt)) == pin.receipt_sha256
    assert owned_journals(pin) == before
    view = custody._CompletedRecords(pin.promotion.journal_location["path"], pin.promotion, selected)
    assert not hasattr(view, "record") and not hasattr(view, "locked")


def test_readonly_identity_rejects_new_rollback_claim(profile, tmp_path):
    pin, _ = profile
    selected = owned_journals(pin)
    selected["journals"][pin.promotion.journal_location["path"]]["files"]["rollback-template.started.claim"] = [1, 2, "e" * 64]
    with pytest.raises((custody.CustodyDenied, recovery.rolling.RollingDenied), match="rollback_started"):
        custody._identity_receipts(pin, selected, summary_refs=summaries(pin, tmp_path))


def test_maintenance_identity_reads_both_actual_principals_and_rejects_drift(profile):
    pin, boundary = profile
    publication = custody._safe_identity_data(pin)
    publication.validate()
    calls = []
    def read(email):
        calls.append(email)
        return copy.deepcopy(boundary.identities[email])
    custody._completed_principals(publication, read)
    assert calls == [publication.shared.email, publication.api.email]
    def changed(email):
        return read(email) | {"uid": "9" * 21}
    with pytest.raises(custody.CustodyDenied, match="native_principal_changed"):
        custody._completed_principals(publication, changed)


def test_transition_accepts_only_exact_shared_adoption_runtime_context():
    first = object.__new__(custody.CompletedAdoption)
    second = object.__new__(custody.CompletedAdoption)
    identity = custody.CompletedIdentity(first)
    context = object.__new__(recovery.Applications)
    context.identity_profile, context.restored = identity, custody.CompletedRestore(first)
    assert custody.completed_recovery_context(identity, context)
    context.restored = custody.CompletedRestore(second)
    assert not custody.completed_recovery_context(identity, context)
    assert not custody.completed_recovery_context(identity, SimpleNamespace(identity_profile=identity))
    assert not hasattr(custody.CompletedRestore(first), "journal")
    assert documents.supported_profile(identity)


def test_authorization_reader_is_transitively_qualified(monkeypatch):
    custody._completed_authorization_source()
    monkeypatch.setattr(custody, "COMPLETED_AUTHORIZATION_SHA", "0" * 64)
    with pytest.raises(custody.CustodyDenied, match="authorization_code_changed"):
        custody._completed_authorization_source()


def test_logical_descriptor_and_current_adoption_binding_remain_separate(profile, tmp_path):
    pin, _ = profile
    adopted = object.__new__(custody.CompletedAdoption)
    adopted.original_profile = pin
    adopted.catalogue_path, adopted.catalogue_sha256 = tmp_path / "owned-catalogue.json", "a" * 64
    runtime = custody.CompletedIdentity(adopted)
    assert runtime.descriptor == pin and runtime.digest == pin.digest
    payload = custody.completed_adoption_binding(runtime, pin)
    assert payload["current_catalogue"] == {"path": str(adopted.catalogue_path), "sha256": "a" * 64}
    assert payload["native_approval"] is False
    record = payload | {"plan_sha256": "b" * 64}
    custody.verify_completed_adoption_binding(record, runtime, pin, "b" * 64)
    adopted.catalogue_sha256 = "c" * 64
    with pytest.raises(custody.CustodyDenied, match="execution_binding_changed"):
        custody.verify_completed_adoption_binding(record, runtime, pin, "b" * 64)


def health_fixture():
    from infra.gcp import schema27_internal_coordinator_completion as original

    stamp = datetime.now(UTC) - timedelta(seconds=60)
    plan = SimpleNamespace(digest="a" * 64, task=lambda phase: "owned/tasks/" + phase,
        url=lambda phase: "https://owned.invalid/api/health?probe=" + phase)
    completed = SimpleNamespace(coordinator=SimpleNamespace(revision="owned-revision"))
    ack = {"name": plan.task("after"), "dispatchDeadline": "15s", "createTime": (stamp - timedelta(seconds=1)).isoformat()}
    entry = {"timestamp": stamp.isoformat(), "insertId": "owned-log", "logName": "projects/" + original.PROJECT + "/logs/run.googleapis.com%2Frequests",
        "resource": {"type": "cloud_run_revision", "labels": {"project_id": original.PROJECT,
            "location": original.rolling.release.REGION, "service_name": original.COORDINATOR, "revision_name": "owned-revision"}},
        "httpRequest": {"status": 200, "requestMethod": "GET", "requestUrl": plan.url("after"), "latency": "0.1s"}}
    source = {"owned": "scan-disabled"}
    receipt = {"kind": "native_internal_request_log_health_v1", "phase": "after", "task": plan.task("after"),
        "task_create_ack_sha256": original.rolling.sha(ack), "request_log": entry, "native_states": {"owned": {}},
        "response_json_observed": False, "scan_disabled_evidence": source,
        "observed_at": (stamp + timedelta(seconds=1)).isoformat(), "single_observed_request": True,
        "rare_duplicate_delivery_impossible": False, "plan_sha256": plan.digest}
    return plan, completed, ack, receipt, source


def test_completed_health_validates_historical_log_content_without_observing_new_request():
    plan, completed, ack, receipt, source = health_fixture()
    assert custody._recorded_health(plan, completed, "after", ack, receipt, source) == receipt
    assert receipt["response_json_observed"] is False


@pytest.mark.parametrize("fault", ["status", "method", "URL", "latency", "clock", "source", "ACK", "scope"])
def test_completed_health_refuses_changed_log_or_ack_semantics(fault):
    plan, completed, ack, receipt, source = health_fixture()
    http = receipt["request_log"]["httpRequest"]
    if fault == "status":
        http["status"] = 403
    elif fault == "method":
        http["requestMethod"] = "POST"
    elif fault == "URL":
        http["requestUrl"] = "https://unowned.invalid/"
    elif fault == "latency":
        http["latency"] = "271s"
    elif fault == "clock":
        receipt["observed_at"] = (datetime.now(UTC) + timedelta(seconds=60)).isoformat()
    elif fault == "source":
        receipt["scan_disabled_evidence"] = {"unowned": True}
    elif fault == "ACK":
        ack["name"] = "unowned/task"
    else:
        receipt["response_json_observed"] = True
    with pytest.raises(custody.CustodyDenied):
        custody._recorded_health(plan, completed, "after", ack, receipt, source)


def test_adoption_parent_counter_and_analysis_checks_are_explicit(tmp_path):
    from infra.gcp import schema27_coordinator_health_finalizer as finalizer

    chain = [{"path": str(tmp_path / f"plan-{i}"), "sha256": str(i) * 64, "root": str(tmp_path / f"root-{i}")} for i in range(5)]
    plans = [SimpleNamespace(parent={"plan": chain[i + 1]["path"], "plan_sha256": chain[i + 1]["sha256"],
        "root": chain[i + 1]["root"], "journal": str(tmp_path / f"journal-{i + 1}")}) for i in range(4)] + [SimpleNamespace()]
    plans[0].previous_calls, plans[0].previous_invocations, plans[0].analysis = 2, 1, {"same": True}
    plans[1].capture_transport_calls, plans[1].analysis = 1, {"same": True}
    counter = {"tasks-rpc." + finalizer.old._suffix(0): {"response_bytes_reserved": 8193}, "invocation." + finalizer.old._suffix(0): {"owned": 2}}
    class View:
        def __init__(self, i):
            self.directory = tmp_path / f"journal-{i}"
            self._files = {name + suffix: [] for name in counter for suffix in (".json", ".claim")} if i == 1 else {}
        def read(self, name):
            return counter.get(name) if self.directory.name == "journal-1" else None
        def claimed(self, name):
            return name + ".claim" in self._files
    views = [View(i) for i in range(5)]
    capsule = {"restore_parent": plans[-2].parent}
    custody._completed_graph(plans, views, chain, capsule)
    plans[0].previous_calls = 3
    with pytest.raises(custody.CustodyDenied, match="parent_counter_changed"):
        custody._completed_graph(plans, views, chain, capsule)
    plans[0].previous_calls = 2
    plans[1].analysis = {"changed": True}
    with pytest.raises(custody.CustodyDenied, match="parent_counter_changed"):
        custody._completed_graph(plans, views, chain, capsule)
    plans[1].analysis = {"same": True}
    counter["tasks-rpc." + finalizer.old._suffix(0)]["response_bytes_reserved"] = 8192
    with pytest.raises(custody.CustodyDenied, match="parent_counter_gap"):
        custody._completed_graph(plans, views, chain, capsule)


def test_application_source_boundary_keeps_serialized_profile_and_runtime_adoption_separate(profile, tmp_path):
    from infra.gcp import document_patched_engine_release as patched

    pin, _ = profile
    adopted = object.__new__(custody.CompletedAdoption)
    adopted.original_profile = pin
    calls = []
    # An owned in-memory verification PORT, not a native/history result.
    def owned_content_read():
        calls.append("owned-content-read")
        return {"identity_receipt": {"owned": True}}
    adopted.verify = owned_content_read
    runtime = custody.CompletedIdentity(adopted)
    boundary = patched.MixedSourceBoundary(tmp_path, pin, completed_identity=runtime)
    assert boundary.identity_profile == pin and boundary.completed_identity is runtime
    assert calls == ["owned-content-read"]
    wrong = replace(pin, receipt_sha256="f" * 64)
    with pytest.raises(patched.rolling.RollingDenied, match="execution_profile_changed"):
        patched.MixedSourceBoundary(tmp_path, wrong, completed_identity=runtime)
    assert calls == ["owned-content-read"]
    boundary.identity_profile = wrong
    with pytest.raises(patched.rolling.RollingDenied, match="execution_profile_changed"):
        boundary.verify_document_configuration(None)
