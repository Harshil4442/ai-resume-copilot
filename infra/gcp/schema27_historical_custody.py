"""One read-only consumer of the original completed coordinator/restore chain.

The original interpreters, source guards, plans and journals remain untouched.
The macOS operator capsule runs the frozen34 reader and its original frozen
parent readers. Custody denies network for the entire subprocess tree; observe
uses only the original ClosedFinalAdmission.verify_current/ReadOnlyRun path.
Neither mode exposes a mutation, claim, health task or proof-renewal entrypoint.
"""
from __future__ import annotations

import hashlib
import json
import os
import selectors
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

FROZEN_ROOT = Path("/Users/harshil/.codex/worktrees/hirewiz-coordinator-health-finalizer-20261124")
RELEASE = "34e562cec8082e801a0dbda1b2cbce53a3d0e5e6"
TREE = "cd15719c0300c33a7302b33222b9fcd1320ed4a2"
EVIDENCE = Path("/Users/harshil/.codex/hirewiz-evidence")
PLAN = EVIDENCE / "20261124/coordinator-health-finalization-execution/plan.json"
PLAN_SHA256 = "596b54423c33e440d8acef661eb0537695a277733ce93a33c1960dd01033082c"
JOURNAL = PLAN.parent / "journal"
RESTORE_PLAN = EVIDENCE / "20261124/interrupted-stage-owned-restore/plan.json"
RESTORE_SHA256 = "4e076ce33494ac478f16fdbd3ab384bbfc49ccf1102cc772f18d3b7344165668"
MAX_BYTES, SECONDS = 262144, 180
KIND = "hirewiz_read_only_frozen34_custody_v1"
_CUSTODY_CACHE = None
OWNER_HOME = Path("/Users/harshil")
AUTH_DIRECTORY = OWNER_HOME / ".config/gcloud"
SDK_ROOT = Path("/opt/homebrew/share/google-cloud-sdk/lib")
SDK_CACHE_CODE = {
    "googlecloudsdk/core/credentials/creds.py": "65ce5bef682e778a68fdcf7fcf0db12a24b8288c914a07cfca5aacb9d4462297",
    "googlecloudsdk/core/credentials/store.py": "1fcb3b856eb1584491d6f6160983808ca1f3574e44de86f53ac8d86f882e2a6f",
    "googlecloudsdk/core/credentials/transports.py": "78eff63f3201c88cc5bf9080a78a6f14d4d5dac03f5ffbf646be47a7d5638c2d",
    "googlecloudsdk/core/util/files.py": "3b1fefbfff1e65bb4e1294b73d26dff1527991aebad931994a0bd63f56dc87d0",
}
FILES = {
    "infra/gcp/document_application_context.py": "742940a33c27ce059d62c0071c127b5af14dfa6e8f52bde20c364195a643a769",
    "infra/gcp/rolling_native.py": "24718be6b201a5dc25b2d3bcb9adfcad7846e982fdc2f1fa028de78e72ad963d",
    "infra/gcp/rolling_release.py": "d11e1fed02dd0e12bc0da4235931052e090253f6dc652b14ff96f9cc494d7583",
    "infra/gcp/schema27_api_identity_operator.py": "1bb94f7aba54614de21569c38eea95ff5cf67c9d11a6dd0b1c6de4cf6f480233",
    "infra/gcp/schema27_api_identity_readback.py": "835819ccc00fa88248919b2d864f3c1d9d9d6e18b37b24857e5a4a3ff829aa7d",
    "infra/gcp/schema27_continuity_scope.py": "a7983694e1e8c6584dbffb0fdc75f682288b1e23199b1af679ff63c7f9fe3ba1",
    "infra/gcp/schema27_coordinator_health_finalizer.py": "b302fde5855af84a2da641d23bd1b0f9db8152bf05e9fa8359f166e73aecbc2d",
    "infra/gcp/schema27_internal_coordinator_completion.py": "e4e6379d3cb60f82fb1db7e5b952ed836a7154db4b5cee155c64c5ab3281a186",
    "infra/gcp/schema27_native_admission_closure.py": "4bf615b43f0d358cba976a00aba77df96a4e9b35417ec791fb344a303d4a05fa",
    "infra/gcp/schema27_native_admission_completion.py": "0a53dfd0bde76a6afc061c49835497c7b12095a5f1076080e6b38647e0d4f797",
    "infra/gcp/schema27_staged_restore.py": "a759d7247281fcc66bbb5c0cf0b33de101f5d0316b67c444e93da1bdfd3150ef",
}


class CustodyDenied(RuntimeError):
    """Fixed nonsecret reasons only; child streams never escape."""


PHASES = {"sandbox", "inputs", "imports", "custody", "restore_binding", "observe_current", "final_inputs"}
ERROR_CLASSES = {"PermissionError", "FileNotFoundError", "OSError", "OperationalError", "ImportError",
                 "ModuleNotFoundError", "RollingDenied", "CustodyDenied", "TimeoutExpired", "ValueError"}
FRAME_CATEGORIES = {
    ("files.py", "PrivatizeFile"): "sdk_privatize_file",
    ("creds.py", "_GetSqliteStore"): "sdk_credential_store",
    ("creds.py", "_GetSqliteStoreWithCache"): "sdk_cache_store",
    ("creds.py", "__enter__"): "sdk_sqlite_open",
    ("store.py", "_Load"): "sdk_credentials_load",
    ("transports.py", "GetApitoolsTransport"): "sdk_transport_init",
    ("rolling_native.py", "_stock_http"): "frozen_auth_init",
}
GUARDS = {"rolling_native_authentication_unavailable", "fence_normal_manager_configuration_refused",
          *{"coordinator_finalizer_" + name for name in ("source_bytes", "source_tree", "api_changed",
              "analysis_changed", "route_not_ready", "native_route_changed", "immutable_revision_changed",
              "internal_target_changed", "current_changed", "parent_counter_changed")}}


def failure_frame(mode, phase, error):
    classes, numbers, frames, guards, seen = set(), set(), set(), set(), set()
    pending = [error]
    while pending and len(seen) < 12:
        item = pending.pop()
        if not isinstance(item, BaseException) or id(item) in seen:
            continue
        seen.add(id(item))
        classes.add(type(item).__name__ if type(item).__name__ in ERROR_CLASSES else "OtherError")
        if type(getattr(item, "errno", None)) is int and item.errno in {1, 2, 13, 28, 30}:
            numbers.add(item.errno)
        if type(item).__name__ == "RollingDenied" and str(item) in GUARDS:
            guards.add(str(item))
        trace = item.__traceback__
        while trace:
            frame = trace.tb_frame
            key = (Path(frame.f_code.co_filename).name, frame.f_code.co_name)
            if key in FRAME_CATEGORIES:
                frames.add(FRAME_CATEGORIES[key])
            trace = trace.tb_next
        pending.extend((item.__cause__, item.__context__))
    return {"kind": KIND, "status": "refused", "mode": mode, "phase": phase,
            "classes": sorted(classes), "errno": sorted(numbers), "frames": sorted(frames), "guards": sorted(guards)}


def parse_failure(raw):
    fallback = {"kind": KIND, "status": "refused", "phase": "unreported"}
    try:
        value = json.loads(raw, object_pairs_hook=pairs)
        need(type(value) is dict and set(value) == {"kind", "status", "mode", "phase", "classes", "errno", "frames", "guards"}
             and value["kind"] == KIND and value["status"] == "refused"
             and value["mode"] in {"custody", "observe"} and value["phase"] in PHASES
             and type(value["classes"]) is list and set(value["classes"]) <= ERROR_CLASSES | {"OtherError"}
             and type(value["errno"]) is list and set(value["errno"]) <= {1, 2, 13, 28, 30}
             and type(value["frames"]) is list and set(value["frames"]) <= set(FRAME_CATEGORIES.values())
             and type(value["guards"]) is list and set(value["guards"]) <= GUARDS
             and raw == canonical(value) + b"\n", "failure_frame")
        return value
    except (ValueError, TypeError, CustodyDenied):
        return fallback


class ChildRefused(CustodyDenied):
    def __init__(self, raw):
        self.diagnostic = parse_failure(raw)
        super().__init__("historical_custody_child_refused")


def need(value, reason):
    if not value:
        raise CustodyDenied("historical_custody_" + reason)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def pairs(rows):
    need(len({key for key, _ in rows}) == len(rows), "duplicate_key")
    return dict(rows)


def private(path, expected=None, *, empty=False):
    path = Path(path)
    need(path.is_absolute() and path.resolve() == path, "private_path")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        _private_info(info, empty=empty)
        raw = stream.read(MAX_BYTES + 1)
    need(len(raw) == info.st_size and (expected is None or digest(raw) == expected), "private_hash")
    return raw


def _private_info(info, *, empty=False):
    need(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
         and stat.S_IMODE(info.st_mode) == 0o600 and (0 if empty else 1) <= info.st_size <= MAX_BYTES,
         "private_file")


def git(root, *args):
    env = {"PATH": "/usr/bin:/bin", "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_OPTIONAL_LOCKS": "0"}
    result = subprocess.run(["/usr/bin/git", "--no-replace-objects", "-c", "core.fsmonitor=false", *args],
        cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False)
    need(result.returncode == 0 and len(result.stdout) <= 4 * 1024**2, "git_read")
    return result.stdout


def checkout(root, pin):
    need(root.is_absolute() and root.resolve() == root and not root.is_symlink(), "frozen_root")
    need(git(root, "rev-parse", "HEAD").decode().strip() == pin["release"]
         and git(root, "rev-parse", "HEAD^{tree}").decode().strip() == pin["tree"]
         and not git(root, "status", "--porcelain", "--untracked-files=all"), "frozen_checkout")
    for name, stamp in pin["files"].items():
        path = root / name
        need(path.is_file() and not path.is_symlink() and path.resolve() == path
             and digest(path.read_bytes()) == stamp
             and digest(git(root, "show", pin["release"] + ":" + name)) == stamp, "frozen_helper")


def inputs():
    """Validate the exact five-plan graph before importing a historical reader."""
    root, path, stamp = FROZEN_ROOT, PLAN, PLAN_SHA256
    chain, locks = [], set()
    restore = None
    for _ in range(5):
        raw = private(path, stamp)
        value = json.loads(raw, object_pairs_hook=pairs)
        source = value["source"]
        need(set(source) == {"release", "tree", "files"} and source["files"]
             and set(source["files"]) <= set(FILES)
             and all(FILES[name] == found for name, found in source["files"].items()), "historical_inventory")
        if not chain:
            need(source == {"release": RELEASE, "tree": TREE, "files": FILES}, "finalizer_source")
        checkout(root, source)
        chain.append({"path": str(path), "sha256": stamp, "root": str(root), "source": source})
        location = value["journal_location"]
        locks.add(Path(location["path"]) / "owner.lock")
        if path == RESTORE_PLAN:
            need(stamp == RESTORE_SHA256 and len(chain) == 5, "restore_selection")
            restore = value
            break
        parent = value["parent"]
        root, path, stamp = Path(parent["root"]), Path(parent["plan"]), parent["plan_sha256"]
    need(restore is not None, "whole_chain_required")

    def locations(value):
        if isinstance(value, dict):
            for name, item in value.items():
                if name == "journal_location":
                    locks.add(Path(item["path"]) / "owner.lock")
                locations(item)
        elif isinstance(value, list):
            for item in value:
                locations(item)
    locations(restore)
    lock_pins = {}
    for path in sorted(locks):
        need(path.is_relative_to(EVIDENCE) and path.resolve() == path, "lock_path")
        raw = private(path, empty=True)
        info = path.stat(follow_symlinks=False)
        lock_pins[str(path)] = [info.st_dev, info.st_ino, digest(raw)]
    return chain, lock_pins


def sdk_cache_pins():
    """Metadata/hash only; never decode, return or print a credential or token."""
    need(Path(os.environ.get("HOME", "")) == OWNER_HOME
         and Path(os.environ.get("CLOUDSDK_CONFIG", str(AUTH_DIRECTORY))) == AUTH_DIRECTORY,
         "sdk_normal_private_configuration")
    need(AUTH_DIRECTORY.resolve() == AUTH_DIRECTORY and not AUTH_DIRECTORY.is_symlink(), "sdk_cache_path")
    directory = AUTH_DIRECTORY.stat(follow_symlinks=False)
    need(stat.S_ISDIR(directory.st_mode) and directory.st_uid == os.getuid()
         and stat.S_IMODE(directory.st_mode) & 0o700 == 0o700
         and stat.S_IMODE(directory.st_mode) & 0o022 == 0, "sdk_cache_directory")
    need(all(digest((SDK_ROOT / name).read_bytes()) == stamp for name, stamp in SDK_CACHE_CODE.items()),
         "sdk_cache_code_changed")
    result = {"directory": [directory.st_dev, directory.st_ino]}
    for name in ("credentials.db", "access_tokens.db"):
        path = AUTH_DIRECTORY / name
        need(path.resolve() == path, "sdk_cache_path")
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            need(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                 and stat.S_IMODE(info.st_mode) == 0o600 and 100 <= info.st_size <= 32 * 1024**2,
                 "sdk_cache_file")
            header = stream.read(32)
            # The reviewed SDK uses sqlite's default rollback journal, not WAL.
            need(header[:16] == b"SQLite format 3\x00" and header[18:20] == b"\x01\x01", "sdk_sqlite_format")
            pin = [info.st_dev, info.st_ino]
            if name == "credentials.db":
                stamp = hashlib.sha256(header)
                total = len(header)
                while block := stream.read(min(65536, info.st_size + 1 - total)):
                    total += len(block)
                    need(total <= info.st_size, "sdk_credentials_changed_during_read")
                    stamp.update(block)
                need(total == info.st_size, "sdk_credentials_changed_during_read")
                pin.append(stamp.hexdigest())
            result[name] = pin
        for suffix in ("-journal", "-wal", "-shm"):
            need(not os.path.lexists(str(path) + suffix), "sdk_cache_sidecar_present")
    return result


def sandbox_profile(mode, locks, *, sdk_cache=False):
    need(mode in {"custody", "observe"}, "mode")
    # Custody grants only existing original lock data and /dev/null, with no
    # network or SDK effects. Observe adds the exact normal cache effects below.
    profile = '(version 1) (allow default) (deny file-write*)'
    if mode == "custody":
        profile += ' (deny network*)'
    for path in [os.devnull, *sorted(locks)]:
        profile += ' (allow file-write-data (literal ' + json.dumps(path) + '))'
    if sdk_cache:
        need(mode == "observe", "sdk_cache_observe_only")
        # Original files.PrivatizeFile always chmods both existing DBs. The
        # account/long-lived credentials DB has NO data-write grant. Only the
        # short-lived token DB and its exact ephemeral rollback journal may
        # receive the normal SDK refresh cache effects. No WAL/SHM/config/log,
        # directory-wide write, login or new-account permission is granted.
        for name in ("credentials.db", "access_tokens.db"):
            profile += ' (allow file-write-mode (literal ' + json.dumps(str(AUTH_DIRECTORY / name)) + '))'
        profile += ' (allow file-write-data (literal ' + json.dumps(str(AUTH_DIRECTORY / "access_tokens.db")) + '))'
        journal = json.dumps(str(AUTH_DIRECTORY / "access_tokens.db-journal"))
        profile += ' (allow file-write-create file-write-data file-write-unlink file-write-mode file-write-owner (literal ' + journal + '))'
    return profile


def snapshot():
    """All immutable inputs consumed by the original five-plan reader graph."""
    chain, locks = inputs()
    values = {"pid": os.getpid(), "chain": chain, "locks": locks, "private": {}, "journals": {}}
    for item in chain:
        path = Path(item["path"])
        raw = private(path, item["sha256"])
        info = path.stat(follow_symlinks=False)
        values["private"][str(path)] = [info.st_dev, info.st_ino, digest(raw)]
    restore = json.loads(private(RESTORE_PLAN, RESTORE_SHA256), object_pairs_hook=pairs)
    path = Path(restore["original_plan_path"])
    raw = private(path, restore["original_plan_file_sha256"])
    info = path.stat(follow_symlinks=False)
    values["private"][str(path)] = [info.st_dev, info.st_ino, digest(raw)]
    for directory in sorted({Path(path).parent for path in locks}):
        info = directory.stat(follow_symlinks=False)
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
             and stat.S_IMODE(info.st_mode) == 0o700, "journal_directory")
        entries = {}
        for path in directory.iterdir():
            raw = private(path, empty=True)
            state = path.stat(follow_symlinks=False)
            entries[path.name] = [state.st_dev, state.st_ino, digest(raw)]
        values["journals"][str(directory)] = {"device": info.st_dev, "inode": info.st_ino, "files": entries}
    return values


def envelope(mode, body):
    result = {"version": 1, "kind": KIND, "mode": mode, "source_release": RELEASE,
              "source_tree": TREE, "plan_sha256": PLAN_SHA256, "restore_plan_sha256": RESTORE_SHA256,
              **body}
    return result | {"sha256": digest(canonical(result))}


def parse_result(raw, mode):
    need(mode in {"custody", "observe"}, "mode")
    need(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES, "output_bound")
    value = json.loads(raw, object_pairs_hook=pairs)
    need(type(value) is dict and set(value) == {"version", "kind", "mode", "source_release",
        "source_tree", "plan_sha256", "restore_plan_sha256", "final_plan_digest", "restore_plan_digest",
        "complete", "restore_parent", "restore_complete", "current", "sha256"}, "output_shape")
    body = {key: item for key, item in value.items() if key != "sha256"}
    need(raw == canonical(value) + b"\n" and value == envelope(mode, {key: value[key] for key in (
        "final_plan_digest", "restore_plan_digest", "complete", "restore_parent", "restore_complete", "current")})
        and value["sha256"] == digest(canonical(body)), "output_binding")
    need(value["current"] is None if mode == "custody" else value["current"] == value["complete"]["services"],
         "current_changed")
    return value


def require_sandbox(mode):
    """Refuse direct unsandboxed child entry, including the CLI internal mode."""
    import ctypes

    need(sys.platform == "darwin", "macos_operator_required")
    check = ctypes.CDLL("/usr/lib/libsandbox.dylib").sandbox_check
    check.restype = ctypes.c_int
    path = os.fsencode(JOURNAL / "historical-capsule-no-write")
    need(check(os.getpid(), b"file-write-create", 1, path) == 1
         and check(os.getpid(), b"file-write-data", 1, os.fsencode(JOURNAL / "complete.json")) == 1,
         "write_sandbox_required")
    if mode == "custody":
        need(check(os.getpid(), b"network-outbound", 0) == 1, "network_sandbox_required")


def bounded_result(process, seconds=SECONDS):
    """Bound the sole output stream while sharing one deadline with every child."""
    deadline, wall_deadline, raw = time.monotonic() + seconds, time.time() + seconds, bytearray()
    try:
        with selectors.DefaultSelector() as ready:
            ready.register(process.stdout, selectors.EVENT_READ)
            while ready.get_map():
                remaining = min(deadline - time.monotonic(), wall_deadline - time.time())
                need(remaining > 0, "child_deadline")
                for key, _ in ready.select(remaining):
                    block = os.read(key.fd, min(8192, MAX_BYTES + 1 - len(raw)))
                    if not block:
                        ready.unregister(key.fileobj)
                    else:
                        raw.extend(block)
                        need(len(raw) <= MAX_BYTES, "output_bound")
            remaining = min(deadline - time.monotonic(), wall_deadline - time.time())
            need(remaining > 0, "child_deadline")
            process.wait(timeout=remaining)
    except BaseException:  # noqa: BLE001 - terminate the whole tree on every indeterminate outcome.
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        raise CustodyDenied("historical_custody_child_outcome_unknown") from None
    finally:
        process.stdout.close()
    if process.returncode < 0:
        raise CustodyDenied("historical_custody_child_signal_outcome_unknown")
    if process.returncode != 0:
        raise ChildRefused(bytes(raw))
    return bytes(raw)


def invoke(mode):
    global _CUSTODY_CACHE
    need(sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file(), "macos_operator_required")
    need(mode in {"custody", "observe"}, "mode")
    before = snapshot()
    auth_pins = sdk_cache_pins() if mode == "observe" else None
    locks = before["locks"]
    if mode == "custody" and _CUSTODY_CACHE is not None:
        pinned, raw = _CUSTODY_CACHE
        need(before == pinned, "cached_inputs_changed")
        return parse_result(raw, mode)
    env = {key: value for key, value in os.environ.items() if key in {
        "PATH", "HOME", "USER", "TMPDIR", "CLOUDSDK_CONFIG", "GOOGLE_APPLICATION_CREDENTIALS",
        "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE", "DOCUMENT_REFRESH_CONTROLLER_UID"}}
    env.update(PATH="/usr/bin:/bin", PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONSAFEPATH="1",
        GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false",
        CLOUDSDK_CORE_ACCOUNT="harshilyogeshbhai886@gmail.com", CLOUDSDK_CORE_PROJECT="ai-resume-parser-482412",
        CLOUDSDK_BILLING_QUOTA_PROJECT="ai-resume-parser-482412", CLOUDSDK_CORE_UNIVERSE_DOMAIN="googleapis.com",
        CLOUDSDK_CORE_DISABLE_FILE_LOGGING="true", CLOUDSDK_CORE_LOG_HTTP="false")
    if mode == "custody":
        for name in ("GOOGLE_APPLICATION_CREDENTIALS", "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE"):
            env.pop(name, None)
        env["CLOUDSDK_CONFIG"] = "/nonexistent/hirewiz-historical-custody-no-credentials"
    else:
        env["CLOUDSDK_CONFIG"] = str(AUTH_DIRECTORY)
    command = ["/usr/bin/sandbox-exec", "-p", sandbox_profile(mode, locks, sdk_cache=mode == "observe"), sys.executable, "-I", "-B",
               str(Path(__file__).resolve()), "--capsule", mode]
    process = subprocess.Popen(command, env=env, cwd=FROZEN_ROOT, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        raw = bounded_result(process)
    finally:
        if auth_pins is not None:
            need(sdk_cache_pins() == auth_pins, "sdk_cache_identity_or_credentials_changed")
    need(snapshot() == before, "inputs_changed")
    result = parse_result(raw, mode)
    if mode == "custody":
        _CUSTODY_CACHE = (before, raw)
    return result


@dataclass(frozen=True)
class ClosedFinalAdmission:
    """Exact typed read-only successor; no mutation methods or freshness waiver."""
    plan_path: Path
    plan_sha256: str
    journal_path: Path
    plan: object = field(init=False, repr=False)

    def __post_init__(self):
        need((self.plan_path, self.plan_sha256, self.journal_path) == (PLAN, PLAN_SHA256, JOURNAL), "selection")
        from infra.gcp import schema27_coordinator_health_finalizer as finalizer
        object.__setattr__(self, "plan", finalizer.load(private(PLAN, PLAN_SHA256), PLAN_SHA256))
        self.verify_custody()

    def _read(self, mode):
        need(type(self) is ClosedFinalAdmission and self.plan_path == PLAN
             and self.plan_sha256 == PLAN_SHA256 and self.journal_path == JOURNAL, "selection")
        value = invoke(mode)
        need(self.plan.digest == value["final_plan_digest"], "plan_changed")
        return value

    def verify_custody(self):
        return self._read("custody")["complete"]

    @property
    def restore_parent(self):
        return self._read("custody")["restore_parent"]

    @property
    def parent_restore_plan_sha256(self):
        return RESTORE_SHA256

    @property
    def parent_restore_complete_sha256(self):
        return self.restore_parent["complete_sha256"]

    def verify_restore_custody(self, plan, journal):
        value = self._read("custody")
        parent = value["restore_parent"]
        need(plan.digest == value["restore_plan_digest"] and journal.plan_hash == plan.digest
             and Path(parent["plan"]) == RESTORE_PLAN and parent["plan_sha256"] == RESTORE_SHA256
             and Path(parent["journal"]) == journal.directory
             and journal.read("complete") == value["restore_complete"], "restore_binding")
        return value["restore_complete"]

    def verify_current(self):
        return self._read("observe")["current"]


# A distinct, explicitly selected content consumer. These are semantic history
# pins, not a claim that a macOS device number survives a restart. The private
# baseline/catalogues and host UUIDs never enter the source archive.
COMPLETED_PROFILE = EVIDENCE / "20261124/expired-v5-refresh-preparation-5941ej6c/identity-profile.canonical.json"
COMPLETED_PROFILE_SHA = "78dbd6e62d4d289bf7370b68d05195cb5beba5a0952d0d6809ed7ff3f7b4b637"
COMPLETED_CAPSULE = EVIDENCE / "20261208/historical-custody-local-validation/frozen-custody-capsule.json"
COMPLETED_CAPSULE_SHA = "d0d38808019a8d306b29e4177a4235385cd6b2a399ef997b2e308548266b1946"
COMPLETED_COMPOSITION = EVIDENCE / "20261208/historical-custody-local-validation/actual-typed-custody-composition.json"
COMPLETED_COMPOSITION_SHA = "5768bd39550305bf9303263638d0ab611b77346ae2aa080e87e006bab4dbd36d"
STAGE_SUMMARY = EVIDENCE / "20261119/api-iam-apply-preparation-rx1utxe9/API_IDENTITY_STAGE_SUMMARY.json"
STAGE_SUMMARY_SHA = "2639474e9094fa6fba2e9d6735715e3633a7f68b6d7be401d3ce349a06f08989"
PROMOTION_SUMMARY = EVIDENCE / "20261119/api-identity-promotion-readerfix-2g7n7crr/PROMOTED_IDENTITY_SUMMARY.json"
PROMOTION_SUMMARY_SHA = "60f9aa1594661eb62d0d8a5d761b47e90912fafb23bf75de3fa172d6d1dd1ef0"
CURRENT_BASELINE = EVIDENCE / "20261209/reboot-device-custody-diagnosis/CURRENT_ADOPTION.json"
CURRENT_BASELINE_SHA = "c3517d7e34f086b2823a1a1d634cade78b5f679df0694a8b64d9bbf4a47dc24c"
DIAGNOSIS = CURRENT_BASELINE.parent / "ROOT_REBOOT_DEVICE_DIAGNOSIS.json"
DIAGNOSIS_SHA = "e81417d014ee8eba370b0732f8e448facfc4703b543f50e49c2e42e3cc489437"
ADOPTION_KIND = "hirewiz_completed_receipt_current_adoption_v1"
# This controller-only authorization reader is transitively pinned by this
# already-qualified helper; no dependency is omitted to preserve a file count.
COMPLETED_AUTHORIZATION_SHA = "750beafef5ba2799e9ad13624d86bc217529ea25a378ab9edf609de55d612184"


def _json_private(path, stamp):
    return json.loads(private(path, stamp), object_pairs_hook=pairs)


def _completed_authorization_source():
    from infra.gcp import schema27_mixed_document_proof as authorization
    from infra.gcp import schema27_mixed_identity_profile as identities

    path = identities.ROOT / "infra/gcp/schema27_mixed_document_proof.py"
    need(path.resolve() == path and Path(authorization.__file__).resolve() == path
         and digest(path.read_bytes()) == COMPLETED_AUTHORIZATION_SHA, "adoption_authorization_code_changed")


def _without_devices(value):
    """Compare content/inodes across explicit CURRENT catalogues, never volumes."""
    if isinstance(value, dict):
        return {key: _without_devices(item) for key, item in value.items() if key != "device"}
    if isinstance(value, list):
        # snapshot's file and lock identities are [device, inode, sha256].
        if len(value) == 3 and type(value[0]) is int and type(value[1]) is int and type(value[2]) is str:
            return ["current-device", value[1], value[2]]
        return [_without_devices(item) for item in value]
    return value


def _adoption_shape(value):
    need(type(value) is dict and set(value) == {"kind", "diagnosis_sha256", "snapshot", "current_volume_metadata",
        "historical_volume_continuity_claimed", "all_historical_file_bytes_unchanged_claimed",
        "native_approval", "processing_authorized", "mutation_authorized"}
        and value["kind"] == ADOPTION_KIND and value["diagnosis_sha256"] == DIAGNOSIS_SHA
        and all(value[key] is False for key in ("historical_volume_continuity_claimed",
            "all_historical_file_bytes_unchanged_claimed", "native_approval", "processing_authorized", "mutation_authorized"))
        and type(value["snapshot"]) is dict and set(value["snapshot"]) == {"chain", "locks", "private", "journals"}
        and type(value["current_volume_metadata"]) is dict, "adoption_shape")


def _volume_metadata(*, run=subprocess.run, platform=None, evidence=EVIDENCE, mount=Path("/System/Volumes/Data")):
    """Actual local read only; no credentials, provider calls or shell expansion."""
    import plistlib

    need((sys.platform if platform is None else platform) == "darwin", "adoption_macos_volume_required")
    need(mount.resolve() == mount and evidence.resolve() == evidence
        and stat.S_ISDIR(mount.stat(follow_symlinks=False).st_mode)
        and evidence.stat(follow_symlinks=False).st_dev == mount.stat(follow_symlinks=False).st_dev,
        "adoption_evidence_mount")
    result = run(["/usr/sbin/diskutil", "info", "-plist", str(mount)],
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}, stdin=subprocess.DEVNULL,
        capture_output=True, timeout=15, check=False)
    need(result.returncode == 0 and 0 < len(result.stdout) <= 262144, "adoption_volume_read")
    value = plistlib.loads(result.stdout)
    keys = {"APFSVolumeGroupID", "DeviceIdentifier", "DiskUUID", "FilesystemType", "MountPoint", "VolumeUUID"}
    need(all(type(value.get(key)) is str and value[key] for key in keys)
        and value["MountPoint"] == str(mount), "adoption_volume_metadata")
    return {key: value[key] for key in keys}


def _current_snapshot():
    value = snapshot()
    del value["pid"]
    need(_snapshot_device(value) == EVIDENCE.stat(follow_symlinks=False).st_dev, "adoption_journal_mount")
    return value


def _snapshot_device(value):
    devices = []
    for rows in (value["private"], value["locks"]):
        devices.extend(row[0] for row in rows.values())
    for journal in value["journals"].values():
        devices.append(journal["device"])
        devices.extend(row[0] for row in journal["files"].values())
    need(devices and all(type(number) is int for number in devices) and len(set(devices)) == 1,
         "adoption_single_current_mount")
    return devices[0]


def _validate_current_catalogue(catalogue, baseline, observed, volume):
    _adoption_shape(catalogue)
    _adoption_shape(baseline)
    _snapshot_device(observed)
    need(canonical(catalogue["snapshot"]) == canonical(observed), "adoption_current_catalogue_changed")
    need(canonical(_without_devices(catalogue["snapshot"])) == canonical(_without_devices(baseline["snapshot"])),
         "adoption_content_or_inode_changed")
    stable_volume = {key: item for key, item in volume.items() if key != "DeviceIdentifier"}
    baseline_volume = {key: item for key, item in baseline["current_volume_metadata"].items() if key != "DeviceIdentifier"}
    need(canonical(catalogue["current_volume_metadata"]) == canonical(volume)
         and canonical(stable_volume) == canonical(baseline_volume), "adoption_current_volume_changed")


class _CompletedRecords:
    """A read-only view, never a Journal and never a mutation ownership token."""
    def __init__(self, directory, plan, catalogue):
        from dataclasses import asdict

        self.directory = Path(directory)
        self.plan_hash = plan.digest if hasattr(plan, "digest") else digest(canonical(asdict(plan)))
        need(str(self.directory) in catalogue["journals"], "adoption_journal_selection")
        self._files = catalogue["journals"][str(self.directory)]["files"]

    def read(self, name):
        import re

        need(type(name) is str and re.fullmatch(r"[a-z0-9.-]{1,100}", name), "adoption_record_name")
        found = self._files.get(name + ".json")
        if found is None:
            return None
        value = _json_private(self.directory / (name + ".json"), found[2])
        need(type(value) is dict and value.get("plan_sha256") == self.plan_hash, "adoption_record_plan")
        return value

    def claimed(self, name):
        return name + ".claim" in self._files


def _safe_identity_data(profile):
    """Same safe fields as public_export, without asserting its old Journal ran."""
    from infra.gcp import schema27_mixed_identity_profile as identities

    plan = profile.promotion
    return identities.PublishedProfile(profile.transition.old_api, profile.transition.new_api,
        {name: value["uid"] for name, value in plan.before["services"].items()},
        {name: identities.rolling.sha(identities.policy_content(plan.before["callers"][name]))
            for name in identities.readback.DOCUMENTS},
        {name: identities.rolling.sha(identities.policy_content(plan.handoff["callers"][name]))
            for name in identities.readback.DOCUMENTS},
        {name: {"role": "roles/run.invoker", "add_member": "serviceAccount:" + profile.transition.new_api.email,
            "condition": None} for name in identities.readback.DOCUMENTS},
        {"release": plan.controller["release"], "promotion_code_sha256": plan.controller["promotion_sha256"],
            "plan_sha256": plan.digest, "receipt_sha256": profile.receipt_sha256})


def _identity_receipts(profile, catalogue, *, summary_refs=None):
    from dataclasses import asdict

    from infra.gcp import schema27_api_identity_operator as operator
    from infra.gcp import schema27_api_identity_promotion as promotion

    profile.validate()
    plan = profile.promotion
    before = _CompletedRecords(plan.predecessor.journal_location["path"], plan.predecessor, catalogue)
    after = _CompletedRecords(plan.journal_location["path"], plan, catalogue)
    for current, selected in ((before, plan.predecessor), (after, plan)):
        need(current.read("binding") == selected.journal_location | {"plan_sha256": selected.digest}
             and current.read("plan") == {"plan": asdict(selected), "plan_sha256": selected.digest}, "adoption_original_binding")
        need(not any(current.claimed(phase + ".started") or current.read(phase + ".started") is not None
            for phase in operator.PHASES[1:]), "adoption_rollback_started")
    need(operator._verify_receipt(plan.predecessor, before, "stage") == plan.predecessor_receipt
         and operator.rolling.sha({name: before.read(name) for name in ("stage.started", "stage.ack", "stage.checked")})
             == plan.predecessor_records_sha256, "adoption_predecessor_receipts")
    receipt = promotion.verify_receipt(plan, after, "promote")
    need(operator.rolling.sha(receipt) == profile.receipt_sha256, "adoption_promotion_receipt")
    refs = ((STAGE_SUMMARY, STAGE_SUMMARY_SHA), (PROMOTION_SUMMARY, PROMOTION_SUMMARY_SHA)) if summary_refs is None else summary_refs
    stage = _json_private(*refs[0])["A_stage"]
    promoted = _json_private(*refs[1])
    need(digest(private(before.directory / "stage.checked.json")) == stage["checked_receipt_sha256"]
         and digest(private(after.directory / "promote.checked.json")) == promoted["checked_receipt_sha256"]
         and before.read("stage.ack")["name"] == stage["native_operation"]
         and after.read("promote.ack")["name"] == promoted["native_operation"]
         and promoted["status"] == "identity_promoted_and_stock_readback_verified", "adoption_independent_receipt_pins")
    return receipt


def _restore_receipts(plan, view, complete):
    """Original completed restore semantics, read without constructing its writer."""
    from infra.gcp import schema27_staged_restore as restore

    need(view.read("complete") == complete and complete.get("all_homogeneous_source70") is True,
         "adoption_restore_complete")
    for pin in plan.services:
        started, ack, staged = restore._record(plan, view, pin, "restore-stage")
        _, _, checked = restore._record(plan, view, pin, "restore-route")
        need(started is not None and ack is not None and staged is not None
             and staged.get("health_verified") is True and staged.get("operation_ack_retained") is True
             and staged.get("replay_authorized") is False and staged.get("service_uid") == pin.before["service_uid"]
             and staged.get("generation") == pin.before["generation"] + 1
             and staged.get("traffic") == restore._stage_traffic(plan, pin)
             and checked is not None and checked.get("health_verified") is True
             and checked.get("operation_ack_retained") is True and checked.get("replay_authorized") is False
             and checked.get("service_uid") == pin.before["service_uid"]
             and checked.get("generation") == pin.before["generation"] + 2
             and checked.get("traffic") == list(pin.traffic) and checked.get("revision") == pin.revision
             and checked.get("prior_revision_uid") == pin.prior_revision_uid
             and checked.get("staged_revision_uid") == pin.staged_revision_uid
             and staged.get("revision") == pin.revision
             and staged.get("revision_uid") == checked.get("revision_uid")
             and staged.get("template_public_sha256") == checked.get("template_public_sha256")
             and complete["services"].get(pin.service) == {key: value for key, value in checked.items()
                if key not in {"health_verified", "operation_ack_retained", "replay_authorized", "plan_sha256"}},
             "adoption_restore_receipt")
    need(complete == {"kind": restore.PROOF, "services": complete["services"], "all_homogeneous_source70": True,
        "forward_release_authorized": False, "acceptance_freshness_authorized": False,
        "payment_activation_authorized": False, "replay_authorized": False, "plan_sha256": plan.digest},
        "adoption_restore_scope")


@dataclass(frozen=True)
class CompletedIdentity:
    """New maintenance data backed by explicit current adoption, not old custody."""
    adoption: object = field(repr=False)

    @property
    def publication(self):
        return _safe_identity_data(self.adoption.original_profile)

    @property
    def promotion(self):
        return self.adoption.original_profile.promotion

    @property
    def digest(self):
        # The descriptor is unchanged; current adoption is a separate binding.
        # This is NOT an assertion that the old filesystem Journal verified.
        return self.descriptor.digest

    @property
    def descriptor(self):
        return self.adoption.original_profile

    @property
    def adoption_reference(self):
        return {"path": str(self.adoption.catalogue_path), "sha256": self.adoption.catalogue_sha256}

    @property
    def transition(self):
        return self.descriptor.transition

    def validate(self):
        need(type(self) is CompletedIdentity and type(self.adoption) is CompletedAdoption, "adoption_identity_type")
        self.publication.validate()
        _completed_authorization_source()

    def verify_custody(self):
        self.validate()
        return self.adoption.verify()["identity_receipt"]

    def identity(self, service):
        return self.publication.identity(service)

    def legacy_policy_component(self, name, actual):
        return self.publication.legacy_policy_component(name, actual)

    def verify_principals(self, reader):
        self.verify_custody()
        _completed_principals(self.publication, reader)


def _completed_principals(publication, reader):
    for identity in (publication.shared, publication.api):
        need(identity.matches(reader(identity.email)), "adoption_native_principal_changed")


def completed_recovery_context(profile, context):
    from infra.gcp import schema27_patched_engine_recovery as recovery

    return (recovery.selected(context) and type(profile) is CompletedIdentity
            and context.identity_profile == profile and type(context.restored) is CompletedRestore
            and context.restored.adoption is profile.adoption)


def completed_adoption_binding(profile, descriptor):
    """Payload for a NEW owned journal; caller still verifies custody/preimages.

    This pure descriptor does not write a record or authorize an operation.
    Keep it separate from the unchanged serialized original Profile/Plan.
    """
    from infra.gcp import schema27_mixed_identity_profile as identities

    need(type(profile) is CompletedIdentity and type(descriptor) is identities.Profile
        and profile.descriptor == descriptor, "adoption_execution_descriptor_changed")
    profile.validate()
    return {"kind": "hirewiz_completed_receipt_execution_binding_v1", "identity_profile_sha256": descriptor.digest,
        "current_catalogue": profile.adoption_reference, "historical_volume_continuity_claimed": False,
        "native_approval": False, "processing_authorized": False, "mutation_authorized": False}


def verify_completed_adoption_binding(record, profile, descriptor, plan_sha256):
    expected = completed_adoption_binding(profile, descriptor) | {"plan_sha256": plan_sha256}
    need(canonical(record) == canonical(expected), "adoption_execution_binding_changed")


@dataclass(frozen=True)
class CompletedAdmission:
    adoption: object = field(repr=False)

    @property
    def plan(self):
        return self.adoption.plans[0]

    @property
    def journal_path(self):
        return JOURNAL

    @property
    def restore_parent(self):
        return self.adoption.capsule["restore_parent"]

    @property
    def parent_restore_plan_sha256(self):
        return RESTORE_SHA256

    @property
    def parent_restore_complete_sha256(self):
        return self.restore_parent["complete_sha256"]

    def verify_custody(self):
        return self.adoption.verify()["complete"]

    def verify_current(self):
        self.verify_custody()
        from infra.gcp import schema27_coordinator_health_finalizer as finalizer

        boundary = finalizer.NativeBoundary()
        try:
            return _completed_current(self.adoption, boundary)
        finally:
            boundary.close()
            self.verify_custody()


def _completed_current(adoption, boundary):
    """Same fresh native metadata guards as frozen34, with read-only parent data."""
    from infra.gcp import schema27_coordinator_health_finalizer as finalizer

    final, history, completed, api_plan, _ = adoption.plans
    complete = adoption.capsule["complete"]
    original, prior, rolling = finalizer.original, finalizer.prior, finalizer.rolling
    api_pin = next(pin for pin in api_plan.services if pin.service == finalizer.API)
    api = prior.exact_changed(boundary, api_pin, api_plan, "route")
    need(api == complete["services"][finalizer.API], "adoption_native_api_changed")
    need(original.projection(boundary.service(finalizer.ANALYSIS), finalizer.ANALYSIS) == final.analysis,
         "adoption_native_analysis_changed")
    route = adoption.views[1].read("route.ack")
    operation = boundary.operation(route["operation"])
    need(operation.get("done") is True and "error" not in operation, "adoption_route_not_ready")
    pin = completed.coordinator
    value = boundary.service(finalizer.COORDINATOR)
    original.ready(value, finalizer.COORDINATOR)
    expected = original.desired(boundary, pin)
    need(value["uid"] == pin.before["service_uid"]
        and int(value["generation"]) == pin.before["generation"] + 2
        and original.projection(value, finalizer.COORDINATOR)["static_public_sha256"] == pin.before["static_public_sha256"]
        and original.normalize(value["template"], finalizer.COORDINATOR) == expected
        and finalizer.logical_traffic(rolling.pinned_traffic(finalizer.COORDINATOR, value))
            == finalizer.logical_traffic(original.traffic(completed, pin, "route"))
        and rolling.short_revision(value["latestCreatedRevision"], finalizer.COORDINATOR) == pin.revision,
        "adoption_native_coordinator_changed")
    revision = boundary.revision(finalizer.COORDINATOR, pin.revision)
    need(revision is not None and any(row.get("type") == "Ready" and row.get("state") == "CONDITION_SUCCEEDED"
        for row in revision.get("conditions", [])) and finalizer.restore.identities.readback.application.template(revision, revision=True)
            == {key: item for key, item in expected.items() if key != "revision"}, "adoption_native_revision_changed")
    tags = [row for row in value.get("trafficStatuses", []) if row.get("tag") == completed.tag]
    need(value.get("ingress") == "INGRESS_TRAFFIC_INTERNAL_ONLY" and len(tags) == 1
        and tags[0].get("uri", "").rstrip("/") == final.target
        and value.get("uri", "").rstrip("/") == final.audience
        and finalizer.old.health_source(completed, value) == history.health_source, "adoption_native_internal_target_changed")
    observed = {finalizer.API: api, finalizer.COORDINATOR: original.projection(value, finalizer.COORDINATOR)
        | {"revision_uid": revision["uid"], "prior_revision_uid": pin.prior_uid}}
    need(observed == complete["services"], "adoption_native_current_changed")
    return observed


@dataclass(frozen=True)
class CompletedRestore:
    adoption: object = field(repr=False)

    @property
    def plan(self):
        return self.adoption.plans[-1]

    @property
    def application_plan(self):
        return self.plan.application

    @property
    def profile(self):
        return CompletedIdentity(self.adoption)

    @property
    def closed(self):
        return CompletedAdmission(self.adoption)

    def verify_custody(self):
        return self.adoption.verify()["restore_complete"]

    def verify_current(self):
        self.verify_custody()
        return self.closed.verify_current()


class CompletedAdoption:
    """Explicit runtime input; no automatic fallback from a refused old Journal."""
    def __init__(self, *, catalogue_path, catalogue_sha256):
        from infra.gcp import schema27_coordinator_health_finalizer as finalizer
        from infra.gcp import schema27_mixed_identity_profile as identities

        need(type(catalogue_sha256) is str and len(catalogue_sha256) == 64
             and all(c in "0123456789abcdef" for c in catalogue_sha256), "adoption_catalogue_pin_required")
        self.catalogue_path, self.catalogue_sha256 = Path(catalogue_path), catalogue_sha256
        self.catalogue = _json_private(self.catalogue_path, catalogue_sha256)
        self.baseline = _json_private(CURRENT_BASELINE, CURRENT_BASELINE_SHA)
        _adoption_shape(self.catalogue)
        _adoption_shape(self.baseline)
        need(canonical(_without_devices(self.catalogue["snapshot"])) == canonical(_without_devices(self.baseline["snapshot"])),
             "adoption_input_graph_changed")
        _completed_authorization_source()
        diagnosis = _json_private(DIAGNOSIS, DIAGNOSIS_SHA)
        need(diagnosis["historical_volume_UUID_observed"] is False
             and diagnosis["current_UUID_does_not_prove_historical_volume_continuity"] is True,
             "adoption_diagnosis_scope")
        self.original_profile = identities.Profile.from_dict(_json_private(COMPLETED_PROFILE, COMPLETED_PROFILE_SHA))
        self.capsule = parse_result(private(COMPLETED_CAPSULE, COMPLETED_CAPSULE_SHA), "custody")
        composition = _json_private(COMPLETED_COMPOSITION, COMPLETED_COMPOSITION_SHA)
        need(composition["completed_frozen_capsule_sha256"] == self.capsule["sha256"]
            and composition["profile_sha256"] == COMPLETED_PROFILE_SHA
            and composition["fresh_native_current_claimed"] is False and composition["native_mutations"] == 0,
            "adoption_completed_semantic_evidence")
        modules = (finalizer, finalizer.old, finalizer.prior, finalizer.original, finalizer.restore)
        chain = self.catalogue["snapshot"]["chain"]
        need(len(chain) == len(modules), "adoption_plan_graph")
        self.plans = tuple(module.load(private(Path(item["path"]), item["sha256"]), item["sha256"])
                           for module, item in zip(modules, chain, strict=True))
        self.views = tuple(_CompletedRecords(plan.journal_location["path"], plan, self.catalogue["snapshot"])
                           for plan in self.plans)
        self.verify()

    def verify(self):
        from dataclasses import asdict

        from infra.gcp import schema27_coordinator_health_finalizer as finalizer

        need(canonical(_json_private(self.catalogue_path, self.catalogue_sha256)) == canonical(self.catalogue)
            and canonical(_json_private(CURRENT_BASELINE, CURRENT_BASELINE_SHA)) == canonical(self.baseline),
            "adoption_catalogue_replaced")
        need(parse_result(private(COMPLETED_CAPSULE, COMPLETED_CAPSULE_SHA), "custody") == self.capsule,
             "adoption_historical_result_replaced")
        need(canonical(asdict(self.original_profile)) == canonical(_json_private(COMPLETED_PROFILE, COMPLETED_PROFILE_SHA)),
             "adoption_original_profile_changed")
        _completed_authorization_source()
        _validate_current_catalogue(self.catalogue, self.baseline, _current_snapshot(), _volume_metadata())
        identity = _identity_receipts(self.original_profile, self.catalogue["snapshot"])
        plan = self.plans[-1]
        _completed_graph(self.plans, self.views, self.catalogue["snapshot"]["chain"], self.capsule)
        need(plan.application.identities == self.original_profile and plan.digest == self.capsule["restore_plan_digest"]
            and self.plans[0].digest == self.capsule["final_plan_digest"], "adoption_plan_binding")
        original = _CompletedRecords(plan.application.journal_location["path"], plan.application.custody(), self.catalogue["snapshot"])
        raw = private(Path(plan.original_plan_path), plan.original_plan_file_sha256)
        need(finalizer.restore.mixed.load(raw, plan.original_plan_file_sha256) == plan.application,
             "adoption_original_application_plan")
        scope = finalizer.restore.scope
        need(original.read(scope.JOURNAL_BINDING) == plan.application.custody().journal_binding()
                | {"plan_sha256": original.plan_hash}
            and original.read(scope.JOURNAL_LOCATION) == plan.application.journal_location
                | {"plan_sha256": original.plan_hash}, "adoption_original_application_binding")
        for pin, stamp in zip(plan.application.services, plan.stages, strict=True):
            need(pin.service == stamp.service and all(finalizer.rolling.sha(original.read("stage." + pin.service + suffix)) == expected
                for suffix, expected in ((".started", stamp.started_sha256), (".ack", stamp.ack_sha256),
                                        (".checked", stamp.checked_sha256))), "adoption_original_stage_changed")
        need(not any(name.startswith(("promote.", "rollback.")) for name in original._files)
            and original.read(finalizer.restore.scope.MIGRATION_FENCE) is None,
            "adoption_original_foreign_intent")
        _restore_receipts(plan, self.views[-1], self.capsule["restore_complete"])
        need(self.views[0].read("complete") == self.capsule["complete"], "adoption_final_complete_changed")
        for name in ("queue", "after", "delete"):
            started, ack = finalizer.record(self.plans[0], self.views[0], name)
            need(started is not None and ack is not None, "adoption_final_ack_missing")
        _completed_health(self.plans, self.views, self.capsule)
        publication = _safe_identity_data(self.original_profile)
        publication.validate()
        need(asdict(publication)["native_approval"] is False, "adoption_identity_scope")
        _validate_current_catalogue(self.catalogue, self.baseline, _current_snapshot(), _volume_metadata())
        return {"identity_receipt": identity, "complete": self.capsule["complete"],
                "restore_complete": self.capsule["restore_complete"], "historical_volume_continuity_claimed": False,
                "all_historical_file_bytes_unchanged_claimed": False, "native_approval": False,
                "processing_authorized": False, "mutation_authorized": False}


def _completed_graph(plans, views, chain, capsule):
    """Preserve original parent links and their independently captured file pins."""
    names = {"before_sha256": "before.checked.json", "route_ack_sha256": "route.ack.json",
        "delete_ack_sha256": "delete.ack.json", "stage_intent_sha256": "stage.hirewiz-resume-coordinator.started.json",
        "stage_ack_sha256": "stage.hirewiz-resume-coordinator.ack.json", "api_stage_sha256": "stage.ai-resume-parser.checked.json",
        "api_route_sha256": "route.ai-resume-parser.checked.json", "rejected_intent_sha256": "stage.hirewiz-resume-coordinator.started.json",
        "complete_sha256": "complete.json"}
    for index, plan in enumerate(plans[:-1]):
        parent, selected = plan.parent, chain[index + 1]
        need(parent["plan"] == selected["path"] and parent["plan_sha256"] == selected["sha256"]
            and parent["root"] == selected["root"] and parent["journal"] == str(views[index + 1].directory),
            "adoption_parent_link_changed")
        for key, name in names.items():
            if key in parent:
                private(Path(parent["journal"]) / name, parent[key])
        for key in ("failure", "rejection"):
            if key in parent:
                private(Path(parent[key]), parent[key + "_sha256"])
    need(plans[-2].parent == capsule["restore_parent"], "adoption_restore_parent_changed")
    from infra.gcp import schema27_coordinator_health_finalizer as finalizer

    final, history = plans[:2]
    calls, invocations = [], []
    for prefix, rows in (("tasks-rpc.", calls), ("invocation.", invocations)):
        for index in range(100):
            name = prefix + finalizer.old._suffix(index)
            value = views[1].read(name)
            if value is None:
                need(not views[1].claimed(name), "adoption_uncertain_parent_counter")
            else:
                need(index == len(rows) and (prefix != "tasks-rpc." or value.get("response_bytes_reserved") == 8193),
                     "adoption_parent_counter_gap")
                rows.append(value)
        for suffix in (".json", ".claim"):
            need(len([name for name in views[1]._files if name.startswith(prefix) and name.endswith(suffix)]) == len(rows),
                 "adoption_parent_extra_counter")
    need(history.capture_transport_calls + len(calls) == final.previous_calls
        and len(invocations) == final.previous_invocations and history.analysis == final.analysis,
        "adoption_parent_counter_changed")
    for name in ("after.started", "after.ack", "after.checked", "topology.started", "topology.checked", "complete"):
        need(views[1].read(name) is None and not views[1].claimed(name), "adoption_parent_incomplete_changed")


def _recorded_health(plan, completed, phase, ack, receipt, health_source):
    """Original internal request-log predicates with an explicit read-only parent."""
    import re
    from datetime import UTC, datetime

    from infra.gcp import schema27_internal_coordinator_completion as original

    need(type(receipt) is dict and type(ack) is dict, "adoption_health_receipt_required")
    entry = receipt["request_log"]
    http = entry.get("httpRequest", {})
    need(entry.get("resource") == {"type": "cloud_run_revision", "labels": {
        "project_id": original.PROJECT, "location": original.rolling.release.REGION,
        "service_name": original.COORDINATOR, "revision_name": completed.coordinator.revision}}
        and set(entry) == {"timestamp", "insertId", "logName", "resource", "httpRequest"}
        and set(http) <= {"status", "requestMethod", "requestUrl", "latency"}
        and entry.get("logName") == "projects/" + original.PROJECT + "/logs/run.googleapis.com%2Frequests"
        and type(entry.get("insertId")) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", entry["insertId"])
        and http.get("status") == 200 and http.get("requestMethod") == "GET"
        and http.get("requestUrl") == plan.url(phase), "adoption_http200_not_verified")
    need(ack["name"] == plan.task(phase) and ack["dispatchDeadline"] == "15s", "adoption_health_ack_identity")
    need(type(http.get("latency")) is str and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,9})?s", http["latency"])
        and float(http["latency"][:-1]) <= 270, "adoption_health_latency")
    created = datetime.fromisoformat(ack["createTime"].replace("Z", "+00:00"))
    stamp = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
    observed = datetime.fromisoformat(receipt["observed_at"])
    need(created.tzinfo is not None and stamp.tzinfo is not None and observed.tzinfo is not None
        and created <= stamp <= observed <= datetime.now(UTC) and (observed - stamp).total_seconds() <= 600,
        "adoption_health_time")
    expected = {"kind": "native_internal_request_log_health_v1", "phase": phase, "task": plan.task(phase),
        "task_create_ack_sha256": original.rolling.sha(ack), "request_log": entry,
        "native_states": receipt["native_states"], "response_json_observed": False,
        "scan_disabled_evidence": health_source, "observed_at": observed.isoformat(),
        "single_observed_request": True, "rare_duplicate_delivery_impossible": False,
        "plan_sha256": plan.digest}
    need(receipt == expected, "adoption_recorded_health_changed")
    return receipt


def _completed_health(plans, views, capsule):
    from infra.gcp import schema27_coordinator_health_finalizer as finalizer

    final, history, completed, _, _ = plans
    before = _recorded_health(history, completed, "before", views[1].read("before.ack"),
                             views[1].read("before.checked"), history.health_source)
    after = _recorded_health(final, completed, "after", views[0].read("after.ack"),
                            views[0].read("after.checked"), history.health_source)
    complete = capsule["complete"]
    need(finalizer.rolling.sha(after) == complete["after_health_receipt_sha256"]
        and after["native_states"] == complete["services"], "adoption_final_health_link")
    before_states, after_states = before["native_states"], after["native_states"]
    need(set(after_states) == {finalizer.API, finalizer.COORDINATOR}
        and after_states[finalizer.API] == before_states[finalizer.API]
        and after_states[finalizer.COORDINATOR]["generation"] == before_states[finalizer.COORDINATOR]["generation"] + 1
        and finalizer.logical_traffic(after_states[finalizer.COORDINATOR]["traffic"])
            == finalizer.logical_traffic(finalizer.original.traffic(completed, completed.coordinator, "route"))
        and {key: value for key, value in before_states[finalizer.COORDINATOR].items() if key not in {"generation", "etag", "traffic"}}
            == {key: value for key, value in after_states[finalizer.COORDINATOR].items() if key not in {"generation", "etag", "traffic"}},
        "adoption_historical_route_snapshot_changed")


def child(mode, stages):
    # This entry runs only beneath the process-tree sandbox selected by invoke.
    stages["phase"] = "sandbox"
    require_sandbox(mode)
    stages["phase"] = "inputs"
    inputs()
    stages["phase"] = "imports"
    sys.path[:0] = [str(FROZEN_ROOT), str(FROZEN_ROOT / "backend"), str(FROZEN_ROOT / "infra/gcp")]
    from infra.gcp import schema27_coordinator_health_finalizer as finalizer
    aliases = {path.stem for path in (FROZEN_ROOT / "infra/gcp").glob("*.py")}
    for module_name, module in tuple(sys.modules.items()):
        name = getattr(module, "__file__", None)
        if name and (module_name == "infra" or module_name.startswith("infra.")
                     or module_name.split(".", 1)[0] in aliases) and Path(name).resolve() != Path(__file__).resolve():
            need(Path(name).resolve().is_relative_to(FROZEN_ROOT), "module_origin")
    need(Path(finalizer.__file__).resolve() == FROZEN_ROOT / "infra/gcp/schema27_coordinator_health_finalizer.py",
         "finalizer_origin")
    stages["phase"] = "custody"
    closed = finalizer.load_closed_final(plan_path=PLAN, plan_sha256=PLAN_SHA256, journal_path=JOURNAL)
    # The exact original constructor has just validated its complete receipt.
    complete = closed.journal.read("complete")
    stages["phase"] = "restore_binding"
    parent = closed.restore_parent
    need(Path(parent["plan"]) == RESTORE_PLAN and parent["plan_sha256"] == RESTORE_SHA256, "restore_selection")
    restore_plan = finalizer.restore.load(private(RESTORE_PLAN, RESTORE_SHA256), RESTORE_SHA256)
    restored = json.loads(private(Path(parent["journal"]) / "complete.json", parent["complete_sha256"]),
                          object_pairs_hook=pairs)
    stages["phase"] = "observe_current"
    if mode == "observe":
        sdk_cache_pins()
    current = closed.verify_current() if mode == "observe" else None
    stages["phase"] = "final_inputs"
    inputs()
    return envelope(mode, {"final_plan_digest": closed.plan.digest, "restore_plan_digest": restore_plan.digest,
        "complete": complete, "restore_parent": parent, "restore_complete": restored, "current": current})


if __name__ == "__main__":
    stages = {"phase": "sandbox"}
    try:
        need(len(sys.argv) == 3 and sys.argv[1] == "--capsule" and sys.argv[2] in {"custody", "observe"}, "entry")
        print(canonical(child(sys.argv[2], stages)).decode())
    except Exception as error:  # noqa: BLE001 - only finite fixed diagnostic categories escape.
        # No child error text, metadata body, path or credential can escape.
        if len(sys.argv) == 3 and sys.argv[2] in {"custody", "observe"}:
            print(canonical(failure_frame(sys.argv[2], stages["phase"], error)).decode())
        raise SystemExit(1) from None
