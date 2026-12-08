"""Closed new R02 proof data; never processing/funding or old-receipt authority."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from evaluation.native_acquisition_v2 import engine as old

FAMILY = "hirewiz_schema27_app_r02_v1"
APP_SHA256 = "8fc5d7a70aa028bd0d93d73be50b5554226b9580a022658bcb971af4f298ffb1"
APP_FILES = 316
POLICY = "824d31150da47d5f058aaa289aea8479d185cc617ce7d0e6916aaaae8e52bad3"
HASH = r"[a-f0-9]{64}"
RUNNER_REPOSITORY = "us-central1-docker.pkg.dev/ai-resume-parser-482412/cloud-run-source-deploy/hirewiz"
SEMANTIC_ENTRY = "backend/scripts/native_acquisition_job.py"
SEMANTIC_SHA256 = "8eef532ef4d4978e9dda000e47ee694b43b55e16a168f93f9c7da724ea9b8740"
TRANSPORT_ENTRY = "backend/evaluation/development40_transport_v2.py"
CHANNEL_SHA256 = "89b65c3c3fb874368f28702f0048c19a3bbeccc7ab910dd12bc35a593225864e"
LOCK_VERSION = "native-development-r02-review-lock-v1"
ORIGIN_VERSION = "development40-r02-native-origin-v1"

class QualifiedRunner(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    schema_version: Literal["development40-r02-qualified-runner-v1"]
    repository: Literal["https://github.com/Harshil4442/ai-resume-copilot.git"]
    release: str = Field(pattern=r"^[a-f0-9]{40}$")
    git_tree: str = Field(pattern=r"^[a-f0-9]{40}$")
    ci_run_id: int = Field(gt=0)
    build_id: str = Field(pattern=r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")
    image: str = Field(pattern="^" + re.escape(RUNNER_REPOSITORY) + r"@sha256:" + HASH + "$")
    qualification_sha256: str = Field(pattern="^" + HASH + "$")
    app_compatibility_sha256: str = Field(pattern="^" + HASH + "$")
    app_sha256: Literal["8fc5d7a70aa028bd0d93d73be50b5554226b9580a022658bcb971af4f298ffb1"]
    app_files: Literal[316]
    entry_path: Literal["backend/evaluation/development40_transport_v2.py"]
    entry_sha256: str = Field(pattern="^" + HASH + "$")
    semantic_entry_path: Literal["backend/scripts/native_acquisition_job.py"]
    semantic_entry_sha256: Literal["8eef532ef4d4978e9dda000e47ee694b43b55e16a168f93f9c7da724ea9b8740"]
    channel_sha256: Literal["89b65c3c3fb874368f28702f0048c19a3bbeccc7ab910dd12bc35a593225864e"]
    runtime_dependencies_sha256: str = Field(pattern="^" + HASH + "$")
    component_sha256: str = Field(pattern="^" + HASH + "$")
    observed_at: datetime
    ci_metadata_sha256: str = Field(pattern="^" + HASH + "$")
    build_metadata_sha256: str = Field(pattern="^" + HASH + "$")
    application_family: Literal["hirewiz_schema27_app_r02_v1"]
    identity_profile_sha256: str = Field(pattern="^" + HASH + "$")
    inspector_acceptance_sha256: str = Field(pattern="^" + HASH + "$")

    @model_validator(mode="after")
    def aware(self):
        old.need(self.observed_at.tzinfo is not None, "r02_runner_receipt_time")
        return self


class WorkerAcceptance(old.Closed):
    schema_version: Literal["r02-patched-worker-acceptance-v1"]
    source_commit: str = Field(pattern=r"^[a-f0-9]{40}$")
    qualification_sha256: str = Field(pattern="^" + HASH + "$")
    engine_version: Literal["1.4.7"]
    image: str = Field(pattern=r"^us-central1-docker\.pkg\.dev/ai-resume-parser-482412/cloud-run-source-deploy/hirewiz-document-inspector@sha256:[a-f0-9]{64}$")
    build_id: str
    build_resource: str
    source_archive_sha256: str = Field(pattern="^" + HASH + "$")
    refresh_dockerfile_sha256: str = Field(pattern="^" + HASH + "$")
    source_sha256: dict[str, str]
    job_name: str
    job_uid: str
    execution_name: str
    execution_uid: str
    probe_sha256: str = Field(pattern="^" + HASH + "$")
    receipt_sha256: str = Field(pattern="^" + HASH + "$")
    policy_sha256: Literal["824d31150da47d5f058aaa289aea8479d185cc617ce7d0e6916aaaae8e52bad3"]
    font_manifest_sha256: str = Field(pattern="^" + HASH + "$")
    renderer_version: str
    definition_expires_at: datetime
    contract_version: Literal[5]
    required_case_count: Literal[17]

    @model_validator(mode="after")
    def identities(self):
        old.need(self.definition_expires_at.tzinfo is not None and bool(self.source_sha256)
                 and all(len(k) > 0 and re.fullmatch(HASH, v) for k, v in self.source_sha256.items()),
                 "r02_worker_identity")
        return self


class NativeDevelopmentTransportLock(old.Closed):
    """Separate successor; original lock-v2 and V1 receipts are never rewritten."""
    schema_version: Literal["native-development-r02-review-lock-v1"]
    purpose: Literal["reviewed_native_development_inputs_before_held_out_capture"]
    state: Literal["locked_before_held_out_native_capture"]
    manifest_sha256: str
    corpus_sha256: str
    protocol_sha256: str
    rubric_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviewed_by: str = Field(min_length=1, max_length=160)
    reviewed_at: datetime
    locked_at: datetime
    native_directory: str = Field(pattern="^" + old.PATH + "$", max_length=256)
    journal_directory: str = Field(pattern="^" + old.PATH + "$", max_length=256)
    review_directory: str = Field(pattern="^" + old.PATH + "$", max_length=256)
    authorization_directory: str = Field(pattern="^" + old.PATH + "$", max_length=256)
    channel_directory: str = Field(pattern="^" + old.PATH + "$", max_length=256)
    origin_directory: str = Field(pattern="^" + old.PATH + "$", max_length=256)
    development_authorization: old.Artifact
    development_plan: old.Artifact
    capture_registry: old.Artifact
    validation_map: old.Artifact
    review_evidence: old.Artifact
    runner_receipt: old.Artifact
    ci_metadata: old.Artifact
    build_metadata: old.Artifact
    channel_binding: old.RetainedObject
    transport_origin: old.TransportOriginFiles
    definitions_bridge: Literal[None] = None
    files: list[old.TransportEvidenceFile] = Field(min_length=1, max_length=old.MAX_AUTHORITY_FILES)

    worker_acceptance: old.Artifact
    identity_profile: old.Artifact

    @model_validator(mode="after")
    def finite(self) -> NativeDevelopmentTransportLock:
        old.need((self.manifest_sha256, self.corpus_sha256, self.protocol_sha256)
             == (old.inputs.MANIFEST_SHA, old.inputs.CORPUS_SHA, old.inputs.PROTOCOL_SHA), "lock_packet")
        old.need(all(t.tzinfo is not None for t in (self.reviewed_at, self.locked_at))
             and self.reviewed_at <= self.locked_at, "lock_time")
        paths = [row.path for row in self.files]
        old.need(len(paths) == len(set(paths)), "duplicate_lock_file")
        counts = Counter(row.kind for row in self.files)
        old.need(all(count <= old.AUTHORITY_KINDS[kind][0] for kind, count in counts.items()), "lock_kind_count")
        directories = (self.native_directory, self.journal_directory, self.review_directory,
                       self.authorization_directory, self.channel_directory, self.origin_directory)
        old.need(len(set(directories)) == 6 and not any(a.startswith(b + "/")
             for a in directories for b in directories if a != b), "lock_directories")
        origin = self.transport_origin
        refs = [origin.source_verification, *origin.jobs]
        old.need(len({row.artifact.path for row in refs}) == 10
             and len({row.reference.name for row in refs}) == 10
             and all(row.artifact.path == self.origin_directory + "/" + row.reference.name
                 and row.artifact.sha256 == row.reference.sha256 for row in refs), "transport_origin_inventory")
        expected = {row.artifact.path: (row.artifact.sha256,
            "transport_origin" if index == 0 else "transport_job") for index, row in enumerate(refs)}
        old.need({row.path: (row.sha256, row.kind) for row in self.files if row.kind in old.TRANSPORT_ORIGIN_KINDS}
             == expected, "transport_origin_inventory")
        return self


class TransportOriginRecord(old.Closed):
    """Retained source/native correlation, not a fresh external verification."""
    schema_version: Literal["development40-r02-native-origin-v1"]
    runner_receipt_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    runner_source: old.TransportSourceObservation
    controller_release: str = Field(pattern=r"^[a-f0-9]{40}$")
    controller_source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    controller_ci_run_id: int = Field(strict=True, gt=0)
    controller_ci_metadata_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    controller_ci_metadata: dict[str, Any]
    source_verified_at: datetime
    native_verified_at: datetime
    verification: old.TransportSourceVerification
    batches: list[old.TransportBatchOrigin] = Field(min_length=9, max_length=9)

    @model_validator(mode="after")
    def finite(self) -> TransportOriginRecord:
        old.need(all(t.tzinfo is not None for t in (self.source_verified_at, self.native_verified_at))
             and self.source_verified_at <= self.native_verified_at, "transport_origin_time")
        old.need([row.batch_index for row in self.batches] == list(range(9))
             and all(row.captured_at.tzinfo is not None for row in self.batches), "transport_origin_batches")
        old.need(len({row.job.artifact.path for row in self.batches}) == 9
             and len({row.job_uid for row in self.batches}) == 9
             and len({row.resource_plan.job_name for row in self.batches}) == 9,
             "transport_origin_job_alias")
        return self


class HeldOutQualifiedRunner(old.Closed):
    schema_version: Literal["held-out-r02-qualified-runner-v1"]
    repository: Literal["https://github.com/Harshil4442/ai-resume-copilot.git"]
    application_family: Literal["hirewiz_schema27_app_r02_v1"]
    release: str = Field(pattern=r"^[a-f0-9]{40}$")
    git_tree: str = Field(pattern=r"^[a-f0-9]{40}$")
    qualification_sha256: str = Field(pattern="^" + HASH + "$")
    app_compatibility_sha256: str = Field(pattern="^" + HASH + "$")
    app_sha256: Literal["8fc5d7a70aa028bd0d93d73be50b5554226b9580a022658bcb971af4f298ffb1"]
    app_files: Literal[316]
    entry_path: Literal["backend/evaluation/native80_r02_v1/job.py"]
    entry_sha256: str = Field(pattern="^" + HASH + "$")
    runtime_dependencies_sha256: str = Field(pattern="^" + HASH + "$")
    proof_inputs_sha256: str = Field(pattern="^" + HASH + "$")
    component_sha256: str = Field(pattern="^" + HASH + "$")
    image: str = Field(pattern="^" + RUNNER_REPOSITORY.replace(".", r"\.") + r"@sha256:[a-f0-9]{64}$")
    ci_run_id: int = Field(strict=True, gt=0)
    build_id: str = Field(pattern=r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")
    observed_at: datetime
    ci_metadata_sha256: str = Field(pattern="^" + HASH + "$")
    build_metadata_sha256: str = Field(pattern="^" + HASH + "$")
    identity_profile_sha256: str = Field(pattern="^" + HASH + "$")
    inspector_acceptance_sha256: str = Field(pattern="^" + HASH + "$")

    @model_validator(mode="after")
    def aware(self):
        old.need(self.observed_at.tzinfo is not None, "r02_held_out_receipt_time")
        return self
