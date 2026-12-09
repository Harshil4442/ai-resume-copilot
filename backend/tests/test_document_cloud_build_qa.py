"""Native Build proof-boundary tests over owned source and read-only ports."""
from __future__ import annotations

import ast
import copy
import hashlib
import io
import json
import shlex
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest
from infra.gcp import document_cloud_build_qa as qa
from test_document_patched_engine_release import patched_source as patched_source


def receipt(current, root):
    image = qa.REPOSITORY + "@sha256:" + "1" * 64
    identity = current.identity | {"immutable_image": image, "nonce": "a" * 32,
        "build_id": "01234567-0123-0123-0123-012345678901"}
    proof = {"image_id": "sha256:" + "2" * 64}
    value = {"event": qa.EVENT, "version": 1, "nonce": identity["nonce"],
        "source_commit": current.commit, "qualification_sha256": current.qualification_sha256,
        "image_id": proof["image_id"], "helper_sha256": qa.helper_hashes(root),
        "shared_scratch": {"native_daemon_round_trip_verified": True, "restricted_container_verified": True},
        "proof": proof, "proof_sha256": hashlib.sha256(qa.canonical(proof)).hexdigest(),
        "immutable_image": image, "cloud_run_isolation_proven": False, "native_acceptance": False}
    entry = {"resource": {"type": "build", "labels": {"build_id": identity["build_id"],
        "project_id": "ai-resume-parser-482412"}},
        "logName": "projects/ai-resume-parser-482412/logs/cloudbuild", "insertId": "native-entry-1",
        "timestamp": "2026-11-24T12:00:00Z", "jsonPayload": value}
    return identity, entry


@pytest.mark.parametrize("fault", [None, "missing", "duplicate", "wrong_image", "wrong_source", "wrong_helper", "wrong_build", "proof_body", "scratch", "pagination", "failure_log"])
def test_native_log_proof_requires_exact_build_source_image_and_one_entry(patched_source, monkeypatch, fault):
    root, current = patched_source
    identity, entry = receipt(current, root)
    if fault == "wrong_image":
        entry["jsonPayload"]["immutable_image"] = qa.REPOSITORY + "@sha256:" + "3" * 64
    elif fault == "wrong_source":
        entry["jsonPayload"]["source_commit"] = "e" * 40
    elif fault == "wrong_helper":
        entry["jsonPayload"]["helper_sha256"][qa.CHECKER] = "f" * 64
    elif fault == "wrong_build":
        entry["resource"]["labels"]["build_id"] = "different-build"
    elif fault == "proof_body":
        entry["jsonPayload"]["proof"]["image_id"] = "sha256:" + "4" * 64
    elif fault == "scratch":
        entry["jsonPayload"]["shared_scratch"]["native_daemon_round_trip_verified"] = False
    elif fault == "failure_log":
        entry["jsonPayload"] = {"event": qa.EVENT, "error": "native-check-failed"}
    entries = [] if fault == "missing" else [entry, copy.deepcopy(entry)] if fault == "duplicate" else [entry]
    calls = []
    def read(http, method, url, body):
        calls.append((http, method, url, body))
        return {"entries": entries} | ({"nextPageToken": "more"} if fault == "pagination" else {})
    monkeypatch.setattr(qa, "_read_retry_delay", lambda: None)
    if fault:
        with pytest.raises(ValueError, match="document_cloud_build_qa_unverified"):
            qa.read_native(object(), identity, read, root=root)
        assert len(calls) == (3 if fault == "missing" else 1)
    else:
        proof, native = qa.read_native(object(), identity, read, root=root)
        assert proof == entry["jsonPayload"]["proof"]
        assert native["build_id"] == identity["build_id"] and native["insert_id"] == "native-entry-1"
    assert all(call[1:3] == ("POST", "https://logging.googleapis.com/v2/entries:list") for call in calls)
    assert all(identity["build_id"] in call[3]["filter"] and qa.EVENT in call[3]["filter"] for call in calls)


def test_native_logging_delay_only_retries_same_read(patched_source, monkeypatch):
    root, current = patched_source
    identity, entry = receipt(current, root)
    calls, sleeps = [], []
    def read(http, method, url, body):
        calls.append(copy.deepcopy(body))
        return {"entries": [] if len(calls) < 3 else [entry]}
    monkeypatch.setattr(qa, "_read_retry_delay", lambda: sleeps.append(2))
    qa.read_native(None, identity, read, root=root)
    assert sleeps == [2, 2] and calls[0] == calls[1] == calls[2]


def test_same_build_checker_archive_contains_only_explicit_public_helpers(patched_source):
    import io
    import tarfile

    from scripts import document_refresh as refresh

    root, current = patched_source
    raw = refresh._full_source_tar(source_revision=True, source_commit=current.commit, source_patched_engine=True)
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        names = set(archive.getnames())
    assert names == {*current.sources, current.policy_path, *qa.FILES}
    assert not any(".env" in name or "identity-profile" in name or "journal" in name for name in names)
    request = refresh.full_source_build_request("a" * 32, {}, source_revision=True,
        source_commit=current.commit, source_patched_engine=True)
    assert request["timeout"] == "900s" and len(request["steps"]) == 2
    assert request["options"]["enableStructuredLogging"] is True
    assert request["options"]["workerRelease"] == qa.WORKER_RELEASE == "2026.09"
    assert request["steps"][0]["entrypoint"] == request["steps"][1]["entrypoint"] == "/bin/bash"
    assert request["steps"][0]["args"][:3] == [qa.DRIVER, "build", "build"]
    assert request["steps"][1]["args"][:2] == [qa.DRIVER, "qa"]
    driver = (root / qa.DRIVER).read_text()
    assert driver.index("run_controller check") < driver.index('"$docker" push "$tag"')
    assert "--network=none" in driver and "CgroupVersion" in driver and "run_controller emit" in driver


def patched_build_value(current):
    from scripts import document_refresh as refresh

    nonce = "a" * 32
    storage = {"bucket": refresh.PROJECT + "_cloudbuild", "object": refresh.FULL_SOURCE_PREFIX + nonce + "/source.tar.gz",
               "generation": "1234"}
    request = refresh.full_source_build_request(nonce, storage, source_revision=True,
        source_commit=current.commit, source_patched_engine=True)
    value = request | {"id": "01234567-0123-0123-0123-012345678901", "projectId": refresh.PROJECT,
        "name": f"projects/{refresh.PROJECT}/locations/{refresh.REGION}/builds/01234567-0123-0123-0123-012345678901",
        "status": "SUCCESS", "sourceProvenance": {"resolvedStorageSource": storage},
        "results": {"images": [{"name": request["images"][0], "digest": "sha256:" + "1" * 64}]}}
    return request, value


@pytest.mark.parametrize("release", ["2026.09", "missing", None, "legacy", "regular", "2026.08", 202609, True])
def test_patched_build_requires_exact_selected_worker_release(patched_source, release):
    from scripts import document_refresh as refresh

    root, current = patched_source
    request, value = patched_build_value(current)
    assert request["options"] == {"logging": "CLOUD_LOGGING_ONLY", "enableStructuredLogging": True,
                                  "workerRelease": "2026.09"}
    assert request["timeout"] == "900s"
    if release == "missing":
        value["options"].pop("workerRelease")
    else:
        value["options"]["workerRelease"] = release
    def consume():
        return refresh.build_contract(value, "a" * 32, hashlib.sha256((root / current.dockerfile).read_bytes()).hexdigest(),
            full_source=True, source_revision=True, source_commit=current.commit, source_patched_engine=True)
    if release == "2026.09":
        assert consume()["source_commit"] == current.commit
    else:
        with pytest.raises(refresh.RefreshDenied, match="execution_inputs_changed"):
            consume()


def test_exact_pre_pin_helper_preserves_original_request_and_legacy_metadata(patched_source):
    from fixtures.retained_native_source import local_git
    from infra.gcp import document_source_patched_engine as engine

    from scripts import document_refresh as refresh

    root, _ = patched_source
    release = "29268f2e4de3d9c4ef08723a6dd12035a121c358"
    old_helper = engine.git(engine.ROOT, "show", release + ":" + qa.PATH)
    assert hashlib.sha256(old_helper).hexdigest() == "23b0adc9e3148a9837ce46ab44e5aa8b7d7a8c8d920521d95a2878a21be3158d"
    (root / qa.PATH).write_bytes(old_helper)
    local_git(root, "add", qa.PATH)
    local_git(root, "-c", "user.name=Owned fixture", "-c", "user.email=fixture@example.invalid", "-c",
              "commit.gpgsign=false", "commit", "-qm", "Select exact historical pre-pin helper")
    current = engine.committed(root=root, clean=True)
    request, value = patched_build_value(current)
    old_script = ast.parse(engine.git(engine.ROOT, "show", release + ":backend/scripts/document_refresh.py"))
    original = next(node for node in old_script.body if isinstance(node, ast.FunctionDef)
                    and node.name == "full_source_build_request")
    namespace = dict(refresh.__dict__)
    exec(compile(ast.Module(body=[original], type_ignores=[]), "<retained-publisher>", "exec"), namespace)
    retained = namespace["full_source_build_request"]("a" * 32, request["source"]["storageSource"],
        source_revision=True, source_commit=current.commit, source_patched_engine=True)
    assert request == retained and "workerRelease" not in request["options"]
    value["options"]["workerRelease"] = "legacy"  # Native default readback was absent from the old request.
    accepted = refresh.build_contract(value, "a" * 32, hashlib.sha256((root / current.dockerfile).read_bytes()).hexdigest(),
        full_source=True, source_revision=True, source_commit=current.commit, source_patched_engine=True)
    assert accepted["source_commit"] == current.commit


@pytest.mark.parametrize("fault", ["future", "dynamic", "duplicate", "unknown_unmarked"])
def test_unknown_selected_worker_release_contract_refuses(patched_source, fault):
    from fixtures.retained_native_source import local_git
    from infra.gcp import document_source_patched_engine as engine

    root, _ = patched_source
    path = root / qa.PATH
    marker = 'WORKER_RELEASE = "2026.09"\n'
    raw = path.read_text()
    replacement = {"future": 'WORKER_RELEASE = "2027.01"\n', "dynamic": 'WORKER_RELEASE = str("2026.09")\n',
                   "duplicate": marker + marker, "unknown_unmarked": "# unknown unmarked helper\n"}[fault]
    assert raw.count(marker) == 1
    path.write_text(raw.replace(marker, replacement, 1))
    local_git(root, "add", qa.PATH)
    local_git(root, "-c", "user.name=Owned fixture", "-c", "user.email=fixture@example.invalid", "-c",
              "commit.gpgsign=false", "commit", "-qm", "Owned invalid worker-release marker")
    current = engine.committed(root=root, clean=True)
    from scripts import document_refresh as refresh
    with pytest.raises(refresh.RefreshDenied, match="worker_release_unverified"):
        patched_build_value(current)


def owned_cli_driver(tmp_path, binary, *, fault="valid"):
    """Run the real download/hash/extraction guards with owned tool/artifact ports."""
    content = binary.encode()
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        entry = tarfile.TarInfo("docker/not-the-client" if fault == "member" else "docker/docker")
        entry.size, entry.mode = len(content), 0o555
        archive.addfile(entry, io.BytesIO(content))
    raw = b"not a gzip archive" if fault == "extract" else stream.getvalue()
    archive_path = tmp_path / "owned-cli.tgz"
    archive_path.write_bytes(raw)
    curl = tmp_path / "owned-curl"
    curl.write_text('''#!/bin/bash
set -eu
printf '%s\\n' "$@" > "$OWNED_CURL_LOG"
if [[ "$OWNED_CLI_FAULT" == download ]]; then printf '%s\\n' "$OWNED_SECRET" >&2; exit 9; fi
if [[ "$OWNED_CLI_FAULT" == missing ]]; then exit 0; fi
while [[ "$#" -gt 0 ]]; do
  if [[ "$1" == --output ]]; then
    if [[ "$OWNED_CLI_FAULT" == oversized ]]; then
      set +e
      dd if=/dev/zero of="$2" bs=1048576 count=90 2>/dev/null
      result=$?
      wc -c < "$2" > "$OWNED_SIZE_LOG"
      exit "$result"
    fi
    cp "$OWNED_ARCHIVE" "$2"; exit
  fi
  shift
done
exit 90
''')
    curl.chmod(0o700)
    checksum = None if sys.platform == "darwin" else shutil.which("sha256sum")
    if checksum is None:
        shasum = shutil.which("shasum")
        assert shasum is not None
        checksum = shlex.quote(shasum) + " -a 256"
    else:
        checksum = shlex.quote(checksum)
    source = (qa.ROOT / qa.DRIVER).read_text()
    assert "/usr/bin/docker" not in source  # No fallback can reach the host Docker tool.
    source = source.replace("/usr/bin/curl", shlex.quote(str(curl)))
    source = source.replace("/usr/bin/sha256sum", checksum)
    source = source.replace("/bin/tar", shlex.quote(shutil.which("tar")))
    source = source.replace("/tmp/hirewiz-build-cli.XXXXXXXX", shlex.quote(str(tmp_path / "owned-cli.XXXXXXXX")))
    source = source.replace("061642059fa7f2ed9b2f04a327a951cff4249585cf04b2661c2a6539197c9962",
        "0" * 64 if fault == "archive" else hashlib.sha256(raw).hexdigest())
    source = source.replace("f71558dcbb6c2e028fc5c7cf67270ef6fafd9cc865570b73700d405b2c2ebc02",
        "0" * 64 if fault == "binary" else hashlib.sha256(content).hexdigest())
    driver = tmp_path / "driver.sh"
    driver.write_text(source)
    env = {"OWNED_ARCHIVE": str(archive_path), "OWNED_CURL_LOG": str(tmp_path / "curl-calls"),
           "OWNED_CLI_FAULT": fault, "OWNED_SIZE_LOG": str(tmp_path / "download-bytes")}
    return driver, env


@pytest.mark.parametrize("original,removal,result", [(0, 0, 0), (0, 7, 1), (3, 0, 3), (3, 7, 3)])
def test_actual_exit_trap_cleans_cli_even_when_container_removal_fails(tmp_path, original, removal, result):
    scratch = tmp_path / "owned-private-client"
    scratch.mkdir(mode=0o700)
    (scratch / "docker").write_text("owned client fixture")
    docker = tmp_path / "owned-container-removal"
    docker.write_text("#!/bin/bash\nprintf 'private-removal-error\\n' >&2\nexit " + str(removal) + "\n")
    docker.chmod(0o700)
    source = (qa.ROOT / qa.DRIVER).read_text()
    start, end = source.index("cleanup() {"), source.index("trap cleanup EXIT")
    # Exercise the actual production EXIT function, including set-e semantics;
    # the owned operation fails without needing a daemon or the /workspace path.
    script = "set -euo pipefail\ncreated=true\nname=owned\ncli_scratch=" + shlex.quote(str(scratch))
    script += "\ndocker=" + shlex.quote(str(docker)) + "\n" + source[start:end]
    script += "trap cleanup EXIT\nexit " + str(original) + "\n"
    value = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=5)
    assert value.returncode == result and value.stdout == value.stderr == "" and not scratch.exists()


@pytest.mark.parametrize("fault,expected", [("download", "cli_download"), ("oversized", "cli_download"), ("missing", "cli_archive"),
    ("archive", "cli_archive"), ("extract", "cli_extract"), ("member", "cli_extract"), ("binary", "cli_binary")])
def test_unverified_download_never_executes_client_and_removes_owned_scratch(tmp_path, fault, expected):
    sentinel = tmp_path / "executed"
    binary = "#!/bin/bash\nprintf executed > " + shlex.quote(str(sentinel)) + "\n"
    driver, env = owned_cli_driver(tmp_path, binary, fault=fault)
    result = subprocess.run(["/bin/bash", str(driver), "build", "build"], capture_output=True, text=True, timeout=5,
        env={"PATH": "/usr/bin:/bin", "HOSTNAME": "a" * 12, "OWNED_SECRET": "private-error-must-not-log", **env})
    assert result.returncode == 1 and result.stdout == ""
    assert result.stderr == "document_cloud_build_preflight_" + expected + "\n"
    assert not sentinel.exists() and (tmp_path / "owned-cli.tgz").is_file()
    assert not any(path.is_dir() for path in tmp_path.glob("owned-cli.*"))
    if fault == "oversized":
        assert 0 < int((tmp_path / "download-bytes").read_text()) <= 83886080


@pytest.mark.parametrize("fault,facts,expected", [
    ("valid", "amd64 linux 2", None), ("valid", "x86_64 linux 2", None),
    ("arguments", "amd64 linux 2", "arguments"), ("build_arguments", "amd64 linux 2", "build_arguments"),
    ("hostname", "amd64 linux 2", "hostname"), ("self_inspect", "amd64 linux 2", "self_inspect"),
    ("builder_inspect", "amd64 linux 2", "builder_inspect"), ("self_builder", "amd64 linux 2", "self_builder"),
    ("docker_info", "amd64 linux 2", "docker_info"), ("valid", "arm64 linux 2", "architecture"),
    ("valid", "amd64 windows 2", "operating_system"), ("valid", "amd64 linux 1", "cgroup"),
    ("valid", "amd64 linux 02", "cgroup"), ("valid", "amd64  linux 2", "runtime_shape"),
    ("valid", "amd64 linux 2\nprivate-value", "runtime_shape"),
])
def test_actual_shell_preflight_reports_only_fixed_codes_with_owned_docker_ports(tmp_path, fault, facts, expected):
    secret = "private-value-must-not-be-logged"
    binary = '''#!/bin/bash
set -eu
printf '%s\\n' "$1" >> "$OWNED_LOG"
case "$1" in
  inspect) op=self_inspect;;
  image) op=builder_inspect;;
  info) op=docker_info;;
  build) printf 'owned_fake_build_reached\\n'; exit 0;;
  *) exit 90;;
esac
if [[ "$OWNED_FAULT" == "$op" ]]; then printf '%s\\n' "$OWNED_SECRET" >&2; exit 9; fi
if [[ "$op" == docker_info ]]; then printf '%s\\n' "$OWNED_FACTS";
elif [[ "$OWNED_FAULT" == self_builder && "$op" == self_inspect ]]; then printf 'sha256:different\\n';
else printf 'sha256:owned-builder\\n'; fi
'''
    driver, env = owned_cli_driver(tmp_path, binary)
    log = tmp_path / "calls"
    argv = ["build"] if fault == "arguments" else ["build", "push" if fault == "build_arguments" else "build"]
    result = subprocess.run(["/bin/bash", str(driver), *argv], capture_output=True, text=True, timeout=5,
        env={"PATH": "/usr/bin:/bin", "HOSTNAME": secret if fault == "hostname" else "a" * 12,
             "OWNED_LOG": str(log), "OWNED_FAULT": fault, "OWNED_FACTS": facts, "OWNED_SECRET": secret, **env})
    calls = log.read_text().splitlines() if log.exists() else []
    assert secret not in result.stdout + result.stderr and "private-value" not in result.stdout + result.stderr
    if expected:
        assert result.returncode == 1 and result.stdout == ""
        assert result.stderr == "document_cloud_build_preflight_" + expected + "\n"
        assert "build" not in calls
    else:
        assert result.returncode == 0 and result.stderr == "" and result.stdout == "owned_fake_build_reached\n"
        assert calls == ["inspect", "image", "info", "build"]
    assert not any(path.is_dir() for path in tmp_path.glob("owned-cli.*"))
    curl_log = tmp_path / "curl-calls"
    if curl_log.exists():
        arguments = curl_log.read_text().splitlines()
        assert arguments[arguments.index("--proto") + 1] == "=https"
        assert arguments[arguments.index("--proto-redir") + 1] == "=https"
        assert arguments[arguments.index("--retry") + 1] == "0"
        assert arguments[arguments.index("--max-time") + 1] == "60"
        assert arguments[arguments.index("--max-filesize") + 1] == "83886080"


def test_shared_scratch_requires_real_restricted_child_roundtrip(tmp_path, monkeypatch):
    scratch = tmp_path / ".document-build-qa/tmp"
    scratch.mkdir(parents=True)
    monkeypatch.setattr(qa.tempfile, "gettempdir", lambda: str(scratch))
    def container(docker, image, platform, args, mounts):
        assert platform == "linux/amd64" and mounts[0][1] == "/tmp/challenge"
        assert mounts[0][0].is_file()
        return 0, hashlib.sha256(mounts[0][0].read_bytes()).hexdigest().encode() + b"\n"
    helper = SimpleNamespace(container=container)
    assert qa.shared_scratch(helper, ["docker"], "sha256:" + "a" * 64, str(tmp_path))["native_daemon_round_trip_verified"]
    helper.container = lambda *_: (0, b"wrong-host-volume\n")
    with pytest.raises(ValueError):
        qa.shared_scratch(helper, ["docker"], "sha256:" + "a" * 64, str(tmp_path))


def test_patched_controller_uses_native_proof_and_never_mac_docker(patched_source, monkeypatch, tmp_path):
    from scripts import document_refresh as refresh
    from scripts import document_test_image as checker

    root, current = patched_source
    image = qa.REPOSITORY + "@sha256:" + "1" * 64
    identity = current.identity | {"immutable_image": image}
    proof = {"image_id": "sha256:" + "2" * 64}
    calls = []
    monkeypatch.setattr(refresh, "native_build", lambda *_a, **_kw: identity)
    monkeypatch.setattr(refresh, "native_http", lambda: SimpleNamespace(close=lambda: calls.append("closed")))
    monkeypatch.setattr(qa, "read_native", lambda *_a, **_kw: (proof, {"same_native_build_log": True}))
    monkeypatch.setattr(checker, "docker_command", lambda: pytest.fail("new profile reached Mac Docker"))
    monkeypatch.setattr(refresh, "proof_contract", lambda actual, *_a, **kw: calls.append((actual, kw)) or {"fresh": True})
    monkeypatch.setattr(refresh, "accepted", lambda: SimpleNamespace(POLICY_SHA256="b" * 64,
        ACCEPTED_RENDERER="fixture", ACCEPTED_FONT_MANIFEST="c" * 64))
    from infra.gcp import schema27_patched_engine_recovery as recovery
    context = object.__new__(recovery.Applications)
    output = tmp_path / "build-output"
    output.mkdir(mode=0o700)
    result = refresh.full_source_candidate(output, publish=True, now=None, nonce="a" * 32,
        source_revision=True, source_patched_engine=True, application_context=context)
    assert result["proof_execution"] == "same_native_cloud_build_daemon"
    assert calls[1][0] == proof and calls[1][1]["source_patched_engine"] is True
    assert (output / "native-build-qa-log.json").is_file()
    assert json.loads((output / "local-native-proof.json").read_bytes()) == proof


def test_malformed_native_checker_proof_stops_before_saved_candidate(patched_source, monkeypatch, tmp_path):
    from infra.gcp import schema27_patched_engine_recovery as recovery

    from scripts import document_refresh as refresh
    from scripts import document_test_image as checker

    _, current = patched_source
    identity = current.identity | {"immutable_image": qa.REPOSITORY + "@sha256:" + "1" * 64}
    monkeypatch.setattr(refresh, "native_build", lambda *_a, **_kw: identity)
    monkeypatch.setattr(refresh, "native_http", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(qa, "read_native", lambda *_a, **_kw: ({"image_id": "sha256:" + "2" * 64}, {}))
    monkeypatch.setattr(checker, "docker_command", lambda: pytest.fail("invalid native proof reached Mac Docker"))
    monkeypatch.setattr(refresh, "accepted", lambda: SimpleNamespace(POLICY_SHA256="b" * 64,
        ACCEPTED_RENDERER="fixture", ACCEPTED_FONT_MANIFEST="c" * 64))
    output = tmp_path / "rejected-native-proof"
    output.mkdir(mode=0o700)
    context = object.__new__(recovery.Applications)
    with pytest.raises(refresh.RefreshDenied, match="local_proof_unverified"):
        refresh.full_source_candidate(output, publish=True, now=None, nonce="a" * 32,
            source_revision=True, source_patched_engine=True, application_context=context)
    assert not (output / "local-native-proof.json").exists()
    assert not (output / "build.completed.json").exists()


@pytest.fixture
def finalizable(patched_source, tmp_path, monkeypatch):
    from infra.gcp import document_patched_engine_release as patched
    from infra.gcp import schema27_patched_engine_recovery as recovery
    from infra.gcp.document_refresh_auth import ReleaseReadOnlyHttp

    from scripts import document_refresh as refresh

    root, current = patched_source
    monkeypatch.setattr(recovery.identities, "ROOT", root)
    directory = tmp_path / "owned-build"
    directory.mkdir(mode=0o700)
    closure_journal = tmp_path / "closure-journal"
    closure_journal.mkdir(mode=0o700)
    context = object.__new__(recovery.Applications)
    context.stage_directory, context.identity_profile = directory, SimpleNamespace(digest="e" * 64)
    context.restored = SimpleNamespace(closed=SimpleNamespace(verify_custody=lambda: None,
        plan=SimpleNamespace(digest="f" * 64), journal=SimpleNamespace(directory=closure_journal)))
    nonce = "a" * 32
    archive = refresh.full_source_archive(source_revision=True, source_commit=current.commit, source_patched_engine=True)
    identity = current.identity | {"version": 1, "nonce": nonce, "immutable_image": qa.REPOSITORY + "@sha256:" + "1" * 64,
        "build_id": "01234567-0123-0123-0123-012345678901", "source_archive_sha256": hashlib.sha256(archive).hexdigest(),
        "refresh_dockerfile_sha256": current.sources[current.dockerfile], "source_bucket": refresh.PROJECT + "_cloudbuild",
        "source_object": refresh.FULL_SOURCE_PREFIX + nonce + "/source.tar.gz", "source_generation": "1234"}
    upload = {"bucket": identity["source_bucket"], "object": identity["source_object"], "generation": identity["source_generation"]}
    request = refresh.full_source_build_request(nonce, upload, source_revision=True,
        source_commit=current.commit, source_patched_engine=True)
    values = {"native-build-identity.json": identity,
        "build-owner.json": recovery.build_owner_scope(directory, current, nonce, identity["source_archive_sha256"], context),
        "build-started.json": {"nonce": nonce, "recipe_sha256": identity["refresh_dockerfile_sha256"],
            "source_archive_sha256": identity["source_archive_sha256"], "automatic_replay": False,
            "unknown_outcome": "reconcile_exact_native_object_and_build_only"},
        "source-upload-acknowledged.json": upload,
        "build-create-started.json": {"nonce": nonce, "request_sha256": recovery.source.corpus.sha(request), "automatic_replay": False},
        "build-acknowledged.json": {"nonce": nonce, "build_id": identity["build_id"],
            "operation_name": "operations/retained-original", "automatic_replay": False}}
    for name, value in values.items():
        refresh.write_new(directory / name, value)
    calls = []
    monkeypatch.setattr(refresh, "native_build", lambda *_a, **_k: pytest.fail("finalize reached Build writer"))
    monkeypatch.setattr(refresh, "native_http", lambda: pytest.fail("finalize constructed native writer transport"))
    monkeypatch.setattr(patched, "run_candidate", lambda *_a, **_k: pytest.fail("finalize reached a Job writer"))
    monkeypatch.setattr(recovery, "promote", lambda *_a, **_k: pytest.fail("finalize reached PATCH path"))
    monkeypatch.setattr(refresh, "verify_current_build_release", lambda *args: calls.append(("read-build", args)) or copy.deepcopy(identity))
    monkeypatch.setattr(ReleaseReadOnlyHttp, "__init__", lambda self: calls.append("readonly-http"))
    monkeypatch.setattr(ReleaseReadOnlyHttp, "close", lambda self: None)
    monkeypatch.setattr(qa, "read_native", lambda *_a, **_k: ({"image_id": "sha256:" + "2" * 64}, {"native-log": True}))
    monkeypatch.setattr(refresh, "accepted", lambda: None)
    monkeypatch.setattr(refresh, "proof_contract", lambda *_a, **_k: {"checked-native-proof": True})
    return SimpleNamespace(directory=directory, context=context, identity=identity, calls=calls, root=root, values=values)


@pytest.mark.parametrize("fault", [None, "missing_upload_ack", "missing_build_ack", "wrong_identity", "wrong_source", "wrong_nonce", "copied_root", "helper_drift", "paused"])
def test_finalize_is_native_read_only_and_preserves_exact_original_custody(finalizable, monkeypatch, tmp_path, fault):
    import shutil

    from infra.gcp import document_source_candidate as base
    from infra.gcp import schema27_patched_engine_recovery as recovery

    c = finalizable
    if fault in {"missing_upload_ack", "missing_build_ack"}:
        name = "source-upload-acknowledged.json" if fault == "missing_upload_ack" else "build-acknowledged.json"
        (c.directory / name).unlink()
    elif fault == "wrong_identity":
        from scripts import document_refresh as refresh

        monkeypatch.setattr(refresh, "verify_current_build_release",
            lambda *_: c.identity | {"immutable_image": qa.REPOSITORY + "@sha256:" + "3" * 64})
    elif fault in {"wrong_source", "wrong_nonce"}:
        changed = copy.deepcopy(c.identity)
        changed["source_generation" if fault == "wrong_source" else "nonce"] = "9999" if fault == "wrong_source" else "b" * 32
        (c.directory / "native-build-identity.json").write_bytes(qa.canonical(changed))
    elif fault == "copied_root":
        other = tmp_path / "copied-build"
        shutil.copytree(c.directory, other)
        c.directory, c.context.stage_directory = other, other
    elif fault == "helper_drift":
        path = c.root / qa.DRIVER
        path.write_bytes(path.read_bytes() + b"\n# uncommitted drift\n")
    elif fault == "paused":
        (c.directory / "operator.pause-requested").touch(mode=0o600)
    if fault and fault != "paused":
        with pytest.raises((recovery.rolling.RollingDenied, base.SourceDenied, FileNotFoundError)):
            recovery.finalize_build(c.directory, application_context=c.context)
        assert not (c.directory / "build.completed.json").exists()
    else:
        result = recovery.finalize_build(c.directory, application_context=c.context)
        assert result["completed_stage"] == "build" and result["next_stage_started"] is False
        assert result["next_stage_required"] == "inventory"
        assert (c.directory / "candidate-build.json").is_file()
        assert not (c.directory / "native-proof").exists()
        again = recovery.finalize_build(c.directory, application_context=c.context)
        assert again == result


def test_late_logging_then_finalize_completes_same_build_without_new_native_writes(finalizable, monkeypatch):
    from infra.gcp import schema27_patched_engine_recovery as recovery

    c = finalizable
    reads = []
    def logs(*args, **kwargs):
        reads.append("read-existing-native-log")
        if len(reads) == 1:
            raise ValueError("document_cloud_build_qa_unverified")
        return {"image_id": "sha256:" + "2" * 64}, {"native-log": True}
    monkeypatch.setattr(qa, "read_native", logs)
    retained = {name: (c.directory / name).read_bytes() for name in c.values}
    with pytest.raises(ValueError):
        recovery.finalize_build(c.directory, application_context=c.context)
    assert not (c.directory / "build.completed.json").exists()
    result = recovery.finalize_build(c.directory, application_context=c.context)
    assert result["completed_stage"] == "build" and len(reads) == 2
    assert all((c.directory / name).read_bytes() == raw for name, raw in retained.items())
    assert not (c.directory / "native-proof").exists()
