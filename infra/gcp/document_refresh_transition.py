"""Bounded fail-closed document maintenance; no credentials or actions at import.

A fresh V2 ten-case or exact Courier V3 eleven-case proof gates every transition. Exact-image refusal makes
old in-flight callers fail safely during this short maintenance window; this
controller never claims those callers drained. Unknown PATCH outcomes stop the
pipeline, retain the closed flags, and permit only same-operation readback.
"""
from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import re
import stat
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

PROJECT, REGION = "ai-resume-parser-482412", "us-central1"
PARENT = f"projects/{PROJECT}/locations/{REGION}"
WORKER = "hirewiz-document-inspector"
CALLERS = ("ai-resume-parser", "hirewiz-analysis-worker", "hirewiz-resume-coordinator")
SERVICES = (WORKER, *CALLERS)
RUNTIME = "hirewiz-runtime-20261014@" + PROJECT + ".iam.gserviceaccount.com"
ACCOUNTS = {WORKER: WORKER + "@" + PROJECT + ".iam.gserviceaccount.com",
            CALLERS[0]: RUNTIME, CALLERS[1]: RUNTIME,
            CALLERS[2]: CALLERS[2] + "@" + PROJECT + ".iam.gserviceaccount.com"}
PAUSE = {CALLERS[0]: ("OPTIONAL_AI_GENERATION_ENABLED", "RESUME_DIRECT_UPLOAD_ENABLED"),
         CALLERS[1]: ("OPTIONAL_AI_GENERATION_ENABLED", "RESUME_DIRECT_UPLOAD_ENABLED"),
         CALLERS[2]: ("RESUME_UPLOAD_COORDINATOR_SCAN_ENABLED", "RESUME_DIRECT_UPLOAD_ENABLED")}
PINS = ("DOCUMENT_WORKER_IMAGE_DIGEST", "DOCUMENT_WORKER_POLICY_SHA256",
        "DOCUMENT_WORKER_DOCX_RENDERER_VERSION", "DOCUMENT_WORKER_DOCX_FONT_MANIFEST_SHA256")
LABELS = ("hirewiz-refresh-build", "hirewiz-refresh-nonce", "hirewiz-refresh-job")
OPERATION = re.compile(re.escape(PARENT + "/operations/") + r"[A-Za-z0-9._-]{1,200}\Z")
# The reviewed schema21 API hotfix honors the upload admission flag on the
# legacy /resume/parse route. The image is pinned to its native Build. Fill
# revision and tag only from the actual production promotion readback.
GUARDED_API_RELEASE = "d25811bf9aab85687d9786bdf6a92918826783d3"
GUARDED_API_IMAGE = ("us-central1-docker.pkg.dev/ai-resume-parser-482412/cloud-run-source-deploy/"
                     "hirewiz@sha256:e8d5d437995820970bc68b2036ad7c09a524ec9d9268be4022370b04c6bc7d51")
GUARDED_API_REVISION = "ai-resume-parser-r-d25811bf9aab-84d9a588"
GUARDED_API_TAG = "rolling-84d9a5889f2f"
# One retained, failed manual rescue. Its Build and native Job are already
# acknowledged; this continuation must never create either again.
RESCUE_RUN_ID = 40771705772
RESCUE_ARTIFACT_ID = 12852818465
RESCUE_ARTIFACT_DIGEST = "39f09c28b9a745041b3052c8604fb1a420622de291ff6b2275fa9b4abdefb144"
RESCUE_JOURNAL_TREE_SHA256 = "8c2694f54a8b3bc9555372034ba66d69b16386fa268dfeb8bcd7284ccd78e677"
RESCUE_BUILD_ID = "f120c030-dd7d-48cc-ae08-398288bc3675"
RESCUE_NONCE = "5436da554bc5437cadccd296f3489bdd"
RESCUE_IMAGE = ("us-central1-docker.pkg.dev/ai-resume-parser-482412/cloud-run-source-deploy/"
                "hirewiz-document-inspector@sha256:5811233d8dd35b1fadc73f4c1a43783c83edde47c5e90142a1e96c1428312db9")
RESCUE_CLAIM_OBJECT = ("hirewiz-document-refresh-source/" + RESCUE_NONCE + "/"
                       + f"rescue-transition-{RESCUE_RUN_ID}-{RESCUE_ARTIFACT_ID}.json")


class TransitionDenied(RuntimeError):
    """Fixed nonsecret refusal, including unknown write outcomes."""


def need(value: Any, code: str) -> None:
    if not value:
        raise TransitionDenied(code)


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def claim_failed_rescue(http: Any, owner: Journal, build: dict[str, Any], acceptance: Any,
                        observed: dict[str, dict[str, Any]], worker_template: dict[str, Any]) -> dict[str, str]:
    """One global create-only claim; an existing or uncertain claim never permits PATCH.

    The failed artifact is immutable but a workflow can be dispatched again. A
    fresh local journal alone cannot prevent that second runner from repeating
    an unknown worker PATCH. This object is shared by every dispatch of the
    exact original run and remains consumed even if the first run stops early.
    """
    bucket = PROJECT + "_cloudbuild"
    name = RESCUE_CLAIM_OBJECT
    root = Path(__file__).resolve().parents[2]
    sources = ("backend/scripts/document_refresh.py", "infra/gcp/document_refresh_transition.py",
               "infra/gcp/document_refresh_auth.py", "infra/gcp/document_refresh_probe.py")
    source_hashes = {path: hashlib.sha256((root / path).read_bytes()).hexdigest() for path in sources}
    preimages = {service: {"uid": value["uid"], "generation": str(value["generation"]),
                           "etag_sha256": hashlib.sha256(value["etag"].encode()).hexdigest(),
                           "template_sha256": sha(value["template"])}
                 for service, value in observed.items()}
    need(set(preimages) == set(SERVICES), "document_transition_rescue_claim_preimages_changed")
    body = {"version": 1, "kind": "exact_failed_v2_scanner_transition_resume_v1",
            "source_run_id": RESCUE_RUN_ID, "source_artifact_id": RESCUE_ARTIFACT_ID,
            "source_artifact_digest": "sha256:" + RESCUE_ARTIFACT_DIGEST,
            "source_journal_tree_sha256": RESCUE_JOURNAL_TREE_SHA256,
            "build_id": build["build_id"], "nonce": build["nonce"], "immutable_image": RESCUE_IMAGE,
            "native_acceptance_sha256": sha(asdict(acceptance)), "preimages": preimages,
            "worker_template_sha256": sha(worker_template), "maintenance_source_sha256": source_hashes,
            "automatic_replay": False}
    metadata_uri = "https://storage.googleapis.com/storage/v1/b/" + bucket + "/o/" + quote(name, safe="")
    response, _ = http.request(metadata_uri, method="GET", redirections=0)
    need(response.status == 404, "document_transition_rescue_claim_exists_or_unknown_reconcile_only")
    owner.write("rescue-claim.started.json", {"object": name, "body_sha256": sha(body),
                                              "automatic_replay": False})
    response, raw = http.request("https://storage.googleapis.com/upload/storage/v1/b/" + bucket + "/o?"
        + urlencode({"uploadType": "media", "name": name, "ifGenerationMatch": "0"}),
        method="POST", body=canonical(body), headers={"Content-Type": "application/json"}, redirections=0)
    need(response.status in (200, 201), "document_transition_rescue_claim_unknown_reconcile_only")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise TransitionDenied("document_transition_rescue_claim_ack_changed") from None
    need(type(value) is dict, "document_transition_rescue_claim_ack_changed")
    acknowledgment = {key: value.get(key) for key in ("name", "bucket", "generation")}
    need(acknowledgment["name"] == name and acknowledgment["bucket"] == bucket
         and type(acknowledgment["generation"]) is str
         and re.fullmatch(r"[1-9][0-9]{0,19}", acknowledgment["generation"]),
         "document_transition_rescue_claim_ack_changed")
    owner.write("rescue-claim.acknowledged.json", acknowledgment)
    response, raw = http.request("https://storage.googleapis.com/download/storage/v1/b/" + bucket
        + "/o/" + quote(name, safe="") + "?" + urlencode({"alt": "media", "generation": acknowledgment["generation"]}),
        method="GET", redirections=0)
    need(response.status == 200 and raw == canonical(body),
         "document_transition_rescue_claim_readback_changed")
    owner.write("rescue-claim.verified.json", {"body_sha256": sha(body), "acknowledgment": acknowledgment})
    return acknowledgment


def environment(template: dict[str, Any]) -> dict[str, dict[str, Any]]:
    containers = template.get("containers")
    need(type(containers) is list and len(containers) == 1, "document_transition_container_changed")
    assert isinstance(containers, list)
    rows = containers[0].get("env", [])
    need(type(rows) is list and len(rows) <= 256, "document_transition_environment_changed")
    result = {}
    for row in rows:
        need(type(row) is dict and type(row.get("name")) is str
             and re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", row["name"])
             and row["name"] not in result, "document_transition_environment_changed")
        result[row["name"]] = copy.deepcopy(row)
    return result


def mutate_template(current: dict[str, Any], service: str, phase: str, nonce: str,
                    image: str, pins: dict[str, str], captured: dict[str, Any], *,
                    worker_policy_sha256: str | None = None, identity_profile: Any = None,
                    recovery_context: Any = None) -> dict[str, Any]:
    """Only documented image/pin/flag/revision fields may change; all else stays exact."""
    need(service in SERVICES and phase in {"close", "worker", "pins", "open"}
         and re.fullmatch(r"[a-f0-9]{32}", nonce), "document_transition_action_refused")
    need((phase == "worker") == (service == WORKER), "document_transition_action_refused")
    template = copy.deepcopy(current["template"])
    expected_account = ACCOUNTS[service]
    from infra.gcp import schema27_patched_engine_recovery as patched

    patched_context = patched.selected(recovery_context)
    if identity_profile is not None:
        from infra.gcp import schema27_expired_v5_recovery as recovery
        from infra.gcp import schema27_mixed_identity_profile as forward

        private = ((recovery.selected(recovery_context) or patched_context)
                   and recovery_context.identity_profile == identity_profile
                   and type(identity_profile) is forward.Profile)
        from infra.gcp import schema27_historical_custody as custody

        adopted = custody.completed_recovery_context(identity_profile, recovery_context)
        need((type(identity_profile) is forward.PublishedProfile or private or adopted) and service in CALLERS,
             "document_transition_forward_identity_refused")
        need(recovery_context is None or private or adopted, "document_transition_forward_identity_refused")
        identity_profile.verify_custody()
        api = identity_profile.identity(CALLERS[0]) if adopted else (identity_profile.transition.new_api if private else identity_profile.api)
        expected_account = api.email if service == CALLERS[0] else ACCOUNTS[service]
    else:
        need(recovery_context is None or patched_context and service == WORKER,
             "document_transition_forward_identity_refused")
    need(template.get("serviceAccount") == expected_account, "document_transition_caller_identity_changed")
    env = environment(template)
    if service == WORKER:
        from infra.gcp import document_source_candidate_v5 as source_v5
        from infra.gcp import document_source_patched_engine as engine

        need(type(worker_policy_sha256) is str and re.fullmatch(r"[a-f0-9]{64}", worker_policy_sha256),
             "document_transition_worker_policy_unverified")
        transport = {"name": source_v5.TRANSPORT_ENV, "value": source_v5.TRANSPORT_MODE}
        expected = {"DOCUMENT_WORKER_IMAGE_DIGEST", "DOCUMENT_WORKER_POLICY_SHA256"}
        if env.get("DOCUMENT_WORKER_POLICY_SHA256", {}).get("value") == source_v5.POLICY_SHA256:
            expected.add(source_v5.TRANSPORT_ENV)
            need(env.get(source_v5.TRANSPORT_ENV) == transport, "document_transition_worker_environment_changed")
            need(worker_policy_sha256 == source_v5.POLICY_SHA256
                 or patched_context and worker_policy_sha256 == engine.POLICY_SHA256,
                 "document_transition_worker_profile_changed")
        need(set(env) == expected,
             "document_transition_worker_environment_changed")
        template["containers"][0]["image"] = image
        env["DOCUMENT_WORKER_IMAGE_DIGEST"] = {"name": "DOCUMENT_WORKER_IMAGE_DIGEST", "value": image}
        env["DOCUMENT_WORKER_POLICY_SHA256"] = {"name": "DOCUMENT_WORKER_POLICY_SHA256", "value": worker_policy_sha256}
        if worker_policy_sha256 == source_v5.POLICY_SHA256 or patched_context and worker_policy_sha256 == engine.POLICY_SHA256:
            env[source_v5.TRANSPORT_ENV] = transport
    else:
        need(worker_policy_sha256 is None, "document_transition_action_refused")
        for key in PAUSE[service]:
            if patched_context and service == CALLERS[0] and key == "RESUME_DIRECT_UPLOAD_ENABLED":
                need(patched.caller_admission_closed(service, current),
                     "document_transition_patched_engine_new_admission_open")
                continue
            if phase == "open":
                if captured[key] is None:
                    env.pop(key, None)
                else:
                    env[key] = copy.deepcopy(captured[key])
            else:
                env[key] = {"name": key, "value": "false"}
        if phase == "pins":
            for key, value in pins.items():
                need(key in PINS and type(value) is str, "document_transition_pin_refused")
                env[key] = {"name": key, "value": value}
    template["containers"][0]["env"] = list(env.values())
    # A new explicit revision prevents an implicit LATEST allocation from racing.
    template["revision"] = service + "-d-" + nonce[:12] + "-" + phase
    return template


class Journal:
    """Exclusive metadata-only journal; a missing ACK never permits another PATCH."""
    def __init__(self, path: Path):
        need(path.is_absolute() and path.resolve() == path and not path.exists(),
             "document_transition_existing_journal_reconcile_only")
        path.mkdir(mode=0o700)
        self.path = path
        self.fd = os.open(path / "owner.lock", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def write(self, name: str, value: Any) -> None:
        need(re.fullmatch(r"[a-z0-9.-]{1,100}\.json", name), "document_transition_journal_name_refused")
        raw = canonical(value) + b"\n"
        need(len(raw) <= 65536, "document_transition_journal_bound")
        fd = os.open(self.path / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @classmethod
    def resume_failed_rescue(cls, path: Path) -> Journal:
        """Lock a private downloaded copy; preserve every prior mutation marker."""
        info = path.lstat()
        need(path.is_absolute() and path.resolve() == path and stat.S_ISDIR(info.st_mode)
             and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
             "document_transition_private_rescue_journal_required")
        allowed = {"native-acceptance.json", "captured-flags.json"}
        for service in CALLERS:
            allowed.update(f"close.{service}.{suffix}.json" for suffix in ("started", "acknowledged", "verified"))
        entries = list(path.iterdir())
        need(1 <= len(entries) <= len(allowed) and all(entry.name in allowed for entry in entries)
             and not (path / "owner.lock").exists() and not (path / "complete.json").exists(),
             "document_transition_rescue_journal_scope_changed")
        for entry in entries:
            state = entry.lstat()
            need(stat.S_ISREG(state.st_mode) and state.st_uid == os.getuid()
                 and state.st_nlink == 1 and stat.S_IMODE(state.st_mode) == 0o600
                 and 0 < state.st_size <= 65536,
                 "document_transition_rescue_journal_file_changed")
        owner = cls.__new__(cls)
        owner.path = path
        owner.fd = os.open(path / "owner.lock", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        fcntl.flock(owner.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return owner

    def read(self, name: str) -> Any:
        need(re.fullmatch(r"[a-z0-9.-]{1,100}\.json", name), "document_transition_journal_name_refused")
        path = self.path / name
        state = path.lstat()
        need(stat.S_ISREG(state.st_mode) and state.st_uid == os.getuid()
             and state.st_nlink == 1 and stat.S_IMODE(state.st_mode) == 0o600
             and 0 < state.st_size <= 65536,
             "document_transition_rescue_journal_file_changed")
        return json.loads(path.read_bytes())

    def close(self) -> None:
        os.close(self.fd)


def checked_json(http: Any, method: str, resource: str, body: Any = None, *, query: dict[str, str] | None = None) -> dict[str, Any]:
    uri = "https://run.googleapis.com/v2/" + resource
    if query:
        uri += "?" + urlencode(query)
    response, raw = http.request(uri, method=method, body=None if body is None else canonical(body),
                                 headers={"Content-Type": "application/json"}, redirections=0)
    need(response.status == 200, "document_transition_native_outcome_unknown_reconcile_only")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise TransitionDenied("document_transition_native_metadata_invalid") from None
    need(type(value) is dict, "document_transition_native_metadata_invalid")
    return value


def require_current_acceptance(acceptance: Any, image: str | None, probe: Any) -> None:
    policy = getattr(acceptance, "policy_sha256", None)
    # Two explicit contracts. A V3 receipt is never presented as V2 and neither
    # a generic policy hash nor a caller-selected case count can authorize writes.
    contracts = {
        "d3baf46026934f48b8def219b48d348d7b03bc3b4d0cb713a6f222c7299df7f2": (2, 10),
        "8ed5f38142d88d88883129681953e939e79157e8b92e3efc516920d2e4409c9f": (3, 11),
    }
    expected = contracts.get(policy) if type(policy) is str else None
    from infra.gcp.document_source_release import (
        ExpiredSourcePredecessor,
        SourceProbe,
        v5_policy,
    )
    need(not isinstance(acceptance, ExpiredSourcePredecessor),
         "document_transition_current_acceptance_required")
    if isinstance(probe, SourceProbe) and policy == probe.POLICY:
        expected = (probe.CONTRACT_VERSION, probe.REQUIRED_CASE_COUNT)
        from infra.gcp import document_source_patched_engine as engine

        if policy in {v5_policy(), engine.POLICY_SHA256}:
            from infra.gcp.document_refresh_probe import NativeAcceptance

            need(type(acceptance) is NativeAcceptance and expected == (5, 17),
                 "document_transition_current_acceptance_required")
    courier = ("us-central1-docker.pkg.dev/ai-resume-parser-482412/cloud-run-source-deploy/"
               "hirewiz-document-inspector@sha256:bbfad0c7faa2acf0ef93d13df300a9ac34cb16a792fee04d873aa994ec3afb94")
    need(type(image) is str and getattr(acceptance, "image", None) == image
         and expected is not None
         and (expected[0] == 3 or image != courier)
         and type(getattr(acceptance, "contract_version", None)) is int and acceptance.contract_version == expected[0]
         and type(getattr(acceptance, "required_case_count", None)) is int and acceptance.required_case_count == expected[1]
         and policy == probe.POLICY,
         "document_transition_current_acceptance_required")


def guarded_api_serving(clients: Any, value: Any, image: str, name: str, *, probe: Any) -> dict[str, Any]:
    """Accept only the reviewed tagged hotfix revision during manual rescue."""
    need(type(GUARDED_API_IMAGE) is str and re.fullmatch(
        r"us-central1-docker\.pkg\.dev/ai-resume-parser-482412/"
        r"cloud-run-source-deploy/hirewiz@sha256:[a-f0-9]{64}", GUARDED_API_IMAGE),
        "document_rescue_guarded_api_image_unpinned")
    need(type(GUARDED_API_REVISION) is str and re.fullmatch(r"ai-resume-parser-[a-z0-9-]{1,36}", GUARDED_API_REVISION)
         and type(GUARDED_API_TAG) is str and re.fullmatch(r"[a-z][a-z0-9-]{0,62}", GUARDED_API_TAG),
         "document_rescue_guarded_api_revision_unpinned")
    expected = PARENT + "/services/ai-resume-parser/revisions/" + GUARDED_API_REVISION
    statuses = value.get("trafficStatuses")
    tagged = statuses[0] if type(statuses) is list and len(statuses) == 1 else {}
    need(name == CALLERS[0] and image == GUARDED_API_IMAGE
         and value.get("latestReadyRevision") == expected
         and value.get("latestCreatedRevision") == expected
         and type(tagged) is dict and tagged.get("revision") in {expected, GUARDED_API_REVISION}
         and type(tagged.get("percent")) is int and tagged["percent"] == 100
         and tagged.get("tag") == GUARDED_API_TAG
         and tagged.get("type") in (None, "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION")
         and set(tagged) <= {"revision", "percent", "tag", "type", "uri"},
         "document_rescue_guarded_api_tagged_traffic_changed")
    # Only normalize the already-exact tagged traffic to reuse the standard
    # native revision/identity check; the original service object remains intact.
    checked = copy.deepcopy(value)
    checked["trafficStatuses"] = [{"revision": expected, "percent": 100}]
    revision = probe.validate_serving(clients, checked, image, name)
    for row in (value["template"], revision):
        env = environment(row)
        need(row["containers"][0]["image"] == GUARDED_API_IMAGE
             and env.get("APP_RELEASE") == {"name": "APP_RELEASE", "value": GUARDED_API_RELEASE}
             and env.get("RESUME_DIRECT_UPLOAD_ENABLED") == {
                 "name": "RESUME_DIRECT_UPLOAD_ENABLED", "value": "false"},
             "document_rescue_guarded_api_not_serving_closed")
    need(value["template"].get("labels", {}).get("hirewiz-source") == GUARDED_API_RELEASE,
         "document_rescue_guarded_api_source_changed")
    return revision


def verify_guarded_api(clients: Any, probe: Any) -> None:
    """The serving API must be the exact closed-upload hotfix before rescue."""
    value = clients.service(PARENT + "/services/ai-resume-parser")
    guarded_api_serving(clients, value, value.get("template", {}).get("containers", [{}])[0].get("image"),
                        CALLERS[0], probe=probe)


def verify_rescue_caller_pins(clients: Any, probe: Any, image: str) -> None:
    """Old V2 pins with only the exact tagged API exception."""
    probe.verify_caller_pins(clients, image, policy_sha256=probe.POLICY,
        api_serving_validator=lambda client, value, observed_image, name:
            guarded_api_serving(client, value, observed_image, name, probe=probe))


class Controller:
    def __init__(self, http: Any, probe: Any, owner: Journal, *, seconds: int = 1800,
                 candidate_image: str | None = None, rescue_expired_v2: bool = False,
                 application_context: Any = None):
        self.http, self.probe, self.owner = http, probe, owner
        self.candidate_image = candidate_image
        self.rescue_expired_v2 = rescue_expired_v2
        self.application_context = application_context
        need(application_context is None or not rescue_expired_v2,
             "document_transition_app_context_mode_refused")
        self.deadline = time.monotonic() + seconds
        self.observed: dict[str, dict[str, Any]] = {}

    def service(self, name: str) -> dict[str, Any]:
        prefix = PARENT + "/services/"
        short = name.removeprefix(prefix)
        need(short in SERVICES and name in {short, prefix + short}, "document_transition_service_refused")
        return checked_json(self.http, "GET", prefix + short)

    def service_retry(self, name: str, *, deadline: float, timeout_code: str) -> dict[str, Any]:
        """Retry only a known transient GET of one fixed service, never a write."""
        need(name in SERVICES, "document_transition_service_refused")
        uri = "https://run.googleapis.com/v2/" + PARENT + "/services/" + name
        return self._json_read_retry(uri, deadline=deadline, timeout_code=timeout_code)

    def operation_retry(self, name: str, *, deadline: float, timeout_code: str) -> dict[str, Any]:
        """Retry only a known transient GET of the one acknowledged LRO."""
        need(type(name) is str and OPERATION.fullmatch(name), "document_transition_operation_refused")
        return self._json_read_retry("https://run.googleapis.com/v2/" + name,
                                     deadline=deadline, timeout_code=timeout_code)

    def _json_read_retry(self, uri: str, *, deadline: float, timeout_code: str) -> dict[str, Any]:
        while True:
            try:
                response, raw = self.http.request(uri, method="GET",
                                                  headers={"Content-Type": "application/json"},
                                                  redirections=0)
            except Exception as error:
                if (type(error).__name__ == "IdentityDenied"
                        and str(error) == "document_refresh_transport_unavailable_reconcile_only"):
                    response, raw = None, b""
                else:
                    raise
            if response is None or response.status in {429, 502, 503, 504}:
                need(time.monotonic() < deadline, timeout_code)
                time.sleep(min(2, max(0, deadline - time.monotonic())))
                continue
            need(response.status == 200, "document_transition_native_outcome_unknown_reconcile_only")
            try:
                value = json.loads(raw)
            except (ValueError, UnicodeError, RecursionError):
                raise TransitionDenied("document_transition_native_metadata_invalid") from None
            need(type(value) is dict, "document_transition_native_metadata_invalid")
            return value

    def revision(self, name: str) -> dict[str, Any]:
        need(any(re.fullmatch(re.escape(PARENT + "/services/" + service + "/revisions/" + service + "-")
                             + r"[a-z0-9-]{1,36}", name) for service in SERVICES),
             "document_transition_revision_refused")
        return self._json_read_retry("https://run.googleapis.com/v2/" + name,
                                     deadline=min(self.deadline, time.monotonic() + 45),
                                     timeout_code="document_transition_revision_read_deadline_reconcile_only")

    def ready(self, service: str, value: dict[str, Any], *, uid: str | None = None) -> None:
        image = value.get("template", {}).get("containers", [{}])[0].get("image")
        need(type(image) is str and re.fullmatch(r"[A-Za-z0-9._/:-]+@sha256:[a-f0-9]{64}", image),
             "document_transition_immutable_image_required")
        statuses = value.get("trafficStatuses")
        tagged = type(statuses) is list and len(statuses) == 1 and type(statuses[0]) is dict and statuses[0].get("tag")
        if self.application_context is not None and service in CALLERS:
            revision = self.application_context.serving(self, value, image, service, uid)
        elif self.rescue_expired_v2 and service == CALLERS[0] and tagged:
            revision = guarded_api_serving(self, value, image, service, probe=self.probe)
        else:
            revision = self.probe.validate_serving(self, value, image, service, uid)
        template = value["template"]
        need({key: revision.get(key) for key in template if key != "revision"}
             == {key: row for key, row in template.items() if key != "revision"},
             "document_transition_serving_template_changed")
        account = ACCOUNTS[service]
        if service in CALLERS:
            from infra.gcp import schema27_mixed_maintenance as forward

            if forward.selected(self.application_context):
                account = self.application_context.account(service)
        need(type(value.get("etag")) is str and value["etag"]
             and value["template"].get("serviceAccount") == account,
             "document_transition_service_identity_changed")

    def patch(self, service: str, phase: str, template: dict[str, Any], *, acceptance: Any,
              labels: dict[str, str] | None = None) -> None:
        """A single etag-fenced PATCH, then only its native LRO GETs and exact readbacks."""
        require_current_acceptance(acceptance, self.candidate_image, self.probe)
        need(time.monotonic() < self.deadline, "document_transition_deadline_reconcile_only")
        before = self.observed[service]
        prewrite_deadline = min(self.deadline, time.monotonic() + 45)
        need(self.service_retry(service, deadline=prewrite_deadline,
                                timeout_code="document_transition_prewrite_read_deadline_reconcile_only") == before,
             "document_transition_preimage_changed")
        self.ready(service, before)
        from infra.gcp import schema27_mixed_maintenance as forward

        if forward.selected(self.application_context):
            self.application_context.prewrite_identity()
        body = {"name": before["name"], "etag": before["etag"], "template": template,
                "traffic": [{"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST", "percent": 100}]}
        qualified = self.application_context is not None and service in CALLERS
        if qualified:
            body["traffic"] = self.application_context.phase_traffic(before, service, template["revision"])
        mask = "template,traffic"
        if labels is not None:
            body["labels"] = {**before.get("labels", {}), **labels}
            mask += ",labels"
        marker = phase + "." + service
        expected = {"service_uid": before["uid"], "prior_generation": str(before["generation"]),
                    "request_sha256": sha(body), "template_sha256": sha(template),
                    "automatic_replay": False}
        self.owner.write(marker + ".started.json", expected)
        from infra.gcp import schema27_patched_engine_recovery as patched

        if patched.selected(self.application_context):
            self.application_context.require_active()
        operation = checked_json(self.http, "PATCH", before["name"], body, query={"updateMask": mask})
        name = operation.get("name")
        need(type(name) is str and OPERATION.fullmatch(name), "document_transition_ack_unknown_reconcile_only")
        assert isinstance(name, str)
        self.owner.write(marker + ".acknowledged.json", {"operation": name, **expected})
        # Cloud Run may take over five minutes to make a new revision Ready.
        # A timeout still stops this one-send path and requires exact readback.
        step_deadline = min(self.deadline, time.monotonic() + 600)
        while True:
            observed = self.operation_retry(name, deadline=step_deadline,
                                            timeout_code="document_transition_deadline_reconcile_only")
            need(observed.get("name") == name and "error" not in observed,
                 "document_transition_operation_failed_reconcile_only")
            if observed.get("done", False) is True:
                break
            need(time.monotonic() < step_deadline, "document_transition_deadline_reconcile_only")
            time.sleep(min(2, max(0, step_deadline - time.monotonic())))
        # An LRO can report done before the service GET reports its newly
        # serving revision. Poll only the same resource; never repeat PATCH.
        # Any different template or unrelated configuration fails immediately.
        readback_deadline = min(self.deadline, time.monotonic() + 180)
        expected_generation = int(before["generation"]) + 1
        expected_revision = PARENT + "/services/" + service + "/revisions/" + template["revision"]
        prior_created = before["latestCreatedRevision"]
        prior_ready = before["latestReadyRevision"]
        # Cloud Run v2 may return a short revision name in trafficStatuses,
        # even while latestReadyRevision is fully qualified. Accept only the
        # exact basename of either known revision during reconciliation.
        def status_revision(value: Any) -> Any:
            if value == prior_ready.rsplit("/", 1)[-1]:
                return prior_ready
            if value == expected_revision.rsplit("/", 1)[-1]:
                return expected_revision
            return value

        expected_labels = body.get("labels", before.get("labels", {}))
        ignored = {"template", "traffic", "labels", "etag", "generation", "observedGeneration", "updateTime",
                   "lastModifier", "reconciling", "terminalCondition", "conditions", "latestReadyRevision",
                   "latestCreatedRevision", "trafficStatuses", "urls"}
        static = {k: v for k, v in before.items() if k not in ignored}
        while True:
            current = self.service_retry(service, deadline=readback_deadline,
                                         timeout_code="document_transition_readback_deadline_reconcile_only")
            need({k: v for k, v in current.items() if k not in ignored} == static,
                 "document_transition_unrelated_configuration_changed")
            generation = int(current["generation"])
            need(generation in {expected_generation - 1, expected_generation},
                 "document_transition_readback_changed")
            normalized = copy.deepcopy(current["template"])
            if "revision" in normalized:
                normalized["revision"] = normalized["revision"].rsplit("/", 1)[-1]
            if generation == expected_generation - 1:
                need(normalized == {**before["template"],
                                    "revision": before["template"]["revision"].rsplit("/", 1)[-1]}
                     and current.get("labels", {}) == before.get("labels", {})
                     and current.get("etag") == before.get("etag")
                     and current.get("traffic") == before.get("traffic"),
                     "document_transition_readback_changed")
            else:
                reconciling = current.get("reconciling", False)
                created = current.get("latestCreatedRevision")
                ready = current.get("latestReadyRevision")
                need(normalized == template
                     and current.get("labels", {}) in (before.get("labels", {}), expected_labels)
                     and current.get("traffic") in (before.get("traffic"), body["traffic"])
                     and (created in {prior_created, expected_revision}
                          or created is None and reconciling is True)
                     and (ready in {prior_ready, expected_revision}
                          or ready is None and reconciling is True),
                     "document_transition_readback_changed")
                statuses = current.get("trafficStatuses", [])
                if qualified:
                    if self.qualified_readback(service, before, current, body, expected_revision,
                                               expected_generation, expected_labels):
                        self.ready(service, current, uid=before["uid"])
                        break
                    need(time.monotonic() < readback_deadline,
                         "document_transition_readback_deadline_reconcile_only")
                    time.sleep(min(2, max(0, readback_deadline - time.monotonic())))
                    continue
                need(type(statuses) is list and len(statuses) <= 2
                     and (statuses or reconciling is True)
                     and all(type(row) is dict
                             and status_revision(row.get("revision")) in {prior_ready, expected_revision}
                             and type(row.get("percent")) is int
                             and 0 <= row["percent"] <= 100 for row in statuses)
                     and len({status_revision(row["revision"]) for row in statuses}) == len(statuses)
                     and (not statuses or sum(row["percent"] for row in statuses) == 100)
                     and (len(statuses) <= 1 or reconciling is True),
                     "document_transition_readback_changed")
                serving = (len(statuses) == 1
                           and status_revision(statuses[0]["revision"]) == expected_revision
                           and statuses[0]["percent"] == 100 and not statuses[0].get("tag"))
                need(ready != expected_revision or created == expected_revision
                     or created is None and reconciling is True,
                     "document_transition_readback_changed")
                if (ready == expected_revision and created == expected_revision
                        and current.get("labels", {}) == expected_labels
                        and current.get("traffic") == body["traffic"]
                        and str(current.get("observedGeneration")) == str(expected_generation)
                        and reconciling is False
                        and current.get("terminalCondition", {}).get("state") == "CONDITION_SUCCEEDED"
                        and serving):
                    self.ready(service, current, uid=before["uid"])
                    break
            need(time.monotonic() < readback_deadline,
                 "document_transition_readback_deadline_reconcile_only")
            time.sleep(min(2, max(0, readback_deadline - time.monotonic())))
        self.observed[service] = current
        self.owner.write(marker + ".verified.json", {**expected, "operation": name,
            "revision": expected_revision, "generation": str(current["generation"])})

    def qualified_readback(self, service: str, before: dict[str, Any], current: dict[str, Any],
                           body: dict[str, Any], expected_revision: str, generation: int,
                           labels: dict[str, str]) -> bool:
        """Only a homogeneous successor can retain each reviewed private alias."""
        import document_application_context as applications

        old = applications.allocations(service, before)
        allowed = {row["revision"] for row in old} | {expected_revision.rsplit("/", 1)[-1]}
        statuses = current.get("trafficStatuses", [])
        tags = {row.get("tag") for row in old}
        need(type(statuses) is list and len(statuses) <= 40
             and all(type(row) is dict and row.get("revision", "").rsplit("/", 1)[-1] in allowed
                     and type(row.get("percent", 0)) is int and 0 <= row.get("percent", 0) <= 100
                     and row.get("tag") in tags for row in statuses)
             and len({(row.get("tag"), row.get("revision")) for row in statuses}) == len(statuses)
             and (not statuses or sum(row.get("percent", 0) for row in statuses) == 100),
             "document_transition_readback_changed")
        if (current.get("latestCreatedRevision") != expected_revision
                or str(current.get("observedGeneration")) != str(generation)
                or current.get("reconciling", False) is not False
                or current.get("terminalCondition", {}).get("state") != "CONDITION_SUCCEEDED"
                or current.get("traffic") != body["traffic"] or current.get("labels", {}) != labels):
            return False
        # Physical allocation and each exact tag must agree with the reviewed
        # intent; a stale unserved latestReady is not serving authority.
        resolved = applications.allocations(service, current)
        return all(row["revision"] == expected_revision.rsplit("/", 1)[-1] for row in resolved)


def transition(image: str, build: dict[str, Any], native_journal: Path, journal: Path,
               *, http: Any, probe: Any, retire_expired_v2: bool = False,
               rescue_expired_v2: bool = False, application_context: Any = None,
               recover_expired_source: bool = False) -> dict[str, Any]:
    """Trusted controller entry: actual fresh native acceptance, never a boolean receipt."""
    need(type(retire_expired_v2) is bool and type(rescue_expired_v2) is bool
         and not (retire_expired_v2 and rescue_expired_v2),
         "document_transition_recovery_mode_invalid")
    from infra.gcp import document_source_candidate as source_v4
    from infra.gcp import document_source_candidate_v5 as source_v5
    from infra.gcp import document_source_patched_engine as engine
    from infra.gcp import schema27_expired_v5_recovery as recovery
    from infra.gcp import schema27_mixed_maintenance as forward
    from infra.gcp import schema27_patched_engine_recovery as patched

    selected_v5 = type(build) is dict and build.get("kind") == source_v5.KIND
    definitions_v5 = type(build) is dict and build.get("kind") == source_v5.DEFINITIONS_KIND
    expired_v5 = recovery.selected(application_context)
    patched_engine = patched.selected(application_context)
    need(not patched_engine or type(build) is dict and build.get("kind") == engine.KIND
         and build.get("policy_sha256") == engine.POLICY_SHA256 and probe.CONTRACT_VERSION == 5
         and recover_expired_source, "document_transition_patched_engine_scope_refused")
    need(not expired_v5 or definitions_v5 and recover_expired_source,
         "document_transition_expired_source_mode_refused")
    upgrade_expired_source = (selected_v5 and recover_expired_source is True
        and build.get("policy_sha256") == source_v5.POLICY_SHA256 and probe.CONTRACT_VERSION == 5)
    need(type(recover_expired_source) is bool and (not recover_expired_source
         or not (retire_expired_v2 or rescue_expired_v2) and application_context is not None
         and (probe.CONTRACT_VERSION == 4 or upgrade_expired_source or expired_v5 or patched_engine)), "document_transition_expired_source_mode_refused")
    need(not selected_v5 or upgrade_expired_source, "document_transition_expired_source_mode_refused")
    need(not definitions_v5 or (not (retire_expired_v2 or rescue_expired_v2)
         and (not recover_expired_source or expired_v5)
         and application_context is not None and build.get("policy_sha256") == source_v5.POLICY_SHA256
         and probe.CONTRACT_VERSION == 5), "document_transition_v5_definitions_mode_refused")
    if recover_expired_source:
        need(upgrade_expired_source or expired_v5 or patched_engine or (type(build) is dict and build.get("kind") == source_v4.DEFINITIONS_KIND),
             "document_transition_expired_source_mode_refused")
    owner = Journal(journal)
    try:
        acceptance = probe.verify_successor(image, build, native_journal)
        require_current_acceptance(acceptance, image, probe)
        if patched_engine:
            application_context.restored.verify_current()
        owner.write("native-acceptance.json", asdict(acceptance))
        mixed = forward.selected(application_context)
        caller_identity = {"identity_profile": application_context.identity_profile} if mixed else {}
        if expired_v5 or patched_engine:
            caller_identity["recovery_context"] = application_context
        if mixed:
            authorization = application_context.authorization(acceptance)
            owner.write("forward-caller-authorization.json", authorization)
        run = Controller(http, probe, owner, candidate_image=image, rescue_expired_v2=rescue_expired_v2,
                         application_context=application_context)
        if application_context is not None:
            application_context.observe()
        caller_mode = ({"caller_serving_validator": application_context.serving}
                       if application_context is not None else {})
        if rescue_expired_v2:
            verify_guarded_api(run, probe)
        captured = {}
        prior_image = None
        prior_policy = None
        prior_expired = False
        expired_source = None
        for name in SERVICES:
            value = run.service(name)
            run.ready(name, value, uid=probe.SERVICE_UID if name == WORKER else None)
            run.observed[name] = value
            env = environment(value["template"])
            if name == WORKER:
                prior_image = value["template"]["containers"][0]["image"]
                if prior_image != probe.BASE_IMAGE and rescue_expired_v2:
                    probe.verify_expired_current_v2_for_retirement(prior_image, value)
                prior_policy = probe.policy_for_serving(value, prior_image)
                need(prior_policy != source_v5.POLICY_SHA256 or probe.POLICY == source_v5.POLICY_SHA256 or patched_engine,
                     "document_transition_worker_profile_changed")
                if patched_engine:
                    need(prior_policy == source_v5.POLICY_SHA256,
                         "document_transition_patched_engine_parent_refused")
                    expired_source = application_context.probe.verify_expired_current_source_predecessor(prior_image, value)
                    need(type(expired_source) is recovery.ExpiredV5Predecessor
                         and expired_source.contract_version == 5 and expired_source.required_case_count == 17
                         and expired_source.policy_sha256 == prior_policy,
                         "document_transition_patched_engine_parent_refused")
                    owner.write("expired-source-predecessor.json", expired_source.report())
                elif definitions_v5:
                    need(prior_policy == source_v5.POLICY_SHA256 and build.get("fixed_renderer_base") == prior_image,
                         "document_transition_v5_definitions_parent_changed")
                    if expired_v5:
                        parent = application_context.probe.verify_expired_current_source_predecessor(prior_image, value)
                        need(type(parent) is recovery.ExpiredV5Predecessor and parent.contract_version == 5
                             and parent.required_case_count == 17 and parent.policy_sha256 == prior_policy,
                             "document_transition_v5_definitions_parent_changed")
                        expired_source = parent
                        owner.write("expired-source-predecessor.json", parent.report())
                    else:
                        parent = probe.verify_current_successor(prior_image, value)
                        require_current_acceptance(parent, prior_image, probe)
                    need(parent.source_sha256 == build.get("source_sha256"),
                         "document_transition_v5_definitions_parent_changed")
                elif recover_expired_source:
                    need((upgrade_expired_source and prior_policy == source_v4.POLICY_SHA256)
                         or (build.get("kind") == source_v4.DEFINITIONS_KIND
                             and build.get("fixed_renderer_base") == prior_image),
                         "document_transition_expired_source_parent_changed")
                    expired_source = probe.verify_expired_current_source_predecessor(prior_image, value)
                    if upgrade_expired_source:
                        from infra.gcp.document_source_release import (
                            ExpiredSourcePredecessor,
                        )

                        need(type(expired_source) is ExpiredSourcePredecessor
                             and expired_source.contract_version == 4 and expired_source.policy_sha256 == prior_policy,
                             "document_transition_expired_source_parent_changed")
                    owner.write("expired-source-predecessor.json", expired_source.report())
                elif prior_image != probe.BASE_IMAGE and not rescue_expired_v2:
                    try:
                        probe.verify_current_successor(prior_image, value)
                    except probe.NativeProofDenied as error:
                        need(retire_expired_v2 and str(error) == "document_native_definitions_expired"
                             and prior_policy == "d3baf46026934f48b8def219b48d348d7b03bc3b4d0cb713a6f222c7299df7f2"
                             and probe.POLICY == "8ed5f38142d88d88883129681953e939e79157e8b92e3efc516920d2e4409c9f",
                             "document_transition_expired_predecessor_refused")
                        prior_expired = True
            else:
                if patched_engine:
                    application_context.require_closed_preimage(name, value)
                    need(patched.caller_admission_closed(name, value),
                         "document_transition_patched_engine_new_admission_open")
                need(env.get("DOCUMENT_WORKER_IMAGE_DIGEST") == {"name": "DOCUMENT_WORKER_IMAGE_DIGEST", "value": prior_image},
                     "document_transition_existing_mixed_pins_reconcile_only")
                captured[name] = {key: copy.deepcopy(env.get(key)) for key in PAUSE[name]}
                need(all(row is None or set(row) == {"name", "value"} and row["value"] in {"true", "false"}
                         for row in captured[name].values()), "document_transition_admission_flag_unverified")
        need(type(prior_image) is str and prior_image != image,
             "document_transition_already_current_reconcile_only")
        assert isinstance(prior_image, str)
        need(not retire_expired_v2 or prior_expired, "document_transition_recovery_requires_expired_v2")
        need(not rescue_expired_v2 or prior_image != probe.BASE_IMAGE and prior_policy == probe.POLICY,
             "document_transition_rescue_v2_predecessor_required")
        if rescue_expired_v2:
            verify_rescue_caller_pins(run, probe, prior_image)
        else:
            probe.verify_caller_pins(run, prior_image, policy_sha256=prior_policy, **caller_mode)
        owner.write("captured-flags.json", captured)
        # No claim of quiescence: old in-flight callers can finish or safely503.
        for name in CALLERS:
            template = mutate_template(run.observed[name], name, "close", build["nonce"], image, {}, captured[name], **caller_identity)
            run.patch(name, "close", template, acceptance=acceptance)
        if recover_expired_source:
            need(expired_source is not None and all(run.service(name) == run.observed[name]
                 and (patched.caller_admission_closed(name, run.observed[name]) if patched_engine
                      else all(environment(run.observed[name]["template"])[key] == {"name": key, "value": "false"}
                               for key in PAUSE[name])) for name in CALLERS)
                 and run.service(WORKER) == run.observed[WORKER],
                 "document_transition_expired_source_predecessor_changed")
            assert expired_source is not None
            expired_reader = (application_context.probe.verify_expired_current_source_predecessor if expired_v5 or patched_engine
                              else probe.verify_expired_current_source_predecessor)
            need(expired_reader(prior_image, run.observed[WORKER]).report()
                 == expired_source.report(), "document_transition_expired_source_predecessor_changed")
        if prior_expired:
            need(all(run.service(name) == run.observed[name]
                     and all(environment(run.observed[name]["template"])[key] == {"name": key, "value": "false"}
                             for key in PAUSE[name]) for name in CALLERS),
                 "document_transition_expired_predecessor_admission_open")
            need(run.service(WORKER) == run.observed[WORKER],
                 "document_transition_expired_predecessor_worker_changed")
            probe.verify_expired_current_v2_for_retirement(prior_image, run.observed[WORKER])
            probe.verify_caller_pins(run, prior_image, policy_sha256=prior_policy, **caller_mode)
            owner.write("expired-v2-retirement-only.json", {"image": prior_image,
                "candidate_image": image, "all_three_callers_closed": True,
                "serving_authority": False, "automatic_replay": False})
        acceptance = probe.verify_successor(image, build, native_journal)
        require_current_acceptance(acceptance, image, probe)
        labels = dict(zip(LABELS, (build["build_id"], build["nonce"], acceptance.job_name.rsplit("/", 1)[-1]), strict=True))
        worker_context = {"recovery_context": application_context} if patched_engine else {}
        run.patch(WORKER, "worker", mutate_template(run.observed[WORKER], WORKER, "worker", build["nonce"], image, {}, {},
            worker_policy_sha256=acceptance.policy_sha256, **worker_context), acceptance=acceptance, labels=labels)
        probe.verify_current_successor(image, run.observed[WORKER])
        pins = dict(zip(PINS, (image, acceptance.policy_sha256, acceptance.renderer_version,
                               acceptance.font_manifest_sha256), strict=True))
        for name in CALLERS:
            template = mutate_template(run.observed[name], name, "pins", build["nonce"], image, pins, captured[name], **caller_identity)
            run.patch(name, "pins", template, acceptance=acceptance)
        probe.verify_caller_pins(run, image, **caller_mode)
        probe.verify_current_successor(image, run.observed[WORKER])
        if rescue_expired_v2:
            # The old API was closed before this transition. Reopen its
            # guarded route only after the new worker and all caller pins are
            # natively proven. The captured original remains in the journal.
            owner.write("rescue-admission-intent.json", {"api_release": GUARDED_API_RELEASE,
                "worker_image": image, "native_acceptance_sha256": sha(asdict(acceptance)),
                "resume_direct_upload_enabled": True, "automatic_replay": False})
            captured = copy.deepcopy(captured)
            captured[CALLERS[0]]["RESUME_DIRECT_UPLOAD_ENABLED"] = {
                "name": "RESUME_DIRECT_UPLOAD_ENABLED", "value": "true"}
        if expired_v5 or patched_engine:
            captured = (patched.final_captured_flags(captured) if patched_engine else
                        {name: {key: {"name": key, "value": "false"} for key in PAUSE[name]} for name in CALLERS})
            owner.write("patched-engine-admission-kept-closed.json" if patched_engine else
                        "expired-v5-admission-kept-closed.json", {"flags": captured,
                "reason": "fresh_policy_and_application_release_required_before_reopening",
                "processing_authorized": False, "automatic_replay": False})
        for name in CALLERS:
            template = mutate_template(run.observed[name], name, "open", build["nonce"], image, {}, captured[name], **caller_identity)
            run.patch(name, "open", template, acceptance=acceptance)
        probe.verify_caller_pins(run, image, **caller_mode)
        probe.verify_current_successor(image, run.observed[WORKER])
        need(all(run.service(name) == run.observed[name] for name in SERVICES),
             "document_transition_final_join_changed")
        result = {"status": "document_refresh_serving", "image": image, "prior_image": prior_image,
                  "native_acceptance_sha256": sha(asdict(acceptance)), "all_three_caller_pins_verified": True,
                  "admission_restored": True, "synchronous_callers_drained": False,
                  "current_native_proof_retained": True, "automatic_replay": False}
        if expired_v5 or patched_engine:
            result.update(status="expired_v5_scanner_refreshed_admission_closed", admission_restored=False,
                          recovery_admission_kept_closed=True)
        if patched_engine:
            need(all(patched.caller_admission_closed(name, run.observed[name]) for name in CALLERS),
                 "document_transition_patched_engine_new_admission_open")
            result.update(status="patched_engine_qualified_admission_closed", engine_version=engine.ENGINE_VERSION,
                          new_admission_closed=True, saved_source_capability_preserved=True)
        if rescue_expired_v2:
            result["expired_v2_rescued"] = True
        if mixed:
            owner.write("forward-caller-authorization-final.json", application_context.authorization(acceptance))
        owner.write("complete.json", result)
        return result
    finally:
        owner.close()


def resume_failed_rescue(image: str, build: dict[str, Any], native_journal: Path, journal: Path,
                         *, source_journal_tree_sha256: str, http: Any, probe: Any) -> dict[str, Any]:
    """Continue only the exact failed rescue after reading back its three closes.

    The first run acknowledged the coordinator close but timed out before its
    Ready revision appeared. A downloaded copy of its immutable artifact is the
    only journal this path accepts. No Build, Job, or prior PATCH is sent again.
    """
    need(image == RESCUE_IMAGE and build.get("build_id") == RESCUE_BUILD_ID
         and build.get("nonce") == RESCUE_NONCE
         and source_journal_tree_sha256 == RESCUE_JOURNAL_TREE_SHA256,
         "document_transition_rescue_candidate_changed")
    owner = Journal.resume_failed_rescue(journal)
    try:
        acceptance = probe.verify_successor(image, build, native_journal)
        require_current_acceptance(acceptance, image, probe)
        need(owner.read("native-acceptance.json") == asdict(acceptance),
             "document_transition_rescue_acceptance_changed")
        captured = owner.read("captured-flags.json")
        need(type(captured) is dict and set(captured) == set(CALLERS),
             "document_transition_rescue_flags_changed")
        for name in CALLERS:
            need(type(captured[name]) is dict and set(captured[name]) == set(PAUSE[name]),
                 "document_transition_rescue_flags_changed")
            for key, row in captured[name].items():
                need(row is None or type(row) is dict and row == {"name": key, "value": row.get("value")}
                     and row["value"] in {"true", "false"},
                     "document_transition_rescue_flags_changed")
        need(captured[CALLERS[0]]["RESUME_DIRECT_UPLOAD_ENABLED"] == {
                 "name": "RESUME_DIRECT_UPLOAD_ENABLED", "value": "false"},
             "document_transition_rescue_upload_preimage_changed")
        run = Controller(http, probe, owner, seconds=4200,
                         candidate_image=image, rescue_expired_v2=True)
        worker = run.service(WORKER)
        run.ready(WORKER, worker, uid=probe.SERVICE_UID)
        prior_image = worker["template"]["containers"][0]["image"]
        need(prior_image != image and prior_image != probe.BASE_IMAGE
             and probe.policy_for_serving(worker, prior_image) == probe.POLICY,
             "document_transition_rescue_predecessor_changed")
        probe.verify_expired_current_v2_for_retirement(prior_image, worker)
        run.observed[WORKER] = worker
        for name in CALLERS:
            marker = "close." + name
            started, ack = owner.read(marker + ".started.json"), owner.read(marker + ".acknowledged.json")
            need(type(started) is dict and set(started) == {
                     "service_uid", "prior_generation", "request_sha256", "template_sha256", "automatic_replay"}
                 and type(ack) is dict and ack == {**started, "operation": ack.get("operation")}
                 and started["automatic_replay"] is False
                 and type(started["prior_generation"]) is str and started["prior_generation"].isdigit()
                 and type(started["template_sha256"]) is str
                 and re.fullmatch(r"[a-f0-9]{64}", started["template_sha256"])
                 and type(started["request_sha256"]) is str
                 and re.fullmatch(r"[a-f0-9]{64}", started["request_sha256"])
                 and type(ack["operation"]) is str and OPERATION.fullmatch(ack["operation"]),
                 "document_transition_rescue_close_journal_changed")
            operation = checked_json(http, "GET", ack["operation"])
            need(operation.get("name") == ack["operation"] and operation.get("done") is True
                 and "error" not in operation,
                 "document_transition_rescue_close_operation_unresolved")
            current = run.service(name)
            run.ready(name, current, uid=started["service_uid"])
            revised = copy.deepcopy(current["template"])
            revised["revision"] = revised["revision"].rsplit("/", 1)[-1]
            expected_revision = name + "-d-" + RESCUE_NONCE[:12] + "-close"
            revision = PARENT + "/services/" + name + "/revisions/" + expected_revision
            response = operation.get("response")
            need(type(response) is dict and response.get("name") == current["name"]
                 and response.get("uid") == current["uid"]
                 and str(response.get("generation")) == str(current["generation"])
                 and str(current["generation"]) == str(int(started["prior_generation"]) + 1)
                 and current.get("latestReadyRevision") == revision
                 and current.get("latestCreatedRevision") == revision
                 and sha(revised) == started["template_sha256"],
                 "document_transition_rescue_close_readback_changed")
            env = environment(current["template"])
            need(env.get("DOCUMENT_WORKER_IMAGE_DIGEST") == {
                     "name": "DOCUMENT_WORKER_IMAGE_DIGEST", "value": prior_image}
                 and all(env.get(key) == {"name": key, "value": "false"} for key in PAUSE[name]),
                 "document_transition_rescue_close_admission_changed")
            if name == CALLERS[0]:
                need(current["template"]["containers"][0]["image"] == GUARDED_API_IMAGE
                     and env.get("APP_RELEASE") == {"name": "APP_RELEASE", "value": GUARDED_API_RELEASE},
                     "document_transition_rescue_guarded_api_changed")
            verified_name = marker + ".verified.json"
            expected = {**ack, "revision": revision, "generation": str(current["generation"])}
            if (owner.path / verified_name).exists():
                need(owner.read(verified_name) == expected,
                     "document_transition_rescue_close_verification_changed")
            else:
                owner.write(verified_name, expected)
            run.observed[name] = current
        probe.verify_caller_pins(run, prior_image, policy_sha256=probe.POLICY)
        # All previous mutation markers are now accounted for. The original
        # artifact has no worker/pins/open markers, and this exclusive copy has
        # not sent those actions. A subsequent timeout needs a new exact review.
        labels = dict(zip(LABELS, (build["build_id"], build["nonce"],
                                   acceptance.job_name.rsplit("/", 1)[-1]), strict=True))
        template = mutate_template(worker, WORKER, "worker", build["nonce"], image, {}, {},
                                   worker_policy_sha256=acceptance.policy_sha256)
        claim_failed_rescue(http, owner, build, acceptance, run.observed, template)
        run.patch(WORKER, "worker", template, acceptance=acceptance, labels=labels)
        probe.verify_current_successor(image, run.observed[WORKER])
        pins = dict(zip(PINS, (image, acceptance.policy_sha256, acceptance.renderer_version,
                               acceptance.font_manifest_sha256), strict=True))
        for name in CALLERS:
            template = mutate_template(run.observed[name], name, "pins", build["nonce"], image, pins,
                                       captured[name])
            run.patch(name, "pins", template, acceptance=acceptance)
        probe.verify_caller_pins(run, image)
        probe.verify_current_successor(image, run.observed[WORKER])
        owner.write("rescue-admission-intent.json", {"api_release": GUARDED_API_RELEASE,
            "worker_image": image, "native_acceptance_sha256": sha(asdict(acceptance)),
            "resume_direct_upload_enabled": True, "automatic_replay": False})
        captured = copy.deepcopy(captured)
        captured[CALLERS[0]]["RESUME_DIRECT_UPLOAD_ENABLED"] = {
            "name": "RESUME_DIRECT_UPLOAD_ENABLED", "value": "true"}
        for name in CALLERS:
            template = mutate_template(run.observed[name], name, "open", build["nonce"], image, {}, captured[name])
            run.patch(name, "open", template, acceptance=acceptance)
        probe.verify_caller_pins(run, image)
        probe.verify_current_successor(image, run.observed[WORKER])
        need(all(run.service(name) == run.observed[name] for name in SERVICES),
             "document_transition_final_join_changed")
        result = {"status": "document_refresh_serving", "image": image, "prior_image": prior_image,
                  "native_acceptance_sha256": sha(asdict(acceptance)), "all_three_caller_pins_verified": True,
                  "admission_restored": True, "synchronous_callers_drained": False,
                  "current_native_proof_retained": True, "expired_v2_rescued": True,
                  "retired_prior_job": False, "automatic_replay": False}
        owner.write("complete.json", result)
        return result
    finally:
        owner.close()


def reconcile(journal: Path, *, http: Any) -> dict[str, Any]:
    """Read the EXACT retained handles. Never PATCH, restore flags, or start a new run."""
    info = journal.lstat()
    need(journal.is_absolute() and journal.resolve() == journal and stat.S_ISDIR(info.st_mode)
         and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
         "document_transition_private_journal_required")
    rows = []
    for path in sorted(journal.glob("*.acknowledged.json")):
        status = path.lstat()
        need(stat.S_ISREG(status.st_mode) and status.st_nlink == 1 and status.st_uid == os.getuid()
             and stat.S_IMODE(status.st_mode) == 0o600 and status.st_size <= 65536,
             "document_transition_journal_unverified")
        ack = json.loads(path.read_bytes())
        name = ack.get("operation")
        need(type(name) is str and OPERATION.fullmatch(name), "document_transition_handle_refused")
        value = checked_json(http, "GET", name)
        need(value.get("name") == name, "document_transition_handle_changed")
        rows.append({"operation": name, "done": value.get("done", False) is True,
                     "error_present": "error" in value})
    return {"status": "read_only_reconciliation", "operations": rows,
            "unknown_without_ack": len(list(journal.glob("*.started.json"))) - len(rows),
            "writes": 0, "replay_authorized": False}
