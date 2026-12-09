"""Pre-create shared infrastructure holds, separate from Resend send envelopes.

There is no default wake allowance. An explicit envelope must bind the current
shared funding authority. Detached holds survive failed/unknown creates, final
mail rejection, owner deletion and period rollover until measured reconciliation.
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import Field, model_validator
from sqlalchemy.orm import Session

from ...models import AdminAuditEvent, User
from ..common import as_utc, payload_fingerprint, utcnow
from ..credits import admission
from ..credits.finance import Closed
from ..free_core.models import FreeCoreReservation
from ..free_core.policy import FreeCorePolicy, current_policy
from ..free_core.service import allocation_usage

OPERATION = "security_mail_wake"
ROUTE = "security.mail.wake.v1"
ACTION = "security_mail_wake_funded_v1"
ATTEMPT_ACTION = "security_mail_wake_worker_begun_v1"
EXHAUSTED_ACTION = "security_mail_wake_exhausted_v1"
MAX_WORKER_ATTEMPTS = 64
Positive = Annotated[int, Field(strict=True, gt=0, le=10**12)]


class WakeFundingUnavailable(RuntimeError):
    pass


class WakeEnvelope(Closed):
    version: str = Field(min_length=1, max_length=120)
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    shared_policy_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    funding_period_id: str = Field(min_length=1, max_length=120)
    valid_from: datetime
    expires_at: datetime
    route_id: Literal["security.mail.wake.v1"]
    # Positive reviewed bounds include queue, receiver CPU/memory, authentication,
    # DB, log/storage and unknown/failed deliveries, including orphan tasks.
    create_minor: Positive
    receiver_attempt_minor: Positive
    retained_storage_minor: Positive
    reserved_minor: Positive
    max_create_attempts: Literal[1]
    max_worker_attempts: Literal[64]
    dispatch_deadline_seconds: Literal[60]
    max_retry_seconds: Literal[1200]
    max_notification_seconds: Literal[900]
    per_account_30_days: int = Field(strict=True, ge=1, le=100)
    cooldown_seconds: Literal[60]

    @model_validator(mode="after")
    def bounded(self):
        if (self.valid_from.tzinfo is None or self.expires_at.tzinfo is None
                or not self.valid_from < self.expires_at <= self.valid_from + timedelta(days=31)):
            raise ValueError("Wake funding requires a bounded current review")
        if self.reserved_minor < self.create_minor + self.max_worker_attempts * self.receiver_attempt_minor + self.retained_storage_minor:
            raise ValueError("Reserve the complete wake work envelope")
        return self


def _funding_id(notification_id: str) -> str:
    return "mailwakefund_" + notification_id.removeprefix("ntf_")


def _audit_id(notification_id: str) -> str:
    return "mailwakealloc_" + notification_id.removeprefix("ntf_")


def _policy(now: datetime) -> tuple[FreeCorePolicy, WakeEnvelope]:
    shared = current_policy(now=now)
    wake = WakeEnvelope.model_validate_json(os.getenv("SECURITY_MAIL_WAKE_ENVELOPE_JSON", ""))
    if (not wake.valid_from <= now < wake.expires_at
            or wake.funding_period_id != shared.funding_period_id
            or wake.shared_policy_sha256 != payload_fingerprint(shared.model_dump(mode="json"))
            or wake.route_id not in shared.execution_budgets.monthly_route_minor
            or wake.reserved_minor > shared.free_allocation_minor):
        raise WakeFundingUnavailable()
    return shared, wake


def reserve_wake_work(db: Session, *, user_id: int, notification_id: str, expires_at: datetime,
                      task_name: str, worker_origin: str) -> None:
    """Commit a new fixed-ID work hold before the one permitted create call."""
    if db.in_transaction() or type(user_id) is not int or user_id <= 0:
        raise WakeFundingUnavailable()
    try:
        owner = db.query(User.id).filter_by(id=user_id).with_for_update().one_or_none()
        if owner is None:
            raise WakeFundingUnavailable()
        admission.lock_money(db)  # Existing owner -> ordered global money locks.
        now = utcnow()  # Refresh after lock waits; never extend the link expiry.
        shared, wake = _policy(now)
        if not now < as_utc(expires_at) <= now + timedelta(seconds=wake.max_notification_seconds):
            raise WakeFundingUnavailable()
        # An old hold may already have funded an uncertain create. Never grant
        # a second create call by reusing an ID or by finding an existing task.
        if db.get(FreeCoreReservation, _funding_id(notification_id)) is not None:
            raise WakeFundingUnavailable()
        recent = db.query(FreeCoreReservation).filter(FreeCoreReservation.created_at >= now - timedelta(days=30))
        if (recent.count() >= shared.global_30_day_operations
                or recent.filter_by(user_id=user_id, operation=OPERATION).count() >= wake.per_account_30_days
                or recent.filter_by(user_id=user_id, operation=OPERATION).filter(
                    FreeCoreReservation.created_at > now - timedelta(seconds=wake.cooldown_seconds)).first() is not None
                or allocation_usage(db, funding_period_id=shared.funding_period_id) + wake.reserved_minor > shared.free_allocation_minor
                or db.query(FreeCoreReservation.id).filter(FreeCoreReservation.route_id == ROUTE,
                    FreeCoreReservation.policy_version == wake.version,
                    FreeCoreReservation.settled_minor > FreeCoreReservation.reserved_minor).first() is not None):
            raise WakeFundingUnavailable()
        admission.assert_headroom(db, user_id=user_id, route_id=ROUTE, required_minor=wake.reserved_minor,
            policy=shared.financial_policy, budgets=shared.execution_budgets, now=now, funding_kind="shared")
        db.add(FreeCoreReservation(id=_funding_id(notification_id), user_id=user_id, operation=OPERATION,
            route_id=ROUTE, policy_version=wake.version, funding_period_id=shared.funding_period_id,
            reserved_minor=wake.reserved_minor, state="reserved", created_at=now))
        db.add(AdminAuditEvent(id=_audit_id(notification_id), actor_user_id=None,
            actor_email="security-mail-wake@system.invalid", action=ACTION, target_type="notification_outbox",
            target_id=notification_id, reason="Once-only security mail wake create intent and complete work allowance",
            before_state={}, after_state={"notification_id": notification_id,
                "expires_at_ms": int(as_utc(expires_at).timestamp() * 1000),
                "reservation_id": _funding_id(notification_id), "task_name": task_name, "worker_origin": worker_origin,
                "envelope": wake.model_dump(mode="json")}, created_at=now))
        db.commit()
    except Exception:  # noqa: BLE001 -- unknown commit cannot authorize a create.
        db.rollback()
        raise WakeFundingUnavailable() from None


def funded_wake_work(db: Session, notification_id: str, expires_at_ms: int, *, task_name: str | None = None) -> bool:
    """Read the accepted immutable envelope; a later policy expiry cannot refund it."""
    audit = db.get(AdminAuditEvent, _audit_id(notification_id))
    if (audit is None or audit.action != ACTION or audit.target_type != "notification_outbox"
            or audit.target_id != notification_id or audit.actor_user_id is not None
            or type(audit.after_state) is not dict):
        return False
    value = audit.after_state
    if (set(value) != {"notification_id", "expires_at_ms", "reservation_id", "task_name", "worker_origin", "envelope"}
            or value["notification_id"] != notification_id or value["expires_at_ms"] != expires_at_ms
            or value["reservation_id"] != _funding_id(notification_id)
            or type(value["task_name"]) is not str or not value["task_name"].endswith("/tasks/security-mail-" + notification_id)
            or type(value["worker_origin"]) is not str
            or task_name is not None and value["task_name"] != task_name):
        return False
    try:
        envelope = WakeEnvelope.model_validate(value["envelope"])
    except ValueError:
        return False
    hold = db.get(FreeCoreReservation, value["reservation_id"])
    return (hold is not None and hold.operation == OPERATION and hold.route_id == ROUTE
        and hold.policy_version == envelope.version and hold.funding_period_id == envelope.funding_period_id
        and hold.reserved_minor == envelope.reserved_minor and hold.state == "reserved")



def _attempt_id(notification_id: str, ordinal: int) -> str:
    return "mailwakeatt_" + hashlib.sha256(f"{notification_id}:{ordinal}".encode()).hexdigest()[:52]


def begin_wake_attempt(db: Session, notification_id: str, expires_at_ms: int) -> Literal["admitted", "exhausted", "frozen", "unavailable"]:
    """Commit one irreversible processing attempt before touching the outbox.

    Queue delivery can duplicate or race. Lock the detached hold, keep every
    begun/unknown attempt charged, and never use provider task headers as count
    authority. Authentication/HTTP/SQL admission overhead still needs its native
    resource envelope; this guard is not a process kill or a free request claim.
    """
    if db.new or db.dirty or db.deleted:
        db.rollback()
        return "unavailable"
    try:
        hold = db.query(FreeCoreReservation).filter_by(id=_funding_id(notification_id)).with_for_update().one_or_none()
        if hold is None or not funded_wake_work(db, notification_id, expires_at_ms):
            db.rollback()
            return "unavailable"
        if frozen(db, notification_id):
            db.rollback()
            return "frozen"
        rows = db.query(AdminAuditEvent).filter_by(action=ATTEMPT_ACTION, target_id=notification_id).limit(MAX_WORKER_ATTEMPTS + 1).all()
        ordinals = set()
        for row in rows:
            value = row.after_state
            if (row.target_type != "notification_outbox" or row.actor_user_id is not None
                    or type(value) is not dict or set(value) != {"notification_id", "expires_at_ms", "ordinal"}
                    or value["notification_id"] != notification_id or value["expires_at_ms"] != expires_at_ms
                    or type(value["ordinal"]) is not int or not 1 <= value["ordinal"] <= MAX_WORKER_ATTEMPTS
                    or row.id != _attempt_id(notification_id, value["ordinal"])):
                raise WakeFundingUnavailable()
            ordinals.add(value["ordinal"])
        if len(rows) > MAX_WORKER_ATTEMPTS or ordinals != set(range(1, len(rows) + 1)):
            raise WakeFundingUnavailable()
        if len(rows) == MAX_WORKER_ATTEMPTS:
            exhausted_id = _attempt_id(notification_id, 0)
            if db.get(AdminAuditEvent, exhausted_id) is None:
                db.add(AdminAuditEvent(id=exhausted_id, actor_user_id=None,
                    actor_email="security-mail-wake@system.invalid", action=EXHAUSTED_ACTION,
                    target_type="notification_outbox", target_id=notification_id,
                    reason="Security mail wake processing attempt envelope exhausted",
                    before_state={}, after_state={"notification_id": notification_id,
                        "expires_at_ms": expires_at_ms, "attempts": MAX_WORKER_ATTEMPTS}, created_at=utcnow()))
            db.commit()
            return "exhausted"
        ordinal = len(rows) + 1
        db.add(AdminAuditEvent(id=_attempt_id(notification_id, ordinal), actor_user_id=None,
            actor_email="security-mail-wake@system.invalid", action=ATTEMPT_ACTION,
            target_type="notification_outbox", target_id=notification_id,
            reason="Irreversible security mail wake processing attempt begun",
            before_state={}, after_state={"notification_id": notification_id,
                "expires_at_ms": expires_at_ms, "ordinal": ordinal}, created_at=utcnow()))
        db.commit()
        db.info[_ATTEMPT_INFO] = (notification_id, expires_at_ms, ordinal)
        return "admitted"
    except Exception:  # noqa: BLE001 -- unknown BEGIN commit spends the attempt.
        db.rollback()
        return "unavailable"


CREATE_BEGIN_ACTION = "security_mail_wake_create_begun_v1"
CREATE_FINISH_ACTION = "security_mail_wake_create_finished_v1"
FINISH_ACTION = "security_mail_wake_worker_finished_v1"
FREEZE_ACTION = "security_mail_wake_frozen_v1"
_ATTEMPT_INFO = "security_mail_wake_processing_attempt"


def control_id(notification_id: str, kind: str, ordinal: int = 0) -> str:
    return "mwctl_" + hashlib.sha256(f"{notification_id}:{kind}:{ordinal}".encode()).hexdigest()[:58]


def frozen(db: Session, notification_id: str) -> bool:
    # Even a malformed marker closes execution; the operator must resolve it.
    return db.get(AdminAuditEvent, control_id(notification_id, "freeze")) is not None


def _control_record(db, notification_id, action, kind, value, *, ordinal=0):
    row = AdminAuditEvent(id=control_id(notification_id, kind, ordinal), actor_user_id=None,
        actor_email="security-mail-wake@system.invalid", action=action,
        target_type="notification_outbox", target_id=notification_id,
        reason="Durable security mail wake logical execution control", before_state={},
        after_state=value, created_at=utcnow())
    db.add(row)
    return row


def claim_create_call(db: Session, notification_id: str, expires_at_ms: int) -> bool:
    """A freeze fences future create claims; an admitted claim stays unknown until closed."""
    try:
        hold = db.query(FreeCoreReservation).filter_by(id=_funding_id(notification_id)).with_for_update().one_or_none()
        if (hold is None or not funded_wake_work(db, notification_id, expires_at_ms)
                or frozen(db, notification_id)
                or db.get(AdminAuditEvent, control_id(notification_id, "create_begin")) is not None):
            db.rollback()
            return False
        intent = db.get(AdminAuditEvent, _audit_id(notification_id))
        _control_record(db, notification_id, CREATE_BEGIN_ACTION, "create_begin",
            {"notification_id": notification_id, "expires_at_ms": expires_at_ms,
             "intent_sha256": payload_fingerprint(intent.after_state)})
        db.commit()
        return True
    except Exception:  # noqa: BLE001 -- unknown BEGIN never authorizes another RPC.
        db.rollback()
        return False


def finish_create_call(db: Session, notification_id: str, expires_at_ms: int, *, acknowledged: bool) -> bool:
    """Record local RPC return, never provider termination or complete native cost."""
    db.rollback()
    try:
        hold = db.query(FreeCoreReservation).filter_by(id=_funding_id(notification_id)).with_for_update().one_or_none()
        begin = db.get(AdminAuditEvent, control_id(notification_id, "create_begin"))
        if hold is None or begin is None:
            raise WakeFundingUnavailable()
        value = {"notification_id": notification_id, "expires_at_ms": expires_at_ms,
            "begin_sha256": payload_fingerprint(begin.after_state),
            "logical_outcome": "acknowledged" if acknowledged else "unknown"}
        existing = db.get(AdminAuditEvent, control_id(notification_id, "create_finish"))
        if existing is None:
            _control_record(db, notification_id, CREATE_FINISH_ACTION, "create_finish", value)
        elif existing.action != CREATE_FINISH_ACTION or existing.after_state != value:
            raise WakeFundingUnavailable()
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False


def finish_wake_attempt(db: Session, notification_id: str, expires_at_ms: int, *, outcome: str) -> bool:
    """Close only this session's acknowledged BEGIN; a crash leaves it unresolved."""
    binding = db.info.pop(_ATTEMPT_INFO, None)
    if binding is None:
        return True
    if binding[:2] != (notification_id, expires_at_ms):
        db.rollback()
        return False
    ordinal = binding[2]
    db.rollback()
    try:
        hold = db.query(FreeCoreReservation).filter_by(id=_funding_id(notification_id)).with_for_update().one_or_none()
        begin = db.get(AdminAuditEvent, _attempt_id(notification_id, ordinal))
        if hold is None or begin is None or outcome not in {"sent", "finished", "retry", "unavailable", "exception"}:
            raise WakeFundingUnavailable()
        value = {"notification_id": notification_id, "expires_at_ms": expires_at_ms,
            "ordinal": ordinal, "begin_sha256": payload_fingerprint(begin.after_state), "logical_outcome": outcome}
        existing = db.get(AdminAuditEvent, control_id(notification_id, "finish", ordinal))
        if existing is None:
            _control_record(db, notification_id, FINISH_ACTION, "finish", value, ordinal=ordinal)
        elif existing.action != FINISH_ACTION or existing.after_state != value:
            raise WakeFundingUnavailable()
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False
