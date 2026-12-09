"""Selected R02 held-out source/image verifier; no old receipt reinterpretation.

The runtime never imports this module. Native source, complete CI, stock Build,
identity custody and exact-image Native17 proof require explicit fresh reads.
"""
from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path

from evaluation import development40_r02_qualification as producer
from evaluation.native80_r02_v1 import contracts

ROOT = Path(__file__).resolve().parents[3]
ENTRY = "backend/evaluation/native80_r02_v1/job.py"
VERSION = "held-out-r02-native-source-v1"
need, digest = producer.need, producer.digest


def source_identity(root):
    """Committed controller import closure; current app role stays source-only."""
    controller = producer.source_identity(root)
    runtime = runner_source(root)
    body = {"schema_version": VERSION, "controller_source": controller,
            "runner_source": runtime, "source_only": True, "native_approval": False,
            "processing_authorized": False, "native_runner_eligible": False,
            "retained_producer_proof": False, "provider_calls": 0}
    return body | {"controller_sha256": digest(body)}


def runner_source(root):
    observed = producer.runtime_source(root, entry=ENTRY)
    # Producer proof is source data, not import permission or an old receipt.
    proof = {name: observed[name] for name in ("app_compatibility_sha256", "app_sha256", "app_files")}
    return {name: value for name, value in observed.items()
            if name not in {"semantic_entry_sha256", "channel_sha256"}} | {
                "proof_inputs_sha256": digest(proof)}


def verify_qualified_runner(plan, raw, *, runner_root, controller_ci_run_id, profile,
                            raw_identity_profile, raw_worker_acceptance):
    from infra.gcp import native_quality_r02_isolation as resources
    from infra.gcp import schema27_patched_app_successor as profiled

    from evaluation.native80_r02_v1 import isolation

    receipt = isolation.bound_runner(plan, raw)
    need(type(controller_ci_run_id) is int and controller_ci_run_id > 0
         and plan.valid_from <= datetime.now(UTC) < plan.expires_at, "r02_active_held_out_plan")
    need(os.environ.get("CLOUDSDK_CORE_DISABLE_FILE_LOGGING") == "true"
         and os.environ.get("CLOUDSDK_CORE_LOG_HTTP") == "false", "r02_safe_logging")
    resources.checked_profile(profile)
    identity, observed = source_identity(ROOT), runner_source(runner_root)
    need(plan.controller_sha256 == identity["controller_sha256"]
         and all(value == getattr(receipt, name) for name, value in observed.items())
         and all(observed[name] == identity["runner_source"][name] for name in
                 ("entry_sha256", "runtime_dependencies_sha256", "component_sha256")), "r02_actual_runner_source")
    observer = profiled.SourceBoundary(runner_root, profile)
    observer.verify_source_image(release=receipt.release, image_digest=receipt.image.split("@", 1)[1],
        build_id=receipt.build_id, ci_run_id=receipt.ci_run_id)
    q = producer.q
    ci = q._successful_ci(observer, runner_root, receipt.release, receipt.ci_run_id)
    build = observer._cloud("builds", "describe", receipt.build_id, "--region", isolation.REGION)
    need(digest(ci) == receipt.ci_metadata_sha256 and digest(build) == receipt.build_metadata_sha256,
         "r02_native_metadata_custody")
    q._successful_ci(profiled.SourceBoundary(ROOT, profile), ROOT,
                     identity["controller_source"]["release"], controller_ci_run_id)
    worker = resources._verify_worker_acceptance(plan, profile=profile, observer=observer)
    producer.verify_bound_proofs(receipt, profile=profile, worker=worker,
        raw_identity_profile=raw_identity_profile, raw_worker_acceptance=raw_worker_acceptance)
    need(source_identity(ROOT) == identity and runner_source(runner_root) == observed
         and plan.valid_from <= datetime.now(UTC) < plan.expires_at, "r02_verification_source_changed")
    return {"schema_version": "held-out-r02-native-runner-verified-v1",
            "runner_receipt_sha256": hashlib.sha256(raw).hexdigest(), "application_family": contracts.FAMILY,
            "controller_sha256": identity["controller_sha256"], "runner_release": receipt.release,
            "fresh_source_CI_Build_verified": True, "memory_qualified": False,
            "native_approval": False, "processing_authorized": False, "authorizes_retail": False}
