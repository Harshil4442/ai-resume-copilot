"""Owned synthetic runner/report controls; never actual-source qualification."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
import test_mail_budget_postgres as mail_pg
from test_mail_budget_postgres import CI_POSTGRES_URL, prepared_ci_postgres_url

from scripts import qualify_schema27 as gate
from scripts.qualify_schema26_retained_v3 import RetainedV3Denied


@pytest.fixture
def ci(tmp_path):
    temporary = tmp_path / "runner"
    temporary.mkdir(mode=0o700)
    binary, report = temporary / "redis-server", temporary / "document.json"
    binary.write_text("synthetic executable, never invoked")
    binary.chmod(0o700)
    report.write_text("{}")
    return {"CI": "true", "GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1",
        "RUNNER_TEMP": str(temporary), "HIREWIZ_TEST_POSTGRES_URL": CI_POSTGRES_URL,
        "HIREWIZ_OWNED_REDIS_SERVER": str(binary), "HIREWIZ_DOCUMENT_TEST_REPORT": str(report),
        "HIREWIZ_NATIVE_TEX_TEST_IMAGE": "sha256:" + "a" * 64,
        "HIREWIZ_APP_COMPATIBILITY_REQUIRED": "true", "HIREWIZ_AUTHORITY_EMULATOR_REQUIRED": "true"}


def test_prepared_ci_context_keeps_only_closed_owned_inputs(ci):
    result = gate.environment(ci | {"DATABASE_URL": "forbidden", "GOOGLE_APPLICATION_CREDENTIALS": "forbidden",
        gate.APPLICATION_FAMILY_ENV: "untrusted-ambient"}, platform="linux")
    assert result["HIREWIZ_TEST_POSTGRES_URL"] == CI_POSTGRES_URL
    assert "DATABASE_URL" not in result and "GOOGLE_APPLICATION_CREDENTIALS" not in result
    assert gate.APPLICATION_FAMILY_ENV not in result
    assert prepared_ci_postgres_url(ci) == CI_POSTGRES_URL


@pytest.mark.parametrize("field,value", [("CI", "false"), ("GITHUB_ACTIONS", "false"),
    ("HIREWIZ_APP_COMPATIBILITY_REQUIRED", "false"), ("HIREWIZ_AUTHORITY_EMULATOR_REQUIRED", "false"),
    ("HIREWIZ_TEST_POSTGRES_URL", "postgresql+psycopg://x@remote.invalid/hirewiz_admission_test"),
    ("HIREWIZ_TEST_POSTGRES_URL", CI_POSTGRES_URL + "?target=other"),
    ("HIREWIZ_TEST_POSTGRES_URL", CI_POSTGRES_URL.replace("55433", "5432")),
    ("HIREWIZ_OWNED_REDIS_SERVER", ""), ("HIREWIZ_DOCUMENT_TEST_REPORT", ""),
    ("HIREWIZ_NATIVE_TEX_TEST_IMAGE", "latest"), ("HIREWIZ_APP25_TEST_ROOT", "/tmp/substitute")])
def test_missing_or_foreign_prerequisite_refuses_instead_of_skipping(ci, field, value):
    with pytest.raises((gate.Schema27QualificationDenied, RetainedV3Denied)):
        gate.environment(ci | {field: value}, platform="linux")


@pytest.mark.parametrize("changes", [{"CI": "false"}, {"GITHUB_ACTIONS": "false"},
    {"HIREWIZ_TEST_POSTGRES_URL": ""}, {"HIREWIZ_TEST_POSTGRES_URL": CI_POSTGRES_URL.replace("admission_test", "test")},
    {"HIREWIZ_TEST_POSTGRES_URL": CI_POSTGRES_URL + "#override"},
    {"HIREWIZ_MAIL_BUDGET_TEST_ROOT": "/tmp/substitute"}])
def test_shared_postgres_ci_branch_never_discovers_or_substitutes_a_database(ci, changes):
    with pytest.raises(ValueError):
        prepared_ci_postgres_url(ci | changes)


def test_missing_ci_database_fails_before_engine_creation_without_skip(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("HIREWIZ_TEST_POSTGRES_URL", raising=False)
    monkeypatch.setattr(mail_pg, "create_engine", lambda *_a, **_k: pytest.fail("No database discovery"))
    with pytest.raises(ValueError, match="exact prepared CI PostgreSQL"):
        next(mail_pg.owned_pg_url.__wrapped__())


@pytest.mark.parametrize("version", [170000, 160000])
def test_ci_fixture_really_checks_server17_and_disposes_owned_client(monkeypatch, version):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("HIREWIZ_TEST_POSTGRES_URL", CI_POSTGRES_URL)
    monkeypatch.delenv("HIREWIZ_MAIL_BUDGET_TEST_ROOT", raising=False)
    observations, disposed = [], []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def scalar(self, statement):
            observations.append(str(statement))
            return {"SHOW server_version_num": version, "SELECT current_database()": "hirewiz_admission_test",
                    "SELECT session_user": "hirewiz"}[str(statement)]

    monkeypatch.setattr(mail_pg, "create_engine", lambda *_a, **_k: SimpleNamespace(
        connect=lambda: Connection(), dispose=lambda: disposed.append(True)))
    fixture = mail_pg.owned_pg_url.__wrapped__()
    if version == 170000:
        assert next(fixture) == CI_POSTGRES_URL
        assert observations == ["SHOW server_version_num", "SELECT current_database()", "SELECT session_user"]
        fixture.close()
    else:
        with pytest.raises(AssertionError):
            next(fixture)
    assert disposed == [True]


def identity():
    return {"family": gate.FAMILY, "source_only": True, "application_source": {"family": gate.FAMILY,
        "qualification_sha256": "a" * 64, "app_sha256": "b" * 64, "app_files": 312},
        **dict.fromkeys(("native_runner_eligible", "retained_producer_proof", "native_approval",
                        "processing_authorized", "authorizes_retail"), False)}


def test_current_application_consumer_keeps_non_native_role_and_exact_family_app_fingerprint():
    contract = SimpleNamespace(CANDIDATE_APP_SHA256="b" * 64, CANDIDATE_APP_FILES=312)
    gate.validate_application_identity(identity(), contract, "a" * 64)


@pytest.mark.parametrize("field", ["family", "source_only", "native_runner_eligible", "retained_producer_proof",
    "native_approval", "processing_authorized", "authorizes_retail", "qualification_sha256", "app_sha256", "app_files"])
def test_current_application_role_cannot_be_relabelled_native_or_other_source(field):
    value = identity()
    if field in {"qualification_sha256", "app_sha256", "app_files"}:
        value["application_source"][field] = 1
    else:
        value[field] = True if field != "source_only" else False
    with pytest.raises(gate.Schema27QualificationDenied):
        gate.validate_application_identity(value, SimpleNamespace(CANDIDATE_APP_SHA256="b" * 64,
            CANDIDATE_APP_FILES=312), "a" * 64)


def write_report(path, *, phase, damage=None, family=gate.FAMILY):
    allowed = gate.public_cases(gate.ROOT, phase, family)
    suite = ElementTree.Element("testsuite")
    for module, names in allowed.items():
        required = {name: count for (mod, name), count in gate.required_cases(phase, family).items() if mod == module}
        entries = required or {sorted(names)[0]: 1}
        for name, count in entries.items():
            for ordinal in range(count):
                ElementTree.SubElement(suite, "testcase", classname=module, name=f"{name}[{ordinal}]")
    if damage in {"failure", "error", "skipped"}:
        ElementTree.SubElement(suite[0], damage)
    elif damage == "missing":
        suite.remove(suite[0])
    elif damage == "duplicate":
        ElementTree.SubElement(suite, "testcase", **suite[0].attrib)
    elif damage == "foreign":
        suite[0].set("classname", "not_a_selected_suite")
    elif damage == "empty":
        suite.clear()
    ElementTree.ElementTree(suite).write(path)
    return allowed


@pytest.mark.parametrize("phase", ["compatibility", "protocol"])
def test_each_selected_suite_and_exact_mandatory_cases_must_actually_pass(tmp_path, phase):
    report = tmp_path / "junit.xml"
    allowed = write_report(report, phase=phase)
    assert gate.validate_report(report, phase=phase, allowed=allowed) > 0


@pytest.mark.parametrize("phase", ["compatibility", "protocol"])
@pytest.mark.parametrize("damage", ["failure", "error", "skipped", "missing", "duplicate", "foreign", "empty"])
def test_missing_duplicate_optional_or_failed_case_cannot_qualify(tmp_path, phase, damage):
    report = tmp_path / "junit.xml"
    allowed = write_report(report, phase=phase, damage=damage)
    with pytest.raises(gate.Schema27QualificationDenied):
        gate.validate_report(report, phase=phase, allowed=allowed)


def test_actual_isolated_cli_refuses_before_any_source_qualification_or_native_child():
    result = subprocess.run([sys.executable, "-I", "-B", str(Path(gate.__file__)), "--phase", "compatibility"],
        env={"PATH": os.environ.get("PATH", ""), "CI": "false", "GITHUB_ACTIONS": "false"},
        capture_output=True, timeout=15, check=False)
    assert result.returncode != 0
    assert json.loads(result.stdout) == {
        "error": "schema27_qualification_refused", "stage": "environment",
        "exception_class": "RetainedV3Denied", "denial_code": "retained_v3_owned_linux_ci_required",
        "qualified": False, "native_approval": False, "automatic_replay": False,
    }
    assert result.stderr.strip() == b"schema27_qualification_unavailable_or_child_outcome_unknown"
    assert b"Traceback" not in result.stderr


def test_actual_workflow_retains_historical_steps_and_makes_new27_phases_mandatory():
    import yaml

    workflow = yaml.safe_load((gate.ROOT / ".github/workflows/ci.yml").read_text())
    assert len(workflow["jobs"]) == 5
    assert all(job["runs-on"] == "ubuntu-24.04" for job in workflow["jobs"].values())
    steps = workflow["jobs"]["backend"]["steps"]
    commands = {
        "Qualify schema26 app v3 compatibility": "qualify_schema26_retained_v3.py --phase compatibility",
        "Qualify schema26 app v3 native protocol": "qualify_schema26_retained_v3.py --phase protocol",
        "Qualify mail schema27 app compatibility": "qualify_schema27.py --phase compatibility --application-family hirewiz_schema27_app_mail_v1",
        "Qualify mail schema27 app native protocol": "qualify_schema27.py --phase protocol --application-family hirewiz_schema27_app_mail_v1",
    }
    redis = next(i for i, step in enumerate(steps) if step.get("id") == "native-metadata-redis")
    for name, command in commands.items():
        found = [(i, step) for i, step in enumerate(steps) if step.get("name") == name]
        assert len(found) == 1
        index, step = found[0]
        assert index > redis and step["run"] == ".venv/bin/python -I -B scripts/" + command
        assert "if" not in step and not step.get("continue-on-error")
        assert step["env"]["HIREWIZ_APP_COMPATIBILITY_REQUIRED"] == "true"
        assert step["env"]["HIREWIZ_AUTHORITY_EMULATOR_REQUIRED"] == "true"
        assert step["env"]["HIREWIZ_TEST_POSTGRES_URL"] == CI_POSTGRES_URL
    assert sum(step.get("name") == "Qualify retained actual-source schema25 app v1" for step in steps) == 1
    assert sum(step.get("name") == "Qualify retained actual-source schema25 app v2" for step in steps) == 1
    full = next(step for step in steps if step.get("name") == "Run backend tests")
    assert full["env"][gate.APPLICATION_FAMILY_ENV] == gate.MAIL_FAMILY
    assert full["env"][gate.MAIL_PG_ENV] == gate.MAIL_PG_URL
    for name in ("Qualify mail schema27 app compatibility", "Qualify mail schema27 app native protocol"):
        assert next(step for step in steps if step.get("name") == name)["env"][gate.MAIL_PG_ENV] == gate.MAIL_PG_URL
    import re

    assert re.findall(r"--ignore=(\S+)", full["run"]) == [
        "tests/test_schema25_app_compatibility_v2_postgres.py", "tests/test_schema25_app_rolling_v2.py",
        "tests/test_schema25_app_alias_retirement.py", "tests/test_schema25_app_protocol_v2.py",
        "tests/test_schema25_app_compatibility_v3_postgres.py", "tests/test_schema25_app_protocol_v3.py",
        "tests/test_schema25_app_rolling_v3.py"]


@pytest.mark.parametrize("outcome", ["failure", "timeout", "changed_source", "success"])
@pytest.mark.parametrize("family", [gate.FAMILY, gate.R02_FAMILY, gate.MAIL_FAMILY])
def test_original_child_once_no_replay_and_cleanup_only_after_success(monkeypatch, tmp_path, capsys, outcome, family):
    root = tmp_path / "source"
    (root / "backend").mkdir(parents=True)
    monkeypatch.setenv(gate.APPLICATION_FAMILY_ENV, "untrusted-ambient")
    monkeypatch.setattr(gate, "environment", lambda *_a, **_k: {
        "RUNNER_TEMP": str(tmp_path), gate.APPLICATION_FAMILY_ENV: "untrusted-ambient"})
    stamps = iter(["a" * 64, "b" * 64 if outcome == "changed_source" else "a" * 64])
    monkeypatch.setattr(gate, "source_identity", lambda *_: next(stamps))
    monkeypatch.setattr(gate, "public_cases", lambda *_: {"test_owned": {"test_owned"}})
    monkeypatch.setattr(gate, "SUITES", {"compatibility": ("tests/test_owned.py",)})
    monkeypatch.setattr(gate, "REQUIRED_CASES", {"compatibility": {("test_owned", "test_owned"): 1}})
    monkeypatch.setattr(gate, "MAIL_COMPATIBILITY_SUITES", ())
    monkeypatch.setattr(gate, "MAIL_REQUIRED_CASES", {})
    calls = []

    def child(command, **kwargs):
        calls.append((command, kwargs))
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(command, gate.CHILD_SECONDS)
        report = Path(command[-1])
        if outcome == "failure":
            report.write_text('<testsuite><testcase classname="test_owned" name="test_owned[private-parameter]">'
                '<failure message="private-assertion">private-body</failure></testcase></testsuite>')
        else:
            report.write_text('<testsuite><testcase classname="test_owned" name="test_owned"/></testsuite>')
        return SimpleNamespace(returncode=int(outcome == "failure"), stdout=b"private-stdout", stderr=b"private-stderr")

    monkeypatch.setattr(gate.subprocess, "run", child)
    if outcome == "success":
        assert gate.run(root, "compatibility", family) == 1
    else:
        with pytest.raises(gate.Schema27QualificationDenied):
            gate.run(root, "compatibility", family)
    assert len(calls) == 1 and calls[0][1]["timeout"] == gate.CHILD_SECONDS
    assert calls[0][0][1:7] == ["-I", "-B", "-m", "pytest", "--noconftest", "-q"]
    assert calls[0][1]["env"][gate.APPLICATION_FAMILY_ENV] == family
    assert os.environ[gate.APPLICATION_FAMILY_ENV] == "untrusted-ambient"
    captured = capsys.readouterr()
    assert "private" not in captured.out + captured.err
    if outcome == "failure":
        diagnostic = json.loads(captured.out)
        assert diagnostic["outcome_counts"]["failed"] == 1 and diagnostic["qualified"] is False
        assert diagnostic["nonpassing_tests"] == [{"module": "test_owned", "function": "test_owned",
            "outcome_counts": {"failed": 1, "errors": 0, "skipped": 0}}]
    else:
        assert captured.out == captured.err == ""
    directories = list(tmp_path.glob("hirewiz-schema27-*"))
    assert bool(directories) is (outcome != "success")


@pytest.fixture
def private_child_report(tmp_path):
    directory = tmp_path / "report-directory"
    directory.mkdir(mode=0o700)
    before = directory.stat()
    report = directory / "junit.xml"
    report.write_text('<testsuite><testcase classname="test_owned" name="test_case"/></testsuite>')
    return directory, report, (before.st_dev, before.st_ino, before.st_uid)


def test_failed_child_names_strip_all_parameters_and_ignore_messages_and_streams(private_child_report):
    directory, report, owner = private_child_report
    report.write_text('<testsuite><testcase classname="private.prefix.test_owned" name="test_case[private-one][private-two]">'
        '<failure message="private-message">private-traceback</failure><system-out>private-token</system-out></testcase>'
        '<testcase classname="test_owned" name="test_case[private-other]"><error>private-error</error></testcase>'
        '<testcase classname="test_owned" name="test_skip[private-skip]"><skipped message="private-reason"/></testcase>'
        '<testcase classname="test_owned" name="test_pass"/></testsuite>')
    result = gate.failed_child_tests(directory, report, owner, {"test_owned": {"test_case", "test_skip", "test_pass"}})
    assert result["available"] is True and result["qualified"] is False
    assert result["outcome_counts"] == {"passed": 1, "failed": 1, "errors": 1, "skipped": 1}
    assert result["nonpassing_tests"] == [
        {"module": "test_owned", "function": "test_case", "outcome_counts": {"failed": 1, "errors": 1, "skipped": 0}},
        {"module": "test_owned", "function": "test_skip", "outcome_counts": {"failed": 0, "errors": 0, "skipped": 1}},
    ]
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("damage", ["unknown_module", "unknown_function", "oversize_name", "duplicate",
    "missing", "symlink", "directory_symlink", "oversize_report", "doctype", "entity", "malformed",
    "extra_file", "changed_owner", "contradictory_outcomes"])
def test_unsafe_failed_child_report_has_only_fixed_unavailable_code(private_child_report, tmp_path, damage):
    directory, report, owner = private_child_report
    if damage == "unknown_module":
        report.write_text('<testsuite><testcase classname="private-module" name="test_case"/></testsuite>')
    elif damage == "unknown_function":
        report.write_text('<testsuite><testcase classname="test_owned" name="private-function[secret]"/></testsuite>')
    elif damage == "oversize_name":
        report.write_text('<testsuite><testcase classname="test_owned" name="test_case[' + 'x' * 65536 + ']"/></testsuite>')
    elif damage == "duplicate":
        report.write_text('<testsuite>' + '<testcase classname="test_owned" name="test_case[private]"/>' * 2 + '</testsuite>')
    elif damage == "missing":
        report.unlink()
    elif damage == "symlink":
        target = tmp_path / "private-target"
        report.replace(target)
        report.symlink_to(target)
    elif damage == "directory_symlink":
        target = tmp_path / "private-directory"
        directory.rename(target)
        directory.symlink_to(target, target_is_directory=True)
    elif damage == "oversize_report":
        report.write_bytes(b'x' * (gate.MAX_REPORT_BYTES + 1))
    elif damage in {"doctype", "entity"}:
        report.write_text('<!' + damage.upper() + ' private><testsuite/>')
    elif damage == "malformed":
        report.write_text('<private-invalid>')
    elif damage == "extra_file":
        (directory / "private-extra").write_text("private")
    elif damage == "changed_owner":
        owner = (owner[0], owner[1] + 1, owner[2])
    else:
        report.write_text('<testsuite><testcase classname="test_owned" name="test_case">'
            '<failure/><error/></testcase></testsuite>')
    result = gate.failed_child_tests(directory, report, owner, {"test_owned": {"test_case"}})
    assert result == {"diagnostic": "schema27_child_test_outcomes", "available": False,
        "code": "schema27_child_report_unavailable", "qualified": False}


@pytest.mark.parametrize("family", [None, gate.FAMILY, gate.R02_FAMILY, gate.MAIL_FAMILY])
def test_mixed_source_fixture_selects_only_the_exact_current_descriptor(monkeypatch, family):
    from test_schema27_app_compatibility_postgres import selected_application_contract

    from scripts import schema27_app_mail_release_contract as mail
    from scripts import schema27_app_r02_release_contract as r02
    from scripts import schema27_app_release_contract as old

    if family is None:
        monkeypatch.delenv(gate.APPLICATION_FAMILY_ENV, raising=False)
    else:
        monkeypatch.setenv(gate.APPLICATION_FAMILY_ENV, family)
    assert selected_application_contract() is {gate.FAMILY: old, gate.R02_FAMILY: r02, gate.MAIL_FAMILY: mail}.get(family, old)


def test_unknown_mixed_source_family_refuses_before_database_or_archive(monkeypatch, tmp_path):
    import test_schema27_app_compatibility_postgres as mixed

    monkeypatch.setenv(gate.APPLICATION_FAMILY_ENV, "unreviewed-family")
    monkeypatch.setattr(mixed.release.initial, "prior_app_files", lambda *_: pytest.fail("Archive must not be read"))

    class NoDatabase:
        def getfixturevalue(self, name):
            pytest.fail("Database must not be created")

    with pytest.raises(pytest.fail.Exception, match="exact application family"):
        mixed.current27_database.__wrapped__(NoDatabase())
    with pytest.raises(pytest.fail.Exception, match="exact application family"):
        mixed.actual_app_roots.__wrapped__(tmp_path)


@pytest.mark.parametrize("error", [RuntimeError("private-body-token-must-not-escape"),
    gate.Schema27QualificationDenied("schema27_qualification_private_body_token"),
    gate.Schema27QualificationDenied(["unhashable-private-body"])])
def test_finite_failure_diagnostic_never_relays_unreviewed_exception_values(error):
    report = gate.failure_diagnostic(error)
    assert report["denial_code"] is None
    assert report["qualified"] is report["native_approval"] is report["automatic_replay"] is False
    encoded = json.dumps(report)
    assert "private" not in encoded and "token" not in encoded and "body" not in encoded


def test_source_profile_failure_names_its_owned_stage_and_public_denial_only(monkeypatch):
    import unified_credit_schema25_release as release

    from scripts import schema27_app_release_contract as contract

    def refuse(*_args):
        raise contract.Source27Denied("source27_forward_document_ci_required")
    monkeypatch.setattr(release, "prior_app_files", lambda *_args: {})
    monkeypatch.setattr(contract, "source_fingerprint", refuse)
    with pytest.raises(contract.Source27Denied) as caught:
        gate.source_identity(gate.ROOT)
    report = gate.failure_diagnostic(caught.value)
    assert report["denial_code"] == "source27_forward_document_ci_required"
    assert report["stage"] == "source_identity" and report["exception_class"] == "Source27Denied"
    assert report["qualified"] is False


@pytest.mark.parametrize("family", [gate.FAMILY, gate.R02_FAMILY])
def test_old_families_keep_original_suites_and_drop_ambient_mail_database(ci, family):
    result = gate.environment(ci | {gate.MAIL_PG_ENV: "untrusted-ambient"}, platform="linux", family=family)
    assert gate.MAIL_PG_ENV not in result
    for phase in gate.SUITES:
        assert gate.selected_suites(phase, family) == gate.SUITES[phase]
        assert gate.required_cases(phase, family) == gate.REQUIRED_CASES[phase]


@pytest.mark.parametrize("value", [None, "", "postgresql+psycopg://hirewiz:hirewiz@remote.invalid/hirewiz_mail_wake_test",
    gate.MAIL_PG_URL + "?options=foreign", gate.MAIL_PG_URL.replace("55433", "5432"),
    gate.MAIL_PG_URL.replace("mail_wake_test", "admission_test")])
def test_mail_family_refuses_unprepared_database_before_child_or_source(ci, value):
    source = ci | ({gate.MAIL_PG_ENV: value} if value is not None else {})
    with pytest.raises(gate.Schema27QualificationDenied, match="owned_mail_postgres_required"):
        gate.environment(source, platform="linux", family=gate.MAIL_FAMILY)


def test_mail_family_keeps_only_the_exact_dedicated_database_and_requires_fourteen_pg_cases(ci):
    result = gate.environment(ci | {gate.MAIL_PG_ENV: gate.MAIL_PG_URL, "DATABASE_URL": "foreign"},
        platform="linux", family=gate.MAIL_FAMILY)
    assert result[gate.MAIL_PG_ENV] == gate.MAIL_PG_URL and "DATABASE_URL" not in result
    assert gate.selected_suites("compatibility", gate.MAIL_FAMILY) == gate.COMPATIBILITY_SUITES + gate.MAIL_COMPATIBILITY_SUITES
    assert gate.selected_suites("protocol", gate.MAIL_FAMILY) == gate.PROTOCOL_SUITES
    assert sum(gate.MAIL_REQUIRED_CASES.values()) == 14
    assert set(gate.required_cases("compatibility", gate.MAIL_FAMILY)) == set(gate.REQUIRED_CASES["compatibility"]) | set(gate.MAIL_REQUIRED_CASES)


@pytest.mark.parametrize("damage", [None, "skipped", "missing"])
def test_mail_report_must_include_every_original_and_new_pg_case(tmp_path, damage):
    report = tmp_path / "mail-junit.xml"
    allowed = write_report(report, phase="compatibility", family=gate.MAIL_FAMILY)
    if damage:
        tree = ElementTree.parse(report)
        root = tree.getroot()
        case = next(case for case in root if case.get("classname") == "test_security_mail_wake_budget_postgres")
        if damage == "missing":
            root.remove(case)
        else:
            ElementTree.SubElement(case, "skipped")
        tree.write(report)
    if damage:
        with pytest.raises(gate.Schema27QualificationDenied):
            gate.validate_report(report, phase="compatibility", allowed=allowed, family=gate.MAIL_FAMILY)
    else:
        assert gate.validate_report(report, phase="compatibility", allowed=allowed, family=gate.MAIL_FAMILY) >= 14
