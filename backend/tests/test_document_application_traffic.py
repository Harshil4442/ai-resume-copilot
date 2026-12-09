"""Native row grouping never changes default traffic, aliases, or desired intent."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest
import test_document_consumed_history as fixture

apps = fixture.apps
REVISION = "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION"
LATEST = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
DENIED = (apps.ApplicationDenied, apps.rolling.RollingDenied)


def split_intent(name, *, revision=None, tag="reviewed-health"):
    revision = revision or name + "-owned"
    return {"traffic": [{"type": REVISION, "revision": revision, "percent": 100},
                        {"type": REVISION, "revision": revision, "tag": tag}],
            "trafficStatuses": [{"type": REVISION, "revision": revision, "percent": 100,
                                 "tag": tag, "uri": "https://owned.invalid"}]}


def test_captured_coordinator_split_intent_preserves_raw_native_payload_and_phase():
    name = "hirewiz-resume-coordinator"
    value = split_intent(name, revision=name + "-nc-00df1104c8b6", tag="nc-00df1104c8b6")
    before = copy.deepcopy(value)
    assert apps.allocations(name, value) == sorted(value["traffic"], key=apps.rolling.canonical)
    moved = apps.phase_traffic(value, name, name + "-successor")
    assert moved == sorted([{**row, "revision": name + "-successor"}
                            for row in value["traffic"]], key=apps.rolling.canonical)
    assert value == before


@pytest.mark.parametrize("name", apps.CALLERS)
@pytest.mark.parametrize("zero", [False, True])
def test_revision_coalescing_across_callers_retains_omitted_or_explicit_zero(name, zero):
    value = split_intent(name)
    if zero:
        value["traffic"][1]["percent"] = 0
    # Full resource revisions remain equivalent to their short native name.
    value["traffic"][1]["revision"] = apps.PARENT + "/services/" + name + "/revisions/" + name + "-owned"
    expected = copy.deepcopy(value["traffic"])
    expected[1]["revision"] = name + "-owned"
    assert apps.allocations(name, value) == sorted(expected, key=apps.rolling.canonical)


def test_same_cardinality_can_group_default_with_another_alias():
    name = apps.CALLERS[0]
    revision = name + "-owned"
    value = {"traffic": [{"type": REVISION, "revision": revision, "percent": 100, "tag": "first"},
                         {"type": REVISION, "revision": revision, "tag": "second"}],
             "trafficStatuses": [{"revision": revision, "tag": "first"},
                                 {"revision": revision, "percent": 100, "tag": "second"}]}
    assert apps.allocations(name, value) == sorted(value["traffic"], key=apps.rolling.canonical)


def test_collapsed_desired_intent_also_accepts_split_native_status():
    name = apps.CALLERS[0]
    value = split_intent(name)
    value["traffic"], value["trafficStatuses"] = value["trafficStatuses"], value["traffic"]
    value["traffic"][0].pop("uri")
    assert apps.allocations(name, value) == value["traffic"]


@pytest.mark.parametrize("change", [
    "default_revision", "alias_revision", "native_alias_revision", "missing_alias", "extra_alias",
    "duplicate_alias", "duplicate_row", "partial_default", "second_default", "untagged_zero",
    "unknown_field", "unknown_type", "missing_type", "bool_zero", "string_zero", "negative_percent",
    "invalid_tag", "null_tag", "foreign_revision", "invalid_revision", "null_revision",
    "integer_revision", "empty", "oversized",
])
def test_semantic_fallback_refuses_drift_and_ambiguous_or_invalid_intent(change):
    name = apps.CALLERS[0]
    value = split_intent(name)
    intent = value["traffic"]
    if change == "default_revision":
        intent[0]["revision"] = name + "-foreign"
    elif change == "alias_revision":
        intent[1]["revision"] = name + "-foreign"
    elif change == "native_alias_revision":
        value["trafficStatuses"][0]["revision"] = name + "-foreign"
    elif change == "missing_alias":
        intent.pop()
    elif change == "extra_alias":
        intent.append({**intent[1], "tag": "extra"})
    elif change in {"duplicate_alias", "duplicate_row"}:
        intent.append(copy.deepcopy(intent[1]))
        if change == "duplicate_alias":
            intent[-1]["revision"] = name + "-foreign"
    elif change == "partial_default":
        intent[0]["percent"] = 99
    elif change == "second_default":
        intent[1]["percent"] = 100
    elif change == "untagged_zero":
        intent.append({"type": REVISION, "revision": name + "-owned", "percent": 0})
    elif change == "unknown_field":
        intent[1]["unknown"] = True
    elif change == "unknown_type":
        intent[1]["type"] = "TRAFFIC_TARGET_ALLOCATION_TYPE_UNSPECIFIED"
    elif change == "missing_type":
        intent[1].pop("type")
    elif change in {"bool_zero", "string_zero", "negative_percent"}:
        intent[1]["percent"] = {"bool_zero": False, "string_zero": "0", "negative_percent": -1}[change]
    elif change == "invalid_tag":
        intent[1]["tag"] = "Invalid_Tag"
    elif change == "null_tag":
        intent[1]["tag"] = None
    elif change == "foreign_revision":
        intent[1]["revision"] = apps.CALLERS[1] + "-owned"
    elif change in {"null_revision", "integer_revision"}:
        intent[1]["revision"] = None if change == "null_revision" else 123
    elif change == "empty":
        intent.clear()
    elif change == "oversized":
        intent.extend({**intent[1], "tag": "extra-" + str(number)} for number in range(19))
    else:
        intent[1]["revision"] = "invalid/revision"
    before = copy.deepcopy(value)
    with pytest.raises(DENIED):
        apps.allocations(name, value)
    assert value == before


def test_latest_keeps_original_strict_matching_and_has_no_coalescing_fallback():
    name = apps.CALLERS[0]
    value = {"traffic": [{"type": LATEST, "percent": 100}],
             "trafficStatuses": [{"revision": name + "-owned", "percent": 100}]}
    assert apps.allocations(name, value) == [{"type": LATEST, "revision": name + "-owned", "percent": 100}]
    assert apps.phase_traffic(value, name, name + "-successor") == value["traffic"]
    value["traffic"].append({"type": REVISION, "revision": name + "-owned", "tag": "reviewed-health"})
    value["trafficStatuses"][0]["tag"] = "reviewed-health"
    with pytest.raises(apps.ApplicationDenied):
        apps.allocations(name, value)


@pytest.mark.parametrize("name", apps.CALLERS)
@pytest.mark.parametrize("mixed_alias", [False, True])
def test_coalesced_traffic_still_checks_every_reachable_revision_template(name, mixed_alias):
    value, revisions = fixture.serving_fixture(name)
    active = value["trafficStatuses"][0]["revision"]
    value.update(split_intent(name, revision=active))
    alias = name + "-separate-alias"
    alias_row = {"type": REVISION, "revision": alias, "tag": "separate-alias"}
    value["traffic"].append(copy.deepcopy(alias_row))
    value["trafficStatuses"].append(copy.deepcopy(alias_row))
    full = value["name"] + "/revisions/" + alias
    revisions[full] = {**copy.deepcopy(revisions[value["name"] + "/revisions/" + active]), "name": full}
    if mixed_alias:
        revisions[full]["containers"][0]["image"] = "unreviewed-image"
    checked = []

    def revision(resource):
        checked.append(resource)
        return revisions[resource]

    clients = SimpleNamespace(revision=revision)
    if mixed_alias:
        with pytest.raises(apps.ApplicationDenied, match="mixed_or_unknown_reachable_template"):
            apps.serving(clients, value, fixture.fixture.APP, name, apps.UIDS[name])
    else:
        assert apps.serving(clients, value, fixture.fixture.APP, name, apps.UIDS[name])["name"].endswith(active)
        assert full in checked and value["latestCreatedRevision"] in checked
