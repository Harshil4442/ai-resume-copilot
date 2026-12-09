"""Owned rollout ports and durable journals; no provider calls or native acceptance."""
from __future__ import annotations

import hashlib
from dataclasses import asdict, replace

import pytest
from infra.gcp import schema27_historical_custody as custody
from infra.gcp import schema27_mixed_app_successor as mixed
from infra.gcp import schema27_mixed_policy_successor as policy
from test_schema27_mixed_policy_successor import application as application
from test_schema27_mixed_policy_successor import candidate as candidate
from test_schema27_mixed_policy_successor import context as context
from test_schema27_mixed_policy_successor import controlled as controlled
from test_schema27_mixed_policy_successor import current as current
from test_schema27_mixed_policy_successor import handoff as handoff
from test_schema27_mixed_policy_successor import lane as lane
from test_schema27_mixed_policy_successor import mixed_app as mixed_app
from test_schema27_mixed_policy_successor import no_network as no_network
from test_schema27_mixed_policy_successor import owned_app_roots as owned_app_roots
from test_schema27_mixed_policy_successor import profile as profile


def owned_identity(c, tmp_path, monkeypatch, *, descriptor=None, stamp="a" * 64):
    # The filesystem/content verifier has separate owned-fixture tests. Here its
    # successful read-only port is finite; journal binding and rollout are real.
    adoption = object.__new__(custody.CompletedAdoption)
    adoption.original_profile = descriptor or c.plan.identities
    adoption.catalogue_path = tmp_path / "owned-catalogue.json"
    adoption.catalogue_sha256 = stamp
    monkeypatch.setattr(custody.CompletedIdentity, "verify_custody", lambda self: {})
    return custody.CompletedIdentity(adoption)


@pytest.mark.parametrize("fixture,operator", [("mixed_app", mixed), ("candidate", policy)])
def test_adopted_rollout_keeps_plan_format_and_original_once_protocol(request, fixture, operator, tmp_path, monkeypatch):
    c = request.getfixturevalue(fixture)
    original = mixed.rolling.canonical(asdict(c.plan))
    c.boundary.completed_identity = owned_identity(c, tmp_path, monkeypatch)
    assert mixed.execution_profile(c.boundary).digest == c.plan.identities.digest
    mixed.bind_current_adoption(c.plan, c.journal, c.boundary, create=True)
    binding = c.journal.read(mixed.ADOPTION_RECORD)
    assert binding["identity_profile_sha256"] == c.plan.identities.digest
    assert binding["mutation_authorized"] is False
    assert mixed.rolling.canonical(asdict(c.plan)) == original
    assert operator.load(original, hashlib.sha256(original).hexdigest()) == c.plan
    operator.execute("stage", c.plan, c.boundary, c.journal)
    assert len(c.fixture.writes) == 3
    operator.execute("advance", c.plan, c.boundary, c.journal)
    count = len(c.fixture.writes)
    assert count == 6
    operator.execute("reconcile", c.plan, c.boundary, c.journal)
    assert len(c.fixture.writes) == count


@pytest.mark.parametrize("fixture,operator", [("mixed_app", mixed), ("candidate", policy)])
@pytest.mark.parametrize("fault", ["missing_binding", "different_catalogue", "omitted_selection", "descriptor_changed"])
def test_adoption_mismatch_blocks_rollout_before_provider_effects(request, fixture, operator, fault, tmp_path, monkeypatch):
    c = request.getfixturevalue(fixture)
    c.boundary.completed_identity = owned_identity(c, tmp_path, monkeypatch)
    if fault != "missing_binding":
        mixed.bind_current_adoption(c.plan, c.journal, c.boundary, create=True)
    if fault == "different_catalogue":
        c.boundary.completed_identity = owned_identity(c, tmp_path, monkeypatch, stamp="b" * 64)
    elif fault == "omitted_selection":
        c.boundary.completed_identity = None
    elif fault == "descriptor_changed":
        c.boundary.completed_identity = owned_identity(c, tmp_path, monkeypatch,
            descriptor=replace(c.plan.identities, receipt_sha256="f" * 64))
    with pytest.raises((mixed.rolling.RollingDenied, custody.CustodyDenied)):
        operator.execute("stage", c.plan, c.boundary, c.journal)
    assert not c.fixture.writes
    assert not any(p.name.startswith(("stage.", "promote.")) for p in c.journal.directory.iterdir())


def test_existing_pending_journal_cannot_gain_adoption_retroactively(mixed_app, tmp_path, monkeypatch):
    c = mixed_app
    c.boundary.completed_identity = owned_identity(c, tmp_path, monkeypatch)
    c.journal.record("stage." + c.plan.services[0].service + ".started", {"replay_authorized": False})
    with pytest.raises(mixed.rolling.RollingDenied, match="adoption_new_journal_required"):
        mixed.bind_current_adoption(c.plan, c.journal, c.boundary, create=True)
    assert c.journal.read(mixed.ADOPTION_RECORD) is None
    assert not c.fixture.writes


@pytest.mark.parametrize("path,stamp", [("owned-catalogue", None), (None, "a" * 64)])
def test_partial_adoption_selection_refuses_before_reader_or_auth(profile, monkeypatch, path, stamp):
    def forbidden(**kwargs):
        pytest.fail("A partial selection must not construct the adoption reader")
    monkeypatch.setattr(custody, "CompletedAdoption", forbidden)
    with pytest.raises(mixed.rolling.RollingDenied, match="paired_current_adoption_pin_required"):
        mixed.selected_completed_identity(profile[0], path, stamp)


def test_descriptor_mismatch_refuses_before_credential_constructor(mixed_app, tmp_path, monkeypatch):
    c = mixed_app
    completed = owned_identity(c, tmp_path, monkeypatch,
        descriptor=replace(c.plan.identities, receipt_sha256="f" * 64))
    def forbidden(*args, **kwargs):
        pytest.fail("A mismatched descriptor must not construct a credential-bearing boundary")
    monkeypatch.setattr(mixed.app.NativeApp27Boundary, "__init__", forbidden)
    with pytest.raises(mixed.rolling.RollingDenied, match="completed_identity_descriptor_changed"):
        mixed.NativeBoundary(tmp_path, tmp_path, tmp_path, c.plan.identities, completed_identity=completed)
