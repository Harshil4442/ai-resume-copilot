"""Explicit recovery of one known pre-transition synthetic failure.

Original journals remain immutable. An exclusive GCS claim binds one fresh build
nonce; neither a failed Job nor an unknown mutation is replayed. Scheduled runs
can reverify retained dispositions, but cannot create a recovery claim.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

FILES = ("build-started.json", "source-upload-acknowledged.json", "build-create-started.json",
         "build-acknowledged.json", "native-build-identity.json", "local-native-proof.json",
         "native-proof/binding.json", "native-proof/create.started.json",
         "native-proof/create.acknowledged.json", "native-proof/run.started.json",
         "native-proof/run.acknowledged.json")
PRE_NATIVE_FILES = FILES[:5]
FAILED_BUILD_FILES = FILES[:4]
JOB = re.compile(r"hirewiz-doc-six-[a-f0-9]{12}\Z")
# Run 41603613130 ended before acceptance/transition markers, after both V4
# executions finished. Only this complete immutable artifact has that history.
EXPIRED_SOURCE_ARTIFACT = "13215934494"
EXPIRED_SOURCE_MANIFEST = "af0f7798e650c5e4c83055bd9b8436e64d620c0cbe32fc93339d76e322699ec0"
EXPIRED_SOURCE_FILES = (
    *FILES[:7],
    *(f"native-proof/{mode}.{phase}.{state}.json" for mode in ("inventory", "corpus")
      for phase in ("create", "run") for state in ("started", "acknowledged")),
)
EXPIRED_SOURCE_PARENT = "sha256:562127e194be4479be9f52756dcd21830b6e64b8b250d39237643ead2c453e36"
# Only nonsecret native identifiers and digests from the exact archived run.
# These let stock maintenance re-read its evidence after GitHub artifact expiry.
EXPIRED_SOURCE_BUILD = "94b2dd9a-fc67-4e09-bc6c-e47486feaf81"
EXPIRED_SOURCE_NONCE = "3aa979140eff45ba9c439e570652e3c4"
EXPIRED_SOURCE_IMAGE = "sha256:167e0a559f68f2140cbaae0f4cc865057e9b738a8163895252ab4c20435ca384"
EXPIRED_SOURCE_BUILD_IDENTITY = "79aff75bbfd6601c351d205a8da2d29c72f4a89aea919faed8d0895a75a77036"
EXPIRED_SOURCE_NATIVE = {
    "inventory": {
        "create": "3025fd3b-7c2b-40d8-8db1-e3b43e70ebf7",
        "run": "a59464a9-400a-47b3-accd-5c04d50b1e8b",
        "request": "8e4dc03a8cb3239b5e1f73a13594ef61cf1d8dbc5c0fe6fcddbac3bc1c8763a5",
        "job_uid": "67128984-2268-4283-9c91-9af6ce7eea97",
        "execution_uid": "9f27da71-d108-4e8d-b196-2ccbe8661af0",
        "receipt": "ebc8a725365edd5966dc94d9c84f4f0a24a6e3deffcef7d67c330f08df712bf7",
    },
    "corpus": {
        "create": "e48b02be-57d6-447f-9bc0-189e8a016eef",
        "run": "52ca3579-a707-4f3b-bf8c-de1879950692",
        "request": "af4de20d2db6c2cec0dbc7999d71ad27b56d57d04df8bdc1e2e82142600a9fe7",
        "job_uid": "8c94709f-b7f2-4cd6-9757-cfdffec2843e",
        "execution_uid": "93218e5f-a4db-4acc-b818-ba2260448eb4",
        "receipt": "f9f2a69d60ea1e62f1092f9ee4f9073d7cc8ea997dda295c33474de5cd0e34ad",
    },
}
EXPIRED_SOURCE_DEFINITIONS_ISSUED = datetime(2026, 11, 3, 6, 27, 52, tzinfo=UTC)

# Workflow 44263912800, attempt 1. This exact source V4 inventory failed
# before corpus creation. Its journal can only account for a new V5 attempt.
FAILED_V4_ARTIFACT = "14410380686"
FAILED_V4_MANIFEST = "3c3a0826961dd0d94d18febd2cf0047cdb1847a67eac340c99c9376e7d791b2a"
FAILED_V4_FILES = (
    *FILES[:7],
    *(f"native-proof/inventory.{phase}.{state}.json" for phase in ("create", "run")
      for state in ("started", "acknowledged")),
)
FAILED_V4_BUILD = "26339580-5a9d-4377-8ce3-08339a819738"
FAILED_V4_SOURCE = "ade1d75633df5e5bb52ac222ed7252dce7d84d57"
FAILED_V4_IMAGE = "sha256:c817ee28254bd2d0e02a3bf75d8f657d35370f3cd489ea3261899c0854965402"
FAILED_V4_NONCE = "1836f3de1d394efabfff9c453735842c"
FAILED_V4_JOB = "hirewiz-doc-six-47def6d5b9f1"
FAILED_V4_JOB_UID = "49ff9e60-4694-4e84-bb5a-5a6ca54c6f98"
FAILED_V4_EXECUTION = "hirewiz-doc-six-47def6d5b9f1-685mg"
FAILED_V4_EXECUTION_UID = "551b52ec-7659-49a4-b72c-5c151b638986"
FAILED_V4_COMPLETED = "2026-11-18T08:15:25.286940Z"
FAILED_V4_RECEIPT = "6ad24eba9a6dcd299d77e61526d3e1a9b6e60c40ff8312e57c3eb0b765ef512a"
FAILED_V4_SERVING = {
    "hirewiz-document-inspector": ("18", "hirewiz-document-inspector-d-32d98b931d16-worker"),
    "ai-resume-parser": ("379", "ai-resume-parser-neonfree-20261115"),
    "hirewiz-analysis-worker": ("90", "hirewiz-analysis-worker-neonfree-20261115"),
    "hirewiz-resume-coordinator": ("50", "hirewiz-resume-coordinator-neonfree-20261115"),
}


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def read(path: Path, build: Any) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        build.need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                   and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= build.MAX_OUTPUT,
                   "document_refresh_recovery_file_refused")
        raw = stream.read(build.MAX_OUTPUT + 1)
    build.need(0 < len(raw) <= build.MAX_OUTPUT, "document_refresh_recovery_file_refused")
    return raw


def private(path: Path, build: Any) -> None:
    info = path.lstat()
    build.need(path.is_absolute() and path.resolve() == path and stat.S_ISDIR(info.st_mode)
               and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
               "document_refresh_recovery_directory_refused")


def snapshot(path: Path, build: Any) -> dict[str, bytes]:
    private(path, build)
    build.need(not os.path.lexists(path / "transition") and not os.path.lexists(path / "result.json"),
               "document_refresh_recovery_transition_or_result_present")
    build.need({entry.name for entry in path.iterdir()} <=
               {name.split("/")[0] for name in FILES} | {"terminal-recoveries"},
               "document_refresh_recovery_unrecognized_journal")
    private(path / "native-proof", build)
    build.need({entry.name for entry in (path / "native-proof").iterdir()} ==
               {name.split("/")[1] for name in FILES if name.startswith("native-proof/")},
               "document_refresh_recovery_unknown_native_marker")
    return {name: read(path / name, build) for name in FILES}


def manifest(files: dict[str, bytes]) -> str:
    return sha(canonical({name: sha(raw) for name, raw in files.items()}))


def expired_source_snapshot(path: Path, build: Any) -> dict[str, bytes]:
    private(path, build)
    native = path / "native-proof"
    private(native, build)
    build.need({entry.name for entry in path.iterdir()} ==
        {name.split("/")[0] for name in EXPIRED_SOURCE_FILES}
        and {entry.name for entry in native.iterdir()} ==
        {name.split("/")[1] for name in EXPIRED_SOURCE_FILES if name.startswith("native-proof/")},
        "document_refresh_expired_source_history_changed")
    files = {name: read(path / name, build) for name in EXPIRED_SOURCE_FILES}
    build.need(manifest(files) == EXPIRED_SOURCE_MANIFEST, "document_refresh_expired_source_history_changed")
    return files


def failed_v4_snapshot(path: Path, build: Any) -> dict[str, bytes]:
    private(path, build)
    native = path / "native-proof"
    private(native, build)
    build.need({entry.name for entry in path.iterdir()} == {name.split("/")[0] for name in FAILED_V4_FILES}
               and {entry.name for entry in native.iterdir()} == {name.split("/")[1]
                   for name in FAILED_V4_FILES if name.startswith("native-proof/")},
               "document_refresh_failed_v4_journal_changed")
    files = {name: read(path / name, build) for name in FAILED_V4_FILES}
    build.need(manifest(files) == FAILED_V4_MANIFEST, "document_refresh_failed_v4_manifest_changed")
    return files


def _require_job_absent(clients, name, build, *, unverified, exists):
    """One exact Job GET; only native not-found proves expected absence."""
    from infra.gcp import schema27_forward_diagnostics as diagnostics

    try:
        clients.job(name)
    except clients.errors.HttpError as error:
        build.need(type(error.status_code) is int and error.status_code == 404, unverified)
    except diagnostics.ForwardDenied as error:
        if not (type(error) is diagnostics.ForwardDenied
                and error.code == "schema27_forward_read_failed"
                and error.operation == "run_job_read"
                and type(error.http_status) is int and error.http_status == 404
                and error.exception_class == "HttpNotFoundError"):
            raise
    else:
        raise build.RefreshDenied(exists)


def verify_failed_v4(files: dict[str, bytes], clients: Any, probe: Any, build: Any) -> dict[str, Any]:
    """Read the failed V4 Job and its receipt without conferring acceptance."""
    build.need(set(files) == set(FAILED_V4_FILES) and manifest(files) == FAILED_V4_MANIFEST,
               "document_refresh_failed_v4_manifest_changed")
    identity = build.decode(files["native-proof/binding.json"])["build_identity"]
    image = build.REPOSITORY + "@" + FAILED_V4_IMAGE
    build.need(build.decode(files["native-proof/binding.json"]) == {
        "version": 4, "image": image, "build_identity": identity}
        and identity == {**build.decode(files["native-build-identity.json"]),
                         "local_native_proof_sha256": sha(files["local-native-proof.json"])}
        and identity["immutable_image"] == image and identity["build_id"] == FAILED_V4_BUILD
        and identity["source_commit"] == FAILED_V4_SOURCE and identity["nonce"] == FAILED_V4_NONCE,
        "document_refresh_failed_v4_binding_changed")
    module = build.infra("document_source_release")
    read_only_release = getattr(clients, "read_only_release", False)
    source = module.SourceProbe(identity, root=build.ROOT, serving_read=True, read_only_release=read_only_release)
    build.need(source.build_identity(read_only_release=read_only_release, build_id=FAILED_V4_BUILD,
                                    nonce=FAILED_V4_NONCE, image=image) == identity,
               "document_refresh_failed_v4_build_changed")
    handles = source.handles(identity)
    inventory_nonce = handles["inventory"]["nonce"]
    wanted = source.desired(image, inventory_nonce, "inventory")
    job_name = probe.PARENT + "/jobs/" + FAILED_V4_JOB
    prefix = "native-proof/inventory"
    build.need(wanted["name"] == job_name and build.decode(files[prefix + ".create.started.json"]) == {
        "body_sha256": sha(canonical(wanted)), "automatic_replay": False},
        "document_refresh_failed_v4_job_intent_changed")
    created = probe.operation_result(clients, build.decode(files[prefix + ".create.acknowledged.json"]), "Job")
    job = clients.job(job_name)
    source.validate_job(job, {"mode": "inventory", "job_nonce": inventory_nonce, "image": image})
    run_mark = build.decode(files[prefix + ".run.started.json"])
    build.need(created is not None and created.get("name") == job_name and created.get("uid") == FAILED_V4_JOB_UID
               and job.get("uid") == FAILED_V4_JOB_UID and run_mark.get("name") == job_name
               and run_mark.get("uid") == FAILED_V4_JOB_UID
               and type(run_mark.get("etag")) is str and bool(run_mark["etag"])
               and run_mark.get("automatic_replay") is False,
               "document_refresh_failed_v4_job_changed")
    run_name = build.decode(files[prefix + ".run.acknowledged.json"])["name"]
    operation = clients.operation(run_name)
    metadata = operation.get("metadata", {})
    execution_name = job_name + "/executions/" + FAILED_V4_EXECUTION
    latest = job.get("latestCreatedExecution", {})
    build.need(operation.get("name") == run_name and operation.get("done") is True
        and not operation.get("response") and type(operation.get("error", {}).get("code")) is int
        and operation["error"]["code"] == 10
        and metadata.get("@type") == "type.googleapis.com/google.cloud.run.v2.Execution"
        and probe.integer(job.get("executionCount"), 1)
        and latest.get("name") in (execution_name, FAILED_V4_EXECUTION)
        and latest.get("completionStatus") == "EXECUTION_FAILED", "document_refresh_failed_v4_run_unverified")
    execution = clients.execution(execution_name)
    for row in (metadata, execution):
        completed = [condition for condition in row.get("conditions", []) if condition.get("type") == "Completed"]
        build.need(row.get("name") == execution_name and row.get("uid") == FAILED_V4_EXECUTION_UID
            and row.get("completionTime") == FAILED_V4_COMPLETED and row.get("reconciling", False) is False
            and probe.integer(row.get("taskCount"), 1) and probe.integer(row.get("failedCount"), 1)
            and all(probe.integer(row.get(key, 0), 0) for key in (
                "succeededCount", "runningCount", "cancelledCount", "retriedCount"))
            and len(completed) == 1 and completed[0].get("state") == "CONDITION_FAILED"
            and completed[0].get("executionReason") == "NON_ZERO_EXIT_CODE"
            and probe.task_matches(row.get("template"), wanted["template"]["template"]),
            "document_refresh_failed_v4_execution_changed")
    receipt = module.corpus.native_payload(clients, job, execution, "inventory", event=module.payload.INVENTORY_EVENT)
    diagnostic = receipt.get("identity_preflight", {}).get("diagnostic", {})
    build.need(sha(canonical(receipt)) == FAILED_V4_RECEIPT
        and receipt.get("failure_stage") == "identity_preflight" and receipt.get("all_required_passed") is False
        and receipt.get("identity_preflight", {}).get("passed") is False
        and receipt.get("identity_preflight", {}).get("cleanup_passed") is False
        and diagnostic.get("launcher") == "returned" and diagnostic.get("launcher_code") == 0
        and diagnostic.get("cleanup") == "unexpected_exit" and diagnostic.get("cleanup_code") == 1
        and diagnostic.get("failure_phase") == "cleanup"
        and all(item.get("attempted") is False and item.get("passed") is False for item in receipt.get("cases", [])),
        "document_refresh_failed_v4_receipt_changed")
    corpus_name = probe.PARENT + "/jobs/hirewiz-doc-six-" + handles["corpus"]["nonce"][:12]
    _require_job_absent(clients, corpus_name, build,
        unverified="document_refresh_failed_v4_corpus_absence_unverified",
        exists="document_refresh_failed_v4_corpus_exists")
    build.need(clients.job(job_name) == job, "document_refresh_failed_v4_job_changed")
    return {"workflow_run": "44263912800", "workflow_attempt": 1, "artifact": FAILED_V4_ARTIFACT,
        "manifest_sha256": FAILED_V4_MANIFEST, "source": FAILED_V4_SOURCE, "build_id": FAILED_V4_BUILD,
        "image": image, "failed_job": job_name, "job_uid": FAILED_V4_JOB_UID,
        "failed_execution": execution_name, "execution_uid": FAILED_V4_EXECUTION_UID,
        "failure_payload_sha256": FAILED_V4_RECEIPT, "corpus_absent": True, "transition_intent_present": False,
        "native_acceptance": False, "failed_job_replayed": False, "promotion_performed": False}


def verify_failed_v4_serving(clients: Any, probe: Any, build: Any) -> None:
    for name, (generation, revision) in FAILED_V4_SERVING.items():
        resource = probe.PARENT + "/services/" + name
        service = clients.service(resource)
        traffic = service.get("trafficStatuses", [])
        serving = [item for item in traffic if not probe.integer(item.get("percent", 0), 0)]
        build.need(service.get("name") == resource and str(service.get("generation")) == generation
            and str(service.get("observedGeneration")) == generation
            and service.get("latestCreatedRevision") in (revision, resource + "/revisions/" + revision)
            and service.get("latestReadyRevision") in (revision, resource + "/revisions/" + revision)
            and len(serving) == 1 and probe.integer(serving[0].get("percent"), 100)
            and serving[0].get("revision") in (revision, resource + "/revisions/" + revision),
            "document_refresh_failed_v4_serving_predecessor_changed")


def verify_expired_source_history(files: dict[str, bytes] | None, clients: Any, probe: Any,
                                  build: Any) -> tuple[str, set[str]]:
    """Re-read completed, expired synthetic work. It cannot be accepted or replayed."""
    read_only_release = getattr(clients, "read_only_release", False)
    if files is None:
        image = build.REPOSITORY + "@" + EXPIRED_SOURCE_IMAGE
        verify = build.verify_current_build_release if read_only_release else build.verify_current_build
        identity = verify(EXPIRED_SOURCE_BUILD, EXPIRED_SOURCE_NONCE, image)
        build.need(sha(canonical(identity)) == EXPIRED_SOURCE_BUILD_IDENTITY,
                   "document_refresh_expired_source_history_binding_changed")
    else:
        build.need(manifest(files) == EXPIRED_SOURCE_MANIFEST, "document_refresh_expired_source_history_changed")
        binding = build.decode(files["native-proof/binding.json"])
        identity, image = binding["build_identity"], binding["image"]
        build.need(binding == {"version": 4, "image": image, "build_identity": identity}
            and identity["immutable_image"] == image
            and identity["local_native_proof_sha256"] == sha(files["local-native-proof.json"]),
            "document_refresh_expired_source_history_binding_changed")
    source = build.infra("document_source_release").SourceProbe(
        identity, root=build.ROOT, serving_read=True, read_only_release=read_only_release)
    if files is not None:
        source.build_identity(read_only_release=read_only_release, build_id=identity["build_id"],
                              nonce=identity["nonce"], image=image)
    observed = {}
    for mode, handle in source.handles(identity).items():
        prefix = f"native-proof/{mode}"
        pin = EXPIRED_SOURCE_NATIVE[mode]
        acknowledgments = ({phase: {"name": probe.PARENT + "/operations/" + pin[phase]} for phase in ("create", "run")}
            if files is None else {phase: build.decode(files[f"{prefix}.{phase}.acknowledged.json"])
                                   for phase in ("create", "run")})
        created = probe.operation_result(clients, acknowledgments["create"], "Job")
        started = probe.operation_result(clients, acknowledgments["run"], "Execution")
        build.need(created is not None and started is not None, "document_refresh_expired_source_history_pending")
        wanted = source.desired(image, handle["nonce"], mode)
        job = clients.job(wanted["name"])
        plan = {"image": image, "job_nonce": handle["nonce"], "mode": mode}
        source.validate_job(job, plan)
        execution = clients.execution(probe.execution_reference(job, job["latestCreatedExecution"]["name"]))
        source.validate_execution(execution, job, plan)
        request_hash = sha(canonical(wanted))
        if files is None:
            build.need(request_hash == pin["request"] and job["uid"] == pin["job_uid"]
                and execution["uid"] == pin["execution_uid"], "document_refresh_expired_source_history_native_changed")
        else:
            run = build.decode(files[prefix + ".run.started.json"])
            build.need(build.decode(files[prefix + ".create.started.json"]) == {
                "body_sha256": request_hash, "automatic_replay": False}
                and run == {"name": job["name"], "uid": job["uid"], "etag": run["etag"], "automatic_replay": False},
                "document_refresh_expired_source_history_native_changed")
        build.need(created.get("name") == job["name"] and created.get("uid") == job["uid"]
            and started.get("name") == execution["name"] and started.get("uid") == execution["uid"],
            "document_refresh_expired_source_history_native_changed")
        observed[mode] = job
    # The existing V4 receipt parser validates exact synthetic events and all 17
    # cases. Unlike current acceptance, this check requires historical expiry.
    _, _, inventory, receipt, stamp = source._verified_evidence(clients)
    build.need(datetime.now(UTC) - stamp >= build.AGE_LIMIT
        and all(clients.job(job["name"]) == job for job in observed.values()),
        "document_refresh_expired_source_history_native_changed")
    if files is None:
        build.need(stamp == EXPIRED_SOURCE_DEFINITIONS_ISSUED
            and source.sha(inventory) == EXPIRED_SOURCE_NATIVE["inventory"]["receipt"]
            and source.sha(receipt) == EXPIRED_SOURCE_NATIVE["corpus"]["receipt"],
            "document_refresh_expired_source_history_receipts_changed")
    return image, {job["name"].rsplit("/", 1)[-1] for job in observed.values()}


def retain(files: dict[str, bytes], target: Path) -> None:
    target.mkdir(mode=0o700)
    if any(name.startswith("native-proof/") for name in files):
        (target / "native-proof").mkdir(mode=0o700)
    for name, raw in files.items():
        fd = os.open(target / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())


def pre_native_snapshot(path: Path, build: Any, *, history_root: bool = False) -> dict[str, bytes]:
    """Only a fully acknowledged Build stopped before local/native proof."""
    private(path, build)
    names = {entry.name for entry in path.iterdir()}
    selected = FAILED_BUILD_FILES if names - {"pre-native-reconciliations"} == set(FAILED_BUILD_FILES) else PRE_NATIVE_FILES
    allowed = set(selected)
    build.need(names == allowed or history_root and names == allowed | {"pre-native-reconciliations"},
               "document_refresh_pre_native_shape_changed")
    return {name: read(path / name, build) for name in selected}


def pre_native_reconciliations(path: Path, build: Any) -> list[tuple[str, dict[str, bytes], dict[str, Any]]]:
    """Read a successor's retained Build-only dispositions without trusting them."""
    root = path / "pre-native-reconciliations"
    if not os.path.lexists(root):
        return []
    private(root, build)
    entries = list(root.iterdir())
    build.need(0 < len(entries) <= 3, "document_refresh_pre_native_reconciliation_shape_changed")
    found = []
    for entry in entries:
        build.need(re.fullmatch(r"[a-f0-9]{32}", entry.name) is not None,
                   "document_refresh_pre_native_reconciliation_shape_changed")
        private(entry, build)
        build.need({child.name for child in entry.iterdir()} == {"original", "reconciliation.json"},
                   "document_refresh_pre_native_reconciliation_shape_changed")
        original = pre_native_snapshot(entry / "original", build)
        receipt = build.decode(read(entry / "reconciliation.json", build))
        build.need(type(receipt) is dict, "document_refresh_pre_native_reconciliation_changed")
        found.append((entry.name, original, receipt))
    return found


def verify_pre_native_history(
    rows: list[tuple[dict[str, bytes], Path]],
    receipts: list[tuple[str, str, dict[str, bytes], dict[str, Any]]],
    clients: Any, probe: Any, build: Any,
) -> tuple[list[tuple[dict[str, Any], dict[str, bytes], Path]], list[dict[str, Any]], set[str]]:
    """Prove each Build and receipt, then leave only unconsumed roots open."""
    by_nonce: dict[str, tuple[dict[str, Any], dict[str, bytes], Path]] = {}
    verified: list[dict[str, Any]] = []
    for files, path in rows:
        fact = verify_pre_native(files, clients, probe, build)
        nonce = fact["nonce"]
        build.need(nonce not in by_nonce, "document_refresh_pre_native_duplicate_history")
        by_nonce[nonce] = (fact, files, path)
        verified.append(fact)
    consumed: dict[str, str] = {}
    used_nonces = set(by_nonce)
    for successor, prior, original, receipt in receipts:
        build.need(type(successor) is str and re.fullmatch(r"[a-f0-9]{32}", successor)
                   and prior != successor and prior not in consumed,
                   "document_refresh_pre_native_reconciliation_changed")
        if prior in by_nonce:
            fact, saved, _ = by_nonce[prior]
            build.need(original == saved, "document_refresh_pre_native_original_changed")
        else:
            # Older artifact may have aged out of the bounded history. Its
            # retained original still needs the same native Build/Job proof.
            fact = verify_pre_native(original, clients, probe, build)
            verified.append(fact)
        status = ("pre_native_failed_build_reconciled_no_image" if fact.get("failed_pre_image_build")
                  else "pre_native_candidate_abandoned_not_acceptance")
        build.need(fact["nonce"] == prior and receipt == {**fact, "version": 1,
            "status": status, "successor_nonce": successor,
            "old_build_replayed": False, "native_acceptance": False, "promotion_performed": False},
            "document_refresh_pre_native_reconciliation_changed")
        consumed[prior] = successor
        used_nonces.update((prior, successor))
    for origin in consumed:
        seen = set()
        cursor = origin
        while cursor in consumed:
            build.need(cursor not in seen, "document_refresh_pre_native_reconciliation_cycle")
            seen.add(cursor)
            cursor = consumed[cursor]
    open_rows = [row for nonce, row in by_nonce.items() if nonce not in consumed]
    return open_rows, verified, used_nonces


def completed_serving_v3(binding: Any, accepted: Any, transition_accepted: Any,
                         complete: Any, result: Any, build: Any) -> None:
    """Recognize a completed V3 receipt only as consumed-history identity."""
    candidate = build.infra("document_candidate_release")
    profile = candidate.profile
    identity: Any = binding.get("build_identity") if type(binding) is dict else None
    keys = {"version", "kind", "nonce", "build_id", "build_resource", "builder_service_account",
            "source_bucket", "source_object", "source_generation", "source_archive_sha256",
            "refresh_dockerfile_sha256", "fixed_renderer_base", "immutable_image", "policy_sha256",
            "source_sha256"}
    completed_keys = {"status", "image", "prior_image", "native_acceptance_sha256",
                      "all_three_caller_pins_verified", "admission_restored", "synchronous_callers_drained",
                      "current_native_proof_retained", "automatic_replay"}
    added_keys = {"definition_expires_at", "renderer_contract_version", "required_case_count",
                  "renderer_parent", "prior_evidence_retained", "fresh_v2_upgraded"}
    build.need(type(binding) is dict and set(binding) == {"version", "image", "build_identity"}
               and type(binding["version"]) is int and binding["version"] == 3
               and type(identity) is dict and set(identity) == keys
               and type(accepted) is dict and set(accepted) == set(candidate.prior.NativeAcceptance.__dataclass_fields__)
               and transition_accepted == accepted
               and type(complete) is dict and set(complete) == completed_keys
               and type(result) is dict and set(result) == completed_keys | added_keys,
               "document_refresh_prior_completed_v3_receipt_changed")
    nonce = identity["nonce"]
    image = binding["image"]
    build.need(type(nonce) is str and re.fullmatch(r"[a-f0-9]{32}", nonce)
               and type(image) is str and candidate.prior.IMAGE.fullmatch(image)
               and type(identity["version"]) is int and identity["version"] == 1
               and identity["kind"] == "native_cloud_build"
               and identity["immutable_image"] == image and identity["fixed_renderer_base"] == profile.IMAGE
               and identity["builder_service_account"] == build.BUILDER
               and identity["source_bucket"] == build.PROJECT + "_cloudbuild"
               and identity["source_object"] == "hirewiz-document-refresh-source/" + nonce + "/source.tar.gz"
               and type(identity["source_generation"]) is str
               and re.fullmatch(r"[1-9][0-9]{0,19}", identity["source_generation"])
               and type(identity["source_archive_sha256"]) is str
               and re.fullmatch(r"[a-f0-9]{64}", identity["source_archive_sha256"])
               and identity["policy_sha256"] == candidate.POLICY
               and identity["refresh_dockerfile_sha256"] == profile.REFRESH_SHA256
               and identity["source_sha256"] == build.infra("document_source_candidate").frozen_v3(build.ROOT)[1]["source_sha256"]
               and accepted["image"] == complete["image"] == result["image"] == image
               and accepted["build_id"] == identity["build_id"]
               and accepted["build_resource"] == identity["build_resource"]
               and identity["build_resource"] == candidate.prior.PARENT + "/builds/" + identity["build_id"]
               and accepted["source_archive_sha256"] == identity["source_archive_sha256"]
               and accepted["refresh_dockerfile_sha256"] == identity["refresh_dockerfile_sha256"]
               and accepted["source_sha256"] == identity["source_sha256"]
               and accepted["job_name"] == candidate.prior.PARENT + "/jobs/hirewiz-doc-six-" + nonce[:12]
               and accepted["probe_sha256"] == sha(candidate.candidate.rendered_payload(image).encode())
               and accepted["policy_sha256"] == candidate.POLICY
               and accepted["font_manifest_sha256"] == profile.FONT
               and accepted["renderer_version"] == profile.RENDERER
               and type(accepted["contract_version"]) is int and accepted["contract_version"] == 3
               and type(accepted["required_case_count"]) is int and accepted["required_case_count"] == 11
               and sha(canonical(accepted)) == complete["native_acceptance_sha256"]
               and all(result[key] == value for key, value in complete.items())
               and result["definition_expires_at"] == accepted["definition_expires_at"]
               and type(result["renderer_contract_version"]) is int and result["renderer_contract_version"] == 3
               and type(result["required_case_count"]) is int and result["required_case_count"] == 11
               and result["renderer_parent"] == profile.IMAGE
               and result["prior_evidence_retained"] is True
               and type(result["fresh_v2_upgraded"]) is bool
               and complete["status"] == "document_refresh_serving"
               and type(complete["prior_image"]) is str and candidate.prior.IMAGE.fullmatch(complete["prior_image"])
               and complete["prior_image"] != image
               and complete["admission_restored"] is True
               and complete["all_three_caller_pins_verified"] is True
               and complete["synchronous_callers_drained"] is False
               and complete["current_native_proof_retained"] is True
               and complete["automatic_replay"] is False,
               "document_refresh_prior_completed_v3_receipt_changed")


def completed_serving_source(run, binding, accepted, transition_accepted, complete, result, build, *, version=4):
    """Source-profile history is identity only; current authority is reread later."""
    source_release = build.infra("document_source_release")
    identity: Any = binding.get("build_identity") if type(binding) is dict else None
    build.need(type(binding) is dict and set(binding) == {"version", "image", "build_identity"}
               and type(binding["version"]) is int and binding["version"] == version,
               "document_refresh_prior_completed_source_receipt_changed")
    probe = source_release.SourceProbe(identity, root=build.ROOT, serving_read=True)
    build.need(version == 4 or version == 5 and probe.CONTRACT_VERSION == version,
               "document_refresh_prior_completed_source_receipt_changed")
    actual = build.verify_native_build(identity)
    build.need(all(identity[key] == value for key, value in actual.items())
               and sha(read(run / "local-native-proof.json", build)) == identity["local_native_proof_sha256"],
               "document_refresh_prior_completed_source_build_changed")
    complete_keys = {"status", "image", "prior_image", "native_acceptance_sha256", "all_three_caller_pins_verified",
        "admission_restored", "synchronous_callers_drained", "current_native_proof_retained", "automatic_replay"}
    added = {"source_commit", "renderer_contract_version", "required_case_count", "definition_expires_at",
             "prior_evidence_retained", "prior_jobs_retained"}
    image = identity["immutable_image"]
    build.need(type(accepted) is dict and set(accepted) == set(source_release.prior.NativeAcceptance.__dataclass_fields__)
        and transition_accepted == accepted and type(complete) is dict and set(complete) == complete_keys
        and type(result) is dict and set(result) == complete_keys | added
        and accepted["image"] == complete["image"] == binding["image"] == image
        and accepted["build_id"] == identity["build_id"] and accepted["build_resource"] == identity["build_resource"]
        and accepted["source_archive_sha256"] == identity["source_archive_sha256"]
        and accepted["refresh_dockerfile_sha256"] == identity["refresh_dockerfile_sha256"]
        and accepted["source_sha256"] == probe.source.sources and accepted["policy_sha256"] == probe.POLICY
        and accepted["renderer_version"] == probe.profile.RENDERER and accepted["font_manifest_sha256"] == probe.profile.FONT
        and type(accepted["contract_version"]) is int and accepted["contract_version"] == version
        and type(accepted["required_case_count"]) is int and accepted["required_case_count"] == 17
        and accepted["job_name"] == source_release.prior.PARENT + "/jobs/hirewiz-doc-six-" + identity["nonce"][:12]
        and accepted["probe_sha256"] == sha(probe._rendered(image).encode())
        and sha(canonical(accepted)) == complete["native_acceptance_sha256"]
        and complete["status"] == "document_refresh_serving" and complete["admission_restored"] is True
        and complete["all_three_caller_pins_verified"] is True and complete["synchronous_callers_drained"] is False
        and complete["current_native_proof_retained"] is True and complete["automatic_replay"] is False
        and all(result[key] == value for key, value in complete.items())
        and result["source_commit"] == identity["source_commit"]
        and result["renderer_contract_version"] == version and type(result["renderer_contract_version"]) is int
        and result["required_case_count"] == 17 and type(result["required_case_count"]) is int
        and result["definition_expires_at"] == accepted["definition_expires_at"]
        and result["prior_evidence_retained"] is True and result["prior_jobs_retained"] is True,
        "document_refresh_prior_completed_source_receipt_changed")
    intent = build.decode(read(run / "native-proof/transition.started.json", build))
    build.need(set(intent) == {"build_identity_sha256", "transition_journal", "automatic_replay", "unknown_outcome"}
        and intent["build_identity_sha256"] == sha(canonical(identity))
        and type(intent["transition_journal"]) is str and Path(intent["transition_journal"]).is_absolute()
        and Path(intent["transition_journal"]).name == "transition" and intent["automatic_replay"] is False
        and intent["unknown_outcome"] == "read_only_reconcile_exact_transition_only",
        "document_refresh_prior_completed_source_intent_changed")


def completed_serving(run: Path, result: dict[str, Any], expected_journal: Path,
                      build: Any, probe: Any, *, allow_v3: bool = False) -> None:
    """The retained serving artifact is identity evidence, never fresh acceptance."""
    private(run, build)
    native = run / "native-proof"
    transition = run / "transition"
    build.need(native == expected_journal and native.resolve() == native,
               "document_rescue_prior_completed_journal_changed")
    for directory in (native, transition):
        private(directory, build)
    binding = build.decode(read(native / "binding.json", build))
    accepted = build.decode(read(native / "acceptance.json", build))
    transition_accepted = build.decode(read(transition / "native-acceptance.json", build))
    complete = build.decode(read(transition / "complete.json", build))
    if type(binding) is dict and binding.get("version") == 4:
        build.need(allow_v3 and not os.path.lexists(run / "prior-native-retirement"),
                   "document_refresh_prior_completed_source_receipt_changed")
        completed_serving_source(run, binding, accepted, transition_accepted, complete, result, build)
        return
    if type(binding) is dict and binding.get("version") == 5:
        build.need(allow_v3 and not os.path.lexists(run / "prior-native-retirement"),
                   "document_refresh_prior_completed_source_receipt_changed")
        completed_serving_source(run, binding, accepted, transition_accepted, complete, result, build, version=5)
        return
    if type(binding) is dict and binding.get("version") == 3:
        build.need(allow_v3 and not os.path.lexists(run / "prior-native-retirement"),
                   "document_refresh_prior_completed_v3_receipt_changed")
        completed_serving_v3(binding, accepted, transition_accepted, complete, result, build)
        return
    prior = run / "prior-native-retirement"
    private(prior, build)
    cleanup = build.decode(read(prior / "cleanup.json", build))
    identity: Any = binding.get("build_identity") if type(binding) is dict else None
    build.need(type(identity) is dict and set(binding) == {"image", "build_identity", "probe_sha256"}
               and type(accepted) is dict and set(accepted) == set(probe.NativeAcceptance.__dataclass_fields__)
               and transition_accepted == accepted and type(complete) is dict
               and type(cleanup) is dict and type(result) is dict,
               "document_rescue_prior_completed_receipt_changed")
    nonce = identity.get("nonce")
    build.need(type(nonce) is str and re.fullmatch(r"[a-f0-9]{32}", nonce)
               and identity.get("kind") == "native_cloud_build"
               and binding["image"] == accepted["image"] == complete.get("image") == result.get("image")
               and binding["probe_sha256"] == accepted["probe_sha256"]
               and identity.get("immutable_image") == binding["image"]
               and identity.get("build_id") == accepted["build_id"]
               and accepted["job_name"] == probe.PARENT + "/jobs/hirewiz-doc-six-" + nonce[:12]
               and accepted["policy_sha256"] == probe.POLICY
               and type(accepted["contract_version"]) is int and accepted["contract_version"] == 2
               and type(accepted["required_case_count"]) is int and accepted["required_case_count"] == 10
               and sha(canonical(accepted)) == result.get("native_acceptance_sha256") == complete.get("native_acceptance_sha256")
               and result.get("definition_expires_at") == accepted["definition_expires_at"]
               and result.get("prior_cleanup") == cleanup and cleanup.get("owned_resources_absent") is True
               and set(result) == set(complete) | {"definition_expires_at", "prior_cleanup"}
               and all(result[key] == value for key, value in complete.items())
               and complete.get("status") == "document_refresh_serving"
               and complete.get("admission_restored") is True
               and complete.get("all_three_caller_pins_verified") is True
               and complete.get("current_native_proof_retained") is True
               and complete.get("automatic_replay") is False,
               "document_rescue_prior_completed_receipt_changed")


# Exact five-file artifact of workflow 41065248592: successful Build, local
# renderer refusal, no proof or Job. This seal grants abandonment only. Native
# Build/archive and both Job absences are independently reread on every use.
SOURCE_PRE_NATIVE_MANIFEST = "26f318939b43ecea19e495b8cdb4094dd1a9f312c04bf1dbc0db40147ec2500e"


def verify_source_pre_native(files, values, clients, probe, build):
    profile = build.infra("document_source_candidate")
    identity = values["native-build-identity.json"]
    build.need(set(files) == set(PRE_NATIVE_FILES) and manifest(files) == SOURCE_PRE_NATIVE_MANIFEST
        and identity.get("kind") == profile.LEGACY_KIND
        and identity.get("source_commit") == "41c57ffb3de9b4553f18c87121b35d4186b7333c"
        and identity.get("policy_sha256") == profile.LEGACY_POLICY_SHA256
        and identity.get("qualification_sha256") == "949cbfed439fb42474494d63ec0dcf0c570f6dd99c02070ddcc6095d1aa1389a",
        "document_refresh_source_pre_native_artifact_changed")
    nonce = identity["nonce"]
    source = {"bucket": identity["source_bucket"], "object": identity["source_object"],
              "generation": identity["source_generation"]}
    request = build.full_source_build_request(nonce, source, source_revision=True,
        source_commit=identity["source_commit"], legacy_source=True)
    build.need(values["build-create-started.json"] == {"nonce": nonce, "automatic_replay": False,
        "request_sha256": sha(canonical(request))}, "document_refresh_source_pre_native_request_changed")
    actual = build.verify_current_build(identity["build_id"], nonce, identity["immutable_image"])
    build.need(actual == identity, "document_refresh_source_pre_native_build_changed")
    nonces = (nonce, hashlib.sha256(("inventory:" + nonce).encode()).hexdigest()[:32])
    jobs = [probe.PARENT + "/jobs/hirewiz-doc-six-" + value[:12] for value in nonces]
    for job in jobs:
        _require_job_absent(clients, job, build,
            unverified="document_refresh_pre_native_absence_unverified",
            exists="document_refresh_pre_native_job_exists_reconcile_only")
    return {"nonce": nonce, "build_id": identity["build_id"], "image": identity["immutable_image"],
        "manifest_sha256": manifest(files), "native_build_identity_sha256": sha(canonical(actual)),
        "absent_native_job": jobs[0], "absent_native_jobs": jobs, "native_job_http_status": 404,
        "historical_v1": False, "source_disposition": "retained_renderer_refusal_abandoned_not_acceptance"}


def verify_failed_pre_image_build(files: dict[str, bytes], build: Any) -> dict[str, Any]:
    """Fresh terminal pre-push failure; never manufacture an image identity."""
    build.need(set(files) == set(FAILED_BUILD_FILES), "document_refresh_failed_build_shape_changed")
    values = {name: build.decode(raw) for name, raw in files.items()}
    started, source = values["build-started.json"], values["source-upload-acknowledged.json"]
    acknowledgment = values["build-acknowledged.json"]
    build.need(type(started) is dict and type(source) is dict and type(acknowledgment) is dict,
               "document_refresh_failed_build_journal_changed")
    nonce, identity = started.get("nonce"), acknowledgment.get("build_id")
    build.need(type(nonce) is str and re.fullmatch(r"[a-f0-9]{32}", nonce)
        and type(identity) is str and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", identity)
        and set(source) == {"bucket", "object", "generation"}
        and source["bucket"] == build.PROJECT + "_cloudbuild"
        and source["object"] == "hirewiz-document-refresh-source/" + nonce + "/source.tar.gz"
        and type(source["generation"]) is str and re.fullmatch(r"[1-9][0-9]{0,19}", source["generation"]),
        "document_refresh_failed_build_journal_changed")
    encoded = base64.urlsafe_b64encode(identity.encode()).decode().rstrip("=")
    build.need(acknowledgment == {"nonce": nonce, "build_id": identity,
        "operation_name": "operations/build/" + build.PROJECT + "/" + encoded, "automatic_replay": False},
        "document_refresh_failed_build_ack_changed")
    http = build.native_http()
    try:
        actual = build.native_json(http, "GET", "https://cloudbuild.googleapis.com/v1/projects/"
            + build.PROJECT + "/locations/" + build.REGION + "/builds/" + identity)
        profile = build.infra("document_source_candidate")
        tags = actual.get("tags", []) if type(actual) is dict else []
        build.need(type(tags) is list and len(tags) == 4 and tags[0] == profile.DEFINITIONS_KIND
            and type(tags[1]) is str and re.fullmatch(r"[a-f0-9]{40}", tags[1])
            and type(tags[3]) is str and re.fullmatch(r"[a-f0-9]{64}", tags[3]),
            "document_refresh_failed_build_source_changed")
        parent = build.REPOSITORY + "@sha256:" + tags[3]
        request = build.source_definitions_build_request(nonce, source, tags[1], parent)
        recipe = profile.definition_recipe(parent, build.ROOT, source_commit=tags[1])
        recipe_sha = sha(recipe)
        archive_sha = started.get("source_archive_sha256")
        build.need(type(archive_sha) is str and re.fullmatch(r"[a-f0-9]{64}", archive_sha)
            and started == {"nonce": nonce, "recipe_sha256": recipe_sha,
                "source_archive_sha256": archive_sha, "automatic_replay": False,
                "unknown_outcome": "reconcile_exact_native_object_and_build_only"}
            and values["build-create-started.json"] == {"nonce": nonce, "automatic_replay": False,
                "request_sha256": sha(canonical(request))}, "document_refresh_failed_build_request_changed")
        steps = actual.get("steps", [])
        build.need(actual.get("id") == identity and actual.get("projectId") == build.PROJECT
            and actual.get("name") in {"projects/" + project + "/locations/" + build.REGION + "/builds/" + identity
                                      for project in (build.PROJECT, "157225724590")}
            and actual.get("status") == "FAILURE" and actual.get("serviceAccount") == request["serviceAccount"]
            and actual.get("source") == request["source"] and actual.get("tags") == request["tags"]
            and actual.get("images") == request["images"] and actual.get("timeout") == request["timeout"]
            and actual.get("options", {}).get("logging") == "CLOUD_LOGGING_ONLY"
            and not any(actual.get("options", {}).get(key) for key in ("env", "secretEnv", "volumes", "automapSubstitutions", "pool"))
            and not any(actual.get(key) for key in ("availableSecrets", "secrets", "substitutions", "automapSubstitutions"))
            and type(steps) is list and len(steps) == 2
            and all(step.get("name") == expected["name"] and step.get("args") == expected["args"]
                and step.get("dir", ".") in {"", "."}
                and not any(step.get(key) for key in ("env", "secretEnv", "volumes", "script", "entrypoint", "automapSubstitutions", "allowFailure", "allowExitCodes"))
                for step, expected in zip(steps, request["steps"], strict=True))
            and steps[0].get("status") == "FAILURE" and type(steps[0].get("exitCode")) is int
            and 1 <= steps[0]["exitCode"] <= 255 and steps[1].get("status") == "QUEUED"
            and not any(key in steps[1] for key in ("exitCode", "timing"))
            and not actual.get("results", {}).get("images"), "document_refresh_failed_build_not_terminal_pre_image")
        provenance = actual.get("sourceProvenance", {})
        key = "gs://" + source["bucket"] + "/" + source["object"] + "#" + source["generation"]
        hashes = provenance.get("fileHashes", {}).get(key, {}).get("fileHash", [])
        native_hashes = [row.get("value") for row in hashes if row.get("type") == "SHA256"]
        build.need(provenance.get("resolvedStorageSource") == source and len(native_hashes) == 1
            and type(native_hashes[0]) is str and len(native_hashes[0]) <= 128
            and base64.b64decode(native_hashes[0], altchars=b"-_", validate=True).hex() == archive_sha,
            "document_refresh_failed_build_archive_changed")
        raw = build.read_native_source(http, {"source_bucket": source["bucket"], "source_object": source["object"],
            "source_generation": source["generation"]})
        build.need(sha(raw) == archive_sha and build.archive_recipe(raw, recipe_sha) == archive_sha,
                   "document_refresh_failed_build_archive_changed")
    finally:
        http.close()
    return {"nonce": nonce, "build_id": identity, "failed_pre_image_build": True,
        "terminal_status": "FAILURE", "failed_step_exit_code": steps[0]["exitCode"],
        "manifest_sha256": manifest(files), "native_build_metadata_sha256": sha(canonical(actual)),
        "source_archive_sha256": archive_sha, "source_commit": tags[1],
        "original_flow_native_phase_reached": False, "image_produced": False,
        "expense_state": "unreconciled_provider_expense_retained"}


def verify_pre_native(files: dict[str, bytes], clients: Any, probe: Any, build: Any) -> dict[str, Any]:
    """Reconcile a terminal Build and absent Job; never accept its image."""
    if set(files) == set(FAILED_BUILD_FILES):
        return verify_failed_pre_image_build(files, build)
    values = {name: build.decode(raw) for name, raw in files.items()}
    identity = values["native-build-identity.json"]
    if type(identity) is dict and identity.get("kind") == build.infra("document_source_candidate").LEGACY_KIND:
        return verify_source_pre_native(files, values, clients, probe, build)
    keys = {"version", "kind", "nonce", "build_id", "build_resource", "builder_service_account",
            "source_bucket", "source_object", "source_generation", "source_archive_sha256",
            "refresh_dockerfile_sha256", "fixed_renderer_base", "immutable_image"}
    build.need(type(identity) is dict and set(identity) == keys
               and type(identity["version"]) is int and identity["version"] == 1
               and identity["kind"] == "native_cloud_build"
               and all(type(value) is str for key, value in identity.items() if key != "version")
               and re.fullmatch(r"[a-f0-9]{32}", identity["nonce"]),
               "document_refresh_pre_native_identity_changed")
    # Frozen V1 bytes may establish abandonment only. They never select weaker
    # acceptance for a new candidate; all current local/native gates still run.
    recipe_sha = identity["refresh_dockerfile_sha256"]
    if (identity["fixed_renderer_base"] == build.RENDERER_BASE
            and recipe_sha == sha((build.ROOT / "infra/document-processing/refresh.Dockerfile").read_bytes())):
        historical_v1 = False
    else:
        build.need(identity["fixed_renderer_base"] == probe.LEGACY_BASE_IMAGE
                   and recipe_sha == sha(probe.legacy_source("refresh.Dockerfile")),
                   "document_refresh_pre_native_recipe_changed")
        historical_v1 = True
    nonce = identity["nonce"]
    source = {"bucket": identity["source_bucket"], "object": identity["source_object"],
              "generation": identity["source_generation"]}
    encoded = base64.urlsafe_b64encode(identity["build_id"].encode()).decode().rstrip("=")
    build.need(values["source-upload-acknowledged.json"] == source
        and values["build-started.json"] == {"nonce": nonce, "recipe_sha256": recipe_sha,
            "source_archive_sha256": identity["source_archive_sha256"], "automatic_replay": False,
            "unknown_outcome": "reconcile_exact_native_object_and_build_only"}
        and values["build-create-started.json"] == {"nonce": nonce, "automatic_replay": False,
            "request_sha256": sha(canonical(build.build_request(nonce, source)))}
        and values["build-acknowledged.json"] == {"nonce": nonce, "build_id": identity["build_id"],
            "operation_name": "operations/build/" + build.PROJECT + "/" + encoded, "automatic_replay": False},
        "document_refresh_pre_native_ack_changed")
    arguments = {"historical_v1": True} if historical_v1 else {}
    actual = build.verify_current_build(identity["build_id"], nonce, identity["immutable_image"], **arguments)
    build.need(identity == {key: value for key, value in actual.items() if key != "source_sha256"},
               "document_refresh_pre_native_build_changed")
    job = probe.PARENT + "/jobs/hirewiz-doc-six-" + nonce[:12]
    _require_job_absent(clients, job, build,
        unverified="document_refresh_pre_native_absence_unverified",
        exists="document_refresh_pre_native_job_exists_reconcile_only")
    return {"nonce": nonce, "build_id": identity["build_id"], "image": identity["immutable_image"],
            "manifest_sha256": manifest(files), "native_build_identity_sha256": sha(canonical(actual)),
            "absent_native_job": job, "native_job_http_status": 404, "historical_v1": historical_v1}


def verify_failed(path: Path, files: dict[str, bytes], clients: Any, probe: Any, build: Any) -> dict[str, Any]:
    """Only the observed cleaned identity-preflight failure is recoverable."""
    values = {name: build.decode(raw) for name, raw in files.items()}
    binding = values["native-proof/binding.json"]
    identity, image = binding["build_identity"], binding["image"]
    nonce = identity["nonce"]
    # Select the historical profile only from the actual exact Job image/policy.
    # Saved success/disposition data does not choose a weaker verifier.
    observed_job = clients.job(probe.PARENT + "/jobs/hirewiz-doc-six-" + nonce[:12])
    historical_v1 = probe.historical_v1_for_serving(
        {"template": observed_job.get("template", {}).get("template", {})}, image)
    actual = (build.verify_native_build(identity, historical_v1=True)
              if historical_v1 else build.verify_native_build(identity))
    build.need(image == identity["immutable_image"] and binding == {
        "image": image, "build_identity": identity,
        "probe_sha256": sha(probe.rendered_payload(image, historical_v1=historical_v1).encode())},
        "document_refresh_recovery_binding_changed")
    build.need(values["native-build-identity.json"] ==
               {key: value for key, value in identity.items()
                if key not in {"local_native_proof_sha256", "source_sha256"}}
               and sha(files["local-native-proof.json"]) == identity["local_native_proof_sha256"],
               "document_refresh_recovery_build_proof_changed")
    local = values["local-native-proof.json"]
    # Historical local proof freshness is not extended; the new candidate must
    # acquire fresh definitions and pass all 25 current cases itself.
    issued = local["corpus"][0]["scan"]["definitions"].split("/", 1)[1]
    from datetime import datetime

    arguments = {"historical_v1": True} if historical_v1 else {}
    build.proof_contract(local, build.accepted(), identity["source_sha256"], now=datetime.fromisoformat(issued), **arguments)
    build.need(values["build-started.json"] == {"nonce": nonce,
        "recipe_sha256": identity["refresh_dockerfile_sha256"],
        "source_archive_sha256": identity["source_archive_sha256"], "automatic_replay": False,
        "unknown_outcome": "reconcile_exact_native_object_and_build_only"}, "document_refresh_recovery_build_intent_changed")
    source = values["source-upload-acknowledged.json"]
    build.need(source == {"bucket": identity["source_bucket"], "object": identity["source_object"],
                          "generation": identity["source_generation"]}, "document_refresh_recovery_source_ack_changed")
    build.need(values["build-create-started.json"] == {"nonce": nonce, "automatic_replay": False,
        "request_sha256": sha(canonical(build.build_request(nonce, source)))}, "document_refresh_recovery_build_request_changed")
    encoded = base64.urlsafe_b64encode(identity["build_id"].encode()).decode().rstrip("=")
    build.need(values["build-acknowledged.json"] == {"nonce": nonce, "build_id": actual["build_id"],
        "operation_name": "operations/build/" + build.PROJECT + "/" + encoded, "automatic_replay": False},
        "document_refresh_recovery_build_ack_changed")
    owner = probe.Journal(path / "native-proof", image, identity, historical_v1=historical_v1)
    job = probe.owned_job(clients, owner, image, nonce, historical_v1=historical_v1)
    build.need(job == observed_job, "document_refresh_recovery_job_changed_during_profile_selection")
    marker = owner.read("run.started.json")
    build.need(set(marker) == {"job_name", "job_uid", "etag", "automatic_replay"}
        and marker["job_name"] == job["name"] and marker["job_uid"] == job["uid"]
        and type(marker["etag"]) is str and marker["etag"] and marker["automatic_replay"] is False,
        "document_refresh_recovery_run_intent_changed")
    acknowledged = owner.read("run.acknowledged.json")
    build.need(set(acknowledged) == {"name"}, "document_refresh_recovery_run_ack_changed")
    operation = clients.operation(acknowledged["name"])
    metadata = operation.get("metadata", {})
    build.need(operation.get("name") == acknowledged["name"] and operation.get("done") is True
        and not operation.get("response") and type(operation.get("error", {}).get("code")) is int
        and operation["error"]["code"] == 10
        and metadata.get("@type") == "type.googleapis.com/google.cloud.run.v2.Execution",
        "document_refresh_recovery_run_not_definitely_failed")
    execution = clients.execution(metadata["name"])
    short = job["name"].rsplit("/", 1)[-1]
    build.need(re.fullmatch(re.escape(job["name"] + "/executions/" + short + "-") + r"[a-z0-9]{1,20}", execution.get("name", ""))
        and execution.get("name") == metadata.get("name") and execution.get("uid") == metadata.get("uid")
        and type(execution.get("uid")) is str and probe.UUID.fullmatch(execution["uid"])
        and execution.get("job") in (job["name"], short) and execution.get("reconciling", False) is False
        and bool(execution.get("completionTime")) and probe.integer(execution.get("taskCount"), 1)
        and probe.integer(execution.get("failedCount"), 1)
        and all(probe.integer(execution.get(key, 0), 0) for key in ("succeededCount", "runningCount", "cancelledCount", "retriedCount"))
        and probe.task_matches(execution.get("template"), probe.desired(image, nonce, historical_v1=historical_v1)["template"]["template"])
        and probe.integer(job.get("executionCount"), 1)
        and job.get("latestCreatedExecution", {}).get("name") in (execution["name"], execution["name"].rsplit("/", 1)[-1])
        and job["latestCreatedExecution"].get("completionStatus") == "EXECUTION_FAILED",
        "document_refresh_recovery_execution_not_single_failed")
    for row in (metadata, execution):
        completed = [condition for condition in row.get("conditions", []) if condition.get("type") == "Completed"]
        build.need(len(completed) == 1 and completed[0].get("state") == "CONDITION_FAILED"
            and completed[0].get("executionReason") == "NON_ZERO_EXIT_CODE"
            and probe.integer(row.get("taskCount"), 1) and probe.integer(row.get("failedCount"), 1)
            and all(probe.integer(row.get(key, 0), 0) for key in ("succeededCount", "runningCount", "cancelledCount", "retriedCount"))
            and row.get("completionTime") == execution.get("completionTime")
            and probe.task_matches(row.get("template"), probe.desired(image, nonce, historical_v1=historical_v1)["template"]["template"]),
            "document_refresh_recovery_execution_failure_changed")
    payload = probe.native_payload(clients, job, execution, historical_v1=historical_v1)
    parser_path = probe.HERE / ("document_legacy_v1/receipt.txt" if historical_v1 else "document_refresh_receipt.txt")
    parser_raw = probe.legacy_source("receipt.txt") if historical_v1 else parser_path.read_bytes()
    parser = probe.load_source("hirewiz_terminal_failure_parser_v1" if historical_v1 else "hirewiz_terminal_failure_parser", parser_path)
    policy = probe.LEGACY_POLICY if historical_v1 else probe.POLICY
    build.need(sha(parser_raw) == (probe.LEGACY_SOURCE_HASHES["receipt.txt"] if historical_v1 else probe.PARSER_SHA)
        and parser.validate(payload, image, policy, probe.runtime_hashes(historical_v1=historical_v1)) is False
        and set(payload) == parser.TOP and payload["failure_stage"] == "identity_preflight"
        and payload["outer_runtime_user_verified"] is True
        and all(row == {"case": name, "passed": False, "attempted": False}
                for row, name in zip(payload["cases"], parser.NAMES, strict=True)),
        "document_refresh_recovery_failure_report_changed")
    diagnostic = payload["identity_preflight"].get("diagnostic", {})
    build.need(payload["identity_preflight"] == {"passed": False, "cleanup_passed": True, "diagnostic": diagnostic}
        and diagnostic["launcher"] == "returned" and diagnostic["launcher_code"] == 1
        and diagnostic["cleanup"] == "returned" and diagnostic["cleanup_code"] == 0
        and diagnostic["processor"] == "not_validated" and diagnostic["validation"] == "not_started"
        and diagnostic["failure_phase"] is None, "document_refresh_recovery_cleanup_unverified")
    return {"failed_job": job["name"], "job_uid": job["uid"], "failed_execution": execution["name"],
        "execution_uid": execution["uid"], "build_id": identity["build_id"], "image": image,
        "manifest_sha256": manifest(files), "failure_payload_sha256": sha(canonical(payload))}


def joined(clients: Any, probe: Any, build: Any, failed_jobs: set[str],
           unaccepted_images: set[str] | None = None, *, retire_expired_v2: bool = False,
           rescue_expired_v2: bool = False, application_context: Any = None,
           recover_expired_source: bool = False, expired_source_files: dict[str, bytes] | None = None,
           expected_image: str | None = None) -> None:
    build.need(type(retire_expired_v2) is bool and type(rescue_expired_v2) is bool
               and not (retire_expired_v2 and rescue_expired_v2),
               "document_refresh_recovery_mode_invalid")
    build.need(type(recover_expired_source) is bool and (not recover_expired_source
               or not (retire_expired_v2 or rescue_expired_v2) and application_context is not None),
               "document_refresh_expired_source_mode_refused")
    snapshot = clients.preflight()
    service = snapshot["service"]
    image = service["template"]["containers"][0]["image"]
    build.need(expected_image is None or image == expected_image, "document_refresh_failed_v4_completed_lineage_changed")
    if expired_source_files is not None or (recover_expired_source and image.endswith("@" + EXPIRED_SOURCE_PARENT)):
        historical_image, jobs = verify_expired_source_history(expired_source_files, clients, probe, build)
        build.need(image != historical_image and service.get("labels", {}).get("hirewiz-refresh-job") not in jobs,
                   "document_refresh_expired_source_history_serving")
    build.need(image not in (unaccepted_images or set()), "document_refresh_pre_native_candidate_serving")
    policy = probe.policy_for_serving(service, image)
    build.need(service.get("labels", {}).get("hirewiz-refresh-job") not in failed_jobs,
               "document_refresh_recovery_failed_job_serving")
    if image != probe.BASE_IMAGE:
        if recover_expired_source:
            from infra.gcp import schema27_expired_v5_recovery as recovery
            from infra.gcp import schema27_patched_engine_recovery as patched

            if recovery.selected(application_context) or patched.selected(application_context):
                application_context.probe.verify_expired_current_source_predecessor(image, service)
            else:
                build.infra("document_source_release").verify_expired_current_source_predecessor(image, service)
        elif retire_expired_v2 or rescue_expired_v2:
            # Both explicit paths use the expired predecessor only as historical
            # identity. Its old proof never authorizes a new serving image.
            probe.verify_expired_current_v2_for_retirement(image, service)
        else:
            # Another fresh, genuinely accepted Job may prove the same image bytes.
            # A failed Job's receipt can never establish that serving authority.
            probe.verify_current_successor(image, service)
    transition = build.infra("document_refresh_transition")
    controller = transition.Controller(clients.http, probe, None, rescue_expired_v2=rescue_expired_v2,
                                       application_context=application_context)
    for name in ("hirewiz-document-inspector", "ai-resume-parser", "hirewiz-analysis-worker", "hirewiz-resume-coordinator"):
        value = clients.service(probe.PARENT + "/services/" + name)
        controller.ready(name, value, uid=probe.SERVICE_UID if name == "hirewiz-document-inspector" else None)
    if rescue_expired_v2:
        transition.verify_rescue_caller_pins(clients, probe, image)
    else:
        options = {"caller_serving_validator": application_context.serving} if application_context is not None else {}
        probe.verify_caller_pins(clients, image, policy_sha256=policy, **options)


def object_name(uid: str) -> str:
    return "hirewiz-document-refresh-source/terminal-recovery/" + uid + ".json"


def verify_claim(body: dict[str, Any], acknowledgment: dict[str, Any], build: Any) -> None:
    name = object_name(body["job_uid"])
    build.need(set(acknowledgment) == {"name", "bucket", "generation"}
        and acknowledgment["name"] == name and acknowledgment["bucket"] == build.PROJECT + "_cloudbuild"
        and re.fullmatch(r"[1-9][0-9]{0,19}", acknowledgment["generation"]), "document_refresh_recovery_claim_ack_changed")
    http = build.native_http()
    try:
        response, raw = http.request("https://storage.googleapis.com/download/storage/v1/b/" + acknowledgment["bucket"]
            + "/o/" + quote(name, safe="") + "?" + urlencode({"alt": "media", "generation": acknowledgment["generation"]}),
            method="GET", redirections=0)
        build.need(response.status == 200 and raw == canonical(body), "document_refresh_recovery_claim_unverified")
    finally:
        http.close()


def failed_v4_claim_body(fact: dict[str, Any], nonce: str) -> dict[str, Any]:
    return {**fact, "version": 1, "status": "terminal_v4_inventory_failure_reconciled_not_acceptance",
        "successor_nonce": nonce, "target_contract": {"kind": "expired-source-v4-to-v5",
            "renderer_contract_version": 5, "required_case_count": 17}}


def verify_completed_v5_consumer(run: Path, failed_v4: dict[str, Any], files: dict[str, bytes],
                                 clients: Any, probe: Any, build: Any, *, application_context: Any = None) -> str:
    """Consume only this failed original after its claimed V5 successor actually served."""
    private(run, build)
    native, transition, claim = (run / name for name in ("native-proof", "transition", "failed-v4-inventory"))
    for directory in (native, transition, claim):
        private(directory, build)
    build.need({entry.name for entry in claim.iterdir()} == {
        "original", "claim.started.json", "claim.acknowledged.json", "disposition.json"}
        and failed_v4_snapshot(claim / "original", build) == files,
        "document_refresh_failed_v4_completed_custody_changed")
    binding = build.decode(read(native / "binding.json", build))
    acceptance = build.decode(read(native / "acceptance.json", build))
    result = build.decode(read(run / "result.json", build))
    complete = build.decode(read(transition / "complete.json", build))
    completed_serving_source(run, binding, acceptance, build.decode(read(transition / "native-acceptance.json", build)),
                             complete, result, build, version=5)
    identity = binding["build_identity"]
    nonce = identity["nonce"]
    body = failed_v4_claim_body(failed_v4, nonce)
    build.need(type(nonce) is str and re.fullmatch(r"[a-f0-9]{32}", nonce) and nonce != FAILED_V4_NONCE
        and complete["prior_image"] == build.REPOSITORY + "@" + EXPIRED_SOURCE_PARENT
        and build.decode(read(claim / "disposition.json", build)) == body
        and build.decode(read(claim / "claim.started.json", build)) == {
            "body_sha256": sha(canonical(body)), "automatic_replay": False},
        "document_refresh_failed_v4_completed_claim_changed")
    verify_claim(body, build.decode(read(claim / "claim.acknowledged.json", build)), build)

    source_release = build.infra("document_source_release")
    read_only_release = getattr(clients, "read_only_release", False)
    successor = source_release.SourceProbe(identity, root=build.ROOT, serving_read=True, read_only_release=read_only_release)
    from infra.gcp import schema27_expired_v5_recovery as recovery
    from infra.gcp import schema27_patched_engine_recovery as patched

    component = (recovery.historical_component(successor, clients)
                 if recovery.selected(application_context) or patched.selected(application_context)
                 else asdict(successor._acceptance(clients, fresh=False)))
    build.need(identity["kind"] == source_release.v5_build_kind() and component == acceptance,
        "document_refresh_failed_v4_completed_acceptance_changed")
    service = clients.service(probe.PARENT + "/services/hirewiz-document-inspector")
    current_image = service["template"]["containers"][0]["image"]
    current = source_release.current_probe(current_image, service, read_only_release=read_only_release)
    successor_image = identity["immutable_image"]
    build.need(current.CONTRACT_VERSION == 5 and (current_image == successor_image
        or current.build["kind"] == source_release.v5_definitions_kind()
        and current.build["fixed_renderer_base"] == successor_image),
        "document_refresh_failed_v4_completed_lineage_changed")
    return current_image


def claim_successor(body: dict[str, Any], target: Path, build: Any) -> None:
    build.write_new(target / "claim.started.json", {"body_sha256": sha(canonical(body)), "automatic_replay": False})
    http = build.native_http()
    try:
        name = object_name(body["job_uid"])
        response, _ = http.request("https://storage.googleapis.com/storage/v1/b/" + build.PROJECT + "_cloudbuild/o/"
            + quote(name, safe=""), method="GET", redirections=0)
        build.need(response.status == 404, "document_refresh_recovery_claim_unknown_or_consumed")
        # Only one successor can claim this original failed Job UID. Neither a
        # duplicate nor an unknown delivery authorizes a second attempt.
        response, raw = http.request("https://storage.googleapis.com/upload/storage/v1/b/" + build.PROJECT + "_cloudbuild/o?"
            + urlencode({"uploadType": "media", "name": name, "ifGenerationMatch": "0"}),
            method="POST", body=canonical(body), headers={"Content-Type": "application/json"}, redirections=0)
        build.need(response.status in (200, 201), "document_refresh_recovery_claim_unknown_or_consumed")
        value = build.decode(raw)
        acknowledgment = {key: value.get(key) for key in ("name", "bucket", "generation")}
        build.write_new(target / "claim.acknowledged.json", acknowledgment)
    finally:
        http.close()
    verify_claim(body, acknowledgment, build)
    build.write_new(target / "disposition.json", body)


def prepare(directory: Path, history: Path | None, selected: str | None, *, refresh_module: Any,
            resuming_original: Path | None = None, retire_expired_v2: bool = False,
            rescue_expired_v2: bool = False,
            rescue_prior_journal: Path | None = None, consumed_history: Any = None,
            application_context: Any = None, source_revision: bool = False,
            recover_expired_source: bool = False, source_v5: bool = False) -> str | None:
    build = refresh_module
    from infra.gcp import schema27_expired_v5_recovery as recovery
    from infra.gcp import schema27_patched_engine_recovery as patched

    expired_v5 = recovery.selected(application_context)
    patched_engine = patched.selected(application_context)
    build.need(type(source_revision) is bool, "document_refresh_contract_version_invalid")
    build.need(type(source_v5) is bool and (not source_v5 or recover_expired_source is True),
               "document_refresh_failed_v4_mode_refused")
    build.need(type(recover_expired_source) is bool and (not recover_expired_source
        or not (source_revision and not source_v5 and not patched_engine
                or retire_expired_v2 or rescue_expired_v2 or resuming_original)
        and selected is None and application_context is not None),
        "document_refresh_expired_source_mode_refused")
    build.need(type(retire_expired_v2) is bool and type(rescue_expired_v2) is bool
               and not (retire_expired_v2 and rescue_expired_v2)
               and (not (retire_expired_v2 or rescue_expired_v2)
                    or selected is None and resuming_original is None),
               "document_refresh_recovery_mode_invalid")
    build.need((rescue_expired_v2 and rescue_prior_journal is not None or
                not rescue_expired_v2 and rescue_prior_journal is None),
               "document_rescue_prior_completed_journal_required")
    build.need(selected is None or type(selected) is str and JOB.fullmatch(selected), "document_refresh_recovery_exact_job_required")
    if consumed_history is not None:
        from document_consumed_history import AuditedDisposition
        build.need(type(consumed_history) is AuditedDisposition
                   and not (rescue_expired_v2 or retire_expired_v2 or resuming_original),
                   "document_refresh_consumed_history_audit_required")
    if history is None:
        build.need(selected is None and not rescue_expired_v2 and not recover_expired_source,
                   "document_refresh_recovery_history_required")
        return None
    build.need(history.is_absolute() and history.is_dir() and not history.is_symlink(), "document_refresh_prior_history_refused")
    if rescue_expired_v2:
        assert rescue_prior_journal is not None
        build.need(rescue_prior_journal.is_absolute() and not rescue_prior_journal.is_symlink()
                   and rescue_prior_journal.parent.parent == history,
                   "document_rescue_prior_completed_journal_required")
    runs = list(history.iterdir())
    build.need(len(runs) <= 3, "document_refresh_prior_history_bound")
    records: dict[str, Any] = {}
    pending: list[tuple[str, dict[str, bytes], Path]] = []
    pre_native: list[tuple[dict[str, bytes], Path]] = []
    pre_native_receipts: list[tuple[str, str, dict[str, bytes], dict[str, Any]]] = []
    record_roots: list[Path] = []
    resume = None
    if resuming_original is not None:
        resume = build.infra("document_refresh_resume")
        build.need(selected is None, "document_resume_cannot_recover_another_job")
        resume.partial_snapshot(resuming_original, build)
    consumed = None
    known_partials = 0
    completed_count = 0
    expired_source_files = None
    failed_v4_files = None
    completed_v5_consumers = []
    rescue_probe = build.infra("document_refresh_probe") if rescue_expired_v2 else None
    for run in runs:
        build.need(run.is_dir() and not run.is_symlink(), "document_refresh_prior_unknown_reconcile_only")
        root = run / "terminal-recoveries"
        if root.exists():
            record_roots.append(root)
        if run.name == EXPIRED_SOURCE_ARTIFACT:
            expired_source_files = expired_source_snapshot(run, build)
            continue
        if run.name == FAILED_V4_ARTIFACT:
            failed_v4_files = failed_v4_snapshot(run, build)
            continue
        result = run / "result.json"
        if consumed_history is not None and consumed_history.matches(run):
            # This exact artifact was already consumed by three spent claims
            # and the separately completed original API restore. The opaque
            # proof is freshly native-verified; a saved report cannot enter here.
            successor = build.decode(read(run / "native-proof/binding.json", build))["build_identity"]["nonce"]
            for prior, original, receipt in pre_native_reconciliations(run, build):
                pre_native_receipts.append((successor, prior, original, receipt))
            continue
        if result.exists():
            previous = build.decode(read(result, build))
            build.need(type(previous) is dict and previous.get("status") == "document_refresh_serving"
                       and previous.get("admission_restored") is True,
                       "document_refresh_prior_unknown_reconcile_only")
            if os.path.lexists(run / "failed-v4-inventory"):
                completed_v5_consumers.append(run)
            if rescue_expired_v2:
                assert rescue_prior_journal is not None and rescue_probe is not None
                completed_serving(run, previous, rescue_prior_journal, build, rescue_probe)
                completed_count += 1
            if os.path.lexists(run / "pre-native-reconciliations"):
                # A completed successor can consume a Build-only predecessor.
                # Its own binding must be a verified serving receipt first.
                if not rescue_expired_v2:
                    completed_serving(run, previous, run / "native-proof", build,
                                      build.infra("document_refresh_probe"), allow_v3=True)
                binding = build.decode(read(run / "native-proof/binding.json", build))
                successor = binding["build_identity"]["nonce"]
                for prior, original, receipt in pre_native_reconciliations(run, build):
                    pre_native_receipts.append((successor, prior, original, receipt))
        else:
            names = {entry.name for entry in run.iterdir()}
            if names in (set(PRE_NATIVE_FILES), set(PRE_NATIVE_FILES) | {"pre-native-reconciliations"},
                         set(FAILED_BUILD_FILES), set(FAILED_BUILD_FILES) | {"pre-native-reconciliations"}):
                files = pre_native_snapshot(run, build, history_root=True)
                pre_native.append((files, run))
                if "pre-native-reconciliations" in names:
                    successor = build.decode(files["build-started.json"])["nonce"]
                    for prior, original, receipt in pre_native_reconciliations(run, build):
                        pre_native_receipts.append((successor, prior, original, receipt))
                continue
            # Only the known pre-Job shape needs the additive resume reader;
            # ordinary V1/V2 failed journals keep their original verifier path.
            partial_shape = {"build-started.json", "source-upload-acknowledged.json", "build-create-started.json",
                             "build-acknowledged.json", "native-build-identity.json", "terminal-recoveries"}
            if names == partial_shape:
                if resume is None:
                    resume = build.infra("document_refresh_resume")
                known = resume.original_partial(run, build)
            else:
                known = False
            if known:
                assert resume is not None
                known_partials += 1
                build.need(known_partials == 1, "document_resume_duplicate_partial_history")
                if resuming_original is None:
                    if consumed is None:
                        consumed = resume.verify_consumed_partial(runs, build)
                    build.need(consumed is True, "document_refresh_prior_unknown_reconcile_only")
                # This is the same exact acknowledged operation, never a new
                # Build/recovery admission. Its carried old claim stays in roots.
                continue
            try:
                files = snapshot(run, build)
                binding = build.decode(files["native-proof/binding.json"])
                job = "hirewiz-doc-six-" + binding["build_identity"]["nonce"][:12]
                build.need(JOB.fullmatch(job), "document_refresh_recovery_exact_job_required")
            except Exception:  # noqa: BLE001 - partial journals never authorize a new mutation.
                raise build.RefreshDenied("document_refresh_prior_unknown_reconcile_only") from None
            pending.append((job, files, run))
    build.need(not rescue_expired_v2 or completed_count == 1,
               "document_rescue_prior_completed_journal_required")
    build.need(not source_v5 or failed_v4_files is not None, "document_refresh_failed_v4_artifact_required")
    if failed_v4_files is not None and not source_v5:
        build.need(not (source_revision and not patched_engine or retire_expired_v2 or rescue_expired_v2
            or resuming_original or recover_expired_source and not (expired_v5 or patched_engine) or selected is not None),
            "document_refresh_failed_v4_mode_refused")
        build.need(len(completed_v5_consumers) == 1 and application_context is not None,
                   "document_refresh_failed_v4_completed_consumer_required")
    # Only failures still present in the bounded retrieved history need a
    # disposition. Completed newer runs must not depend forever on old logs,
    # LROs or source objects reaching the end of their provider retention.
    required = {job for job, _, _ in pending}
    for root in record_roots:
        for job in required:
            record = root / job
            if not os.path.lexists(record):
                continue
            private(root, build)
            private(record, build)
            files = snapshot(record / "original", build)
            raw = {name: read(record / name, build) for name in
                   ("disposition.json", "claim.started.json", "claim.acknowledged.json")}
            current = (files, raw)
            build.need(job not in records or records[job][:2] == current,
                       "document_refresh_recovery_disposition_changed")
            records[job] = (*current, record / "original")
    targets = [row for row in pending if row[0] == selected]
    build.need(selected is None or len(targets) == 1 and selected not in records,
               "document_refresh_recovery_missing_or_consumed_selection")
    for job, files, _ in pending:
        build.need(job == selected or job in records and records[job][0] == files,
                   "document_refresh_prior_unknown_reconcile_only")
    if not (recover_expired_source or expired_source_files or records or selected or pre_native or pre_native_receipts
            or failed_v4_files is not None):
        return None
    probe = build.infra("document_refresh_probe")
    from infra.gcp import schema27_mixed_maintenance as forward

    if forward.selected(application_context):
        probe = application_context.probe
    clients = probe.Clients()
    try:
        failed_v4 = verify_failed_v4(failed_v4_files, clients, probe, build) if failed_v4_files is not None else None
        expected_image = None
        if source_v5:
            verify_failed_v4_serving(clients, probe, build)
        elif failed_v4 is not None:
            assert failed_v4_files is not None
            options = {"application_context": application_context} if expired_v5 or patched_engine else {}
            expected_image = verify_completed_v5_consumer(completed_v5_consumers[0], failed_v4,
                failed_v4_files, clients, probe, build, **options)
        facts = {}
        for job, (files, raw, original_path) in records.items():
            fact = verify_failed(original_path, files, clients, probe, build)
            body = build.decode(raw["disposition.json"])
            build.need(body == {**fact, "version": 1, "status": "terminal_failure_reconciled_not_acceptance",
                "successor_nonce": body.get("successor_nonce"), "failed_job_replayed": False}
                and JOB.fullmatch(job) and fact["failed_job"].rsplit("/", 1)[-1] == job
                and type(body["successor_nonce"]) is str and re.fullmatch(r"[a-f0-9]{32}", body["successor_nonce"])
                and build.decode(raw["claim.started.json"]) == {"body_sha256": sha(canonical(body)), "automatic_replay": False},
                "document_refresh_recovery_disposition_changed")
            verify_claim(body, build.decode(raw["claim.acknowledged.json"]), build)
            facts[job] = fact
        chosen = None
        if selected is not None:
            _, files, original_path = targets[0]
            chosen = verify_failed(original_path, files, clients, probe, build)
        open_rows, verified_pre_native, used_nonces = verify_pre_native_history(
            pre_native, pre_native_receipts, clients, probe, build)
        build.need(source_revision or not any("source_disposition" in fact for fact, _, _ in open_rows),
                   "document_refresh_source_pre_native_current_attempt_required")
        failed_jobs = set(facts)
        if chosen is not None:
            assert selected is not None
            failed_jobs.add(selected)
        mode: dict[str, Any] = ({"retire_expired_v2": True} if retire_expired_v2 else
                {"rescue_expired_v2": True} if rescue_expired_v2 else {})
        if application_context is not None:
            mode["application_context"] = application_context
        if recover_expired_source:
            mode["recover_expired_source"] = True
        if expired_source_files is not None:
            mode["expired_source_files"] = expired_source_files
        if expected_image is not None:
            mode["expected_image"] = expected_image
        if verified_pre_native or failed_v4 is not None:
            failed_jobs.update(job.rsplit("/", 1)[-1] for fact in verified_pre_native
                for job in fact.get("absent_native_jobs", [fact["absent_native_job"]] if "absent_native_job" in fact else []))
            unaccepted_images = {fact["image"] for fact in verified_pre_native if "image" in fact}
            if failed_v4 is not None:
                failed_jobs.add(FAILED_V4_JOB)
                unaccepted_images.add(failed_v4["image"])
            joined(clients, probe, build, failed_jobs, unaccepted_images, **mode)
        else:
            joined(clients, probe, build, failed_jobs, **mode)
        nonce = uuid.uuid4().hex if chosen is not None or open_rows or source_v5 else None
        build.need(nonce is None or nonce not in used_nonces,
                   "document_refresh_pre_native_successor_nonce_reused")
        if open_rows:
            assert nonce is not None
            root = directory / "pre-native-reconciliations"
            root.mkdir(mode=0o700)
            for fact, files, original_path in open_rows:
                build.need(pre_native_snapshot(original_path, build, history_root=True) == files,
                           "document_refresh_pre_native_original_changed")
                target = root / fact["nonce"]
                target.mkdir(mode=0o700)
                retain(files, target / "original")
                status = ("pre_native_failed_build_reconciled_no_image" if fact.get("failed_pre_image_build")
                          else "pre_native_candidate_abandoned_not_acceptance")
                build.write_new(target / "reconciliation.json", {**fact, "version": 1,
                    "status": status, "successor_nonce": nonce,
                    "old_build_replayed": False, "native_acceptance": False, "promotion_performed": False})
        target_root = directory / "terminal-recoveries"
        if records or chosen is not None:
            target_root.mkdir(mode=0o700)
        for job, (files, raw, _) in records.items():
            target = target_root / job
            target.mkdir(mode=0o700)
            retain(files, target / "original")
            for name, content in raw.items():
                fd = os.open(target / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
        if source_v5:
            assert failed_v4 is not None and failed_v4_files is not None and nonce is not None
            build.need(nonce != FAILED_V4_NONCE, "document_refresh_recovery_successor_nonce_reused")
            build.need(failed_v4_snapshot(history / FAILED_V4_ARTIFACT, build) == failed_v4_files,
                       "document_refresh_failed_v4_manifest_changed")
            verify_failed_v4_serving(clients, probe, build)
            target = directory / "failed-v4-inventory"
            target.mkdir(mode=0o700)
            retain(failed_v4_files, target / "original")
            claim_successor(failed_v4_claim_body(failed_v4, nonce), target, build)
        if chosen is None:
            return nonce
        assert selected is not None
        assert nonce is not None
        build.need(nonce != build.decode(targets[0][1]["native-proof/binding.json"])["build_identity"]["nonce"],
                   "document_refresh_recovery_successor_nonce_reused")
        target = target_root / selected
        target.mkdir(mode=0o700)
        retain(targets[0][1], target / "original")
        body = {**chosen, "version": 1, "status": "terminal_failure_reconciled_not_acceptance",
                "successor_nonce": nonce, "failed_job_replayed": False}
        claim_successor(body, target, build)
        return nonce
    finally:
        clients.close()
