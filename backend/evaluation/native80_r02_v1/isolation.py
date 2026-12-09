"""Opt-in R02 held-out isolation; old V2 plans/receipts remain unchanged.

The pure input catalog and UNKNOWN accounting retain the original bounds. The
new runner and origin select actual R02 source and patched worker native proof.
"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from evaluation.native80_r02_v1 import channel as c
from evaluation.native80_r02_v1 import engine as e
from evaluation.native80_r02_v1 import job as j
from evaluation.native80_r02_v1.contracts import HeldOutQualifiedRunner as QualifiedRunner
from evaluation.native_acquisition_v2 import isolation as original
from evaluation.native_acquisition_v2.isolation import Closed as Closed

ROOT = Path(__file__).resolve().parents[3]
PROJECT, REGION, PROJECT_NUMBER = original.PROJECT, original.REGION, original.PROJECT_NUMBER
EVALUATOR, BUCKET, ROLE = original.EVALUATOR, original.BUCKET, original.ROLE
RUNNER_REPOSITORY, SHA = original.RUNNER_REPOSITORY, original.SHA
MAX_COMMON_FILES, MAX_INPUT_OBJECTS = original.MAX_COMMON_FILES, original.MAX_INPUT_OBJECTS
RESERVED_VARIABLE_INPUT_BYTES = original.RESERVED_VARIABLE_INPUT_BYTES
IsolationDenied, need, digest = original.IsolationDenied, original.need, original.digest
VERSION: Literal["held-out-r02-native-isolation-v1"] = "held-out-r02-native-isolation-v1"
ENTRY = "backend/evaluation/native80_r02_v1/job.py"
_ports, _development_reads = original._ports, original._development_reads


class Plan(Closed):
    schema_version: Literal["held-out-r02-native-isolation-v1"] = VERSION
    purpose: Literal["unreviewed_held_out_capture_no_model_no_retail"]
    evaluator: Literal["hirewiz-quality-dev@ai-resume-parser-482412.iam.gserviceaccount.com"]
    evaluator_uid: str = Field(pattern=r"^[0-9]{19,21}$")
    bucket: Literal["hirewiz-quality-dev-482412-20261031"]
    bucket_metageneration: str = Field(pattern=r"^[1-9][0-9]{0,19}$")
    experiment_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{7,79}$")
    valid_from: datetime
    expires_at: datetime
    controller_sha256: str = Field(pattern="^" + SHA + "$")
    job_name: str = Field(pattern=r"^hirewiz-quality-held-out-[a-z0-9-]{8,32}$")
    qualified_runner_receipt_sha256: str = Field(pattern="^" + SHA + "$")
    inspector_service_uid: str = Field(min_length=1, max_length=128)
    inspector_revision_uid: str = Field(min_length=1, max_length=128)
    compiler_service_uid: str = Field(min_length=1, max_length=128)
    compiler_revision_uid: str = Field(min_length=1, max_length=128)
    inspector_image: str = Field(pattern=r"^us-central1-docker\.pkg\.dev/ai-resume-parser-482412/cloud-run-source-deploy/hirewiz-document-inspector@sha256:" + SHA + "$")
    compiler_image: str = Field(pattern=r"^us-central1-docker\.pkg\.dev/ai-resume-parser-482412/cloud-run-source-deploy/hirewiz-native-tex@sha256:" + SHA + "$")
    inspector_release: str = Field(pattern=r"^[a-f0-9]{40}$")
    compiler_release: str = Field(pattern=r"^[a-f0-9]{40}$")
    funding_evidence_sha256: str = Field(pattern="^" + SHA + "$")
    acquisition_authorization_sha256: str = Field(pattern="^" + SHA + "$")
    native_development_lock_sha256: str = Field(pattern="^" + SHA + "$")
    native_dispatch_review_sha256: str = Field(pattern="^" + SHA + "$")
    input_catalog_sha256: str = Field(pattern="^" + SHA + "$")
    input_budget_sha256: str = Field(pattern="^" + SHA + "$")
    bundle_name: str = Field(pattern=r"^input\.bundle\.(?:[0-2][0-9]|3[0-2])\.json$")
    bundle_generation: str = Field(pattern=r"^[1-9][0-9]{0,20}$")
    bundle_sha256: str = Field(pattern="^" + SHA + "$")

    @model_validator(mode="after")
    def finite(self) -> Plan:
        need(all(value.tzinfo is not None for value in (self.valid_from, self.expires_at))
             and self.valid_from < self.expires_at <= self.valid_from + timedelta(days=1), "window")
        return self

    @property
    def namespace(self) -> str:
        return f"gs://{self.bucket}/quality-held-out/{self.experiment_id}/"

    @property
    def condition(self) -> dict[str, str]:
        prefix = f"projects/_/buckets/{self.bucket}/objects/quality-held-out/{self.experiment_id}/"
        start, end = (value.astimezone(UTC).isoformat().replace("+00:00", "Z")
                      for value in (self.valid_from, self.expires_at))
        return {"title": "quality-held-out-" + self.experiment_id,
            "expression": ('resource.type == "storage.googleapis.com/Object" && '
                f'resource.name.startsWith("{prefix}") && request.time >= timestamp("{start}") && '
                f'request.time < timestamp("{end}")')}


def checked_plan(value: Plan) -> Plan:
    need(type(value) is Plan, "r02_plan_type")
    return Plan.model_validate(value)


def bound_runner(plan: Plan, raw: bytes) -> QualifiedRunner:
    plan = checked_plan(plan)
    need(type(raw) is bytes and 0 < len(raw) <= 16384
         and hashlib.sha256(raw).hexdigest() == plan.qualified_runner_receipt_sha256, "runner_receipt_bytes")
    e._json(raw)
    result = QualifiedRunner.model_validate_json(raw)
    need(result.observed_at.tzinfo is not None, "runner_receipt_time")
    return result


class CommonInput(Closed):
    group: Literal["native", "authority"]
    path: str = Field(pattern="^" + e.PATH + "$", max_length=512)
    kind: str = Field(min_length=1, max_length=32)
    object: c.ObjectRef

    @model_validator(mode="after")
    def finite(self) -> CommonInput:
        if self.group == "native":
            maximum = e.MAX_METADATA if self.path == "materialization-manifest.json" else e.inspection.MAX_SOURCE_BYTES
            need(self.kind == "source" and self.object.size <= maximum, "catalog_native_bound")
        else:
            need(self.kind in e.AUTHORITY_KINDS and self.object.size <= e.AUTHORITY_KINDS[self.kind][1], "catalog_authority_bound")
        return self


class InputCatalog(Closed):
    """One mirrored input union; origin references remain inside exact raw bytes."""
    schema_version: Literal["held-out-r02-native-input-catalog-v1"]
    provenance: Literal["mirrored_bytes_original_references_retained"]
    namespace: str = Field(pattern=r"^gs://[a-z0-9][a-z0-9._-]{2,221}/quality-held-out/[a-z0-9][a-z0-9-]{7,79}/$")
    native_development_lock_sha256: str = Field(pattern="^" + SHA + "$")
    common_files: list[CommonInput] = Field(min_length=162, max_length=MAX_COMMON_FILES)

    @model_validator(mode="after")
    def finite(self) -> InputCatalog:
        rows = self.common_files
        keys = [(row.group, row.path) for row in rows]
        need(keys == sorted(keys) and len(set(keys)) == len(keys), "catalog_order_or_alias")
        need(all(row.object.name == f"input.common.{index:04}" for index, row in enumerate(rows)), "catalog_fixed_names")
        for group in ("native", "authority"):
            paths = [row.path for row in rows if row.group == group]
            need(not any(b.startswith(a + "/") for a in paths for b in paths), "catalog_path_collision")
        native = [row for row in rows if row.group == "native"]
        authority = [row for row in rows if row.group == "authority"]
        need(len(native) == 161 and sum(row.path == "materialization-manifest.json" for row in native) == 1,
             "catalog_complete_native_files")
        for kind, (maximum, _) in e.AUTHORITY_KINDS.items():
            need(sum(row.kind == kind for row in authority) <= maximum - (kind == "control"), "catalog_authority_count")
        need(sum(row.object.size for row in rows) + RESERVED_VARIABLE_INPUT_BYTES <= e.MAX_INPUT_BYTES,
             "experiment_input_union_bound")
        return self


class InputSlot(Closed):
    batch_index: int = Field(ge=0, le=32)
    object: c.ObjectRef


class InputBudget(Closed):
    schema_version: Literal["held-out-r02-native-input-budget-v1"]
    catalog_sha256: str = Field(pattern="^" + SHA + "$")
    reviews: list[InputSlot] = Field(max_length=33)
    bundles: list[InputSlot] = Field(max_length=33)
    unknown_slots: list[str] = Field(max_length=MAX_INPUT_OBJECTS)

    @model_validator(mode="after")
    def finite(self) -> InputBudget:
        for kind, rows, maximum in (("review", self.reviews, e.MAX_METADATA), ("bundle", self.bundles, e.MAX_BUNDLE_BYTES)):
            indices = [row.batch_index for row in rows]
            need(indices == sorted(set(indices)), "input_slot_order_or_duplicate")
            need(all(row.object.name == f"input.{kind}.{row.batch_index:02}.json"
                     and row.object.size <= maximum for row in rows), "input_slot_name_or_bound")
        known = {row.object.name for row in [*self.reviews, *self.bundles]}
        need(len(set(self.unknown_slots)) == len(self.unknown_slots) and not known.intersection(self.unknown_slots),
             "unknown_slot_collision")
        need(all(re.fullmatch(r"input\.(?:common\.[0-9]{4}|(?:review|bundle)\.(?:[0-2][0-9]|3[0-2])\.json)", name)
                 for name in self.unknown_slots), "unknown_slot_name")
        return self


def check_input_budget(catalog: InputCatalog, budget: InputBudget, *, previous: InputBudget | None = None) -> dict[str, Any]:
    """Pure metadata accounting. No upload, replay, expense release or custody proof."""
    catalog, budget = InputCatalog.model_validate(catalog), InputBudget.model_validate(budget)
    need(budget.catalog_sha256 == digest(catalog.model_dump(mode="json")), "input_catalog_changed")
    common_names = {row.object.name for row in catalog.common_files}
    need(all(not name.startswith("input.common.") or name in common_names for name in budget.unknown_slots), "unknown_common_slot")
    if previous is not None:
        previous = InputBudget.model_validate(previous)
        need(previous.catalog_sha256 == budget.catalog_sha256 and set(previous.unknown_slots) <= set(budget.unknown_slots),
             "input_history_or_unknown_changed")
        for old, current in ((previous.reviews, budget.reviews), (previous.bundles, budget.bundles)):
            now = {row.batch_index: row.object for row in current}
            need(all(now.get(row.batch_index) == row.object for row in old), "input_generation_changed")
    return {"common_objects": len(catalog.common_files), "maximum_input_objects": MAX_INPUT_OBJECTS,
        "maximum_retained_input_bytes": sum(row.object.size for row in catalog.common_files) + RESERVED_VARIABLE_INPUT_BYTES,
        "maximum_logical_input_read_bytes": 33 * e.MAX_INPUT_BYTES,
        "input_bound_authority": "closed_catalog_metadata_only",
        "input_upload_enforcement_proven": False,
        "conservative_unenforced_retention_bytes": 33 * e.MAX_INPUT_BYTES,
        "state": "unknown_no_replay" if budget.unknown_slots else "bounded_unreviewed_metadata",
        "native_approval": False, "processing_authorized": False, "reserved_expense_released": False,
        "memory_qualified": False, "authorizes_retail": False}


def check_identity_bucket(plan: Plan, snapshot: dict[str, Any], *, profile) -> None:
    plan = checked_plan(plan)
    _, documents, _, _ = _ports()
    account = snapshot["evaluator_service_account"]
    need(account.get("name") == f"projects/{PROJECT}/serviceAccounts/{EVALUATOR}"
         and account.get("projectId") == PROJECT and account.get("email") == EVALUATOR
         and account.get("uniqueId") == plan.evaluator_uid and account.get("disabled", False) is False, "evaluator_identity")
    keys = snapshot["evaluator_service_account_keys"].get("keys", [])
    need(type(keys) is list and len(keys) <= 100 and all(type(key) is dict and key.get("keyType") == "SYSTEM_MANAGED" for key in keys), "evaluator_keys")
    member = "serviceAccount:" + EVALUATOR
    for row in documents._bindings(snapshot["project_iam"], project_conditions=True):
        need(not ({member, "allUsers", "allAuthenticatedUsers"} & set(row["members"])), "project_grant")
    bucket = snapshot["bucket"]
    iam = bucket.get("iamConfiguration", {})
    need(bucket.get("name") == BUCKET and str(bucket.get("projectNumber")) == PROJECT_NUMBER
         and bucket.get("location") == "US-CENTRAL1" and bucket.get("storageClass") == "STANDARD"
         and str(bucket.get("metageneration")) == plan.bucket_metageneration
         and iam.get("uniformBucketLevelAccess", {}).get("enabled") is True
         and iam.get("publicAccessPrevention") == "enforced" and not bucket.get("acl") and not bucket.get("defaultObjectAcl"), "private_bucket")
    role = snapshot["object_role"]
    need(role.get("name") == ROLE and role.get("stage") == "GA" and role.get("deleted", False) is False
         and type(role.get("includedPermissions")) is list
         and sorted(role["includedPermissions"]) == ["storage.objects.create", "storage.objects.get"], "object_role")
    bindings = documents._bindings(snapshot["bucket_iam"], project_conditions=True)
    need([row for row in bindings if member in row["members"]]
         == [{"role": ROLE, "members": [member], "condition": plan.condition}], "exact_held_out_prefix_window_grant")
    need(not any({"allUsers", "allAuthenticatedUsers", "serviceAccount:" + documents.UPLOAD_COORDINATOR,
                  "serviceAccount:" + documents.API_INVOKER} & set(row["members"]) for row in bindings), "bucket_other_runtime_grant")


    from infra.gcp import native_quality_r02_isolation as resources
    resources._no_api_grant(snapshot["project_iam"], profile, "r02_api_project_grant")
    resources._no_api_grant(snapshot["bucket_iam"], profile, "r02_api_bucket_grant")


def check_evaluation_workers(plan: Plan, inspector: dict[str, Any], compiler: dict[str, Any], *, profile) -> None:
    plan = checked_plan(plan)
    from infra.gcp import native_quality_r02_isolation as resources
    resources._check_workers(plan, inspector, compiler, profile=profile)


def expected_job(plan: Plan, raw_runner: bytes, *, batch: int) -> dict[str, Any]:
    plan, runner = checked_plan(plan), bound_runner(plan, raw_runner)
    c.batch_limit(batch)
    need(plan.bundle_name == f"input.bundle.{batch:02}.json", "batch_bundle_slot")
    return {"taskCount": 1, "parallelism": 1, "template": {
        "serviceAccount": EVALUATOR, "executionEnvironment": "EXECUTION_ENVIRONMENT_GEN2", "maxRetries": 0,
        "timeout": "240s" if batch == 0 else "1200s",
        "vpcAccess": {"egress": "PRIVATE_RANGES_ONLY", "networkInterfaces": [
            {"network": "hirewiz-private", "subnetwork": "hirewiz-callers-us-central1"}]},
        "containers": [{"image": runner.image, "command": ["/app/backend/.venv/bin/python"],
            "args": ["-I", "-B", "/app/" + ENTRY, "--namespace", plan.namespace,
                "--bundle-name", plan.bundle_name, "--bundle-generation", plan.bundle_generation,
                "--bundle-sha256", plan.bundle_sha256, "--workspace", str(j.WORKSPACE)],
            "env": [{"name": j.NO_BUCKET_METADATA, "value": "true"}],
            "resources": {"limits": {"cpu": "2", "memory": "8Gi"}}}]}}


def check_job(plan: Plan, raw_runner: bytes, value: dict[str, Any], *, batch: int) -> None:
    plan = checked_plan(plan)
    _, documents, _, _ = _ports()
    need(value.get("name") == f"projects/{PROJECT}/locations/{REGION}/jobs/{plan.job_name}"
         and type(value.get("uid")) is str and bool(value["uid"])
         and re.fullmatch(r"[1-9][0-9]{0,18}", str(value.get("generation")))
         and str(value["generation"]) == str(value.get("observedGeneration"))
         and value.get("reconciling", False) is False
         and value.get("terminalCondition", {}).get("state") == "CONDITION_SUCCEEDED", "job_identity")
    need(documents._same(value.get("template"), expected_job(plan, raw_runner, batch=batch)), "job_template")
    need(not any(value.get(key) for key in ("startExecutionToken", "runExecutionToken", "binaryAuthorization"))
         and not any(key in value for key in ("overrides", "runOverrides", "containerOverrides")), "job_extra")


def check_future_bundle(plan: Plan, raw_runner: bytes, raw: bytes, *, batch: int,
                        catalog: InputCatalog, budget: InputBudget) -> None:
    plan, runner = checked_plan(plan), bound_runner(plan, raw_runner)
    c.batch_limit(batch)
    need(type(raw) is bytes and 0 < len(raw) <= e.MAX_BUNDLE_BYTES
         and hashlib.sha256(raw).hexdigest() == plan.bundle_sha256, "bundle_bytes")
    bundle = j.Bundle.model_validate(e._json(raw))
    _, documents, tex, _ = _ports()
    need(digest(catalog.model_dump(mode="json")) == plan.input_catalog_sha256
         and digest(budget.model_dump(mode="json")) == plan.input_budget_sha256, "input_union_plan")
    check_input_budget(catalog, budget)
    need(catalog.namespace == plan.namespace and catalog.native_development_lock_sha256 == plan.native_development_lock_sha256,
         "catalog_origin_or_namespace")
    review = next((row.object for row in budget.reviews if row.batch_index == batch), None)
    stored = next((row.object for row in budget.bundles if row.batch_index == batch), None)
    need(not budget.unknown_slots and review is not None and stored is not None
         and stored.name == plan.bundle_name == f"input.bundle.{batch:02}.json"
         and stored.generation == plan.bundle_generation and stored.sha256 == plan.bundle_sha256
         and stored.size == len(raw) and review.sha256 == plan.native_dispatch_review_sha256, "input_union_dispatch")
    assert review is not None
    need(bundle.job_name == plan.job_name and bundle.entry_sha256 == runner.entry_sha256
         and bundle.configuration.namespace == plan.namespace and bundle.authorization.experiment_id == plan.experiment_id
         and bundle.configuration.engine_source_sha256 == e.packet.file_digest(Path(e.__file__))
         and bundle.configuration.channel_source_sha256 == e.packet.file_digest(Path(c.__file__))
         and digest(bundle.authorization.model_dump(mode="json")) == plan.acquisition_authorization_sha256
         and bundle.authorization.native_development_lock.sha256 == plan.native_development_lock_sha256
         and bundle.authorization.funding_evidence.sha256 == plan.funding_evidence_sha256
         and bundle.dispatch.batch_index == batch and bundle.dispatch.maximum_requests == c.batch_limit(batch)
         and bundle.dispatch.external_authority_review.sha256 == plan.native_dispatch_review_sha256, "bundle_authorization")
    auth = bundle.authorization
    need(auth.state == "authorized" and auth.valid_from <= plan.valid_from < plan.expires_at <= auth.expires_at
         and auth.journal_path == str(j.WORKSPACE / "journal") and auth.request_limit == 320
         and auth.inspector.url == documents.ACCEPTED_ORIGIN + "/inspect" and auth.inspector.image == plan.inspector_image
         and auth.inspector.policy == e.POLICY
         and auth.compiler.url == tex.ACCEPTED_ORIGIN + "/compile" and auth.compiler.image == plan.compiler_image
         and auth.compiler.policy == tex.POLICY_SHA256, "bundle_native_bindings")
    review_path = bundle.dispatch.external_authority_review.path
    shared = {(row.group, row.path): row for row in catalog.common_files}
    need(("authority", review_path) not in shared, "review_must_not_alias_common")
    for artifact in (auth.native_development_lock, auth.funding_evidence, bundle.runner_funding_evidence):
        retained = shared.get(("authority", artifact.path))
        need(retained is not None and retained.kind == "control" and retained.object.sha256 == artifact.sha256,
             "funding_or_lock_mirror_reference")
    actual = {("native", row.path): ("source", row.object) for row in bundle.native_files}
    for row in bundle.authority_files:
        if row.path == review_path:
            need(row.kind == "control" and row.object == review, "review_mirror_reference")
        else:
            actual[("authority", row.path)] = row.kind, row.object
    need(set(actual) == set(shared) and all(actual[key] == (row.kind, row.object) for key, row in shared.items()),
         "exact_shared_input_generations")
    need(sum(row.path == review_path for row in bundle.authority_files) == 1, "review_mirror_membership")


def check(plan: Plan, snapshot: dict[str, Any], *, controller_sha256: str, profile) -> dict[str, Any]:
    plan = checked_plan(plan)
    need(plan.controller_sha256 == controller_sha256, "controller_source")
    need(plan.valid_from <= datetime.now(UTC) < plan.expires_at, "expired_plan")
    try:
        check_identity_bucket(plan, snapshot, profile=profile)
        check_evaluation_workers(plan, snapshot["inspector"], snapshot["compiler"], profile=profile)
    except (KeyError, TypeError, AttributeError, ValueError, OSError):
        raise IsolationDenied("held_out_isolation_snapshot_refused") from None
    return {"schema_version": VERSION, "configuration_matches": True,
        "plan_sha256": digest(plan.model_dump(mode="json")), "input_authority": "untrusted_offline_snapshot",
        "runner_authority": "not_verified_by_offline_snapshot", "effective_iam_proven": False,
        "native_approval": False, "processing_authorized": False, "memory_qualified": False,
        "provider_calls": 0, "model_calls": 0, "authorizes_retail": False}


def verify_development_transport_origin(plan: Plan, raw_lock: bytes, authority_root: Path, *,
        runner_root: Path, controller_root: Path, sdk_library: Path, account: str, profile) -> dict[str, Any]:
    """Fresh native origin proof required externally before transport-v3 use.

    Historical development Plans are inspected as historical data. They are not
    renewed, re-authorized or replayed. The *current held-out* resource Plan must
    still be active. This returns no permission to upload, run, fund or process.
    Container-side JSON correlation alone cannot replace this gate or the
    separate current worker/IAM, funding and measured-memory gates.
    """
    plan = checked_plan(plan)
    need(plan.valid_from <= datetime.now(UTC) < plan.expires_at
         and os.environ.get("CLOUDSDK_CORE_DISABLE_FILE_LOGGING") == "true"
         and os.environ.get("CLOUDSDK_CORE_LOG_HTTP") == "false", "active_private_development_read")
    need(type(raw_lock) is bytes and 0 < len(raw_lock) <= e.MAX_METADATA
         and e.packet.digest(raw_lock) == plan.native_development_lock_sha256, "development_lock_bytes")
    lock = e.load_development_lock(raw_lock)
    need(isinstance(lock, e.NativeDevelopmentTransportLock), "development_transport_schema")
    assert isinstance(lock, e.NativeDevelopmentTransportLock)
    from infra.gcp import native_quality_r02_isolation as resources
    from infra.gcp import schema27_patched_app_successor as profiled

    from evaluation import development40_r02_qualification as development_source
    resources.checked_profile(profile)
    closure = e._Closure(authority_root, lock)
    e._reviewed_runner(closure, lock)
    origin = e._transport_origin(closure, lock)
    raw_runner = closure.read(lock.runner_receipt, "control")
    runner = e.ReviewedDevelopmentTransportRunner.model_validate_json(raw_runner)
    controller = development_source.source_identity(controller_root)
    need(controller["release"] == origin.controller_release
         and controller["controller_sha256"] == origin.controller_source_sha256,
         "development_controller_source")
    observed = development_source.runner_source(runner_root)
    need(observed == origin.runner_source.model_dump(), "development_runner_source")
    q = development_source.q
    observed_runtime = development_source.runtime_source(runner_root)
    need(all(value == getattr(runner, name) for name, value in observed_runtime.items()),
         "development_application_source")
    observer = profiled.SourceBoundary(runner_root, profile)
    observer.verify_source_image(release=runner.release, image_digest=runner.image.split("@", 1)[1],
        build_id=runner.build_id, ci_run_id=runner.ci_run_id)
    ci = q._successful_ci(observer, runner_root, runner.release, runner.ci_run_id)
    build = observer._cloud("builds", "describe", runner.build_id, "--region", REGION)
    controller_ci = q._successful_ci(profiled.SourceBoundary(controller_root, profile), controller_root,
        origin.controller_release, origin.controller_ci_run_id)
    need(e.bridge.digest(ci) == runner.ci_metadata_sha256 and e.bridge.digest(build) == runner.build_metadata_sha256
         and e.bridge.digest(controller_ci) == origin.controller_ci_metadata_sha256, "development_native_metadata_custody")
    # Current held-out Plan is active. Historical development data is never
    # renewed; fresh proof checks the same worker while preserving its horizon.
    worker = resources._verify_worker_acceptance(plan, profile=profile, observer=observer)
    development_source.verify_bound_proofs(runner, profile=profile, worker=worker,
        raw_identity_profile=closure.read(lock.identity_profile, "control"),
        raw_worker_acceptance=closure.read(lock.worker_acceptance, "control"))
    reads = _development_reads(sdk_library, account)
    for batch in origin.batches:
        historical = development_source.original.Plan.model_validate(batch.resource_plan.model_dump())
        # Reuse producer V2's exact Job template check. The separate complete
        # engine gate binds the original Bundles and journal before held-out
        # selection; using this historical Plan never extends its permit.
        development_source.check_job(historical, raw_runner,
            e._json(closure.read(batch.job.artifact, "transport_job")), batch=batch.batch_index)
        current_job = reads.get("run", f"projects/{PROJECT}/locations/{REGION}/jobs/{historical.job_name}", {})
        development_source.check_job(historical, raw_runner, current_job, batch=batch.batch_index)
        need(current_job.get("uid") == batch.job_uid
             and str(current_job.get("generation")) == batch.job_generation
             and e.bridge.digest(current_job.get("template")) == batch.job_template_sha256
             and not any(key in current_job for key in ("overrides", "runOverrides", "containerOverrides")),
             "development_native_job_changed")
        execution = e._json(closure.read(batch.execution, "provider"))
        expected = f"projects/{PROJECT}/locations/{REGION}/jobs/{historical.job_name}/executions/"
        name = execution.get("name", "")
        need(type(name) is str and re.fullmatch(re.escape(expected + historical.job_name + "-") + r"[a-z0-9]{1,20}", name),
             "development_native_execution_name")
        # A completed execution's retained response must match the fresh exact
        # GET. Provider drift refuses; no invented projection or inferred ACK.
        need(digest(reads.get("run", name, {})) == digest(execution), "development_native_execution_changed")
    need(development_source.source_identity(controller_root) == controller
         and development_source.runner_source(runner_root) == observed
         and plan.valid_from <= datetime.now(UTC) < plan.expires_at, "development_origin_changed")
    for name in tuple(closure.used):
        row = closure.rows[name]
        closure.read(row, row.kind)
    return {"schema_version": "development40-r02-transport-origin-verified-v1",
        "held_out_resource_plan_sha256": digest(plan.model_dump(mode="json")),
        "observed_at": datetime.now(UTC).isoformat(),
        "native_development_lock_sha256": plan.native_development_lock_sha256,
        "origin_record_sha256": lock.transport_origin.source_verification.artifact.sha256,
        "runner_receipt_sha256": lock.runner_receipt.sha256, "runner_release": runner.release,
        "controller_release": controller["release"], "fresh_source_CI_Build_and_18_exact_native_GETs": True,
        "memory_qualified": False, "native_approval": False, "processing_authorized": False,
        "funding_authorized": False, "authorizes_retail": False}
