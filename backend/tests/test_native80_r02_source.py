"""Local current-R02 source/consumer contracts over owned fake read ports."""
from __future__ import annotations

import base64
import copy
import json
import threading
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_native_acquisition_v2_engine as engine_toys
import test_native_acquisition_v2_source as source_toys
from infra.gcp import native_quality_r02_isolation as resources
from pydantic import ValidationError
from test_native80_r02_review import controlled as controlled  # noqa: F401
from test_native80_r02_review import handoff as handoff
from test_native80_r02_review import profile as profile
from test_native80_r02_review import r02_toys as r02_toys  # noqa: F401
from test_native80_r02_review import resource_packet as resource_packet  # noqa: F401
from test_native80_r02_review import worker_read_ports as worker_read_ports  # noqa: F401

from app.domains.analysis import quality_packet as packet
from evaluation import development40_r02_qualification as producer
from evaluation.native80_r02_v1 import channel as c
from evaluation.native80_r02_v1 import contracts
from evaluation.native80_r02_v1 import engine as e
from evaluation.native80_r02_v1 import isolation as i
from evaluation.native80_r02_v1 import job as j
from evaluation.native80_r02_v1 import qualification as q
from evaluation.native_acquisition_v2 import isolation as old_isolation

private_write = engine_toys.private_write
toy_source = engine_toys.toy_source


@pytest.fixture
def r02_heldout(r02_toys, monkeypatch, tmp_path):
    """160 newly authored tiny toy inputs, never the actual held-out corpus."""
    t = r02_toys
    native = tmp_path / "heldout-owned-toys"
    native.mkdir(mode=0o700)
    cases: list[dict[str, Any]] = [{"case_id": f"synth-{i:03}", "split": "held_out", "source_format": kind,
        "resume": {"raw_text": f"Owned toy {i}", "sections": []}}
        for i, kind in enumerate([k for k in ("pdf", "docx", "tex", "texzip") for _ in range(40)], 40)]
    rows = []
    for case in cases:
        name = case["case_id"] + "." + case["source_format"]
        ref = private_write(native, name, toy_source(case["source_format"], case["case_id"]))
        rows.append({"case_id": case["case_id"], "input_sha256": e.inputs.digest(case), "input_artifact": ref})
    value = {"packet_manifest_sha256": e.inputs.MANIFEST_SHA, "corpus_sha256": e.inputs.CORPUS_SHA, "cases": rows}
    ref = private_write(native, "materialization-manifest.json", value)
    t.auth = t.auth.model_copy(update={"native_manifest_sha256": ref["sha256"]})
    original_select, original_verify, events = e.inputs.selected_cases, e.verify_native_development_lock, []

    def verify(*args, **kwargs):
        result = original_verify(*args, **kwargs)
        events.append("complete-native40-review-matched")
        return result

    def selected(root, split):
        if split == "development":
            return original_select(root, split)
        assert events and events[-1] == "complete-native40-review-matched"
        events.append("owned-toy160-selected")
        return {"cases": [{"case_id": c["case_id"], "split": "held_out"} for c in cases]}, copy.deepcopy(cases)

    monkeypatch.setattr(e, "verify_native_development_lock", verify)
    monkeypatch.setattr(e.inputs, "selected_cases", selected)
    return SimpleNamespace(**vars(t), native=native, native_manifest=value, cases=cases, events=events)


class ToyObjects:
    def __init__(self, namespace):
        self.namespace, self.data, self.calls = namespace, {}, []
        self.lock, self.counter = threading.Lock(), 0
        self.lose_ack = None

    def fetch(self, name, *, generation=None, maximum):
        with self.lock:
            self.calls.append(("get", name, generation))
            value = self.data.get(name)
            if value is None or generation is not None and generation != value.reference.generation:
                return None
            assert len(value.raw) <= maximum
            return value

    def create(self, name, raw):
        with self.lock:
            self.calls.append(("create", name))
            if name in self.data:
                raise FileExistsError("TOY-CREATE-ONLY")
            self.counter += 1
            ref = c.ObjectRef(name=name, generation=str(self.counter), size=len(raw), sha256=packet.digest(raw))
            self.data[name] = c.Object(ref, raw)
            if self.lose_ack == name:
                self.lose_ack = None
                raise TimeoutError("TOY-PRIVATE-LOST-ACK")
            return ref


@pytest.fixture
def r02_capture(r02_heldout):  # noqa: F811
    t = r02_heldout
    t.events.clear()
    report = e.plan(t.packet, t.native, t.auth, t.root)
    store = ToyObjects("gs://owned-toy-private-bucket/quality-held-out/" + t.auth.experiment_id + "/")
    configuration = c.binding(report, store.namespace)
    review = e.Artifact.model_validate(private_write(t.root, "dispatch-review.json", {
        "synthetic_only": "not provider attestation, funding or native approval"}))
    store.create("acquisition-plan.json", packet.canonical(report))
    binding_ref = store.create("channel-binding.json", packet.canonical(configuration.model_dump(mode="json")))
    context = c.JobContext(schema_version="held-out-r02-native-job-context-v1", job="hirewiz-quality-held-out-toy-00000000",
        execution="hirewiz-quality-held-out-toy-00000000-exec1", task_index=0, task_attempt=0, task_count=1,
        custody="environment_observation_not_provider_attestation")

    def issue(index, parent=None):
        before = (json.loads(store.data[parent.name].raw)["after_checkpoint_sha256"] if parent else
                  packet.digest(packet.canonical({})))
        placeholder = c.ObjectRef(name=f"dispatch.{index:02}.json", generation="1", size=1, sha256="0" * 64)
        dispatch = c.Dispatch(schema_version="reviewed-held-out-r02-native-dispatch-v1",
            purpose="unreviewed_held_out_capture_external_authority_required", reviewed_by="toy-only-not-authority",
            external_authority_review=review, channel_binding=binding_ref, acknowledgment=placeholder,
            batch_index=index, before_checkpoint_sha256=before, parent_terminal=parent,
            maximum_requests=c.batch_limit(index))
        ack = store.create(placeholder.name, c.dispatch_bytes(dispatch))
        return dispatch.model_copy(update={"acknowledgment": ack})

    by_hash = {row["source"]["sha256"]: row for row in report["selected_cases"]}

    class ToyTransport:
        def __init__(self):
            self.calls = []
            self.pdfs = {}
            self.failure = None

        def _claimed(self):
            assert any(name.endswith(".context.json") for name in store.data)
            assert any(name.endswith(".intent.json") and name.startswith("synth-") for name in store.data)

        def inspect(self, binding, source, kind):
            self._claimed()
            self.calls.append(("inspect", packet.digest(source), kind))
            if self.failure:
                raise self.failure
            row = by_hash.get(packet.digest(source)) or self.pdfs[packet.digest(source)]
            text = "" if kind in {"tex", "texzip"} else "Owned toy " + str(int(row["case_id"].split("-")[1]))
            return packet.canonical({"version": 1, "sha256": packet.digest(source), "size_bytes": len(source),
                "source_format": kind, "worker_image": binding.image, "policy_sha256": binding.policy,
                "scan": {"engine": "ClamAV", "version": "toy", "definitions": "toy-not-native"},
                "parsed": {"raw_text": text, "sections": {}, "skills": [], "experience_years": 0, "contact_info": {}}})

        def compile(self, binding, source, kind):
            self._claimed()
            self.calls.append(("compile", packet.digest(source), kind))
            row = by_hash[packet.digest(source)]
            pdf = b"%PDF-1.4\nOWNED-TOY-COMPILED " + row["case_id"].encode()
            self.pdfs[packet.digest(pdf)] = row
            return packet.canonical({"protocol": "hirewiz-tex-v1", "pdf": base64.b64encode(pdf).decode(),
                "sha256": packet.digest(pdf), "size": len(pdf), "renderer": "pdftex-no-shell-escape-v1",
                "request_sha256": packet.digest(e.native.compile_request(source, kind)),
                "renderer_image": binding.image, "isolation_policy_sha256": binding.policy})

    return SimpleNamespace(**vars(t), report=report, store=store, configuration=configuration, context=context,
                           issue=issue, transport=ToyTransport(), first=issue(0))


def adapter(t, dispatch=None):
    return c.Channel(t.store, t.configuration, dispatch or t.first, authorization_root=t.root, authorization=t.auth)


def execute(t, dispatch=None, *, initialize=False, channel=None):
    t.events.clear()
    dispatch = dispatch or t.first
    return e.execute(t.packet, t.native, t.auth, t.root, Path(t.auth.journal_path),
        initialize=initialize, maximum_requests=dispatch.maximum_requests,
        channel=channel or adapter(t, dispatch), context=t.context, transport=t.transport)


def reconcile(t, dispatch=None):
    t.events.clear()
    return c.inspect((t.packet, t.native, t.auth, t.root), adapter(t, dispatch))


def restore(t, dispatch):
    t.events.clear()
    return c.restore((t.packet, t.native, t.auth, t.root), Path(t.auth.journal_path), adapter(t, dispatch))


def test_real_r02_entry_captures_and_restores_into_a_second_ephemeral_job(r02_capture):
    t = r02_capture
    first = execute(t, initialize=True)
    assert first["requests_sent"] == len(t.transport.calls) == 1
    assert first["status"]["schema_version"] == e.VERSION
    intent = json.loads(t.store.data["synth-040.source.intent.json"].raw)
    assert intent["schema_version"] == e.VERSION
    Path(t.auth.journal_path).rename(Path(t.auth.journal_path).with_name("first-r02-job"))
    second = t.issue(1, c.ObjectRef.model_validate(first["terminal"]))
    restore(t, second)
    out = execute(t, second)
    assert out["requests_sent"] == 10 and len(t.transport.calls) == 11
    assert reconcile(t, second)["batch_states"] == {0: "completed_unreviewed", 1: "completed_unreviewed"}
    assert out["status"]["native_approval"] is out["status"]["processing_authorized"] is False


@pytest.mark.parametrize("lost", ["native_response", "run.00.intent.json", "job.00.context.json",
                                   "synth-040.source.intent.json", "run.00.terminal.json"])
def test_r02_entry_unknown_custody_retains_reserve_and_never_replays(r02_capture, lost):
    t = r02_capture
    if lost == "native_response":
        t.transport.failure = TimeoutError("owned toy response lost")
    else:
        t.store.lose_ack = lost
    with pytest.raises(ValueError, match="no_replay"):
        execute(t, initialize=True)
    before = len(t.transport.calls)
    Path(t.auth.journal_path).rename(Path(t.auth.journal_path).with_name("unknown-r02-job"))
    t.transport.failure = None
    restore(t, t.first)
    with pytest.raises(ValueError, match="no_replay"):
        execute(t)
    state = reconcile(t)
    assert len(t.transport.calls) == before and state["reserved_expense_released"] is False
    assert state["actual_native_cost_minor"] is None


def test_full_r02_runtime_captures_all_160_inputs_320_phases_in_33_boundaries(r02_capture):
    t, parent, counts = r02_capture, None, []
    for index in range(33):
        dispatch = t.first if index == 0 else t.issue(index, parent)
        if index:
            Path(t.auth.journal_path).rename(Path(t.auth.journal_path).with_name(f"r02-job-{index-1}"))
            restore(t, dispatch)
        result = execute(t, dispatch, initialize=index == 0)
        counts.append(result["requests_sent"])
        parent = c.ObjectRef.model_validate(result["terminal"])
    assert counts == [1, *([10] * 31), 9]
    assert len(t.transport.calls) == len(set(t.transport.calls)) == 320
    state = reconcile(t, dispatch)
    assert state["object_count"] == 1814 and len(state["batch_states"]) == 33
    assert not state["unknown_phases"] and not state["reserved_expense_released"]
    assert state["native_approval"] is state["processing_authorized"] is False


def heldout_receipt(**changes):
    return dict(schema_version="held-out-r02-qualified-runner-v1", application_family=contracts.FAMILY,
        repository="https://github.com/Harshil4442/ai-resume-copilot.git", release="c" * 40, git_tree="d" * 40,
        ci_run_id=1, build_id="11111111-1111-1111-1111-111111111111",
        image=i.RUNNER_REPOSITORY + "@sha256:" + "d" * 64,
        qualification_sha256="e" * 64, app_compatibility_sha256="8" * 64,
        app_files=contracts.APP_FILES, app_sha256=contracts.APP_SHA256, entry_path=i.ENTRY,
        entry_sha256=packet.file_digest(Path(j.__file__)), runtime_dependencies_sha256="2" * 64,
        proof_inputs_sha256="3" * 64, component_sha256="4" * 64,
        observed_at=datetime.now(UTC).isoformat(), ci_metadata_sha256="5" * 64,
        build_metadata_sha256="6" * 64, identity_profile_sha256="7" * 64,
        inspector_acceptance_sha256="9" * 64) | changes


@pytest.fixture
def isolated_r02():
    t = source_toys.isolated_metadata.__wrapped__()
    raw_runner = packet.canonical(heldout_receipt())
    catalog_data = t.catalog.model_dump(mode="json") | {"schema_version": "held-out-r02-native-input-catalog-v1"}
    catalog = i.InputCatalog.model_validate_json(json.dumps(catalog_data))
    bundle_data = t.bundle.model_dump(mode="json")
    bundle_data["schema_version"] = j.VERSION
    bundle_data["entry_sha256"] = packet.file_digest(Path(j.__file__))
    bundle_data["authorization"]["inspector"]["policy"] = contracts.POLICY
    bundle_data["configuration"].update(schema_version=c.VERSION,
        channel_source_sha256=packet.file_digest(Path(c.__file__)), engine_source_sha256=packet.file_digest(Path(e.__file__)))
    bundle_data["dispatch"]["schema_version"] = "reviewed-held-out-r02-native-dispatch-v1"
    bundle = j.Bundle.model_validate_json(json.dumps(bundle_data))
    raw = packet.canonical(bundle.model_dump(mode="json"))
    budget_data = t.budget.model_dump(mode="json") | {"schema_version": "held-out-r02-native-input-budget-v1",
        "catalog_sha256": i.digest(catalog.model_dump(mode="json"))}
    budget_data["bundles"][0]["object"].update(size=len(raw), sha256=packet.digest(raw))
    budget = i.InputBudget.model_validate_json(json.dumps(budget_data))
    plan_data = t.plan.model_dump(mode="json") | {"schema_version": i.VERSION,
        "qualified_runner_receipt_sha256": packet.digest(raw_runner),
        "bundle_sha256": packet.digest(raw), "input_catalog_sha256": i.digest(catalog.model_dump(mode="json")),
        "input_budget_sha256": i.digest(budget.model_dump(mode="json")),
        "acquisition_authorization_sha256": i.digest(bundle.authorization.model_dump(mode="json"))}
    plan = i.Plan.model_validate_json(json.dumps(plan_data))
    return SimpleNamespace(plan=plan, runner=raw_runner, bundle=bundle, raw=raw, catalog=catalog, budget=budget)


def test_r02_resource_and_input_boundary_is_explicit_and_exact(isolated_r02):
    t = isolated_r02
    i.check_future_bundle(t.plan, t.runner, t.raw, batch=0, catalog=t.catalog, budget=t.budget)
    template = i.expected_job(t.plan, t.runner, batch=0)
    assert template["template"]["containers"][0]["args"][2] == "/app/" + i.ENTRY
    assert template["taskCount"] == template["parallelism"] == 1 and template["template"]["maxRetries"] == 0
    assert template["template"]["timeout"] == "240s"
    with pytest.raises(ValueError):
        old_isolation.checked_plan(t.plan)
    with pytest.raises(ValidationError):
        old_isolation.QualifiedRunner.model_validate_json(t.runner)
    with pytest.raises(ValidationError):
        j.Bundle.model_validate_json(t.raw.replace(j.VERSION.encode(), b"held-out-native-job-input-v2"))


@pytest.mark.parametrize("change", ["unknown", "missing_review", "changed_generation", "old_policy", "wrong_entry"])
def test_r02_dispatch_does_not_bypass_input_custody_or_policy(isolated_r02, change):
    t = isolated_r02
    if change == "unknown":
        t.budget = t.budget.model_copy(update={"unknown_slots": ["input.bundle.01.json"]})
    elif change == "missing_review":
        t.budget = t.budget.model_copy(update={"reviews": []})
    elif change == "changed_generation":
        t.plan = t.plan.model_copy(update={"bundle_generation": "999"})
    else:
        data = t.bundle.model_dump(mode="json")
        if change == "old_policy":
            data["authorization"]["inspector"]["policy"] = source_toys.i._ports()[3].POLICY_SHA256
        else:
            data["entry_sha256"] = "0" * 64
        t.raw = packet.canonical(data)
        obj = t.budget.bundles[0].object.model_copy(update={"size": len(t.raw), "sha256": packet.digest(t.raw)})
        t.budget = t.budget.model_copy(update={"bundles": [i.InputSlot(batch_index=0, object=obj)]})
        t.plan = t.plan.model_copy(update={"bundle_sha256": packet.digest(t.raw),
            "acquisition_authorization_sha256": i.digest(data["authorization"])})
    t.plan = t.plan.model_copy(update={"input_budget_sha256": i.digest(t.budget.model_dump(mode="json"))})
    with pytest.raises(ValueError):
        i.check_future_bundle(t.plan, t.runner, t.raw, batch=0, catalog=t.catalog, budget=t.budget)


def test_current_r02_receipts_reject_naive_times(r02_toys):
    data = r02_toys.runner_data | {"observed_at": "2026-12-08T00:00:00"}
    with pytest.raises(ValidationError):
        contracts.QualifiedRunner.model_validate_json(json.dumps(data))
    with pytest.raises(ValidationError):
        contracts.HeldOutQualifiedRunner.model_validate_json(json.dumps(heldout_receipt(observed_at="2026-12-08T00:00:00")))


def test_raw_profile_and_acceptance_are_consumed_not_extra_unverified_fields(r02_toys, resource_packet):
    t = r02_toys
    selected = resource_packet[2]
    raw_profile = json.dumps(asdict(selected), indent=2).encode() + b"\n"
    raw_worker = (t.root / t.lock["worker_acceptance"]["path"]).read_bytes()
    worker = contracts.WorkerAcceptance.model_validate_json(raw_worker)
    receipt = SimpleNamespace(identity_profile_sha256=packet.digest(raw_profile),
                              inspector_acceptance_sha256=packet.digest(raw_worker))
    producer.verify_bound_proofs(receipt, profile=selected, worker=worker,
        raw_identity_profile=raw_profile, raw_worker_acceptance=raw_worker)
    for profile_raw, worker_raw in ((raw_profile + b" ", raw_worker), (raw_profile, raw_worker + b" ")):
        with pytest.raises(ValueError, match="proof_bytes"):
            producer.verify_bound_proofs(receipt, profile=selected, worker=worker,
                raw_identity_profile=profile_raw, raw_worker_acceptance=worker_raw)
    changed = worker.model_copy(update={"receipt_sha256": "0" * 64})
    with pytest.raises(ValueError, match="native_proof_values"):
        producer.verify_bound_proofs(receipt, profile=selected, worker=changed,
            raw_identity_profile=raw_profile, raw_worker_acceptance=raw_worker)


def test_committed_source_closure_includes_conditional_imports_without_executing_them(tmp_path):
    import subprocess

    checkout = (tmp_path / "owned-repository").resolve()
    checkout.mkdir()
    def git(*args):
        return subprocess.run(["/usr/bin/git", "-C", str(checkout), *args], check=True,
                              capture_output=True).stdout
    paths = {"backend/evaluation/__init__.py": '"""Owned initializer."""\n',
             "backend/evaluation/proof_entry.py": 'if False:\n    from scripts import owned_dependency\n',
             "backend/scripts/owned_dependency.py": 'raise RuntimeError("source must never execute")\n'}
    for name, raw in paths.items():
        target = checkout / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(raw)
    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Owned", "-c", "user.email=owned@example.invalid", "commit", "-qm", "Owned source toy")
    head, files = producer._closure(checkout, ("backend/evaluation/proof_entry.py",))
    assert head == git("rev-parse", "HEAD").decode().strip()
    assert set(files) == set(paths)
    dependency = checkout / "backend/scripts/owned_dependency.py"
    dependency.write_text("changed = True\n")
    with pytest.raises(ValueError, match="clean_source"):
        producer._closure(checkout, ("backend/evaluation/proof_entry.py",))
    git("checkout", "--", "backend/scripts/owned_dependency.py")
    linked = tmp_path / "linked-repository"
    linked.symlink_to(checkout, target_is_directory=True)
    with pytest.raises(ValueError, match="source_root"):
        producer._closure(linked, ("backend/evaluation/proof_entry.py",))


def test_runtime_is_shipped_and_has_no_operator_or_provider_import_boundary():
    import ast

    root = Path(__file__).resolve().parents[2]
    assert b"COPY backend/ ./" in (root / "Dockerfile").read_bytes()
    for name in ("__init__", "contracts", "engine", "channel", "job"):
        path = root / "backend/evaluation/native80_r02_v1" / (name + ".py")
        tree = ast.parse(path.read_bytes())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [row.name for row in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                continue
            assert not any(module == "infra" or module.startswith("infra.") for module in modules)
            assert not any("qualification" in module or module.endswith(".isolation") for module in modules)
    assert "backend/evaluation/native80_r02_v1/isolation.py" in producer.COMPONENTS
    assert "infra/gcp/native_quality_r02_isolation.py" in producer.COMPONENTS


def test_legacy_runtime_qualifiers_and_default_entries_are_byte_unchanged():
    root = Path(__file__).resolve().parents[2]
    paths = ["backend/evaluation/development40_qualification_v2.py", "backend/evaluation/development40_transport_v2.py",
             "backend/scripts/native_acquisition_job.py", "backend/scripts/native_acquisition_channel.py",
             "infra/gcp/native_quality_acquisition_isolation.py", "backend/scripts/qualify_native_quality_acquisition.py",
             "backend/scripts/schema27_app_r02_release_contract.py"]
    paths += ["backend/evaluation/native_acquisition_v2/" + name + ".py" for name in
              ("__init__", "engine", "channel", "job", "isolation", "qualification", "bridge")]
    for path in paths:
        assert (root / path).read_bytes() == producer.q.git(root, "show", "HEAD:" + path)
    source = (root / "backend/scripts/qualify_native_quality_acquisition.py").read_text()
    assert '"native_runner_eligible": False' in source and '"retained_producer_proof": False' in source


def test_selected_heldout_plan_composes_with_the_complete_real_worker_guard(isolated_r02, worker_read_ports):
    """No selected-Plan or worker validator is replaced by a passing test stub."""
    t = worker_read_ports
    pins = {name: getattr(t.plan, name) for name in (
        "inspector_service_uid", "inspector_revision_uid", "compiler_service_uid", "compiler_revision_uid",
        "inspector_image", "compiler_image", "inspector_release", "compiler_release", "expires_at")}
    plan = i.checked_plan(isolated_r02.plan.model_copy(update=pins))
    with pytest.raises(ValueError, match="operator_plan_type"):
        resources.old.checked_plan(plan)
    before = copy.deepcopy(t.snapshot)
    proof = resources._verify_worker_acceptance(plan, profile=t.profile, observer=t.observer)
    assert proof.image == plan.inspector_image and proof.required_case_count == 17
    assert proof.engine_version == "1.4.7" and t.acceptance_calls == [False]
    assert t.snapshot == before


@pytest.fixture
def origin_ports(r02_toys, isolated_r02, resource_packet, monkeypatch):
    t = r02_toys
    profile = resource_packet[2]
    t.lock["identity_profile"] = t.put("identity-profile.json", asdict(profile))
    t.reseal_r02(support=True)
    raw_lock = (t.root / "native-lock.json").read_bytes()
    plan = isolated_r02.plan.model_copy(update={"native_development_lock_sha256": packet.digest(raw_lock),
        "inspector_image": t.auth.inspector.image, "compiler_image": t.auth.compiler.image})
    controller = {"release": t.origin["controller_release"],
                  "controller_sha256": t.origin["controller_source_sha256"]}
    observed = dict(t.origin["runner_source"])
    runtime = observed | {name: t.runner_data[name] for name in
                          ("app_compatibility_sha256", "app_sha256", "app_files")}
    ci = json.loads((t.root / t.lock["ci_metadata"]["path"]).read_bytes())
    build = json.loads((t.root / t.lock["build_metadata"]["path"]).read_bytes())
    calls = []
    class Observer:
        def __init__(self, root, selected):
            assert selected is profile
            self.root = root
        def verify_source_image(self, **kwargs):
            calls.append(("source_image", kwargs))
        def _cloud(self, *args):
            assert args == ("builds", "describe", t.runner_data["build_id"], "--region", i.REGION)
            calls.append(("build", args))
            return build
    def successful(observer, root, release, ci_id):
        calls.append(("ci", release, ci_id))
        return ci if release == t.runner_data["release"] else t.origin["controller_ci_metadata"]
    monkeypatch.setattr(producer, "source_identity", lambda root: controller)
    monkeypatch.setattr(producer, "runner_source", lambda root: observed)
    monkeypatch.setattr(producer, "runtime_source", lambda root: runtime)
    monkeypatch.setattr(producer.profiled, "SourceBoundary", Observer)
    monkeypatch.setattr(producer.q, "_successful_ci", successful)
    worker = contracts.WorkerAcceptance.model_validate(t.acceptance)
    monkeypatch.setattr(resources, "_verify_worker_acceptance", lambda *args, **kwargs: worker)
    current = {}
    for row, job in zip(t.origin["batches"], t.transport_jobs, strict=True):
        current[job["name"]] = copy.deepcopy(job)
        execution = json.loads((t.root / row["execution"]["path"]).read_bytes())
        current[execution["name"]] = execution
    class Reads:
        def get(self, service, resource, parameters):
            assert service == "run" and parameters == {}
            calls.append(("get", resource))
            return copy.deepcopy(current[resource])
    monkeypatch.setattr(i, "_development_reads", lambda *args: Reads())
    monkeypatch.setenv("CLOUDSDK_CORE_DISABLE_FILE_LOGGING", "true")
    monkeypatch.setenv("CLOUDSDK_CORE_LOG_HTTP", "false")
    return SimpleNamespace(toy=t, plan=plan, raw_lock=raw_lock, profile=profile,
                           current=current, calls=calls, raw=t.root)


def verify_origin(t):
    return i.verify_development_transport_origin(t.plan, t.raw_lock, t.raw,
        runner_root=producer.ROOT, controller_root=producer.ROOT, sdk_library=Path("/owned/fake-sdk"),
        account="owned-read-port", profile=t.profile)


def test_fresh_r02_origin_compares_all_nine_jobs_and_nine_executions_without_renewal(origin_ports):
    t = origin_ports
    before = copy.deepcopy(t.toy.origin)
    out = verify_origin(t)
    assert len([row for row in t.calls if row[0] == "get"]) == 18
    assert len([row for row in t.calls if row[0] == "ci"]) == 2
    assert out["fresh_source_CI_Build_and_18_exact_native_GETs"] is True
    assert out["native_approval"] is out["processing_authorized"] is out["funding_authorized"] is False
    assert t.toy.origin == before


@pytest.mark.parametrize("change", ["job_uid", "job_generation", "job_override", "execution", "expired_current"])
def test_fresh_r02_origin_refuses_drift_and_expired_current_authority(origin_ports, change):
    t = origin_ports
    if change == "expired_current":
        t.plan = t.plan.model_copy(update={"valid_from": datetime.now(UTC) - timedelta(hours=2),
                                         "expires_at": datetime.now(UTC) - timedelta(hours=1)})
    elif change == "execution":
        execution = next(value for key, value in t.current.items() if "/executions/" in key)
        execution["uid"] = "00000000-0000-0000-0000-000000000000"
    else:
        job = next(value for key, value in t.current.items() if "/executions/" not in key)
        if change == "job_uid":
            job["uid"] = "changed"
        elif change == "job_generation":
            job["generation"] = job["observedGeneration"] = "2"
        else:
            job["overrides"] = {"taskCount": 1}
    with pytest.raises(ValueError):
        verify_origin(t)
    assert not any("create" == row[0] for row in t.calls)


@pytest.fixture
def qualification_ports(isolated_r02, resource_packet, r02_toys, monkeypatch):
    selected = resource_packet[2]
    raw_profile = packet.canonical(asdict(selected))
    raw_worker = (r02_toys.root / r02_toys.lock["worker_acceptance"]["path"]).read_bytes()
    worker = contracts.WorkerAcceptance.model_validate_json(raw_worker)
    ci, build = {"owned": "exact-source five-job port"}, {"owned": "stock native build proof port"}
    data = heldout_receipt(identity_profile_sha256=packet.digest(raw_profile),
        inspector_acceptance_sha256=packet.digest(raw_worker), ci_metadata_sha256=q.digest(ci),
        build_metadata_sha256=q.digest(build))
    raw = packet.canonical(data)
    receipt = contracts.HeldOutQualifiedRunner.model_validate_json(raw)
    fields = {name: getattr(receipt, name) for name in ("release", "git_tree", "qualification_sha256",
        "app_compatibility_sha256", "app_sha256", "app_files", "entry_sha256",
        "runtime_dependencies_sha256", "proof_inputs_sha256", "component_sha256")}
    t = SimpleNamespace(plan=isolated_r02.plan.model_copy(update={"qualified_runner_receipt_sha256": packet.digest(raw)}),
        raw=raw, profile=selected, raw_profile=raw_profile, raw_worker=raw_worker, fail=None, calls=[])
    identity = {"controller_sha256": t.plan.controller_sha256, "runner_source": fields,
                "controller_source": {"release": "9" * 40}}
    def reached(name):
        t.calls.append(name)
        if t.fail == name:
            raise ValueError("owned required native boundary refused")
    class Observer:
        def __init__(self, root, profile):
            assert profile is selected
        def verify_source_image(self, **kwargs):
            reached("source_image")
        def _cloud(self, *args):
            reached("build")
            return build
    def successful(observer, root, release, run):
        reached("controller_ci" if release == "9" * 40 else "runner_ci")
        return ci
    def acceptance(*args, **kwargs):
        reached("worker")
        return worker
    monkeypatch.setattr(q, "source_identity", lambda root: identity)
    monkeypatch.setattr(q, "runner_source", lambda root: fields)
    monkeypatch.setattr(producer.profiled, "SourceBoundary", Observer)
    monkeypatch.setattr(producer.q, "_successful_ci", successful)
    monkeypatch.setattr(resources, "_verify_worker_acceptance", acceptance)
    monkeypatch.setenv("CLOUDSDK_CORE_DISABLE_FILE_LOGGING", "true")
    monkeypatch.setenv("CLOUDSDK_CORE_LOG_HTTP", "false")
    return t


def qualify(t):
    return q.verify_qualified_runner(t.plan, t.raw, runner_root=q.ROOT, controller_ci_run_id=2,
        profile=t.profile, raw_identity_profile=t.raw_profile, raw_worker_acceptance=t.raw_worker)


def test_heldout_runner_requires_each_fresh_source_ci_build_worker_boundary(qualification_ports):
    t = qualification_ports
    out = qualify(t)
    assert t.calls == ["source_image", "runner_ci", "build", "controller_ci", "worker"]
    assert out["fresh_source_CI_Build_verified"] is True and out["application_family"] == contracts.FAMILY
    assert out["native_approval"] is out["processing_authorized"] is out["memory_qualified"] is False


@pytest.mark.parametrize("failure", ["source_image", "runner_ci", "build", "controller_ci", "worker"])
def test_no_retained_json_or_receipt_can_skip_a_required_fresh_boundary(qualification_ports, failure):
    t = qualification_ports
    t.fail = failure
    with pytest.raises(ValueError, match="required native boundary refused"):
        qualify(t)
    assert t.calls[-1] == failure
