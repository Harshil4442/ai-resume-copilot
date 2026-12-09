"""Owned R02 review packets only; no corpus, provider evidence, or approval."""
from __future__ import annotations

import builtins
import copy
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_native_acquisition_v2_engine as toys
import test_native_quality_acquisition_isolation as resource_toys
from infra.gcp import native_quality_r02_isolation as resources
from test_schema27_api_identity_operator import controlled as controlled  # noqa: F401
from test_schema27_api_identity_promotion import handoff as handoff  # noqa: F401
from test_schema27_mixed_app_successor import profile as profile  # noqa: F401

from app.domains.analysis import native_input_acquisition as development
from evaluation.native80_r02_v1 import contracts
from evaluation.native80_r02_v1 import engine as engine
from evaluation.native_acquisition_v2 import engine as legacy
from scripts import schema27_app_r02_release_contract as application


@pytest.fixture
def r02_toys(tmp_path, monkeypatch, request):
    """Adapt the existing synthetic builder without its frozen-source fixture."""
    backend = Path(__file__).resolve().parents[1]
    layout = tmp_path / "owned-current-runtime"
    for relative in ("evaluation/native_acquisition_v2/engine.py", "evaluation/development40_transport_v2.py"):
        target = layout / "backend" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((backend / relative).read_bytes())

    # Seed the builder's explicitly artificial worker binding before it creates
    # its journal. Restore the real validator before exercising the R02 gate.
    validate = development.Authorization.model_validate.__func__

    def seeded(cls, value, *args, **kwargs):
        if isinstance(value, dict) and value.get("experiment_id") == "toy-native-development":
            value = copy.deepcopy(value)
            value["inspector"]["policy"] = getattr(request, "param", contracts.POLICY)
        return validate(cls, value, *args, **kwargs)

    with pytest.MonkeyPatch.context() as seed:
        seed.setattr(development.Authorization, "model_validate", classmethod(seeded))
        t = toys.reviewed_toys.__wrapped__(tmp_path, monkeypatch, layout)
        t = toys.transport_toys.__wrapped__(t)

    t.acceptance = {
        "schema_version": "r02-patched-worker-acceptance-v1", "source_commit": "a" * 40,
        "qualification_sha256": "b" * 64, "engine_version": "1.4.7", "image": t.auth.inspector.image,
        "build_id": "12345678-1234-1234-1234-123456789012",
        "build_resource": "projects/ai-resume-parser-482412/locations/us-central1/builds/12345678-1234-1234-1234-123456789012",
        "source_archive_sha256": "c" * 64, "refresh_dockerfile_sha256": "d" * 64,
        "source_sha256": {"owned-native-source.py": "e" * 64},
        "job_name": "owned-native-probe", "job_uid": "owned-probe-job-uid",
        "execution_name": "owned-native-probe/executions/owned", "execution_uid": "owned-probe-execution-uid",
        "probe_sha256": "1" * 64, "receipt_sha256": "2" * 64,
        "policy_sha256": contracts.POLICY, "font_manifest_sha256": "3" * 64,
        "renderer_version": "owned-renderer-not-native-proof",
        "definition_expires_at": (t.now + timedelta(hours=1)).isoformat(),
        "contract_version": 5, "required_case_count": 17,
    }
    t.lock["worker_acceptance"] = t.put("worker-acceptance.json", t.acceptance)
    t.lock["identity_profile"] = t.put("identity-profile.json", {"owned_toy": "hash-bound data, not live IAM proof"})
    t.lock["schema_version"] = contracts.LOCK_VERSION
    t.origin["schema_version"] = contracts.ORIGIN_VERSION
    ci = json.loads((t.root / t.lock["ci_metadata"]["path"]).read_bytes())
    backend_job = next(row for row in ci["jobs"] if row["name"] == "backend")
    backend_job["steps"] = [{"name": name, "status": "completed", "conclusion": "success"} for name in (
        application.COMPATIBILITY_STEP, application.PROTOCOL_STEP, application.RETAINED_STEP,
        application.RETAINED_PROTOCOL_STEP, application.v3.RETAINED_STEP,
    )]
    t.lock["ci_metadata"] = t.put("ci.json", ci)
    t.runner_data.update(
        schema_version="development40-r02-qualified-runner-v1", application_family=contracts.FAMILY,
        app_sha256=contracts.APP_SHA256, app_files=316, ci_metadata_sha256=toys.source.digest(ci),
        identity_profile_sha256=t.lock["identity_profile"]["sha256"],
        inspector_acceptance_sha256=t.lock["worker_acceptance"]["sha256"],
    )

    def reseal(*, support=False):
        if support:
            t.runner_data["identity_profile_sha256"] = t.lock["identity_profile"]["sha256"]
            t.runner_data["inspector_acceptance_sha256"] = t.lock["worker_acceptance"]["sha256"]
        t.lock["runner_receipt"] = t.put("runner.json", t.runner_data)
        digest = t.lock["runner_receipt"]["sha256"]
        t.origin["runner_receipt_sha256"] = digest
        t.origin["verification"]["runner_receipt_sha256"] = digest
        t.origin["runner_source"] = {key: t.runner_data[key] for key in legacy.TransportSourceObservation.model_fields}
        for batch in t.origin["batches"]:
            batch["resource_plan"]["qualified_runner_receipt_sha256"] = digest
        t.reseal_transport()

    t.reseal_r02 = reseal
    reseal()
    return t


def check(t):
    return engine.verify_native_development_lock(t.packet, t.auth, t.root)


def test_complete_r02_packet_keeps_all_forty_cases_eighty_phases_and_nine_origins(r02_toys):
    t = r02_toys
    result = check(t)
    lock = engine.load_development_lock((t.root / "native-lock.json").read_bytes())
    assert type(lock) is engine.NativeDevelopmentTransportLock
    assert len(result.case_ids) == 40
    assert len(t.origin["batches"]) == len(lock.transport_origin.jobs) == 9
    assert len({row["job_uid"] for row in t.origin["batches"]}) == 9
    assert sum(len(row["phase_terminals"]) for row in t.evidence["native_batches"]) == 80
    assert [len(row["phase_terminals"]) for row in t.evidence["native_batches"]] == [1, *([10] * 7), 9]
    assert result.processing_authorized is False and result.native_approval is False
    assert set(t.selections) == {"development"}
    for path, raw in t.original_transport_bundles.items():
        assert (t.root / path).read_bytes() == raw


def test_old_reader_does_not_reinterpret_the_new_r02_lock_or_runner(r02_toys):
    t = r02_toys
    with pytest.raises(ValueError):
        legacy.load_development_lock((t.root / "native-lock.json").read_bytes())
    with pytest.raises(ValueError):
        legacy.ReviewedDevelopmentTransportRunner.model_validate(t.runner_data)


@pytest.mark.parametrize("version", ["native-development-review-lock-v2", "native-development-review-lock-v3"])
def test_new_reader_never_silently_selects_an_old_lock_family(r02_toys, version):
    t = r02_toys
    t.lock["schema_version"] = version
    with pytest.raises(ValueError):
        engine.NativeDevelopmentTransportLock.model_validate(t.lock)


@pytest.mark.parametrize(("field", "value"), [
    ("schema_version", "development40-transport-qualified-runner-v2"),
    ("application_family", "hirewiz_schema27_app_v1"),
    ("application_family", "hirewiz_schema26_app_rolling_v3"),
    ("app_sha256", "0aa88661470debdd81749474358bb901df7cae5e2035d06e2b519f586d9b11f6"),
    ("app_files", 290), ("semantic_entry_sha256", "0" * 64),
    ("entry_sha256", "0" * 64), ("channel_sha256", "0" * 64),
    ("identity_profile_sha256", "0" * 64), ("inspector_acceptance_sha256", "0" * 64),
])
def test_self_consistent_runner_references_cannot_change_family_or_delegated_source(r02_toys, field, value):
    t = r02_toys
    t.runner_data[field] = value
    t.reseal_r02()
    with pytest.raises(ValueError):
        check(t)
    assert "held_out" not in t.selections


@pytest.mark.parametrize("step", [application.RETAINED_PROTOCOL_STEP, application.v3.RETAINED_STEP])
@pytest.mark.parametrize("damage", ["missing", "failed"])
def test_all_five_r02_ci_steps_include_genuine_retained_protocol_and_v3_success(r02_toys, step, damage):
    t = r02_toys
    ci = json.loads((t.root / t.lock["ci_metadata"]["path"]).read_bytes())
    backend = next(row for row in ci["jobs"] if row["name"] == "backend")
    if damage == "missing":
        backend["steps"] = [row for row in backend["steps"] if row["name"] != step]
    else:
        next(row for row in backend["steps"] if row["name"] == step)["conclusion"] = "failure"
    t.lock["ci_metadata"] = t.put("ci.json", ci)
    t.runner_data["ci_metadata_sha256"] = toys.source.digest(ci)
    t.reseal_r02()
    with pytest.raises(ValueError):
        check(t)
    assert "held_out" not in t.selections


@pytest.mark.parametrize(("field", "value"), [
    ("schema_version", "native-acceptance-v1"), ("engine_version", "1.4.3"),
    ("contract_version", 4), ("required_case_count", 16), ("required_case_count", 18),
    ("definition_expires_at", "2026-12-08T00:00:00"),
    ("policy_sha256", "22a012f2fb7b6d3b696d8772563e9363566b9f03fb83385cfeffbc84a26459eb"),
    ("image", "us-central1-docker.pkg.dev/ai-resume-parser-482412/cloud-run-source-deploy/hirewiz-document-inspector@sha256:" + "9" * 64),
])
def test_rehashed_acceptance_cannot_replace_the_exact_patched_worker_proof(r02_toys, field, value):
    t = r02_toys
    t.acceptance[field] = value
    t.lock["worker_acceptance"] = t.put("worker-acceptance.json", t.acceptance)
    t.reseal_r02(support=True)
    with pytest.raises(ValueError):
        check(t)
    assert "held_out" not in t.selections


@pytest.mark.parametrize("missing", ["worker_acceptance", "identity_profile"])
def test_new_supporting_artifacts_are_required_and_part_of_the_private_closure(r02_toys, missing):
    t = r02_toys
    path = t.lock[missing]["path"]
    (t.root / path).unlink()
    with pytest.raises((ValueError, OSError)):
        check(t)
    assert "held_out" not in t.selections


def test_original_capture_and_current_authorization_keep_the_exact_worker_binding(r02_toys):
    t = r02_toys
    t.auth = t.auth.model_copy(update={"inspector": t.auth.inspector.model_copy(update={"policy": "f" * 64})})
    with pytest.raises(ValueError):
        check(t)
    assert "held_out" not in t.selections


@pytest.mark.parametrize("r02_toys", ["f" * 64], indirect=True)
def test_a_matching_pair_of_old_policy_permits_cannot_borrow_patched_acceptance(r02_toys):
    t = r02_toys
    assert t.auth.inspector.policy == "f" * 64
    with pytest.raises(ValueError):
        check(t)
    assert "held_out" not in t.selections


def test_hash_bound_profile_bytes_cannot_change_after_source_verification(r02_toys):
    t = r02_toys
    path = t.root / t.lock["identity_profile"]["path"]
    path.write_bytes(b'{"owned_toy":"changed after source verification"}')
    with pytest.raises(ValueError):
        check(t)
    assert "held_out" not in t.selections


def test_each_capture_must_precede_the_bound_definition_expiry(r02_toys):
    t = r02_toys
    t.acceptance["definition_expires_at"] = (t.now - timedelta(minutes=9)).isoformat()
    t.lock["worker_acceptance"] = t.put("worker-acceptance.json", t.acceptance)
    t.reseal_r02(support=True)
    with pytest.raises(ValueError):
        check(t)


def test_current_permit_cannot_extend_beyond_acceptance_even_when_original_capture_fits(r02_toys):
    t = r02_toys
    t.acceptance["definition_expires_at"] = (t.now + timedelta(minutes=1)).isoformat()
    t.lock["worker_acceptance"] = t.put("worker-acceptance.json", t.acceptance)
    t.reseal_r02(support=True)
    with pytest.raises(ValueError):
        check(t)


@pytest.mark.parametrize("change", ["missing_phase", "duplicate_job_uid", "missing_job", "execution_override"])
def test_complete_eighty_phase_nine_execution_origin_cannot_be_reduced_or_replayed(r02_toys, change):
    t = r02_toys
    if change == "missing_phase":
        t.evidence["native_batches"][-1]["phase_terminals"].popitem()
    elif change == "duplicate_job_uid":
        uid = t.origin["batches"][0]["job_uid"]
        t.origin["batches"][1]["job_uid"] = uid
        t.transport_jobs[1]["uid"] = uid
    elif change == "missing_job":
        t.lock["transport_origin"]["jobs"].pop()
        t.auth = t.auth.model_copy(update={"native_development_lock": legacy.Artifact.model_validate(t.seal())})
        with pytest.raises(ValueError):
            check(t)
        assert "held_out" not in t.selections
        return
    else:
        batch = t.evidence["native_batches"][1]
        execution = json.loads((t.root / batch["execution"]["path"]).read_bytes())
        execution["overrides"] = {"taskCount": 1}
        batch["execution"] = t.put(batch["execution"]["path"], execution, "provider")
        t.origin["batches"][1]["execution"] = copy.deepcopy(batch["execution"])
    t.reseal_r02()
    with pytest.raises(ValueError):
        check(t)
    assert "held_out" not in t.selections


def test_unknown_capture_retains_its_original_intent_and_blocks_review(r02_toys):
    t = r02_toys
    intent = t.root / "journal/synth-000.source.intent.json"
    retained = intent.read_bytes()
    (t.root / "journal/synth-000.source.result.json").unlink()
    with pytest.raises((ValueError, OSError)):
        check(t)
    assert intent.read_bytes() == retained and "held_out" not in t.selections


def test_self_consistent_page_metadata_does_not_replace_actual_page_review(r02_toys):
    t = r02_toys
    value = json.loads((t.root / "reviews/synth-000.json").read_bytes())
    value["visual_review"]["reviewed_page_hashes"] = []
    ref = t.put("reviews/synth-000.json", value, "validation")
    validations = json.loads((t.root / "validations.json").read_bytes())
    validations["synth-000"] = {"path": "synth-000.json", "sha256": ref["sha256"]}
    t.lock["validation_map"] = t.put("validations.json", validations)
    t.evidence["validation_map_sha256"] = t.lock["validation_map"]["sha256"]
    t.reseal_r02()
    with pytest.raises(ValueError):
        check(t)
    assert "held_out" not in t.selections


def test_extra_hash_bound_control_cannot_escape_exact_review_closure(r02_toys):
    t = r02_toys
    t.put("unbound-extra.json", {"owned_toy": "not approval"})
    t.reseal_r02()
    with pytest.raises(ValueError, match="unused_or_missing_review_artifact"):
        check(t)
    assert "held_out" not in t.selections


def test_runtime_review_does_not_import_unshipped_cloud_or_controller_modules(r02_toys, monkeypatch):
    original = builtins.__import__

    def shipped(name, globals=None, locals=None, fromlist=(), level=0):
        assert name != "infra" and not name.startswith("infra."), "Cloud controllers are not shipped into the Job"
        assert not (name == "scripts" and {
            "qualify_native_quality_acquisition", "schema27_app_r02_release_contract",
        } & set(fromlist)), "Runtime should read pinned controller literals as data"
        return original(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", shipped)
    assert check(r02_toys).native_approval is False


@pytest.fixture
def resource_packet(profile):
    """Real Profile type/custody over the existing wholly owned promotion port."""
    selected, _ = profile
    old = resources.old
    plan = resource_toys.plan(compiler_image=old.tex.ACCEPTED_IMAGE)
    snapshot = resource_toys.snapshot(plan)
    snapshot["inspector"] = resource_toys.worker(old.documents, old.documents.render(
        plan.inspector_image, plan.inspector_release, source_patched_engine=True))
    snapshot["compiler"] = resource_toys.worker(old.tex, old.tex.render(
        plan.compiler_image, plan.compiler_release, coordinator_phase=True))
    members = sorted("serviceAccount:" + email for email in (
        selected.transition.new_api.email, old.documents.UPLOAD_COORDINATOR, old.EVALUATOR))
    for name in ("inspector", "compiler"):
        snapshot[name]["service_iam"] = {"version": 3, "bindings": [
            {"role": "roles/run.invoker", "members": list(members)}]}
    return plan, snapshot, selected


def check_resources(packet):
    plan, snapshot, selected = packet
    return resources.check(plan, snapshot, controller_sha256=plan.controller_sha256, profile=selected)


def add_owned_maintenance(snapshot):
    documents = resources.old.documents
    snapshot["service_iam"]["bindings"].append({"role": documents.MAINTENANCE_ROLE,
        "members": ["serviceAccount:" + documents.MAINTENANCE_ACCOUNT]})
    snapshot["maintenance_service_account"] = {
        "name": f"projects/{documents.PROJECT}/serviceAccounts/{documents.MAINTENANCE_ACCOUNT}",
        "email": documents.MAINTENANCE_ACCOUNT, "projectId": documents.PROJECT,
        "uniqueId": "114516539163849938583", "disabled": False,
    }
    snapshot["maintenance_service_account_keys"] = {"keys": []}
    snapshot["maintenance_role"] = {"name": documents.MAINTENANCE_ROLE, "deleted": False,
        "stage": "GA", "etag": "owned-role-etag", "includedPermissions": sorted(documents.MAINTENANCE_PERMISSIONS)}


@pytest.mark.parametrize("maintenance", [False, True])
def test_actual_three_caller_snapshot_remains_unchanged_and_grants_no_authority(resource_packet, maintenance):
    plan, snapshot, selected = resource_packet
    assert type(selected) is resources.identities.Profile
    if maintenance:
        add_owned_maintenance(snapshot["inspector"])
    before = copy.deepcopy(snapshot)
    result = check_resources(resource_packet)
    assert result["configuration_matches"] is True and result["plan_sha256"] == resources.digest(plan.model_dump(mode="json"))
    assert result["native_approval"] is result["processing_authorized"] is result["funding_authorized"] is False
    assert snapshot == before


@pytest.mark.parametrize("service", ["inspector", "compiler"])
@pytest.mark.parametrize("change", ["old_api_alias", "missing_api", "missing_evaluator", "missing_coordinator",
                                    "extra_caller", "conditional_api", "public_caller"])
def test_dedicated_api_coordinator_and_evaluator_are_the_only_three_invokers(resource_packet, service, change):
    _, snapshot, selected = resource_packet
    policy = snapshot[service]["service_iam"]
    members = policy["bindings"][0]["members"]
    api = "serviceAccount:" + selected.transition.new_api.email
    if change == "old_api_alias":
        members.remove(api)
        members.append("serviceAccount:" + resources.old.documents.API_INVOKER)
    elif change == "missing_api":
        members.remove(api)
    elif change == "missing_evaluator":
        members.remove("serviceAccount:" + resources.old.EVALUATOR)
    elif change == "missing_coordinator":
        members.remove("serviceAccount:" + resources.old.documents.UPLOAD_COORDINATOR)
    elif change == "conditional_api":
        members.remove(api)
        policy["bindings"].append({"role": "roles/run.invoker", "members": [api],
                                   "condition": {"title": "owned-extra-condition", "expression": "true"}})
    else:
        members.append("allUsers" if change == "public_caller" else "serviceAccount:extra@owned.invalid")
    before = copy.deepcopy(snapshot)
    with pytest.raises(ValueError):
        check_resources(resource_packet)
    assert snapshot == before


def test_compiler_cannot_inherit_the_inspectors_allowed_maintenance_binding(resource_packet):
    _, snapshot, _ = resource_packet
    add_owned_maintenance(snapshot["compiler"])
    with pytest.raises(ValueError):
        check_resources(resource_packet)


@pytest.mark.parametrize("location", ["project_iam", "bucket_iam", "inspector", "compiler"])
def test_dedicated_api_has_no_project_or_bucket_role_shortcut(resource_packet, location):
    _, snapshot, selected = resource_packet
    policy = snapshot[location] if location.endswith("iam") else snapshot[location]["project_iam"]
    policy["bindings"].append({"role": "roles/viewer",
        "members": ["serviceAccount:" + selected.transition.new_api.email]})
    with pytest.raises(ValueError):
        check_resources(resource_packet)


@pytest.mark.parametrize("change", ["evaluator_uid", "evaluator_keys", "inspector_keys", "compiler_keys",
                                    "coordinator_uid", "coordinator_keys", "worker_uid", "prefix_grant"])
def test_inherited_identity_key_uid_and_prefix_guards_are_preserved(resource_packet, change):
    _, snapshot, _ = resource_packet
    if change == "evaluator_uid":
        snapshot["evaluator_service_account"]["uniqueId"] = "109100000000000000002"
    elif change == "evaluator_keys":
        snapshot["evaluator_service_account_keys"]["keys"] = [{"keyType": "USER_MANAGED"}]
    elif change in {"inspector_keys", "compiler_keys"}:
        snapshot[change.removesuffix("_keys")]["service_account_keys"]["keys"] = [{"keyType": "USER_MANAGED"}]
    elif change == "coordinator_uid":
        snapshot["inspector"]["upload_coordinator_service_account"]["uniqueId"] = "109155185167233588128"
    elif change == "coordinator_keys":
        snapshot["compiler"]["upload_coordinator_service_account_keys"]["keys"] = [{"keyType": "USER_MANAGED"}]
    elif change == "worker_uid":
        snapshot["compiler"]["service"]["uid"] = "other-worker-service-uid"
    else:
        snapshot["bucket_iam"]["bindings"][0]["condition"]["expression"] = "true"
    with pytest.raises(ValueError):
        check_resources(resource_packet)


@pytest.fixture
def worker_read_ports(resource_packet, monkeypatch):
    """Owned metadata endpoints; only the native proof port is synthetic."""
    plan, snapshot, selected = resource_packet
    plan = plan.model_copy(update={"inspector_service_uid": resources.patched.Probe.SERVICE_UID})
    snapshot["inspector"]["service"]["uid"] = plan.inspector_service_uid
    nonce = "8" * 32
    snapshot["inspector"]["service"].setdefault("labels", {}).update({
        "hirewiz-refresh-build": "12345678-1234-1234-1234-123456789012", "hirewiz-refresh-nonce": "7" * 32,
        "hirewiz-refresh-job": "hirewiz-doc-six-" + nonce[:12],
    })
    observer = object.__new__(resources.app.SourceBoundary)
    observer.identity_profile = selected
    principals = {identity.email: {"email": identity.email, "uniqueId": identity.uid, "disabled": False}
                  for identity in (selected.transition.old_api, selected.transition.new_api)}
    principal_keys = {email: [] for email in principals}
    calls, acceptance_calls = [], []

    def get(api, name):
        calls.append((api, name))
        assert api == "run"
        for module, worker in ((resources.old.documents, snapshot["inspector"]),
                               (resources.old.tex, snapshot["compiler"])):
            if name == module.RESOURCE:
                return copy.deepcopy(worker["service"])
            if name == worker["revision"]["name"]:
                return copy.deepcopy(worker["revision"])
        raise AssertionError("Unreviewed owned metadata read: " + name)

    def cloud(*args):
        calls.append(args)
        if args[:3] == ("iam", "service-accounts", "describe"):
            email = args[3]
            if email in principals:
                return copy.deepcopy(principals[email])
            for worker in (snapshot["inspector"], snapshot["compiler"]):
                for key in ("service_account", "upload_coordinator_service_account", "maintenance_service_account"):
                    if worker.get(key, {}).get("email") == email:
                        return copy.deepcopy(worker[key])
        elif args[:5] == ("iam", "service-accounts", "keys", "list", "--iam-account"):
            email = args[5]
            if email in principal_keys:
                return copy.deepcopy(principal_keys[email])
            for worker in (snapshot["inspector"], snapshot["compiler"]):
                for key in ("service_account", "upload_coordinator_service_account", "maintenance_service_account"):
                    if worker.get(key, {}).get("email") == email:
                        return copy.deepcopy(worker[key + "_keys"]["keys"])
        elif args[:3] == ("run", "services", "get-iam-policy"):
            name = "inspector" if args[3] == resources.old.documents.SERVICE else "compiler"
            return copy.deepcopy(snapshot[name]["service_iam"])
        elif args[:3] == ("projects", "get-iam-policy", resources.old.PROJECT):
            return copy.deepcopy(snapshot["project_iam"])
        elif args[:3] == ("iam", "roles", "describe"):
            return copy.deepcopy(snapshot["inspector"]["maintenance_role"])
        raise AssertionError("Unreviewed owned cloud metadata read: " + repr(args))

    observer._get, observer._cloud = get, cloud
    probe = object.__new__(resources.patched.Probe)
    probe.source = SimpleNamespace(commit=plan.inspector_release, qualification_sha256="b" * 64)
    probe.POLICY = contracts.POLICY
    probe.build = {"immutable_image": plan.inspector_image}
    probe.handles = lambda _build: {"corpus": {"nonce": nonce}}
    probe.clients = lambda: SimpleNamespace(close=lambda: None)
    acceptance_type = resources.patched.prior.NativeAcceptance
    acceptance = {name: "a" * 64 if name.endswith("sha256") else "owned-" + name
                  for name in acceptance_type.__dataclass_fields__}
    acceptance.update(image=plan.inspector_image, source_sha256={"owned-native-source.py": "a" * 64},
        policy_sha256=contracts.POLICY, contract_version=5, required_case_count=17,
        definition_expires_at=(plan.expires_at + timedelta(hours=1)).isoformat())

    def accepted(_clients, *, fresh):
        acceptance_calls.append(fresh)
        return acceptance_type(**acceptance)

    probe._acceptance = accepted

    def current(profile, image, metadata, *, read_only_release):
        assert profile is selected and image == plan.inspector_image and read_only_release is True
        assert metadata == snapshot["inspector"]["service"]
        return probe

    monkeypatch.setattr(resources.patched, "current_probe", current)
    return SimpleNamespace(plan=plan, snapshot=snapshot, profile=selected, observer=observer, probe=probe,
                           calls=calls, acceptance_calls=acceptance_calls, principals=principals,
                           principal_keys=principal_keys, acceptance=acceptance)


@pytest.mark.parametrize("maintenance", [False, True])
def test_serving_metadata_checks_keep_real_raw_shapes_and_existing_freshness(worker_read_ports, maintenance):
    t = worker_read_ports
    if maintenance:
        add_owned_maintenance(t.snapshot["inspector"])
    before = copy.deepcopy(t.snapshot)
    result = resources.verify_worker_acceptance(t.plan, profile=t.profile, observer=t.observer)
    assert result.image == t.plan.inspector_image and result.required_case_count == 17
    assert result.engine_version == "1.4.7" and t.acceptance_calls == [False]
    assert t.snapshot == before
    if maintenance:
        assert ("iam", "roles", "describe", resources.old.documents.MAINTENANCE_ROLE.rsplit("/", 1)[1],
                "--project", resources.old.PROJECT) in t.calls


@pytest.mark.parametrize("change", ["matching_forged_uid", "serving_policy", "corpus_label"])
def test_original_serving_guards_remain_required_before_lower_native_acceptance(worker_read_ports, change):
    t = worker_read_ports
    service = t.snapshot["inspector"]["service"]
    if change == "matching_forged_uid":
        t.plan = t.plan.model_copy(update={"inspector_service_uid": "forged-matching-plan-and-snapshot"})
        service["uid"] = t.plan.inspector_service_uid
    elif change == "serving_policy":
        row = next(row for row in service["template"]["containers"][0]["env"]
                   if row["name"] == "DOCUMENT_WORKER_POLICY_SHA256")
        row["value"] = "f" * 64
    else:
        service["labels"]["hirewiz-refresh-job"] = "hirewiz-doc-six-" + "9" * 12
    with pytest.raises(ValueError):
        resources.verify_worker_acceptance(t.plan, profile=t.profile, observer=t.observer)
    assert not t.acceptance_calls


@pytest.mark.parametrize("change", ["uid", "keys"])
def test_profile_principal_uid_and_keyless_state_are_observed_again_before_worker_proof(worker_read_ports, change):
    t = worker_read_ports
    api = t.profile.transition.new_api.email
    if change == "uid":
        t.principals[api]["uniqueId"] = "9" * 21
    else:
        t.principal_keys[api] = [{"keyType": "USER_MANAGED"}]
    with pytest.raises(resources.identities.rolling.RollingDenied, match="principal_changed"):
        resources.verify_worker_acceptance(t.plan, profile=t.profile, observer=t.observer)
    assert not t.acceptance_calls


def test_metadata_change_during_native_evidence_read_never_returns_an_acceptance(worker_read_ports):
    t = worker_read_ports
    accepted = t.probe._acceptance

    def changed(clients, *, fresh):
        result = accepted(clients, fresh=fresh)
        t.snapshot["inspector"]["service"]["etag"] = "changed-during-owned-native-proof"
        return result

    t.probe._acceptance = changed
    with pytest.raises(ValueError, match="worker_changed_during_proof"):
        resources.verify_worker_acceptance(t.plan, profile=t.profile, observer=t.observer)
    assert t.acceptance_calls == [False]


def _model_boundary_packets(t):
    """Owned proof data for the four distinct R02 wire families."""
    import test_native_acquisition_v2_source as source_toys

    from evaluation.native80_r02_v1 import isolation as selected
    from evaluation.native_acquisition_v2 import isolation as prior

    plan = source_toys.isolated_metadata.__wrapped__().plan.model_dump(mode="python")
    plan["schema_version"] = selected.VERSION
    intent = {"schema_version": engine.VERSION, "local_intent_id": "synth-040.source",
        "request_sha256": "1" * 64, "source_sha256": "2" * 64,
        "original_source_sha256": "3" * 64, "authorization_sha256": "4" * 64,
        "reserved_minor": 1, "actual_native_cost_minor": None, "created_at": t.now,
        "replay_authorized": False}
    return [
        (contracts.NativeDevelopmentTransportLock, legacy.NativeDevelopmentTransportLock,
         copy.deepcopy(t.lock), "native-development-review-lock-v3"),
        (contracts.TransportOriginRecord, legacy.TransportOriginRecord,
         copy.deepcopy(t.origin), "development40-transport-native-origin-v1"),
        (engine.PhaseIntent, legacy.PhaseIntent, intent, legacy.VERSION),
        (selected.Plan, prior.Plan, plan, prior.VERSION),
    ]


def test_r02_standalone_models_keep_closed_distinct_selectors_and_original_authorization(r02_toys):
    """A type repair cannot reinterpret an old proof or mint a new permit ABI."""
    assert engine.Authorization is legacy.Authorization
    assert engine.Artifact is legacy.Artifact
    assert engine.PhaseResult is legacy.PhaseResult
    for model, old_model, raw, old_version in _model_boundary_packets(r02_toys):
        accepted = model.model_validate(raw)
        assert accepted.schema_version == raw["schema_version"]
        with pytest.raises(ValueError):
            old_model.model_validate(accepted.model_dump(mode="python"))
        with pytest.raises(ValueError):
            model.model_validate(raw | {"schema_version": old_version})
        with pytest.raises(ValueError):
            model.model_validate(raw | {"unbound_authority": True})
    model, _, plan, _ = _model_boundary_packets(r02_toys)[-1]
    omitted = dict(plan)
    del omitted["schema_version"]
    assert model.model_validate(omitted).schema_version == plan["schema_version"]


def test_r02_standalone_models_preserve_time_no_replay_and_nine_job_budgets(r02_toys):
    """Independent models retain the original semantic refusal boundaries."""
    lock, origin, intent, plan = _model_boundary_packets(r02_toys)
    for model, _, raw, _ in (lock, origin, intent, plan):
        model.model_validate(raw)

    invalid_lock = copy.deepcopy(lock[2])
    invalid_lock["reviewed_at"] = r02_toys.now + timedelta(days=2)
    with pytest.raises(ValueError):
        lock[0].model_validate(invalid_lock)
    invalid_lock = copy.deepcopy(lock[2])
    invalid_lock["journal_directory"] = invalid_lock["native_directory"] + "/nested"
    with pytest.raises(ValueError):
        lock[0].model_validate(invalid_lock)
    invalid_lock = copy.deepcopy(lock[2])
    invalid_lock["transport_origin"]["jobs"][0]["reference"]["sha256"] = "f" * 64
    with pytest.raises(ValueError):
        lock[0].model_validate(invalid_lock)

    invalid_origin = copy.deepcopy(origin[2])
    invalid_origin["batches"] = invalid_origin["batches"][:-1]
    with pytest.raises(ValueError):
        origin[0].model_validate(invalid_origin)
    invalid_origin = copy.deepcopy(origin[2])
    invalid_origin["batches"][1]["job_uid"] = invalid_origin["batches"][0]["job_uid"]
    with pytest.raises(ValueError):
        origin[0].model_validate(invalid_origin)

    for changes in ({"replay_authorized": True}, {"reserved_minor": True},
                    {"actual_native_cost_minor": 0}, {"created_at": r02_toys.now.replace(tzinfo=None)}):
        with pytest.raises(ValueError):
            intent[0].model_validate(intent[2] | changes)
    for expiry in (plan[2]["valid_from"], plan[2]["valid_from"] + timedelta(days=1, microseconds=1)):
        with pytest.raises(ValueError):
            plan[0].model_validate(plan[2] | {"expires_at": expiry})
