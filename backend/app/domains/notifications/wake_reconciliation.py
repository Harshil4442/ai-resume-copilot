"""Purpose-bound mail wake closure for the existing reviewed expense engine.

Logical SQL FINISH/freeze records are necessary, never physical termination or
billing evidence. Original independently reviewed native readbacks remain
mandatory. No zero-cost lane or automatic expiry/refund is introduced.
"""
from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from ...models import AdminAuditEvent
from ..common import as_utc, utcnow
from ..credits import reconciliation as expense
from ..employer.testing_promotion import Operator
from ..free_core.models import FreeCoreReservation
from . import wake
from . import wake_budget as budget

VERSION = "security-mail-wake-controls-v1"
FREEZE_VERSION = "security-mail-wake-freeze-v1"
NATIVE_CLOSURE_VERSION = "security-mail-wake-native-closure-v1"
NATIVE_CLOSURE_ACTION = "security_mail_wake_native_closed_v1"
_need = expense._need
_digest = expense.digest


def is_wake_purpose(row: FreeCoreReservation) -> bool:
    return (row.id.startswith("mailwakefund_") or row.operation == budget.OPERATION
        or row.route_id == budget.ROUTE)


def target(db: Session, reservation_id: str, *, lock: bool = False) -> FreeCoreReservation:
    query = db.query(FreeCoreReservation).filter_by(id=reservation_id).populate_existing()
    row = (query.with_for_update() if lock else query).one_or_none()
    _need(row is not None, "wake_expense_target_missing")
    _purpose(row)
    return row


def _purpose(row: FreeCoreReservation) -> str:
    _need(row.operation == budget.OPERATION and row.route_id == budget.ROUTE
        and re.fullmatch(r"mailwakefund_[a-f0-9]{32}", row.id) is not None,
        "wake_expense_purpose_mismatch")
    return "ntf_" + row.id.removeprefix("mailwakefund_")


def _audit(row: AdminAuditEvent | None) -> dict | None:
    if row is None:
        return None
    return {"id": row.id, "actor_user_id": row.actor_user_id, "actor_email": row.actor_email,
        "action": row.action, "target_type": row.target_type, "target_id": row.target_id,
        "reason": row.reason, "before_state": row.before_state, "after_state": row.after_state,
        "correlation_id": row.correlation_id, "created_at": as_utc(row.created_at).isoformat()}


def _row(db, identity, *, action, notification_id):
    row = db.get(AdminAuditEvent, identity, populate_existing=True)
    if row is not None:
        _need(row.action == action and row.target_type == "notification_outbox"
            and row.target_id == notification_id and row.actor_user_id is None
            and type(row.after_state) is dict and type(row.before_state) is dict
            and row.before_state == {}, "wake_control_audit_invalid")
        if action not in {budget.FREEZE_ACTION, NATIVE_CLOSURE_ACTION}:
            _need(row.actor_email == "security-mail-wake@system.invalid", "wake_control_actor_invalid")
    return row


def snapshot(db: Session, row: FreeCoreReservation) -> dict:
    notification_id = _purpose(row)
    intent = _row(db, budget._audit_id(notification_id), action=budget.ACTION, notification_id=notification_id)
    _need(intent is not None, "wake_funded_intent_missing")
    value = intent.after_state
    _need(set(value) == {"notification_id", "expires_at_ms", "reservation_id", "task_name", "worker_origin", "envelope"}
        and value["notification_id"] == notification_id and type(value["expires_at_ms"]) is int
        and value["reservation_id"] == row.id and type(value["task_name"]) is str
        and type(value["worker_origin"]) is str, "wake_funded_intent_invalid")
    expiry = value["expires_at_ms"]
    envelope = budget.WakeEnvelope.model_validate(value["envelope"])
    _need(row.policy_version == envelope.version and row.funding_period_id == envelope.funding_period_id
        and row.reserved_minor == envelope.reserved_minor, "wake_funded_hold_mismatch")
    # The stored create intent is the exact origin/name/configuration authority.
    _need(re.fullmatch(r"projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/locations/[a-z]+-[a-z]+[1-9][0-9]*/queues/"
        + wake.QUEUE + r"/tasks/security-mail-" + re.escape(notification_id), value["task_name"]) is not None
        and "---" not in value["worker_origin"]
        and re.fullmatch(r"https://hirewiz-security-mail-worker-[a-z0-9-]+(?:\.[a-z]+-[a-z]+[1-9][0-9]*)?\.run\.app",
            value["worker_origin"]) is not None, "wake_create_target_mismatch")
    _need(0 < expiry - int(as_utc(row.created_at).timestamp()*1000) <= envelope.max_notification_seconds*1000
        and as_utc(intent.created_at) == as_utc(row.created_at), "wake_funding_timeline_invalid")
    create_begin = _row(db, budget.control_id(notification_id, "create_begin"), action=budget.CREATE_BEGIN_ACTION, notification_id=notification_id)
    create_finish = _row(db, budget.control_id(notification_id, "create_finish"), action=budget.CREATE_FINISH_ACTION, notification_id=notification_id)
    if create_begin is not None:
        _need(create_begin.after_state == {"notification_id": notification_id, "expires_at_ms": expiry,
            "intent_sha256": _digest(value)} and as_utc(create_begin.created_at) >= as_utc(intent.created_at),
            "wake_create_begin_invalid")
    if create_finish is not None:
        _need(create_begin is not None and set(create_finish.after_state) == {"notification_id", "expires_at_ms", "begin_sha256", "logical_outcome"}
            and create_finish.after_state["notification_id"] == notification_id and create_finish.after_state["expires_at_ms"] == expiry
            and create_finish.after_state["begin_sha256"] == _digest(create_begin.after_state)
            and create_finish.after_state["logical_outcome"] in {"acknowledged", "unknown"}
            and as_utc(create_finish.created_at) >= as_utc(create_begin.created_at), "wake_create_finish_invalid")
    ack = _row(db, wake._proof_id(notification_id), action=wake.ACK_ACTION, notification_id=notification_id)
    if ack is not None:
        _need(create_finish is not None and create_finish.after_state["logical_outcome"] == "acknowledged"
            and set(ack.after_state) == {"version", "notification_id", "task_name", "expires_at_ms", "acknowledged_at_ms"},
            "wake_acknowledgement_invalid")
        proof = wake.LinkWakeProof(ack.after_state["notification_id"], ack.after_state["expires_at_ms"],
            ack.after_state["task_name"], ack.after_state["acknowledged_at_ms"])
        _need(ack.after_state["version"] == wake.ACK_VERSION and wake._valid_proof(proof, notification_id, expiry)
            and proof.task_name == value["task_name"] and as_utc(ack.created_at) >= as_utc(create_finish.created_at),
            "wake_acknowledgement_invalid")
    attempts = []
    ids = [budget._attempt_id(notification_id, i) for i in range(1, budget.MAX_WORKER_ATTEMPTS+1)]
    census = db.query(AdminAuditEvent).filter(or_(AdminAuditEvent.id.in_(ids), and_(
        AdminAuditEvent.action == budget.ATTEMPT_ACTION, AdminAuditEvent.target_id == notification_id
    ))).limit(budget.MAX_WORKER_ATTEMPTS+1).populate_existing().all()
    _need(len(census) <= budget.MAX_WORKER_ATTEMPTS and all(record.id in ids for record in census),
        "wake_attempt_census_invalid")
    begins = {record.id: record for record in census}
    for ordinal in range(1, budget.MAX_WORKER_ATTEMPTS+1):
        begin = begins.get(budget._attempt_id(notification_id, ordinal))
        finish = _row(db, budget.control_id(notification_id, "finish", ordinal), action=budget.FINISH_ACTION, notification_id=notification_id)
        if begin is None:
            _need(finish is None and not any(budget._attempt_id(notification_id, later) in begins
                for later in range(ordinal+1, budget.MAX_WORKER_ATTEMPTS+1)), "wake_attempt_ledger_gap")
            continue
        _need(create_begin is not None and begin.action == budget.ATTEMPT_ACTION
            and begin.target_type == "notification_outbox" and begin.target_id == notification_id
            and begin.actor_user_id is None and begin.actor_email == "security-mail-wake@system.invalid" and begin.before_state == {}
            and type(begin.after_state.get("ordinal")) is int
            and begin.after_state == {"notification_id": notification_id, "expires_at_ms": expiry, "ordinal": ordinal}
            and as_utc(begin.created_at) >= as_utc(create_begin.created_at), "wake_attempt_begin_invalid")
        if finish is not None:
            _need(set(finish.after_state) == {"notification_id", "expires_at_ms", "ordinal", "begin_sha256", "logical_outcome"}
                and finish.after_state["notification_id"] == notification_id and finish.after_state["expires_at_ms"] == expiry
                and type(finish.after_state["ordinal"]) is int and finish.after_state["ordinal"] == ordinal
                and finish.after_state["begin_sha256"] == _digest(begin.after_state)
                and finish.after_state["logical_outcome"] in {"sent", "finished", "retry", "unavailable", "exception"}
                and as_utc(finish.created_at) >= as_utc(begin.created_at), "wake_attempt_finish_invalid")
        attempts.append({"begin": _audit(begin), "finish": _audit(finish)})
    exhaustion = _row(db, budget._attempt_id(notification_id, 0), action=budget.EXHAUSTED_ACTION, notification_id=notification_id)
    if exhaustion is not None:
        _need(len(attempts) == budget.MAX_WORKER_ATTEMPTS and exhaustion.after_state == {
            "notification_id": notification_id, "expires_at_ms": expiry, "attempts": budget.MAX_WORKER_ATTEMPTS},
            "wake_exhaustion_invalid")
    freeze = _row(db, budget.control_id(notification_id, "freeze"), action=budget.FREEZE_ACTION, notification_id=notification_id)
    if freeze is not None:
        frozen = freeze.after_state
        _need(set(frozen) == {"version", "notification_id", "expires_at_ms", "pre_freeze_snapshot_sha256", "operator_native_identity_sha256"}
            and frozen["version"] == FREEZE_VERSION and frozen["notification_id"] == notification_id and frozen["expires_at_ms"] == expiry
            and all(type(frozen[key]) is str and re.fullmatch(r"[a-f0-9]{64}", frozen[key]) is not None
                for key in ("pre_freeze_snapshot_sha256", "operator_native_identity_sha256")), "wake_freeze_invalid")
        Operator(freeze.actor_email, frozen["operator_native_identity_sha256"]).validate()
        _need(type(freeze.correlation_id) is str and re.fullmatch(r"[a-f0-9]{32}", freeze.correlation_id) is not None,
            "wake_freeze_invalid")
        for started in [create_begin, ack, *begins.values()]:
            _need(started is None or as_utc(started.created_at) <= as_utc(freeze.created_at), "wake_work_after_freeze")
    control = {"version": VERSION, "reservation": {"id": row.id, "operation": row.operation,
        "route_id": row.route_id, "policy_version": row.policy_version, "funding_period_id": row.funding_period_id,
        "reserved_minor": row.reserved_minor, "created_at": as_utc(row.created_at).isoformat()},
        "notification_id": notification_id, "expires_at_ms": expiry, "intent": _audit(intent),
        "create_begin": _audit(create_begin), "create_finish": _audit(create_finish),
        "acknowledgement": _audit(ack), "attempts": attempts, "exhaustion": _audit(exhaustion), "freeze": _audit(freeze), "native_closure": None}
    closure = _row(db, budget.control_id(notification_id, "native_closure"),
        action=NATIVE_CLOSURE_ACTION, notification_id=notification_id)
    if closure is not None:
        _validate_native_closure_audit(control, closure)
        control["native_closure"] = _audit(closure)
    return control


def snapshot_sha256(db: Session, row: FreeCoreReservation) -> str:
    return _digest(snapshot(db, row))


def freeze_work(db: Session, row: FreeCoreReservation, *, expected_snapshot_sha256: str,
                actor: Operator, nonce: str, now: datetime) -> dict:
    """Caller holds money→target locks and owns commit; this never settles funds."""
    actor.validate()
    notification_id = _purpose(row)
    current = snapshot(db, row)
    existing = current["freeze"]
    value = {"version": FREEZE_VERSION, "notification_id": notification_id,
        "expires_at_ms": current["expires_at_ms"], "pre_freeze_snapshot_sha256": expected_snapshot_sha256,
        "operator_native_identity_sha256": actor.native_identity_sha256}
    if existing is not None:
        _need(existing["actor_email"] == actor.email and existing["correlation_id"] == nonce
            and existing["after_state"] == value, "wake_freeze_conflict")
        return {"status": "already_frozen", "money_released": False}
    _need(row.state == "reserved" and row.settled_minor is None, "wake_funds_not_reserved")
    _need(_digest(current) == expected_snapshot_sha256, "wake_freeze_snapshot_changed")
    _need(re.fullmatch(r"[a-f0-9]{32}", nonce) is not None, "wake_freeze_nonce_invalid")
    db.add(AdminAuditEvent(id=budget.control_id(notification_id, "freeze"), actor_user_id=None,
        actor_email=actor.email, action=budget.FREEZE_ACTION, target_type="notification_outbox",
        target_id=notification_id, reason="Reviewed security mail wake freeze; funds remain held",
        before_state={}, after_state=value, correlation_id=nonce, created_at=as_utc(now)))
    db.flush()
    return {"status": "frozen", "money_released": False}


def require_terminal(db: Session, row: FreeCoreReservation, receipt, terminal) -> None:
    current = snapshot(db, row)
    _need(receipt.kind == "free_core" and terminal.financial_group_id is None
        and terminal.target_id == row.id and terminal.reservation_id == row.id, "wake_expense_correlation_mismatch")
    _need(current["freeze"] is not None, "wake_expense_not_frozen")
    if current["native_closure"] is None:
        _need(current["create_begin"] is None or current["create_finish"] is not None, "wake_create_outcome_unresolved")
        _need(all(attempt["finish"] is not None for attempt in current["attempts"]), "wake_worker_outcome_unresolved")
    readbacks = terminal.execution_readback_sha256
    _need(len(readbacks) >= 2 and readbacks[0] == _digest(current), "wake_control_snapshot_changed")
    # The remaining readbacks are independently reviewed native execution and
    # future-queue proof, not booleans synthesized from these SQL records.
    _need(terminal.all_native_attempts_terminal is True and terminal.no_future_native_work is True,
        "wake_native_execution_unresolved")
    timestamps = [current["intent"]["created_at"], current["freeze"]["created_at"]]
    for key in ("create_begin", "create_finish", "acknowledgement", "exhaustion"):
        if current[key] is not None:
            timestamps.append(current[key]["created_at"])
    for attempt in current["attempts"]:
        timestamps.append(attempt["begin"]["created_at"])
        if attempt["finish"] is not None:
            timestamps.append(attempt["finish"]["created_at"])
    if current["native_closure"] is not None:
        timestamps.append(current["native_closure"]["created_at"])
    _need(all(receipt.window_start <= datetime.fromisoformat(stamp) <= receipt.terminal_at for stamp in timestamps),
        "wake_expense_window_incomplete")



def _unresolved(control: dict) -> tuple[str | None, list[dict]]:
    create = (_digest(control["create_begin"]["after_state"])
        if control["create_begin"] is not None and control["create_finish"] is None else None)
    workers = [{"ordinal": attempt["begin"]["after_state"]["ordinal"],
        "begin_sha256": _digest(attempt["begin"]["after_state"])}
        for attempt in control["attempts"] if attempt["finish"] is None]
    return create, workers


def _native_terminal(control: dict, terminal, snapshot_digest: str, *, now: datetime) -> None:
    terminal = expense.TerminalWorkEvidence.model_validate(
        {name: getattr(terminal, name) for name in expense.TerminalWorkEvidence.model_fields})
    _need(control["freeze"] is not None and terminal.kind == "free_core"
        and terminal.target_id == control["reservation"]["id"] and terminal.reservation_id == terminal.target_id
        and terminal.financial_group_id is None, "wake_native_closure_correlation_mismatch")
    _need(len(terminal.execution_readback_sha256) >= 2 and terminal.execution_readback_sha256[0] == snapshot_digest,
        "wake_native_closure_snapshot_mismatch")
    _need(terminal.all_native_attempts_terminal is True and terminal.no_future_native_work is True
        and terminal.terminal_at <= terminal.observed_at <= as_utc(now), "wake_native_closure_unresolved")
    records = [control[key] for key in ("intent", "create_begin", "create_finish", "acknowledgement", "exhaustion", "freeze")]
    for attempt in control["attempts"]:
        records.extend([attempt["begin"], attempt["finish"]])
    _need(all(record is None or datetime.fromisoformat(record["created_at"]) <= terminal.terminal_at
        for record in records), "wake_native_closure_window_incomplete")


def _validate_native_closure_audit(control: dict, closure: AdminAuditEvent) -> None:
    value = closure.after_state
    _need(set(value) == {"version", "notification_id", "expires_at_ms", "pre_resolution_snapshot_sha256",
        "unresolved_create_begin_sha256", "unresolved_worker_begins", "terminal", "evidence_artifact_sha256",
        "operator_native_identity_sha256"} and value["version"] == NATIVE_CLOSURE_VERSION
        and value["notification_id"] == control["notification_id"] and value["expires_at_ms"] == control["expires_at_ms"]
        and value["pre_resolution_snapshot_sha256"] == _digest(control), "wake_native_closure_changed")
    create, workers = _unresolved(control)
    _need((create is not None or bool(workers)) and value["unresolved_create_begin_sha256"] == create
        and value["unresolved_worker_begins"] == workers, "wake_native_closure_unknown_set_changed")
    _need(type(value["evidence_artifact_sha256"]) is str
        and re.fullmatch(r"[a-f0-9]{64}", value["evidence_artifact_sha256"]) is not None,
        "wake_native_closure_evidence_invalid")
    actor = Operator(closure.actor_email, value["operator_native_identity_sha256"])
    actor.validate()
    _need(type(closure.correlation_id) is str and re.fullmatch(r"[a-f0-9]{32}", closure.correlation_id) is not None,
        "wake_native_closure_operator_invalid")
    terminal = expense.TerminalWorkEvidence.model_validate(value["terminal"])
    _native_terminal(control, terminal, _digest(control), now=as_utc(closure.created_at))


def require_native_closure(db: Session, row: FreeCoreReservation, *, expected_snapshot_sha256: str,
                           terminal, artifact_sha256: str, now: datetime | None = None) -> None:
    current = snapshot(db, row)
    _need(current["native_closure"] is None and _digest(current) == expected_snapshot_sha256,
        "wake_native_closure_snapshot_changed")
    _need(row.state == "reserved" and row.settled_minor is None, "wake_funds_not_reserved")
    create, workers = _unresolved(current)
    _need(create is not None or bool(workers), "wake_no_unknown_closure")
    _need(type(artifact_sha256) is str and re.fullmatch(r"[a-f0-9]{64}", artifact_sha256) is not None,
        "wake_native_closure_evidence_invalid")
    _native_terminal(current, terminal, expected_snapshot_sha256, now=now or utcnow())


def native_closure_work(db: Session, row: FreeCoreReservation, *, expected_snapshot_sha256: str,
                        terminal, artifact_sha256: str, actor: Operator, nonce: str, now: datetime) -> dict:
    """Preserve missing FINISH; record independently reviewed native resolution only."""
    actor.validate()
    terminal = expense.TerminalWorkEvidence.model_validate(
        {name: getattr(terminal, name) for name in expense.TerminalWorkEvidence.model_fields})
    current = snapshot(db, row)
    create, workers = _unresolved(current)
    value = {"version": NATIVE_CLOSURE_VERSION, "notification_id": current["notification_id"],
        "expires_at_ms": current["expires_at_ms"], "pre_resolution_snapshot_sha256": expected_snapshot_sha256,
        "unresolved_create_begin_sha256": create, "unresolved_worker_begins": workers,
        "terminal": terminal.model_dump(mode="json"), "evidence_artifact_sha256": artifact_sha256,
        "operator_native_identity_sha256": actor.native_identity_sha256}
    existing = current["native_closure"]
    if existing is not None:
        _need(existing["actor_email"] == actor.email and existing["correlation_id"] == nonce
            and existing["after_state"] == value, "wake_native_closure_conflict")
        return {"status": "already_native_closed", "money_released": False}
    require_native_closure(db, row, expected_snapshot_sha256=expected_snapshot_sha256,
        terminal=terminal, artifact_sha256=artifact_sha256, now=now)
    _need(re.fullmatch(r"[a-f0-9]{32}", nonce) is not None, "wake_native_closure_nonce_invalid")
    db.add(AdminAuditEvent(id=budget.control_id(current["notification_id"], "native_closure"), actor_user_id=None,
        actor_email=actor.email, action=NATIVE_CLOSURE_ACTION, target_type="notification_outbox",
        target_id=current["notification_id"], reason="Reviewed native closure of exact unresolved logical wake calls; funds remain held",
        before_state={}, after_state=value, correlation_id=nonce, created_at=as_utc(now)))
    db.flush()
    return {"status": "native_closure_recorded", "money_released": False}
