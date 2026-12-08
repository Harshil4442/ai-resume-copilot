"""New R02 producer qualification; application source roles remain non-native.

The unchanged development transport/semantic/channel bytes are runtime inputs.
Controller, runtime, application and worker identities are bound separately.
No import, source-only result or receipt JSON grants funding or processing.
"""
from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path

from infra.gcp import native_quality_acquisition_isolation as original
from infra.gcp import native_quality_r02_isolation as resources
from infra.gcp import schema27_patched_app_successor as profiled

from evaluation.native80_r02_v1 import contracts
from scripts import qualify_native_quality_acquisition as q

ROOT = Path(__file__).resolve().parents[2]
ENTRY = contracts.TRANSPORT_ENTRY
QualifiedRunner = contracts.QualifiedRunner
need, digest = original.need, original.digest
COMPONENTS = ("backend/evaluation/development40_r02_qualification.py",
              "infra/gcp/native_quality_r02_isolation.py",
              "backend/evaluation/native80_r02_v1/qualification.py",
              "backend/evaluation/native80_r02_v1/isolation.py")
RUNTIME_DATA = ("backend/scripts/schema27_app_r02_release_contract.py",
                "backend/scripts/schema27_app_release_contract.py",
                "backend/scripts/schema25_app_release_contract_v3.py",
                "backend/scripts/qualify_native_quality_acquisition.py", ENTRY,
                contracts.SEMANTIC_ENTRY, "backend/scripts/native_acquisition_channel.py")
RUNBOOK = "docs/runbooks/NATIVE_QUALITY_R02_PATCHED_V1.md"


def _closure(root, seeds):
    need(root.is_absolute() and root.resolve() == root, "r02_source_root")
    head = q.git(root, "rev-parse", "HEAD").decode().strip()
    need(not q.git(root, "status", "--porcelain", "--untracked-files=all"), "r02_clean_source")
    from evaluation.native_acquisition_v2 import qualification as graph
    values = graph._imports(root, tuple(seeds), head, q)
    need(q.git(root, "rev-parse", "HEAD").decode().strip() == head, "r02_source_changed")
    return head, values


def source_identity(root):
    head, dependencies = _closure(root, COMPONENTS)
    for name in ("Dockerfile", "backend/pyproject.toml", "backend/uv.lock", ".github/workflows/ci.yml", RUNBOOK,
                 "backend/tests/test_native80_r02_review.py", "backend/tests/test_native80_r02_source.py"):
        raw = (root / name).read_bytes()
        need(raw == q.git(root, "show", head + ":" + name), "r02_controller_proof_not_committed")
        dependencies[name] = hashlib.sha256(raw).hexdigest()
    body = {"schema_version": "native80-r02-controller-source-v1", "release": head,
            "git_tree": q.git(root, "rev-parse", head + "^{tree}").decode().strip(),
            "application_family": contracts.FAMILY, "controller_dependencies": dependencies,
            "source_only": True, "native_approval": False, "processing_authorized": False}
    return body | {"controller_sha256": digest(body)}


def runtime_source(root, *, entry=ENTRY):
    need(entry in {ENTRY, "backend/evaluation/native80_r02_v1/job.py"}, "r02_runtime_entry")
    head, files = _closure(root, (entry,))
    from evaluation.native_acquisition_v2 import qualification as graph
    for name in (*RUNTIME_DATA, *graph.SOURCE_ASSETS, "Dockerfile", "backend/pyproject.toml", "backend/uv.lock"):
        raw = (root / name).read_bytes()
        need(raw == q.git(root, "show", head + ":" + name), "r02_runtime_data_not_committed")
        files[name] = hashlib.sha256(raw).hexdigest()
    need(files[contracts.SEMANTIC_ENTRY] == contracts.SEMANTIC_SHA256
         and files["backend/scripts/native_acquisition_channel.py"] == contracts.CHANNEL_SHA256,
         "r02_original_capture_ABI")
    need(b"COPY backend/ ./" in (root / "Dockerfile").read_bytes(), "r02_runtime_not_copied")
    selected = profiled.qualify_selected(root, head)
    need(selected.app_sha256 == contracts.APP_SHA256 and selected.app_files == contracts.APP_FILES,
         "r02_runtime_application")
    body = {"schema_version": "native80-r02-runtime-source-v1", "entry_path": entry,
            "runtime_dependencies": files, "application_family": contracts.FAMILY,
            "app_compatibility_sha256": selected.qualification_sha256}
    return {"release": head, "git_tree": q.git(root, "rev-parse", head + "^{tree}").decode().strip(),
            "qualification_sha256": digest(body), "runtime_dependencies_sha256": digest(files),
            "component_sha256": digest({name: files[name] for name in (entry, contracts.SEMANTIC_ENTRY,
                                        "backend/scripts/native_acquisition_channel.py")}),
            "entry_sha256": files[entry], "semantic_entry_sha256": contracts.SEMANTIC_SHA256,
            "channel_sha256": contracts.CHANNEL_SHA256,
            "app_compatibility_sha256": selected.qualification_sha256,
            "app_sha256": selected.app_sha256, "app_files": selected.app_files}


def runner_source(root):
    return {name: value for name, value in runtime_source(root).items()
            if name not in {"app_compatibility_sha256", "app_sha256", "app_files"}}


def bound_runner(plan, raw):
    original.checked_plan(plan)
    need(type(raw) is bytes and 0 < len(raw) <= 16384
         and hashlib.sha256(raw).hexdigest() == plan.qualified_runner_receipt_sha256, "r02_receipt_bytes")
    # Reject duplicate keys before strict JSON scalar/datetime parsing.
    from evaluation.native_acquisition_v2.engine import _json
    _json(raw)
    result = QualifiedRunner.model_validate_json(raw)
    need(result.observed_at.tzinfo is not None and result.release != q.HISTORICAL_RELEASE, "r02_receipt_time")
    return result


def expected_job(plan, raw_runner, *, batch):
    runner = bound_runner(plan, raw_runner)
    need(type(batch) is int and 0 <= batch < 9, "r02_batch")
    from evaluation.native_acquisition_v2.engine import TransportResourcePlan, _transport_template
    retained = TransportResourcePlan.model_validate(plan.model_dump())
    return _transport_template(retained, runner.image, batch)


def check_job(plan, raw_runner, job, *, batch):
    original.checked_plan(plan)
    need(job.get("name") == f"projects/{original.PROJECT}/locations/{original.REGION}/jobs/{plan.job_name}"
         and type(job.get("uid")) is str and bool(job["uid"])
         and str(job.get("generation")) == str(job.get("observedGeneration"))
         and str(job.get("generation", "")).isdigit() and int(job["generation"]) > 0
         and job.get("reconciling", False) is False
         and job.get("terminalCondition", {}).get("state") == "CONDITION_SUCCEEDED"
         and not any(job.get(k) for k in ("startExecutionToken", "runExecutionToken", "binaryAuthorization",
                                         "overrides", "runOverrides", "containerOverrides")), "r02_job_identity")
    need(original.documents._same(job.get("template"), expected_job(plan, raw_runner, batch=batch)), "r02_job_template")


def check_future_bundle(plan, raw_runner, raw, *, batch):
    from evaluation.native_acquisition_v2.engine import _json
    from scripts.native_acquisition_job import Bundle
    runner = bound_runner(plan, raw_runner)
    need(type(batch) is int and 0 <= batch < 9 and type(raw) is bytes and 0 < len(raw) <= 256 * 1024
         and hashlib.sha256(raw).hexdigest() == plan.bundle_sha256, "r02_bundle_bytes")
    bundle = Bundle.model_validate(_json(raw))
    auth = bundle.authorization
    need(bundle.entry_sha256 == runner.semantic_entry_sha256 and bundle.job_name == plan.job_name
         and bundle.configuration.namespace == plan.namespace
         and auth.experiment_id == plan.experiment_id and auth.state == "authorized" and auth.request_limit == 80
         and auth.funding_evidence.sha256 == plan.funding_evidence_sha256
         and bundle.dispatch.external_authority_review.sha256 == plan.native_dispatch_review_sha256
         and digest(auth.model_dump(mode="json")) == plan.acquisition_authorization_sha256, "r02_bundle_authorization")
    need(auth.valid_from <= plan.valid_from < plan.expires_at <= auth.expires_at
         and auth.journal_path == original.WORKSPACE + "/journal"
         and auth.inspector.url == original.documents.ACCEPTED_ORIGIN + "/inspect"
         and auth.inspector.image == plan.inspector_image and auth.inspector.policy == contracts.POLICY
         and auth.compiler.url == original.tex.ACCEPTED_ORIGIN + "/compile"
         and auth.compiler.image == plan.compiler_image and auth.compiler.policy == original.tex.POLICY_SHA256,
         "r02_bundle_workers")
    need(len(bundle.native_files) == 41 and {row.path for row in bundle.native_files} >= {"materialization-manifest.json"}
         and bundle.dispatch.maximum_requests == (1 if batch == 0 else 9 if batch == 8 else 10), "r02_bundle_population")


def verify_bound_proofs(receipt, *, profile, worker, raw_identity_profile, raw_worker_acceptance):
    """Raw artifact custody and native values are separate, exact bindings."""
    from infra.gcp import schema27_mixed_identity_profile as identities

    from evaluation.native_acquisition_v2.engine import _json

    for raw, stamp in ((raw_identity_profile, receipt.identity_profile_sha256),
                       (raw_worker_acceptance, receipt.inspector_acceptance_sha256)):
        need(type(raw) is bytes and 0 < len(raw) <= 1024 * 1024
             and hashlib.sha256(raw).hexdigest() == stamp, "r02_proof_bytes")
    retained_profile = identities.Profile.from_dict(_json(raw_identity_profile))
    retained_worker = contracts.WorkerAcceptance.model_validate(_json(raw_worker_acceptance))
    need(retained_profile == profile and retained_worker == worker, "r02_native_proof_values")
    resources.checked_profile(retained_profile)


def verify_qualified_runner(plan, raw, *, runner_root, controller_ci_run_id, profile,
                            raw_identity_profile, raw_worker_acceptance):
    receipt = bound_runner(plan, raw)
    need(type(controller_ci_run_id) is int and controller_ci_run_id > 0
         and plan.valid_from <= datetime.now(UTC) < plan.expires_at, "r02_active_controller_CI")
    need(os.environ.get("CLOUDSDK_CORE_DISABLE_FILE_LOGGING") == "true"
         and os.environ.get("CLOUDSDK_CORE_LOG_HTTP") == "false", "r02_safe_logging")
    resources.checked_profile(profile)
    own, observed = source_identity(ROOT), runtime_source(runner_root)
    need(plan.controller_sha256 == own["controller_sha256"]
         and all(value == getattr(receipt, name) for name, value in observed.items()), "r02_runner_source")
    observer = profiled.SourceBoundary(runner_root, profile)
    observer.verify_source_image(release=receipt.release, image_digest=receipt.image.split("@", 1)[1],
                                 build_id=receipt.build_id, ci_run_id=receipt.ci_run_id)
    ci = q._successful_ci(observer, runner_root, receipt.release, receipt.ci_run_id)
    build = observer._cloud("builds", "describe", receipt.build_id, "--region", original.REGION)
    need(digest(ci) == receipt.ci_metadata_sha256 and digest(build) == receipt.build_metadata_sha256,
         "r02_native_metadata_custody")
    # SourceBoundary selects R02's verify_native_ci (including retained protocol
    # and retained-v3 steps), rather than manufacturing a three-step substitute.
    q._successful_ci(profiled.SourceBoundary(ROOT, profile), ROOT, own["release"], controller_ci_run_id)
    worker = resources.verify_worker_acceptance(plan, profile=profile, observer=observer)
    verify_bound_proofs(receipt, profile=profile, worker=worker,
                        raw_identity_profile=raw_identity_profile, raw_worker_acceptance=raw_worker_acceptance)
    need(source_identity(ROOT) == own and runtime_source(runner_root) == observed
         and plan.valid_from <= datetime.now(UTC) < plan.expires_at, "r02_source_changed")
    return {"runner_receipt_sha256": hashlib.sha256(raw).hexdigest(), "fresh_source_CI_Build_verified": True,
            "native_approval": False, "processing_authorized": False, "funding_authorized": False}
