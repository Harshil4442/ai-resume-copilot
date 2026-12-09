"""Phase2 adoption wiring over owned fixtures; never native acceptance."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from infra.gcp import schema27_historical_custody as custody
from infra.gcp import schema27_mixed_policy_successor as phase1
from infra.gcp import schema27_patched_app_successor as op
from test_schema27_mixed_policy_successor import candidate as candidate
from test_schema27_patched_app_successor import application as application
from test_schema27_patched_app_successor import context as context
from test_schema27_patched_app_successor import controlled as controlled
from test_schema27_patched_app_successor import current as current
from test_schema27_patched_app_successor import handoff as handoff
from test_schema27_patched_app_successor import lane as lane
from test_schema27_patched_app_successor import mixed_app as mixed_app
from test_schema27_patched_app_successor import no_network as no_network
from test_schema27_patched_app_successor import owned_app_roots as owned_app_roots
from test_schema27_patched_app_successor import profile as profile
from test_schema27_patched_app_successor import selected as selected

ROOT = Path(op.__file__).resolve().parents[2]
RECORD = "completed-receipt.adoption"


@pytest.fixture
def completed(selected, tmp_path):
    # Replace only the historical catalogue I/O. Keep the real wrapper,
    # descriptor linkage, public projection and source-code guards.
    adoption = object.__new__(custody.CompletedAdoption)
    adoption.original_profile = selected.plan.identities
    adoption.catalogue_path = tmp_path / "owned-current-catalogue.json"
    adoption.catalogue_sha256 = "a" * 64
    calls = []
    adoption.verify = lambda: calls.append("custody") or {"identity_receipt": {}}
    wrapper = custody.CompletedIdentity(adoption)
    return SimpleNamespace(context=selected, wrapper=wrapper, adoption=adoption, calls=calls)


def attach(value):
    boundary = value.context.boundary
    boundary.completed_identity = value.wrapper
    for observer in (boundary.observer, boundary.prior_observer):
        observer.completed_identity = value.wrapper
    return boundary


def test_factory_checks_adopted_descriptor_before_auth_and_keeps_original_metadata(completed, monkeypatch, tmp_path):
    value = completed
    descriptor = value.context.plan.identities
    calls = value.calls

    def stock(self, root, target, prior, original, *, completed_identity=None):
        calls.append("auth")
        self.root, self.target_root, self.prior_root = root, target, prior
        self.identity_profile, self.completed_identity = original, completed_identity

    def observer(self, root, original, *, completed_identity=None):
        self.root, self.identity_profile = root, original
        self.completed_identity = completed_identity

    monkeypatch.setattr(op.mixed.NativeBoundary, "__init__", stock)
    monkeypatch.setattr(op.SourceBoundary, "__init__", observer)
    boundary = op.build_boundary(ROOT, tmp_path / "target", tmp_path / "prior", descriptor,
                                 completed_identity=value.wrapper)
    assert calls[0] == "custody" and calls.index("custody") < calls.index("auth")
    assert boundary.identity_profile is descriptor
    assert boundary.observer.identity_profile is boundary.prior_observer.identity_profile is descriptor
    assert boundary.completed_identity is boundary.observer.completed_identity is value.wrapper
    assert boundary.prior_observer.completed_identity is value.wrapper
    assert type(descriptor) is op.identities.Profile
    op._selected(boundary)


def test_factory_rejects_a_different_original_descriptor_before_auth(completed, monkeypatch, tmp_path):
    value = completed
    descriptor = value.context.plan.identities
    value.adoption.original_profile = replace(descriptor, receipt_sha256="f" * 64)
    calls = []
    monkeypatch.setattr(op.mixed.NativeBoundary, "__init__", lambda *_a, **_kw: calls.append("auth"))
    with pytest.raises((op.rolling.RollingDenied, custody.CustodyDenied)):
        op.build_boundary(ROOT, tmp_path, tmp_path, descriptor, completed_identity=value.wrapper)
    assert calls == []


def test_document_verification_uses_runtime_wrapper_without_replacing_original_metadata(completed, monkeypatch):
    value = completed
    observer = attach(value).observer
    original = observer.identity_profile
    calls, application_pin = [], object()
    receipt = {"scope": "owned synthetic document port"}

    def document(actual_observer, application, execution):
        calls.append((actual_observer, application, execution))
        return receipt

    monkeypatch.setattr(op.patched, "verify_document_profile", document)
    assert observer.verify_document_configuration(application_pin) is receipt
    assert calls == [(observer, application_pin, value.wrapper)]
    assert observer.last_document_authorization is receipt
    assert observer.identity_profile is original and type(original) is op.identities.Profile


@pytest.mark.parametrize("mode", ["stage", "advance", "observe", "reconcile", "rollback"])
def test_bound_adoption_keeps_original_plan_roundtrip_and_delegates_stock_flow(completed, monkeypatch, mode):
    value = completed
    c, boundary = value.context, attach(value)
    before = op.rolling.canonical(asdict(c.plan))
    op.mixed.bind_current_adoption(c.plan, c.journal, boundary, create=True)
    binding = c.journal.read(RECORD)
    assert binding["identity_profile_sha256"] == c.plan.identities.digest
    assert binding["current_catalogue"] == value.wrapper.adoption_reference
    assert binding["mutation_authorized"] is False
    events = []

    def stock(actual_mode, plan, owner, journal):
        events.append(actual_mode)
        assert plan is c.plan and owner is boundary and journal is c.journal
        assert journal.read(RECORD) == binding
        return {"status": "owned stock delegation"}

    monkeypatch.setattr(op.mixed, "execute", stock)
    assert op.execute(mode, c.plan, boundary, c.journal) == {"status": "owned stock delegation"}
    assert events == [mode] and not c.fixture.writes
    assert op.rolling.canonical(asdict(c.plan)) == before
    assert op.mixed.load(before, hashlib.sha256(before).hexdigest()) == c.plan
    assert type(c.plan.identities) is op.identities.Profile


def test_adoption_cannot_be_added_to_an_existing_pending_journal(completed, monkeypatch):
    value = completed
    c, boundary = value.context, attach(value)
    c.journal.record("stage." + c.plan.services[0].service + ".started", {"synthetic_pending": True})
    monkeypatch.setattr(op.mixed, "execute", lambda *_a: pytest.fail("Pending operation observed before adoption binding"))
    with pytest.raises((op.rolling.RollingDenied, custody.CustodyDenied)):
        op.execute("reconcile", c.plan, boundary, c.journal)
    with pytest.raises((op.rolling.RollingDenied, custody.CustodyDenied)):
        op.mixed.bind_current_adoption(c.plan, c.journal, boundary, create=True)
    assert c.journal.read(RECORD) is None and not c.fixture.writes


def test_switching_catalogue_or_losing_observer_wrapper_refuses_before_delegation(completed, monkeypatch):
    value = completed
    c, boundary = value.context, attach(value)
    op.mixed.bind_current_adoption(c.plan, c.journal, boundary, create=True)
    before = c.journal.read(RECORD)
    monkeypatch.setattr(op.mixed, "execute", lambda *_a: pytest.fail("Delegated after adoption selection changed"))
    value.adoption.catalogue_sha256 = "b" * 64
    with pytest.raises((op.rolling.RollingDenied, custody.CustodyDenied)):
        op.execute("advance", c.plan, boundary, c.journal)
    value.adoption.catalogue_sha256 = "a" * 64
    boundary.prior_observer.completed_identity = None
    with pytest.raises(op.rolling.RollingDenied, match="patched_observer_required"):
        op.execute("stage", c.plan, boundary, c.journal)
    assert c.journal.read(RECORD) == before and not c.fixture.writes


def private_json(path, value):
    raw = op.rolling.canonical(value) + b"\n"
    path.write_bytes(raw)
    path.chmod(0o600)
    return hashlib.sha256(raw).hexdigest()


def test_CLI_capture_then_loaded_stage_preserves_plan_and_explicit_adoption(completed, monkeypatch, tmp_path, capsys):
    value, events = completed, []
    c = value.context
    directory = tmp_path / "phase2-cli-journal"
    directory.mkdir(mode=0o700)
    plan = replace(c.plan, journal_location=op.mixed.scope.journal_location(SimpleNamespace(directory=directory)))
    profile_path, plan_path, config_path = (tmp_path / name for name in ("profile.json", "plan.json", "config.json"))
    profile_hash = private_json(profile_path, asdict(plan.identities))
    options = {"controller_ci_run_id": plan.controller_ci_run_id, "nonce": plan.nonce,
               "workers_release": plan.workers_release}
    config_hash = private_json(config_path, {"source": asdict(plan.source), "prior": asdict(plan.prior_source),
                                             "options": options})

    def adopted_init(self, *, catalogue_path, catalogue_sha256):
        events.append("adoption")
        assert catalogue_path == value.adoption.catalogue_path and catalogue_sha256 == "a" * 64
        self.original_profile, self.catalogue_path, self.catalogue_sha256 = plan.identities, catalogue_path, catalogue_sha256
        self.verify = lambda: events.append("custody") or {"identity_receipt": {}}

    def factory(root, target, prior, original, *, completed_identity=None):
        events.append("boundary")
        assert "custody" in events and original == plan.identities
        assert type(original) is op.identities.Profile and type(completed_identity) is custody.CompletedIdentity
        c.boundary.identity_profile, c.boundary.completed_identity = original, completed_identity
        for observer in (c.boundary.observer, c.boundary.prior_observer):
            observer.identity_profile, observer.completed_identity = original, completed_identity
        c.boundary.close = lambda: None
        c.boundary.capture = lambda *_a, **_kw: plan
        c.boundary.verify_global = lambda _plan: events.append("global") if c.boundary.journal.read(RECORD) else pytest.fail("Missing capture binding")
        return c.boundary

    monkeypatch.setattr(custody.CompletedAdoption, "__init__", adopted_init)
    monkeypatch.setattr(op, "build_boundary", factory)
    monkeypatch.setattr(op.mixed, "execute", lambda mode, actual_plan, _boundary, journal:
        {"status": "owned loaded stage"} if mode == "stage" and actual_plan == plan and journal.read(RECORD)
        else pytest.fail("Wrong loaded plan or missing adoption binding"))
    common = ["--root", str(ROOT), "--target-root", str(c.boundary.target_root),
        "--prior-root", str(c.boundary.prior_root), "--plan", str(plan_path), "--journal", str(directory),
        "--identity-profile", str(profile_path), "--identity-profile-sha256", profile_hash,
        "--current-adoption-catalogue", str(value.adoption.catalogue_path),
        "--current-adoption-catalogue-sha256", "a" * 64]
    monkeypatch.setattr("sys.argv", ["phase2", "capture", *common, "--capture-config", str(config_path),
                                   "--capture-config-sha256", config_hash])
    assert op.main() == 0
    assert json.loads(capsys.readouterr().out)["native_mutations"] == 0
    raw = plan_path.read_bytes()
    assert op.mixed.load(raw, hashlib.sha256(raw).hexdigest()) == plan
    assert raw == op.rolling.canonical(asdict(plan)) + b"\n"
    monkeypatch.setattr("sys.argv", ["phase2", "stage", *common, "--plan-sha256", hashlib.sha256(raw).hexdigest()])
    assert op.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "owned loaded stage"
    assert plan_path.read_bytes() == raw and not c.fixture.writes
    assert events.index("custody") < events.index("boundary")


@pytest.mark.parametrize("missing", ["path", "sha256"])
def test_CLI_orphan_adoption_argument_refuses_before_auth(completed, monkeypatch, tmp_path, capsys, missing):
    original = completed.context.plan.identities
    profile_path = tmp_path / "original-profile.json"
    profile_hash = private_json(profile_path, asdict(original))
    monkeypatch.setattr(op, "build_boundary", lambda *_a, **_kw: pytest.fail("Auth after orphan adoption argument"))
    arguments = ["phase2", "observe", "--root", str(ROOT), "--target-root", str(ROOT), "--prior-root", str(ROOT),
        "--plan", str(tmp_path / "plan.json"), "--journal", str(tmp_path / "journal"),
        "--identity-profile", str(profile_path), "--identity-profile-sha256", profile_hash]
    arguments += (["--current-adoption-catalogue-sha256", "a" * 64] if missing == "path" else
                  ["--current-adoption-catalogue", str(completed.adoption.catalogue_path)])
    monkeypatch.setattr("sys.argv", arguments)
    assert op.main() == 1
    assert json.loads(capsys.readouterr().out)["status"] == "schema27_forward_refused"
    assert not completed.context.fixture.writes


def test_phase1_CLI_capture_then_loaded_stage_keeps_original_profile_and_adoption(candidate, completed,
                                                                                monkeypatch, tmp_path, capsys):
    c, value, events = candidate, completed, []
    directory = tmp_path / "phase1-cli-journal"
    directory.mkdir(mode=0o700)
    plan = replace(c.plan, journal_location=phase1.scope.journal_location(SimpleNamespace(directory=directory)))
    profile_path, plan_path, config_path = (tmp_path / name for name in ("phase1-profile.json", "phase1-plan.json",
                                                                      "phase1-config.json"))
    profile_hash = private_json(profile_path, asdict(plan.identities))
    options = {"controller_ci_run_id": plan.controller_ci_run_id, "nonce": plan.nonce,
               "workers_release": plan.workers_release,
               "candidate_expense_secret": plan.candidate_policies.expense_secret,
               "candidate_model_policy_secret": plan.candidate_policies.model_policy_secret}
    config_hash = private_json(config_path, {"source": asdict(plan.source), "prior": asdict(plan.prior_source),
                                             "options": options})

    def adopted_init(self, *, catalogue_path, catalogue_sha256):
        events.append("adoption")
        assert catalogue_path == value.adoption.catalogue_path and catalogue_sha256 == "a" * 64
        self.original_profile, self.catalogue_path, self.catalogue_sha256 = plan.identities, catalogue_path, catalogue_sha256
        self.verify = lambda: events.append("custody") or {"identity_receipt": {}}

    def stock(self, root, target, prior, original, *, completed_identity=None):
        events.append("boundary")
        assert "custody" in events and original == plan.identities
        assert type(original) is op.identities.Profile and type(completed_identity) is custody.CompletedIdentity
        self.__dict__.update(c.boundary.__dict__)
        self.root, self.target_root, self.prior_root = root, target, prior
        self.identity_profile, self.completed_identity = original, completed_identity
        for observer in (self.observer, self.prior_observer):
            observer.identity_profile, observer.completed_identity = original, completed_identity
        self.close = lambda: None
        self.capture = lambda *_a, **_kw: plan
        self._sources = lambda actual: phase1.need(actual == plan, "owned_cli_source_changed")
        self.verify_global = lambda actual: events.append("global") if actual == plan and self.journal.read(RECORD) else pytest.fail("Missing phase1 capture binding")

    monkeypatch.setattr(custody.CompletedAdoption, "__init__", adopted_init)
    monkeypatch.setattr(phase1.NativeBoundary, "__init__", stock)
    c.fixture.plan = plan
    common = ["--root", str(ROOT), "--target-root", str(tmp_path / "owned-phase1-target"),
        "--prior-root", str(tmp_path / "owned-phase1-prior"), "--plan", str(plan_path), "--journal", str(directory),
        "--identity-profile", str(profile_path), "--identity-profile-sha256", profile_hash,
        "--current-adoption-catalogue", str(value.adoption.catalogue_path),
        "--current-adoption-catalogue-sha256", "a" * 64]
    monkeypatch.setattr("sys.argv", ["phase1", "capture", *common, "--capture-config", str(config_path),
                                   "--capture-config-sha256", config_hash])
    assert phase1.main() == 0
    assert json.loads(capsys.readouterr().out)["native_mutations"] == 0
    raw = plan_path.read_bytes()
    assert phase1.load(raw, hashlib.sha256(raw).hexdigest()) == plan
    assert raw == phase1.rolling.canonical(asdict(plan)) + b"\n"
    monkeypatch.setattr("sys.argv", ["phase1", "stage", *common, "--plan-sha256", hashlib.sha256(raw).hexdigest()])
    assert phase1.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["rolling_release_complete"] is False and result["payment_activation_authorized"] is False
    assert len(c.fixture.writes) == 3
    assert plan_path.read_bytes() == raw and type(plan.identities) is op.identities.Profile
    assert events.index("custody") < events.index("boundary")
    binding = phase1.rolling.Journal(directory, plan.custody()).read(RECORD)
    assert binding["identity_profile_sha256"] == plan.identities.digest
    assert binding["current_catalogue"] == value.wrapper.adoption_reference
