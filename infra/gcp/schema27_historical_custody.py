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
        need(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
             and stat.S_IMODE(info.st_mode) == 0o600 and (0 if empty else 1) <= info.st_size <= MAX_BYTES,
             "private_file")
        raw = stream.read(MAX_BYTES + 1)
    need(len(raw) == info.st_size and (expected is None or digest(raw) == expected), "private_hash")
    return raw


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
