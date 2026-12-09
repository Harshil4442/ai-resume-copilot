"""Opt-in R02 Native40 review and held-out capture; old loaders stay unchanged."""
from __future__ import annotations

import ast
import fcntl
import hashlib
import json
import os
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from app.domains.analysis import native_input_acquisition as development
from app.domains.analysis import quality_packet as packet
from app.domains.analysis import supported_evaluation_native as native
from app.domains.analysis import supported_evaluation_plan as inputs
from app.services import document_ingestion as inspection
from app.services.resume_layout import ResumeLayoutError, ResumeProcessingUnavailable
from evaluation.native80_r02_v1.contracts import (
    POLICY,
    NativeDevelopmentTransportLock,
    TransportOriginRecord,
    WorkerAcceptance,
)
from evaluation.native80_r02_v1.contracts import (
    QualifiedRunner as ReviewedDevelopmentTransportRunner,
)
from evaluation.native_acquisition_v2 import bridge
from evaluation.native_acquisition_v2 import engine as old
from evaluation.native_acquisition_v2.engine import (
    AcquisitionDenied as AcquisitionDenied,
)
from evaluation.native_acquisition_v2.engine import (
    Artifact as Artifact,
)
from evaluation.native_acquisition_v2.engine import (
    Authorization as Authorization,
)
from evaluation.native_acquisition_v2.engine import (
    Closed as Closed,
)
from evaluation.native_acquisition_v2.engine import (
    NativeTransport as NativeTransport,
)
from evaluation.native_acquisition_v2.engine import (
    OriginalDevelopmentBatch as OriginalDevelopmentBatch,
)
from evaluation.native_acquisition_v2.engine import (
    PhaseResult as PhaseResult,
)
from evaluation.native_acquisition_v2.engine import (
    RetainedObject as RetainedObject,
)
from evaluation.native_acquisition_v2.engine import (
    RetainedObjectReference as RetainedObjectReference,
)
from evaluation.native_acquisition_v2.engine import (
    ReviewedDevelopmentRunner as ReviewedDevelopmentRunner,
)
from evaluation.native_acquisition_v2.engine import (
    TransportResourcePlan as TransportResourcePlan,
)
from evaluation.native_acquisition_v2.engine import (
    TransportSourceObservation as TransportSourceObservation,
)
from evaluation.native_acquisition_v2.engine import (
    VerifiedDevelopment as VerifiedDevelopment,
)

need = old.need
PATH, MAX_ARTIFACT, MAX_INPUT_BYTES, MAX_BUNDLE_BYTES = old.PATH, old.MAX_ARTIFACT, old.MAX_INPUT_BYTES, old.MAX_BUNDLE_BYTES
MAX_METADATA, MAX_PHASE_METADATA = old.MAX_METADATA, old.MAX_PHASE_METADATA
DevelopmentLock = NativeDevelopmentTransportLock
AUTHORITY_KINDS, KINDS, MAX_AUTHORITY_FILES = old.AUTHORITY_KINDS, old.KINDS, old.MAX_AUTHORITY_FILES
TRANSPORT_ENTRY, TRANSPORT_CHANNEL_SHA256 = old.TRANSPORT_ENTRY, old.TRANSPORT_CHANNEL_SHA256
_json, _path, read_artifact = old._json, old._path, old.read_artifact
_active, _review_pages = old._active, old._review_pages
_transport_template = old._transport_template
MAX_JOURNAL_BYTES = old.MAX_JOURNAL_BYTES
journal_new, _request, _validate_capture = old.journal_new, old._request, old._validate_capture
VERSION = "held-out-r02-native-service-acquisition-v1"


class _Closure(old._Closure):
    def __init__(self, root, lock):
        need(type(lock) is NativeDevelopmentTransportLock, "r02_lock_type")
        self.root, self.rows = root, {row.path: row for row in lock.files}
        self.limits, self.used, self.bytes = AUTHORITY_KINDS, set(), 0


def load_development_lock(raw):
    return NativeDevelopmentTransportLock.model_validate(_json(raw))

def _reviewed_runner(closure: _Closure, lock: DevelopmentLock) -> str:
    """Cross-bind retained metadata, never replace the fresh native verifier."""
    # Docker COPY ships backend, not the owner's infra checkout. Read finite
    # existing source constants as data rather than importing a controller and
    # accidentally requiring /app/infra inside the keyless capture Job.
    backend = Path(__file__).resolve().parents[2]

    def literals(name: str, required: set[str]) -> dict[str, Any]:
        path = backend / "scripts" / name
        need(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 512 * 1024, "runner_contract_path")
        values = {}
        for node in ast.parse(path.read_bytes()).body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in required:
                        need(target.id not in values, "runner_contract_duplicate")
                        values[target.id] = ast.literal_eval(node.value)
        need(set(values) == required, "runner_contract_constants")
        return values

    source = literals("qualify_native_quality_acquisition.py", {"R02_APPLICATION_APP_SHA256", "ENTRY", "ENTRY_SHA256", "HISTORICAL_RELEASE"})
    contract = literals("schema27_app_r02_release_contract.py", {"CANDIDATE_APP_SHA256", "CANDIDATE_APP_FILES",
        "COMPATIBILITY_STEP", "PROTOCOL_STEP", "RETAINED_STEP"})
    protocol = literals("schema27_app_release_contract.py", {"RETAINED_PROTOCOL_STEP"})
    retained = literals("schema25_app_release_contract_v3.py", {"RETAINED_STEP"})
    raw_runner_bytes = closure.read(lock.runner_receipt, "control")
    raw_runner = _json(raw_runner_bytes)
    transport = isinstance(lock, NativeDevelopmentTransportLock)
    runner: ReviewedDevelopmentRunner | ReviewedDevelopmentTransportRunner
    runner = (ReviewedDevelopmentTransportRunner.model_validate_json(raw_runner_bytes) if transport
              else ReviewedDevelopmentRunner.model_validate(raw_runner))
    need(runner.app_sha256 == source["R02_APPLICATION_APP_SHA256"] == contract["CANDIDATE_APP_SHA256"]
         and runner.app_files == contract["CANDIDATE_APP_FILES"]
         and runner.release != source["HISTORICAL_RELEASE"], "original_runner_contract")
    if isinstance(runner, ReviewedDevelopmentTransportRunner):
        entry = backend / "evaluation/development40_transport_v2.py"
        need(runner.entry_path == TRANSPORT_ENTRY and entry.is_file() and not entry.is_symlink()
             and runner.entry_sha256 == packet.file_digest(entry)
             and runner.semantic_entry_path == source["ENTRY"]
             and runner.semantic_entry_sha256 == source["ENTRY_SHA256"]
             and runner.channel_sha256 == TRANSPORT_CHANNEL_SHA256, "transport_runner_contract")
    else:
        need(runner.entry_path == source["ENTRY"] and runner.entry_sha256 == source["ENTRY_SHA256"],
             "original_runner_contract")
    ci = _json(closure.read(lock.ci_metadata, "control"))
    build = _json(closure.read(lock.build_metadata, "control"))
    def metadata_digest(value: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

    need(runner.ci_metadata_sha256 == metadata_digest(ci)
         and runner.build_metadata_sha256 == metadata_digest(build), "original_metadata_hashes")
    jobs = ci.get("jobs", [])
    names = {"backend", "frontend", "security-and-container", "browser-companion", "cold-browser-journey"}
    need(ci.get("headSha") == runner.release and ci.get("workflowName") == "CI"
         and ci.get("status") == "completed" and ci.get("conclusion") == "success"
         and type(jobs) is list and len(jobs) == 5 and {j.get("name") for j in jobs} == names
         and all(j.get("status") == "completed" and j.get("conclusion") == "success" for j in jobs),
         "original_ci_not_complete")
    steps = next(j for j in jobs if j["name"] == "backend").get("steps", [])
    required = {contract[key] for key in ("COMPATIBILITY_STEP", "PROTOCOL_STEP", "RETAINED_STEP")}
    required.update((protocol["RETAINED_PROTOCOL_STEP"], retained["RETAINED_STEP"]))
    for name in required:
        matches = [s for s in steps if s.get("name") == name]
        need(len(matches) == 1 and matches[0].get("status") == "completed"
             and matches[0].get("conclusion") == "success", "original_qualification_steps")
    repository, digest = runner.image.split("@")
    tag = repository + ":" + runner.release
    images = build.get("results", {}).get("images", [])
    stock_steps = [{"name": "gcr.io/cloud-builders/docker", "args": ["build", "--tag", tag, "."]},
                   {"name": "gcr.io/cloud-builders/docker", "args": ["push", tag]}]
    steps_projection = [{"name": s.get("name"), "args": s.get("args")} for s in build.get("steps", [])]
    if transport:
        need(all(not any(step.get(key) for key in ("entrypoint", "script", "env", "secretEnv", "dir", "volumes"))
                 for step in build.get("steps", [])), "transport_build_override")
        # Cloud Build's stock API accepts both literal Docker --tag spellings.
        if steps_projection and steps_projection[0].get("args") == ["build", "--tag=" + tag, "."]:
            stock_steps[0]["args"] = ["build", "--tag=" + tag, "."]
    need(build.get("id") == runner.build_id and build.get("projectId") == "ai-resume-parser-482412"
         and build.get("status") == "SUCCESS"
         and build.get("sourceProvenance", {}).get("resolvedGitSource") == {
             "url": runner.repository, "revision": runner.release, "dir": "."}
         and type(images) is list and len(images) == 1 and images[0].get("name") == tag
         and images[0].get("digest") == digest
         and steps_projection == stock_steps, "original_build_binding")
    semantic_sha = (runner.semantic_entry_sha256 if isinstance(runner, ReviewedDevelopmentTransportRunner)
                    else runner.entry_sha256)
    need(semantic_sha == packet.file_digest(backend / "scripts/native_acquisition_job.py"),
         "original_entry_changed")
    WorkerAcceptance.model_validate(_json(closure.read(lock.worker_acceptance, "control")))
    profile = closure.read(lock.identity_profile, "control")
    need(lock.worker_acceptance.sha256 == runner.inspector_acceptance_sha256
         and lock.identity_profile.sha256 == runner.identity_profile_sha256
         and packet.digest(profile) == runner.identity_profile_sha256, "r02_worker_profile_binding")
    return runner.image


def _transport_origin(closure: _Closure, lock: NativeDevelopmentTransportLock) -> TransportOriginRecord:
    """Closed retained correlation only; the owner must still verify native GETs."""
    bound = lock.transport_origin.source_verification
    raw = closure.read(bound.artifact, "transport_origin")
    need(bound.reference.size == len(raw), "transport_origin_size")
    origin = TransportOriginRecord.model_validate(_json(raw))
    runner = ReviewedDevelopmentTransportRunner.model_validate_json(closure.read(lock.runner_receipt, "control"))
    expected_source = {key: getattr(runner, key) for key in TransportSourceObservation.model_fields}
    need(origin.runner_receipt_sha256 == lock.runner_receipt.sha256
         == origin.verification.runner_receipt_sha256
         and origin.runner_source.model_dump() == expected_source
         and runner.observed_at <= origin.source_verified_at <= origin.native_verified_at <= lock.reviewed_at,
         "transport_origin_source")
    need(bridge.digest(origin.controller_ci_metadata) == origin.controller_ci_metadata_sha256,
         "transport_controller_ci_hash")
    controller_ci = origin.controller_ci_metadata
    jobs = controller_ci.get("jobs", [])
    need(controller_ci.get("headSha") == origin.controller_release
         and controller_ci.get("workflowName") == "CI" and controller_ci.get("status") == "completed"
         and controller_ci.get("conclusion") == "success" and type(jobs) is list and len(jobs) == 5
         and {row.get("name") for row in jobs} == {"backend", "frontend", "security-and-container",
             "browser-companion", "cold-browser-journey"}
         and all(row.get("status") == "completed" and row.get("conclusion") == "success" for row in jobs),
         "transport_controller_ci")
    need([row.job for row in origin.batches] == lock.transport_origin.jobs, "transport_origin_jobs")
    for row in origin.batches:
        plan = row.resource_plan
        raw_job = closure.read(row.job.artifact, "transport_job")
        job = _json(raw_job)
        name = "projects/ai-resume-parser-482412/locations/us-central1/jobs/" + plan.job_name
        expected = _transport_template(plan, runner.image, row.batch_index)
        need(row.job.reference.size == len(raw_job) and job.get("name") == name
             and job.get("uid") == row.job_uid and str(job.get("generation")) == row.job_generation
             == str(job.get("observedGeneration")) and job.get("reconciling", False) is False
             and job.get("terminalCondition", {}).get("state") == "CONDITION_SUCCEEDED"
             and packet.canonical(job.get("template")) == packet.canonical(expected)
             and bridge.digest(expected) == row.job_template_sha256
             and not any(job.get(key) for key in ("startExecutionToken", "runExecutionToken", "binaryAuthorization"))
             and not any(key in job for key in ("overrides", "runOverrides", "containerOverrides")),
             "transport_native_job")
        need(plan.qualified_runner_receipt_sha256 == lock.runner_receipt.sha256
             and plan.controller_sha256 == origin.controller_source_sha256
             and plan.valid_from <= origin.source_verified_at < plan.expires_at
             and plan.valid_from <= row.captured_at <= origin.native_verified_at
             and (plan.bundle_name, plan.bundle_generation, plan.bundle_sha256)
                 == (row.bundle.name, row.bundle.generation, row.bundle.sha256), "transport_origin_plan")
    return origin


def _original_batches(closure: _Closure, lock: DevelopmentLock, evidence: dict[str, Any],
                      original: development.Authorization, report: dict[str, Any], runner_image: str) -> None:
    """Validate original V1 data as V1, never authorize V2 through V1 code."""
    from scripts import native_acquisition_channel as original_channel
    from scripts import native_acquisition_job as original_job

    origin = _transport_origin(closure, lock) if isinstance(lock, NativeDevelopmentTransportLock) else None

    def retained(value: RetainedObject, kind: str, *, channel_object: bool = True) -> bytes:
        need(value.reference.sha256 == value.artifact.sha256, "original_object_hash")
        if channel_object:
            need(value.artifact.path == lock.channel_directory + "/" + value.reference.name, "original_object_path")
        raw = closure.read(value.artifact, kind)
        need(value.reference.size == len(raw), "original_object_size")
        return raw

    binding_raw = retained(lock.channel_binding, "control")
    configuration = original_channel.Binding.model_validate(_json(binding_raw))
    need(binding_raw == packet.canonical(configuration.model_dump(mode="json"))
         and configuration.namespace.endswith("/quality-development/" + original.experiment_id + "/")
         and configuration.acquisition_plan_sha256 == packet.digest(packet.canonical(report))
         and configuration.channel_source_sha256 == packet.file_digest(Path(original_channel.__file__)), "original_channel_binding")
    batches = evidence.get("native_batches", [])
    need(type(batches) is list and len(batches) == 9, "original_native_executions_required")
    phases = [(row, phase, row["case_id"] + "." + phase) for row in report["selected_cases"] for phase in row["phases"]]
    native_map = {"materialization-manifest.json": original.native_manifest_sha256,
                  **{row["source"]["path"]: row["source"]["sha256"] for row in report["selected_cases"]}}
    accumulated: dict[str, Any] = {}
    prior_terminal = None
    prior_dispatch = None
    names: set[str] = set()
    transport_execution_uids: set[str] = set()
    cursor = 0
    for index, raw_batch in enumerate(batches):
        batch = OriginalDevelopmentBatch.model_validate(raw_batch)
        count = 1 if index == 0 else 9 if index == 8 else 10
        wanted = phases[cursor:cursor + count]
        cursor += count
        need(batch.batch_index == index and set(batch.phase_terminals) == {key for _, _, key in wanted}, "original_batch_population")
        raw_bundle = retained(batch.bundle, "control", channel_object=False)
        bundle = original_job.Bundle.model_validate(_json(raw_bundle))
        need(bundle.authorization == original and bundle.configuration == configuration
             and re.fullmatch(r"hirewiz-quality-dev-[a-z0-9-]{8,32}", bundle.job_name)
             and bundle.entry_sha256 == packet.file_digest(Path(original_job.__file__))
             and bundle.dispatch.maximum_requests == count
             and bundle.dispatch.channel_binding.model_dump() == lock.channel_binding.reference.model_dump()
             and bundle.previous_dispatch == prior_dispatch
             and len(bundle.native_files) == 41
             and {row.path: row.object.sha256 for row in bundle.native_files} == native_map,
             "original_bundle_sources_or_authority")
        for row in bundle.native_files:
            artifact = closure.relative(lock.native_directory, row.path, "control" if row.path == "materialization-manifest.json" else "source")
            need(row.object.size == len(read_artifact(closure.root, artifact,
                MAX_METADATA if row.path == "materialization-manifest.json" else inspection.MAX_SOURCE_BYTES)), "original_input_size")
        reviews = {bundle.dispatch.external_authority_review.path}
        if prior_dispatch is not None:
            reviews.add(prior_dispatch.external_authority_review.path)
        required_authority = {original.funding_evidence.path, bundle.runner_funding_evidence.path, *reviews}
        need({row.path for row in bundle.authorization_files} == required_authority, "original_authority_files")
        for row in bundle.authorization_files:
            ref = closure.relative(lock.authorization_directory, row.path, "dispatch_review" if row.path in reviews else "control")
            need(row.object.sha256 == ref.sha256 and row.object.size == len(read_artifact(closure.root, ref)), "original_authority_input")
        artifacts = [original.funding_evidence, bundle.runner_funding_evidence, bundle.dispatch.external_authority_review]
        if prior_dispatch is not None:
            artifacts.append(prior_dispatch.external_authority_review)
        for artifact in artifacts:
            ref = closure.relative(lock.authorization_directory, artifact.path,
                "dispatch_review" if artifact.path in reviews else "control")
            need(ref.sha256 == artifact.sha256, "original_review_reference")
        ack = retained(batch.dispatch_ack, "batch")
        need(ack == original_channel.dispatch_bytes(bundle.dispatch)
             and bundle.dispatch.acknowledgment.model_dump() == batch.dispatch_ack.reference.model_dump()
             and bundle.dispatch.parent_terminal == prior_terminal
             and bundle.dispatch.before_checkpoint_sha256 == packet.digest(packet.canonical(accumulated)), "original_dispatch_binding")
        claim = _json(retained(batch.run_intent, "batch"))
        need(batch.run_intent.reference.name == "run." + bundle.dispatch.before_checkpoint_sha256 + ".intent.json"
             and claim == {"version": original_channel.VERSION, "dispatch_sha256": packet.digest(ack),
                           "before_checkpoint_sha256": bundle.dispatch.before_checkpoint_sha256}, "original_run_claim")
        execution = _json(closure.read(batch.execution, "provider"))
        name = execution.get("name", "")
        job_resource = "projects/ai-resume-parser-482412/locations/us-central1/jobs/" + bundle.job_name
        need(type(name) is str and re.fullmatch(re.escape(job_resource + "/executions/" + bundle.job_name + "-") + r"[a-z0-9]{1,20}", name)
             and name not in names and type(execution.get("uid")) is str
             and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", execution["uid"])
             and type(execution.get("taskCount")) is int and execution["taskCount"] == 1
             and type(execution.get("succeededCount")) is int and execution["succeededCount"] == 1
             and all(type(execution.get(k, 0)) is int and execution.get(k, 0) == 0
                     for k in ("failedCount", "cancelledCount", "runningCount", "retriedCount"))
             and execution.get("reconciling", False) is False, "original_execution_not_complete")
        need(execution.get("job") in {job_resource, bundle.job_name}, "original_execution_job")
        started, finished = (datetime.fromisoformat(execution.get(key, "")) for key in ("startTime", "completionTime"))
        need(started.tzinfo is not None and finished.tzinfo is not None
             and original.valid_from <= started <= finished <= lock.reviewed_at, "original_execution_time")
        template = execution.get("template", {})
        containers = template.get("containers", [])
        expected_args = ["-B", "-m", "scripts.native_acquisition_job", "--namespace", configuration.namespace,
            "--bundle-name", batch.bundle.reference.name, "--bundle-generation", batch.bundle.reference.generation,
            "--bundle-sha256", batch.bundle.reference.sha256, "--workspace", "/app/backend/.quality-development"]
        if origin is None:
            need(template.get("serviceAccount") == "hirewiz-quality-dev@ai-resume-parser-482412.iam.gserviceaccount.com"
                 and type(template.get("maxRetries")) is int and template["maxRetries"] == 0
                 and type(containers) is list and len(containers) == 1 and containers[0].get("image") == runner_image
                 and containers[0].get("command") == ["/app/backend/.venv/bin/python"]
                 and containers[0].get("args") == expected_args
                 and not containers[0].get("env") and not containers[0].get("envFrom"), "original_execution_bundle")
        else:
            proof = origin.batches[index]
            resource = proof.resource_plan
            need(execution["uid"] not in transport_execution_uids
                 and not any(key in execution for key in ("overrides", "runOverrides", "containerOverrides")),
                 "transport_execution_identity")
            transport_execution_uids.add(execution["uid"])
            need(proof.execution == batch.execution and proof.bundle == batch.bundle.reference
                 and resource.job_name == bundle.job_name and resource.experiment_id == original.experiment_id
                 and configuration.namespace == f"gs://{resource.bucket}/quality-development/{resource.experiment_id}/"
                 and original.valid_from <= resource.valid_from < resource.expires_at <= original.expires_at
                 and resource.valid_from <= started < resource.expires_at and finished <= proof.captured_at
                 and resource.acquisition_authorization_sha256 == bridge.digest(original.model_dump(mode="json"))
                 and resource.funding_evidence_sha256 == original.funding_evidence.sha256
                 and resource.native_dispatch_review_sha256 == bundle.dispatch.external_authority_review.sha256
                 and resource.inspector_image == original.inspector.image
                 and resource.compiler_image == original.compiler.image
                 and packet.canonical(template) == packet.canonical(_transport_template(resource, runner_image, index)["template"]),
                 "transport_execution_bundle")
        context = _json(retained(batch.job_context, "batch"))
        need(batch.job_context.reference.name == "job." + packet.digest(ack) + ".context.json"
             and type(context.get("task_index")) is int and type(context.get("task_attempt")) is int
             and context == {"job": bundle.job_name, "execution": name.rsplit("/", 1)[-1], "task_index": 0,
                             "task_attempt": 0, "custody": "environment_observation_not_provider_attestation"}, "original_execution_context")
        for row, phase, key in wanted:
            record = batch.phase_terminals[key]
            terminal = _json(retained(record, "terminal"))
            intent_raw = development._read(closure.root / lock.journal_directory, key + ".intent.json", MAX_PHASE_METADATA)
            stamp = datetime.fromisoformat(_json(intent_raw)["created_at"])
            need(started <= stamp <= finished and record.reference.name == key + ".terminal.json"
                 and set(terminal) == {"version", "key", "intent", "files"}
                 and terminal["version"] == original_channel.VERSION and terminal["key"] == key, "original_phase_terminal")
            intent = RetainedObjectReference.model_validate(terminal["intent"])
            need(intent.name == key + ".intent.json" and intent.sha256 == packet.digest(intent_raw)
                 and intent.size == len(intent_raw), "original_phase_intent")
            expected = {key + suffix for suffix in (".raw.json", ".retained.json", ".result.json")}
            if phase == "compile":
                expected.add(row["case_id"] + ".compiled.pdf")
            refs = [RetainedObjectReference.model_validate(ref) for ref in terminal["files"]]
            need(len(refs) == len(expected) and {ref.name for ref in refs} == expected, "original_phase_files")
            for ref in refs:
                raw = development._read(closure.root / lock.journal_directory, ref.name)
                need(ref.sha256 == packet.digest(raw) and ref.size == len(raw), "original_phase_response_binding")
            accumulated[key] = record.reference.model_dump(mode="json")
        terminal_raw = retained(batch.run_terminal, "batch")
        terminal = _json(terminal_raw)
        need(batch.run_terminal.reference.name == "run." + bundle.dispatch.before_checkpoint_sha256 + ".terminal.json"
             and type(terminal.get("requests_sent")) is int and terminal.get("authorizes_retail") is False
             and terminal == {"version": original_channel.VERSION, "state": "completed_unreviewed",
                 "channel_binding": bundle.dispatch.channel_binding.model_dump(mode="json"),
                 "dispatch": batch.dispatch_ack.reference.model_dump(mode="json"), "dispatch_sha256": packet.digest(ack),
                 "before_checkpoint_sha256": bundle.dispatch.before_checkpoint_sha256,
                 "after_checkpoint_sha256": packet.digest(packet.canonical(accumulated)),
                 "parent_terminal": prior_terminal.model_dump(mode="json") if prior_terminal else None,
                 "requests_sent": count, "actual_native_cost_minor": None, "authorizes_retail": False}, "original_checkpoint_chain")
        prior_terminal = original_channel.ObjectRef.model_validate(batch.run_terminal.reference.model_dump())
        prior_dispatch = bundle.dispatch
        names.add(name)
    need(cursor == len(phases) == 80, "original_complete_phase_chain")


def verify_native_development_lock(packet_root: Path, auth: Authorization,
                                   authorization_root: Path, *, require_active: bool = True) -> VerifiedDevelopment:
    """No held-out selection/materialization, model lock or provider access."""
    auth = _active(auth) if require_active else Authorization.model_validate(auth)
    need(auth.state == "authorized", "authorized_record_required")
    funding = read_artifact(authorization_root, auth.funding_evidence)
    raw_lock = read_artifact(authorization_root, auth.native_development_lock)
    lock = load_development_lock(raw_lock)
    need(lock.locked_at <= auth.valid_from, "lock_after_permit")
    closure = _Closure(authorization_root, lock)
    runner_image = _reviewed_runner(closure, lock)
    original = development.Authorization.model_validate(_json(closure.read(lock.development_authorization, "control")))
    need(original.state == "authorized" and original.split == "development" and original.request_limit == 80
         and original.inspector == auth.inspector and original.compiler == auth.compiler, "development_binding")
    worker = WorkerAcceptance.model_validate(_json(closure.read(lock.worker_acceptance, "control")))
    need(original.inspector.policy == auth.inspector.policy == worker.policy_sha256 == POLICY
         and original.inspector.image == auth.inspector.image == worker.image
         and original.expires_at <= worker.definition_expires_at
         and auth.expires_at <= worker.definition_expires_at, "r02_worker_capture_binding")
    native_root = authorization_root / lock.native_directory
    journal = authorization_root / lock.journal_directory
    source_authority = authorization_root / lock.authorization_directory
    # This is the original forty DEVELOPMENT plan and original DEVELOPMENT
    # journal, never a fabricated old authorization for held-out work.
    materialized = closure.relative(lock.native_directory, "materialization-manifest.json", "control")
    need(materialized.sha256 == original.native_manifest_sha256, "development_manifest")
    closure.relative(lock.authorization_directory, original.funding_evidence.path, "control")
    report = development.plan(packet_root, native_root, original, source_authority)
    need(closure.read(lock.development_plan, "control") == packet.canonical(report), "development_plan_changed")
    manifest, cases = inputs.selected_cases(packet_root, "development")
    need(lock.rubric_sha256 == manifest["rubric_sha256"] and len(cases) == 40
         and Counter(c["source_format"] for c in cases) == dict.fromkeys(("pdf", "docx", "tex", "texzip"), 10),
         "complete_development_population")
    registry = _json(closure.read(lock.capture_registry, "control"))
    validations = _json(closure.read(lock.validation_map, "control"))
    expected_ids = {c["case_id"] for c in cases}
    need(registry.get("custody") == "operator_reviewed_native_capture_v1"
         and registry.get("manifest_sha256") == inputs.MANIFEST_SHA
         and registry.get("reviewed_by") == lock.reviewed_by
         and registry.get("reviewed_at") == lock.reviewed_at.isoformat()
         and set(registry.get("captures", {})) == expected_ids and set(validations) == expected_ids,
         "complete_review_registry")
    by_id = {case["case_id"]: case for case in cases}
    for row in report["selected_cases"]:
        source = closure.relative(lock.native_directory, row["source"]["path"], "source")
        need(source.sha256 == row["source"]["sha256"], "development_source_changed")
        for phase in row["phases"]:
            key = row["case_id"] + "." + phase
            for suffix, kind in (("intent", "intent"), ("retained", "retained"), ("result", "result"),
                                 ("raw", "compile_raw" if phase == "compile" else "pdf_raw" if phase == "pdf" else "source_raw")):
                closure.relative(lock.journal_directory, key + "." + suffix + ".json", kind)
        if row["source_format"] in {"tex", "texzip"}:
            closure.relative(lock.journal_directory, row["case_id"] + ".compiled.pdf", "compiled_pdf")
        capture = registry["captures"][row["case_id"]]
        need(capture == development._capture(journal, row), "capture_correlation_changed")
        imported = native.decode(journal, capture, read_artifact(authorization_root, source, inspection.MAX_SOURCE_BYTES),
            row["source_format"], worker_image=auth.inspector.image, worker_policy=auth.inspector.policy,
            compiler_image=auth.compiler.image, compiler_policy=auth.compiler.policy)
        _review_pages(closure, lock.review_directory, validations[row["case_id"]], source.sha256,
                      imported.extraction, by_id[row["case_id"]])
    development._verify_journal(journal, report, native_root, original)
    status = development._status(journal, report)
    phases = [phase for row in status["cases"] for phase in row["phases"].values()]
    need(len(phases) == 80 and all(p["state"] == "captured_unreviewed" for p in phases), "development_capture_incomplete")
    evidence = _json(closure.read(lock.review_evidence, "control"))
    need(evidence.get("state") == "completed_native_development_review"
         and evidence.get("reviewed_by") == lock.reviewed_by
         and evidence.get("reviewed_at") == lock.reviewed_at.isoformat()
         and evidence.get("development_plan_sha256") == lock.development_plan.sha256
         and evidence.get("capture_registry_sha256") == lock.capture_registry.sha256
         and evidence.get("validation_map_sha256") == lock.validation_map.sha256, "review_evidence_binding")
    _original_batches(closure, lock, evidence, original, report, runner_image)
    need(closure.used == set(closure.rows), "unused_or_missing_review_artifact")
    # Re-read exact hashes after decoders/page checks; do not cache an approved
    # object across a changed underlying file or use hashes as reviewer intent.
    for row in lock.files:
        closure.read(row, row.kind)
    need(read_artifact(authorization_root, auth.native_development_lock) == raw_lock, "lock_changed_during_review")
    if require_active:
        _active(auth)
    authority_bytes = closure.bytes + len(raw_lock) + len(funding)
    need(authority_bytes + MAX_BUNDLE_BYTES <= MAX_INPUT_BYTES, "authority_bytes")
    return VerifiedDevelopment(auth.native_development_lock.sha256,
        inputs.digest({name: closure.rows[name].sha256 for name in sorted(closure.used)}),
        lock.development_plan.sha256, tuple(c["case_id"] for c in cases), authority_bytes)


def plan(packet_root: Path, native_root: Path, auth: Authorization,
         authorization_root: Path, *, require_active: bool = True) -> dict[str, Any]:
    """Select no held-out text until the full native40 lock has matched."""
    # Expired allocations may be reconciled read-only. Native execution always
    # uses the active default and rechecks again immediately before each send.
    reviewed = (verify_native_development_lock(packet_root, auth, authorization_root) if require_active
                else verify_native_development_lock(packet_root, auth, authorization_root, require_active=False))
    manifest, cases = inputs.selected_cases(packet_root, "held_out")
    need(len(cases) == 160 and Counter(c["source_format"] for c in cases)
         == dict.fromkeys(("pdf", "docx", "tex", "texzip"), 40), "complete_held_out_population")
    artifact = Artifact(path="materialization-manifest.json", sha256=auth.native_manifest_sha256)
    materialized = _json(read_artifact(native_root, artifact))
    need(materialized.get("packet_manifest_sha256") == inputs.MANIFEST_SHA
         and materialized.get("corpus_sha256") == inputs.CORPUS_SHA, "materialization_corpus")
    rows = materialized.get("cases", [])
    need(type(rows) is list and len(rows) == 160, "exact_native_membership")
    indexed = {r["case_id"]: r for r in rows}
    need(len(indexed) == 160 and set(indexed) == {c["case_id"] for c in cases}, "exact_native_membership")
    selected, total = [], reviewed.authority_bytes + MAX_BUNDLE_BYTES + len(read_artifact(native_root, artifact))
    for case in cases:
        row = indexed[case["case_id"]]
        need(row.get("input_sha256") == inputs.digest(case), "case_changed")
        source = Artifact.model_validate(row["input_artifact"])
        raw = read_artifact(native_root, source, inspection.MAX_SOURCE_BYTES)
        total += len(raw)
        need(total <= MAX_INPUT_BYTES and packet._native(native_root / source.path, case["source_format"]), "source_format_or_bound")
        need(read_artifact(native_root, source, inspection.MAX_SOURCE_BYTES) == raw, "source_changed_during_format_check")
        selected.append({"case_id": case["case_id"], "source_format": case["source_format"],
                         "source": source.model_dump(), "phases": list(development.PHASES if case["source_format"]
                                                                 in {"tex", "texzip"} else development.PHASES[:1])})
    need(sum(len(row["phases"]) for row in selected) == auth.request_limit == 320, "request_population")
    expected_files = {"materialization-manifest.json", *(row["source"]["path"] for row in selected)}
    need(len(expected_files) == 161, "duplicate_native_source")
    expected_directories = {str(parent) for name in expected_files for parent in Path(name).parents if str(parent) != "."}
    pending = [native_root]
    observed: set[str] = set()
    while pending:
        directory = pending.pop()
        development._private(directory, directory=True)
        for path in directory.iterdir():
            relative = str(path.relative_to(native_root))
            need(not path.is_symlink(), "native_link")
            if path.is_dir():
                need(relative in expected_directories, "extra_native_directory")
                pending.append(path)
            else:
                need(relative in expected_files, "extra_native_file")
                development._private(path)
                observed.add(relative)
    need(observed == expected_files, "exact_native_membership")
    need(read_artifact(authorization_root, auth.native_development_lock)
         and read_artifact(native_root, artifact), "input_changed")
    if require_active:
        _active(auth)
    return {"schema_version": VERSION, "split": "held_out", "case_count": 200,
        "split_counts": {"development": 40, "held_out": 160}, "selected_cases": selected,
        "complete_case_registry": manifest["cases"], "maximum_http_requests": 320,
        "reserved_minor": 320 * auth.reserved_minor_per_request,
        "reserved_minor_per_request": auth.reserved_minor_per_request,
        "journal_path": auth.journal_path, "authorization_sha256": inputs.digest(auth.model_dump(mode="json")),
        "native_development_lock_sha256": reviewed.lock_sha256, "reviewed_closure_sha256": reviewed.closure_sha256,
        "tool_sha256": packet.file_digest(Path(__file__)), "provider_requests": 0,
        "processing_authorized": False, "native_approval": False, "actual_native_cost_minor": None,
        "authorizes_retail": False}


class PhaseIntent(Closed):
    schema_version: Literal["held-out-r02-native-service-acquisition-v1"]
    local_intent_id: str = Field(pattern=r"^synth-[0-9]{3}\.(?:source|compile|pdf)$")
    request_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    original_source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    authorization_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    reserved_minor: int = Field(strict=True, gt=0)
    actual_native_cost_minor: None
    created_at: datetime
    replay_authorized: bool = Field(strict=True)

    @model_validator(mode="after")
    def aware(self) -> PhaseIntent:
        need(self.created_at.tzinfo is not None, "intent_time")
        need(self.replay_authorized is False, "intent_replay_forbidden")
        return self


def phase_state(root: Path, key: str, *, reserved_minor: int) -> dict[str, Any]:
    """An intent alone is UNKNOWN with its entire native expense still held."""
    need(re.fullmatch(r"synth-[0-9]{3}\.(?:source|compile|pdf)", key) and type(reserved_minor) is int
         and reserved_minor > 0, "phase_identity")
    intent, result = root / (key + ".intent.json"), root / (key + ".result.json")
    if not intent.exists():
        need(not any((root / (key + suffix)).exists() for suffix in (".result.json", ".raw.json", ".retained.json")),
             "orphan_result")
        return {"state": "never_sent"}
    value = PhaseIntent.model_validate(_json(development._read(root, intent.name, MAX_PHASE_METADATA)))
    need(value.local_intent_id == key and value.reserved_minor == reserved_minor, "intent_changed")
    need(not result.exists(), "terminal_requires_durable_channel")
    return {"state": "unknown_no_replay", "reserved_minor": reserved_minor,
            "actual_native_cost_minor": None, "replay_authorized": False, "reserved_expense_released": False}


def create_phase_intent(root: Path, key: str, value: dict[str, Any]) -> Artifact:
    """Create-only local custody; not a channel ACK or permission to send."""
    value = PhaseIntent.model_validate(value).model_dump(mode="json")
    development._private(root, directory=True)
    raw = packet.canonical(value)
    need(0 < len(raw) <= MAX_PHASE_METADATA, "intent_bound")
    descriptor = os.open(root / "intent.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        development._private(root / "intent.lock")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AcquisitionDenied("held_out_native_journal_busy") from None
        state = phase_state(root, key, reserved_minor=value["reserved_minor"])
        need(state["state"] == "never_sent" and value["local_intent_id"] == key, "intent_not_new")
        count, size = 0, 0
        for path in root.iterdir():
            development._private(path)
            count += 1
            size += path.stat().st_size
            need(count < 2048 and size + len(raw) <= MAX_JOURNAL_BYTES, "journal_bound")
        return Artifact.model_validate(development._new(root, key + ".intent.json", raw))
    finally:
        os.close(descriptor)


def verify_journal(root: Path, report: dict[str, Any], native_root: Path, auth: Authorization) -> None:
    """R02 intent/retained/result validation; no historical journal reinterpretation."""
    for row in report["selected_cases"]:
        original = read_artifact(native_root, Artifact.model_validate(row["source"]), inspection.MAX_SOURCE_BYTES)
        previous = True
        for phase in row["phases"]:
            key = row["case_id"] + "." + phase
            names = {suffix: root / (key + suffix) for suffix in
                     (".intent.json", ".raw.json", ".retained.json", ".result.json")}
            if not names[".intent.json"].exists():
                need(not any(path.exists() for suffix, path in names.items() if suffix != ".intent.json"), "orphan_result")
                if phase == "compile":
                    need(not (root / (row["case_id"] + ".compiled.pdf")).exists(), "orphan_compilation")
                previous = False
                continue
            need(previous, "phase_predecessor_not_captured")
            source = (development._read(root, row["case_id"] + ".compiled.pdf", inspection.MAX_SOURCE_BYTES)
                      if phase == "pdf" else original)
            raw_intent = development._read(root, key + ".intent.json", MAX_PHASE_METADATA)
            intent = PhaseIntent.model_validate(_json(raw_intent))
            need(intent.local_intent_id == key and intent.request_sha256 == packet.digest(_request(source, row, phase))
                 and intent.source_sha256 == packet.digest(source) and intent.original_source_sha256 == packet.digest(original)
                 and intent.authorization_sha256 == report["authorization_sha256"]
                 and intent.reserved_minor == auth.reserved_minor_per_request
                 and auth.valid_from <= intent.created_at < auth.expires_at, "intent_changed")
            if not names[".result.json"].exists():
                previous = False
                continue
            result = PhaseResult.model_validate(_json(development._read(root, key + ".result.json", MAX_PHASE_METADATA)))
            need(result.reserved_minor == auth.reserved_minor_per_request, "result_changed")
            previous = result.state == "captured_unreviewed"
            if result.state == "refused_no_replay":
                need(not names[".raw.json"].exists() and not names[".retained.json"].exists(), "refusal_artifact_conflict")
                continue
            raw = development._read(root, key + ".raw.json", MAX_ARTIFACT if phase == "compile" else inspection.MAX_RESPONSE_BYTES)
            retained = _json(development._read(root, key + ".retained.json", MAX_PHASE_METADATA))
            need(retained == {"intent_sha256": packet.digest(raw_intent), "response": {
                "path": key + ".raw.json", "sha256": packet.digest(raw)}}, "retained_response_changed")
            if previous:
                _validate_capture(root, row, phase, source, raw, auth)


def status(root: Path, report: dict[str, Any], auth: Authorization) -> dict[str, Any]:
    rows = []
    for row in report["selected_cases"]:
        phases = {}
        for phase in row["phases"]:
            key = row["case_id"] + "." + phase
            if (root / (key + ".result.json")).exists():
                phases[phase] = PhaseResult.model_validate(_json(development._read(root,
                    key + ".result.json", MAX_PHASE_METADATA))).model_dump(mode="json")
            elif (root / (key + ".intent.json")).exists():
                phases[phase] = {"state": "unknown_no_replay", "reserved_minor": auth.reserved_minor_per_request,
                                 "actual_native_cost_minor": None, "replay_authorized": False}
            else:
                phases[phase] = {"state": "never_sent"}
        rows.append({"case_id": row["case_id"], "phases": phases})
    return {"schema_version": VERSION, "cases": rows, "native_approval": False,
            "processing_authorized": False, "actual_native_cost_minor": None,
            "reserved_expense_released": False, "authorizes_retail": False}


def execute(packet_root: Path, native_root: Path, auth: Authorization, authorization_root: Path,
            journal: Path, *, channel: Any, context: Any, initialize: bool = False,
            maximum_requests: int = 1, transport: NativeTransport | None = None) -> dict[str, Any]:
    """One source-level batch; native Job/dispatch qualification is still separate."""
    from evaluation.native80_r02_v1.channel import Channel, JobContext

    need(type(channel) is Channel and type(maximum_requests) is int
         and maximum_requests == channel.dispatch.maximum_requests, "exact_durable_channel_required")
    context = JobContext.model_validate(context)
    report = plan(packet_root, native_root, auth, authorization_root)
    _active(auth)
    need(journal.is_absolute() and str(journal.resolve()) == str(journal) == auth.journal_path, "journal_authorization_mismatch")
    with development.locked(journal, report, create=initialize):
        try:
            verify_journal(journal, report, native_root, auth)
            observed = status(journal, report, auth)
            need(not any(p["state"] == "unknown_no_replay" for r in observed["cases"] for p in r["phases"].values()),
                 "unknown_reconcile_only")
            channel.begin(journal, report, initialize=initialize, maximum_requests=maximum_requests, context=context)
            sender = transport or development.ServiceTransport()
            sent = 0
            for row in report["selected_cases"]:
                original = read_artifact(native_root, Artifact.model_validate(row["source"]), inspection.MAX_SOURCE_BYTES)
                for phase in row["phases"]:
                    key = row["case_id"] + "." + phase
                    result_path = journal / (key + ".result.json")
                    if result_path.exists():
                        prior = PhaseResult.model_validate(_json(development._read(journal, result_path.name, MAX_PHASE_METADATA)))
                        if prior.state != "captured_unreviewed":
                            break
                        continue
                    if sent == maximum_requests:
                        terminal = channel.finish()
                        return {"status": status(journal, report, auth), "terminal": terminal.model_dump(mode="json"), "requests_sent": sent}
                    source = development._read(journal, row["case_id"] + ".compiled.pdf", inspection.MAX_SOURCE_BYTES) if phase == "pdf" else original
                    payload = _request(source, row, phase)
                    _active(auth)
                    create_phase_intent(journal, key, {"schema_version": VERSION, "local_intent_id": key,
                        "request_sha256": packet.digest(payload), "source_sha256": packet.digest(source),
                        "original_source_sha256": packet.digest(original), "authorization_sha256": report["authorization_sha256"],
                        "reserved_minor": auth.reserved_minor_per_request, "actual_native_cost_minor": None,
                        "created_at": datetime.now(UTC), "replay_authorized": False})
                    channel.before_send(journal, key)
                    _active(auth)
                    sent += 1
                    try:
                        raw = (sender.compile(auth.compiler, source, row["source_format"]) if phase == "compile"
                               else sender.inspect(auth.inspector, source, "pdf" if phase == "pdf" else row["source_format"]))
                        need(type(raw) is bytes and 0 < len(raw) <= (MAX_ARTIFACT if phase == "compile" else inspection.MAX_RESPONSE_BYTES), "response_bound")
                        response = journal_new(journal, key + ".raw.json", raw)
                        journal_new(journal, key + ".retained.json", packet.canonical({
                            "intent_sha256": packet.digest(development._read(journal, key + ".intent.json", MAX_PHASE_METADATA)),
                            "response": response.model_dump(mode="json")}))
                    except ResumeProcessingUnavailable:
                        raise AcquisitionDenied("held_out_native_unknown_reconcile_only") from None
                    except (inspection.DocumentInspectionError, ResumeLayoutError) as error:
                        if isinstance(error, inspection.DocumentInspectionError) and error.status_code != 422:
                            raise AcquisitionDenied("held_out_native_unknown_reconcile_only") from None
                        result = PhaseResult(state="refused_no_replay", reserved_minor=auth.reserved_minor_per_request,
                                             actual_native_cost_minor=None, replay_authorized=False)
                        journal_new(journal, key + ".result.json", packet.canonical(result.model_dump(mode="json")))
                        channel.terminal(journal, key)
                        break
                    try:
                        _validate_capture(journal, row, phase, source, raw, auth, create_pdf=True)
                        state: Literal["captured_unreviewed", "invalid_response_no_replay"] = "captured_unreviewed"
                    except Exception:
                        state = "invalid_response_no_replay"
                    result = PhaseResult(state=state, reserved_minor=auth.reserved_minor_per_request,
                                         actual_native_cost_minor=None, replay_authorized=False)
                    journal_new(journal, key + ".result.json", packet.canonical(result.model_dump(mode="json")))
                    channel.terminal(journal, key)
                    if state != "captured_unreviewed":
                        break
            terminal = channel.finish()
            return {"status": status(journal, report, auth), "terminal": terminal.model_dump(mode="json"), "requests_sent": sent}
        except BaseException:
            try:
                channel.stop(journal)
            except BaseException:
                pass  # Original durable claims remain; never repair by POST.
            raise AcquisitionDenied("held_out_native_unknown_or_refused_no_replay") from None
