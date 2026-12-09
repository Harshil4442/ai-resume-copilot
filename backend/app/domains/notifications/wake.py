"""Default-off, pre-admission wake for security link email.

A fresh named-task acknowledgement precedes the funded SQL admission. An
uncertain create (including AlreadyExists) never authorizes that admission.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from google.api_core.exceptions import GoogleAPICallError
from google.auth.exceptions import GoogleAuthError
from google.cloud import tasks_v2
from sqlalchemy.orm import Session

from ...models import AdminAuditEvent
from ..common import as_utc, utcnow
from .service import SecurityEmailRetry, retry_security_email

QUEUE = "hirewiz-security-mail-wake"
PATH = "/internal/security-mail/wake"
RPC_TIMEOUT_SECONDS = 2.0
WAKE_DELAY = timedelta(seconds=30)
DISPATCH_DEADLINE = timedelta(seconds=60)
MAX_LIFETIME = timedelta(minutes=15)
ACK_ACTION = "security_mail_wake_acknowledged_v1"
ACK_VERSION = "security-mail-precommit-wake-v1"


class LinkWakeUnavailable(RuntimeError):
    """No fresh task acknowledgement; no SQL link admission is permitted."""


@dataclass(frozen=True)
class LinkWakeProof:
    notification_id: str
    expires_at_ms: int
    task_name: str
    acknowledged_at_ms: int


def enabled() -> bool:
    return os.getenv("SECURITY_MAIL_TASK_WAKE_ENABLED", "false") == "true"


def _target() -> tuple[str, str] | None:
    project = os.getenv("GOOGLE_CLOUD_PROJECT", "")
    location = os.getenv("SECURITY_MAIL_TASK_LOCATION", "")
    queue = os.getenv("SECURITY_MAIL_TASK_QUEUE", "")
    origin = os.getenv("SECURITY_MAIL_WORKER_AUDIENCE", "")
    if (
        not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project)
        or not re.fullmatch(r"[a-z]+-[a-z]+[1-9][0-9]*", location)
        or queue != QUEUE
        or "---" in origin
        or not re.fullmatch(
            r"https://hirewiz-security-mail-worker-[a-z0-9-]+(?:\.[a-z]+-[a-z]+[1-9][0-9]*)?\.run\.app", origin
        )
    ):
        return None
    return f"projects/{project}/locations/{location}/queues/{queue}", origin


def _task_name(parent: str, notification_id: str) -> str:
    return f"{parent}/tasks/security-mail-{notification_id}"


def _confirm(parent: str, origin: str, notification_id: str, scheduled: datetime, expires: datetime) -> bool:
    # Queue-level OIDC binds its distinct invoker to the private receiver. No
    # task-level identity means the publisher does not need invoker actAs.
    expiry_ms = int(expires.timestamp() * 1000)
    task = tasks_v2.Task(
        name=_task_name(parent, notification_id),
        http_request=tasks_v2.HttpRequest(
            http_method=tasks_v2.HttpMethod.POST, url=f"{origin}{PATH}/{notification_id}/{expiry_ms}",
        ),
        schedule_time=scheduled,
        dispatch_deadline=DISPATCH_DEADLINE,
    )
    try:
        with tasks_v2.CloudTasksClient() as client:
            created = client.create_task(
                request=tasks_v2.CreateTaskRequest(parent=parent, task=task, response_view=tasks_v2.Task.View.BASIC),
                retry=None, timeout=RPC_TIMEOUT_SECONDS,
            )
    except (GoogleAPICallError, GoogleAuthError):
        # AlreadyExists can describe a deleted name or an ACK lost by another
        # attempt. Neither proves that this exact live task was acknowledged.
        return False
    return created.name == task.name and utcnow() < expires


def acknowledge_link_wake(db: Session, notification_id: str, expires_at: datetime, *, user_id: int | None = None) -> LinkWakeProof | None:
    """Create once, outside SQL; only a fresh ACK can precede link admission."""
    if not enabled():
        return None
    if (re.fullmatch(r"ntf_[a-f0-9]{32}", notification_id) is None or db.in_transaction()
            or expires_at.utcoffset() is None):
        raise LinkWakeUnavailable()
    now, expires = utcnow(), as_utc(expires_at)
    target = _target()
    if target is None or not now + WAKE_DELAY < expires <= now + MAX_LIFETIME:
        raise LinkWakeUnavailable()
    from .wake_budget import WakeFundingUnavailable, reserve_wake_work
    try:
        if user_id is None:
            raise WakeFundingUnavailable()
        reserve_wake_work(db, user_id=user_id, notification_id=notification_id, expires_at=expires,
            task_name=_task_name(target[0], notification_id), worker_origin=target[1])
    except WakeFundingUnavailable:
        raise LinkWakeUnavailable() from None
    # The funding commit must be acknowledged before crossing this boundary.
    # No token/outbox has been accepted yet; a stranded hold is safe to retain.
    if db.in_transaction():
        raise LinkWakeUnavailable()
    now = utcnow()
    if now + WAKE_DELAY >= expires:
        raise LinkWakeUnavailable()
    from .wake_budget import claim_create_call, finish_create_call
    expiry_ms = int(expires.timestamp() * 1000)
    if not claim_create_call(db, notification_id, expiry_ms):
        raise LinkWakeUnavailable()
    try:
        confirmed = _confirm(*target, notification_id, now + WAKE_DELAY, expires)
    except Exception:  # noqa: BLE001 -- no provider detail or uncertain admission.
        confirmed = False
    if not finish_create_call(db, notification_id, expiry_ms, acknowledged=confirmed):
        raise LinkWakeUnavailable()
    acknowledged = int(utcnow().timestamp() * 1000)
    if not confirmed or acknowledged >= expiry_ms:
        raise LinkWakeUnavailable()
    return LinkWakeProof(notification_id, expiry_ms, _task_name(target[0], notification_id), acknowledged)


def _proof_id(notification_id: str) -> str:
    return "mailwake_" + notification_id.removeprefix("ntf_")


def _valid_proof(proof: LinkWakeProof, notification_id: str, expires_at_ms: int) -> bool:
    return (proof.notification_id == notification_id and proof.expires_at_ms == expires_at_ms
        and type(proof.acknowledged_at_ms) is int and 0 < proof.acknowledged_at_ms < expires_at_ms
        and re.fullmatch(
            r"projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/locations/[a-z]+-[a-z]+[1-9][0-9]*/queues/"
            + QUEUE + r"/tasks/security-mail-" + re.escape(notification_id), proof.task_name
        ) is not None)


def record_link_wake(db: Session, proof: LinkWakeProof | None, notification_id: str, expires_at: datetime) -> None:
    """Caller commits this non-sensitive receipt with the funded token/outbox."""
    if proof is None:
        return
    expiry_ms = int(as_utc(expires_at).timestamp() * 1000)
    from ..free_core.models import FreeCoreReservation
    from .wake_budget import _funding_id, frozen, funded_wake_work
    db.query(FreeCoreReservation).filter_by(id=_funding_id(notification_id)).with_for_update().one_or_none()
    current = int(utcnow().timestamp() * 1000)
    if (frozen(db, notification_id) or not _valid_proof(proof, notification_id, expiry_ms) or not proof.acknowledged_at_ms <= current < expiry_ms
            or not funded_wake_work(db, notification_id, expiry_ms, task_name=proof.task_name)):
        raise LinkWakeUnavailable()
    db.add(AdminAuditEvent(id=_proof_id(notification_id), actor_user_id=None,
        actor_email="security-mail-wake@system.invalid", action=ACK_ACTION,
        target_type="notification_outbox", target_id=notification_id,
        reason="Fresh pre-admission security mail task acknowledgement", before_state={},
        after_state={"version": ACK_VERSION, "notification_id": notification_id,
            "task_name": proof.task_name, "expires_at_ms": expiry_ms,
            "acknowledged_at_ms": proof.acknowledged_at_ms}, created_at=utcnow()))


def acknowledged_link_wake(db: Session, notification_id: str, expires_at_ms: int) -> bool:
    row = db.get(AdminAuditEvent, _proof_id(notification_id))
    if row is None:
        return False
    value = row.after_state
    if (row.action != ACK_ACTION or row.target_type != "notification_outbox" or row.target_id != notification_id
            or row.actor_user_id is not None or type(value) is not dict
            or set(value) != {"version", "notification_id", "task_name", "expires_at_ms", "acknowledged_at_ms"}
            or value["version"] != ACK_VERSION or type(value["task_name"]) is not str
            or type(value["expires_at_ms"]) is not int):
        return False
    proof = LinkWakeProof(value["notification_id"], value["expires_at_ms"], value["task_name"], value["acknowledged_at_ms"])
    from .wake_budget import funded_wake_work
    return (_valid_proof(proof, notification_id, expires_at_ms)
        and funded_wake_work(db, notification_id, expires_at_ms, task_name=proof.task_name))


def deliver_link_with_wake(db: Session, notification_id: str) -> SecurityEmailRetry:
    # The optional wake is now acknowledged before admission. Immediate delivery
    # is still useful, but no post-commit provider publication can close a gap.
    return retry_security_email(db, notification_id)
