"""Explicit R02/patched evaluator boundary over real three-caller snapshots.

No snapshot is rewritten for a historical validator. Native reads happen only
inside the explicitly invoked verifier, never at import or offline checking.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from evaluation.native80_r02_v1 import contracts

from infra.gcp import document_patched_engine_release as patched
from infra.gcp import native_quality_acquisition_isolation as old
from infra.gcp import schema27_mixed_identity_profile as identities
from infra.gcp import schema27_patched_app_successor as app

ROOT = Path(__file__).resolve().parents[2]
Plan = old.Plan
need, digest = old.need, old.digest


def checked_profile(profile):
    need(type(profile) is identities.Profile, "r02_profile_type")
    profile.verify_custody()
    return profile


def check_evaluation_workers(plan, inspector, compiler, *, profile):
    plan = old.checked_plan(plan)
    _check_workers(plan, inspector, compiler, profile=profile)


def _check_workers(plan, inspector, compiler, *, profile):
    """Shared fields only; each selected entry validates its own Plan first."""
    profile = checked_profile(profile)
    documents, tex = old.documents, old.tex
    need(inspector["service"].get("uid") == plan.inspector_service_uid
         and inspector["revision"].get("uid") == plan.inspector_revision_uid
         and compiler["service"].get("uid") == plan.compiler_service_uid
         and compiler["revision"].get("uid") == plan.compiler_revision_uid, "worker_plan_identity")
    expected = documents.render(plan.inspector_image, plan.inspector_release, source_patched_engine=True)
    old._service_configuration(inspector, expected, documents)
    need(plan.compiler_image == tex.ACCEPTED_IMAGE, "r02_compiler_image")
    old._service_configuration(compiler, tex.render(plan.compiler_image, plan.compiler_release,
                                                  coordinator_phase=True), tex)
    wanted = [{"role": "roles/run.invoker", "members": sorted("serviceAccount:" + account for account in
               (profile.transition.new_api.email, documents.UPLOAD_COORDINATOR, old.EVALUATOR))}]
    bindings, maintenance = documents.service_bindings_without_maintenance(inspector["service_iam"], documents.SERVICE)
    if maintenance:
        documents.validate_maintenance_identity(inspector)
    need(bindings == wanted and documents._bindings(compiler["service_iam"]) == wanted,
         "r02_exact_three_invokers")
    for snapshot in (inspector, compiler):
        _no_api_grant(snapshot["project_iam"], profile, "r02_worker_api_project_grant")


def _no_api_grant(policy, profile, reason):
    api = "serviceAccount:" + checked_profile(profile).transition.new_api.email
    need(not any(api in row["members"] for row in
                 old.documents._bindings(policy, project_conditions=True)), reason)


def check_identity_bucket(plan, snapshot, *, profile):
    old.check_identity_bucket(plan, snapshot)
    _no_api_grant(snapshot["project_iam"], profile, "r02_api_project_grant")
    _no_api_grant(snapshot["bucket_iam"], profile, "r02_api_bucket_grant")


def check(plan, snapshot, *, controller_sha256, profile):
    plan = old.checked_plan(plan)
    need(plan.controller_sha256 == controller_sha256 and plan.valid_from <= datetime.now(UTC) < plan.expires_at,
         "r02_active_controller_plan")
    check_identity_bucket(plan, snapshot, profile=profile)
    check_evaluation_workers(plan, snapshot["inspector"], snapshot["compiler"], profile=profile)
    return {"schema_version": "native-quality-r02-isolation-v1", "configuration_matches": True,
            "plan_sha256": digest(plan.model_dump(mode="json")), "native_approval": False,
            "processing_authorized": False, "funding_authorized": False}


def worker_snapshot(observer, module):
    """Bounded stock metadata reads; all returned native fields remain intact."""
    service = observer._get("run", module.RESOURCE)
    cloud = observer._cloud
    def identity(account):
        return cloud("iam", "service-accounts", "describe", account)
    def keys(account):
        return {"keys": cloud("iam", "service-accounts", "keys", "list", "--iam-account", account)}
    result = {"service": service, "revision": observer._get("run", service["latestReadyRevision"]),
              "service_iam": cloud("run", "services", "get-iam-policy", module.SERVICE, "--region", old.REGION),
              "project_iam": cloud("projects", "get-iam-policy", old.PROJECT),
              "service_account": identity(module.SERVICE_ACCOUNT), "service_account_keys": keys(module.SERVICE_ACCOUNT),
              "upload_coordinator_service_account": identity(old.documents.UPLOAD_COORDINATOR),
              "upload_coordinator_service_account_keys": keys(old.documents.UPLOAD_COORDINATOR)}
    _, maintenance = old.documents.service_bindings_without_maintenance(result["service_iam"], module.SERVICE)
    if maintenance:
        result["maintenance_service_account"] = identity(old.documents.MAINTENANCE_ACCOUNT)
        result["maintenance_service_account_keys"] = keys(old.documents.MAINTENANCE_ACCOUNT)
        result["maintenance_role"] = cloud("iam", "roles", "describe",
            old.documents.MAINTENANCE_ROLE.rsplit("/", 1)[1], "--project", old.PROJECT)
    return result


def verify_worker_acceptance(plan, *, profile, observer):
    """Genuine exact-image Native17 evidence plus separately selected evaluator IAM.

    The release Probe's lower evidence/acceptance verifier is reused only after
    our complete real three-caller resource check; its frozen two-caller
    preflight is never given a filtered or fabricated snapshot.
    """
    plan = old.checked_plan(plan)
    return _verify_worker_acceptance(plan, profile=profile, observer=observer)


def _verify_worker_acceptance(plan, *, profile, observer):
    """Caller has validated its selected Plan; no permit is converted here."""
    profile = checked_profile(profile)
    need(type(observer) is app.SourceBoundary and observer.identity_profile == profile,
         "r02_profiled_observer")
    profile.verify_principals(lambda email: identities.read_identity(observer, email))
    before = {"inspector": worker_snapshot(observer, old.documents),
              "compiler": worker_snapshot(observer, old.tex)}
    _check_workers(plan, **before, profile=profile)
    metadata = before["inspector"]["service"]
    probe = patched.current_probe(profile, plan.inspector_image, metadata, read_only_release=True)
    need(probe.source.commit == plan.inspector_release and probe.POLICY == contracts.POLICY,
         "r02_inspector_source")
    need(probe.policy_for_serving(metadata, plan.inspector_image) == probe.POLICY
         and metadata.get("uid") == probe.SERVICE_UID
         and metadata.get("labels", {}).get("hirewiz-refresh-job")
         == "hirewiz-doc-six-" + probe.handles(probe.build)["corpus"]["nonce"][:12],
         "r02_serving_worker_identity")
    clients = probe.clients()
    try:
        accepted = probe._acceptance(clients, fresh=False)
    finally:
        clients.close()
    proof = contracts.WorkerAcceptance.model_validate(asdict(accepted) | {
        "schema_version": "r02-patched-worker-acceptance-v1", "engine_version": "1.4.7",
        "source_commit": probe.source.commit, "qualification_sha256": probe.source.qualification_sha256})
    need(proof.image == plan.inspector_image and plan.expires_at <= proof.definition_expires_at,
         "r02_worker_processing_window")
    after = {"inspector": worker_snapshot(observer, old.documents),
             "compiler": worker_snapshot(observer, old.tex)}
    _check_workers(plan, **after, profile=profile)
    need(before == after, "r02_worker_changed_during_proof")
    return proof
