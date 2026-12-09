"""Purpose-bound schema27 security-mail wake freeze and expense review.

Inspection and capture are read-only. Freezing prevents future logical wake
admissions; it does not prove native execution termination or zero expense.
Settlement delegates to the established schema27 receipt/accounting engine.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.domains.credits.reconciliation import TerminalWorkEvidence
    from app.domains.employer.testing_promotion import Operator

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
ReservationId = Annotated[str, Field(pattern=r"^mailwakefund_[a-f0-9]{32}$")]
FREEZE_PLAN_VERSION = "security-mail-wake-freeze-schema27-v1"
CLOSURE_PLAN_VERSION = "security-mail-wake-native-closure-schema27-v1"


class FreezePlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal["security-mail-wake-freeze-schema27-v1"] = "security-mail-wake-freeze-schema27-v1"
    nonce: str = Field(pattern=r"^[a-f0-9]{32}$")
    database_sha256: Digest
    reservation_id: ReservationId
    target_sha256: Digest
    pre_freeze_snapshot_sha256: Digest
    operator_email: str = Field(min_length=3, max_length=320)
    operator_native_identity_sha256: Digest
    created_at: datetime
    expires_at: datetime

    @model_validator(mode="after")
    def bounded(self):
        from app.domains.employer.testing_promotion import Operator

        Operator(self.operator_email, self.operator_native_identity_sha256).validate()
        if (self.created_at.tzinfo is None or self.expires_at.tzinfo is None
                or not self.created_at < self.expires_at <= self.created_at + timedelta(hours=24)):
            raise ValueError("A bounded current wake-freeze review is required")
        return self


class NativeClosurePlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal["security-mail-wake-native-closure-schema27-v1"] = "security-mail-wake-native-closure-schema27-v1"
    nonce: str = Field(pattern=r"^[a-f0-9]{32}$")
    database_sha256: Digest
    reservation_id: ReservationId
    target_sha256: Digest
    pre_closure_snapshot_sha256: Digest
    terminal: TerminalWorkEvidence
    artifact_sha256: Digest
    operator_email: str = Field(min_length=3, max_length=320)
    operator_native_identity_sha256: Digest
    created_at: datetime
    expires_at: datetime

    @model_validator(mode="after")
    def bounded(self):
        from app.domains.employer.testing_promotion import Operator

        Operator(self.operator_email, self.operator_native_identity_sha256).validate()
        if (self.created_at.tzinfo is None or self.expires_at.tzinfo is None
                or not self.created_at < self.expires_at <= self.created_at + timedelta(hours=24)
                or self.terminal.observed_at > self.created_at
                or self.terminal.kind != "free_core" or self.terminal.target_id != self.reservation_id
                or self.terminal.reservation_id != self.reservation_id
                or self.terminal.financial_group_id is not None
                or len(self.terminal.execution_readback_sha256) < 2
                or self.terminal.execution_readback_sha256[0] != self.pre_closure_snapshot_sha256):
            raise ValueError("Exact reviewed native wake closure evidence is required")
        return self


def _closure_model() -> type[NativeClosurePlan]:
    # Keep --help inert: application models load only after argument parsing.
    from scripts import native_expense_schema27 as native

    NativeClosurePlan.model_rebuild(_types_namespace={"TerminalWorkEvidence": native.expense.TerminalWorkEvidence})
    return NativeClosurePlan


def _checked_closure(plan: NativeClosurePlan) -> NativeClosurePlan:
    from scripts import native_expense_schema27 as native

    native._need(type(plan) is NativeClosurePlan and plan.version == CLOSURE_PLAN_VERSION,
        "wake_exact_closure_plan_required")
    value = {name: getattr(plan, name) for name in NativeClosurePlan.model_fields}
    value["terminal"] = {name: getattr(plan.terminal, name) for name in native.expense.TerminalWorkEvidence.model_fields}
    return _closure_model().model_validate(value)


def capture_native_closure(db: Session, *, reservation_id: str, expected_snapshot_sha256: str,
                           terminal: TerminalWorkEvidence, artifact_sha256: str, actor: Operator,
                           nonce: str, now: datetime | None = None) -> NativeClosurePlan:
    from app.domains.notifications import wake_reconciliation as wake
    from scripts import native_expense_schema27 as native

    actor.validate()
    stamp = native.expense.service._stamp(now)
    identity = native.database_identity(db)
    row = wake.target(db, reservation_id, lock=False)
    value = wake.snapshot(db, row)
    native._need(value["freeze"] is not None, "wake_freeze_required")
    native._need(value["native_closure"] is None, "wake_already_native_closed")
    native._need(wake.snapshot_sha256(db, row) == expected_snapshot_sha256, "wake_snapshot_changed")
    plan = _closure_model()(nonce=nonce, database_sha256=identity, reservation_id=reservation_id,
        target_sha256=native.expense.digest(value["reservation"]),
        pre_closure_snapshot_sha256=expected_snapshot_sha256, terminal=terminal,
        artifact_sha256=artifact_sha256, operator_email=actor.email,
        operator_native_identity_sha256=actor.native_identity_sha256,
        created_at=stamp, expires_at=stamp + timedelta(hours=24))
    plan = _checked_closure(plan)
    wake.require_native_closure(db, row, expected_snapshot_sha256=plan.pre_closure_snapshot_sha256,
        terminal=plan.terminal, artifact_sha256=plan.artifact_sha256, now=stamp)
    return plan


def _closure_readback(db: Session, plan: NativeClosurePlan, *, lock: bool):
    from app.domains.notifications import wake_reconciliation as wake
    from scripts import native_expense_schema27 as native

    native._need(native.database_identity(db) == plan.database_sha256, "wake_database_changed")
    if lock:
        native.expense.admission.lock_money(db)
    row = wake.target(db, plan.reservation_id, lock=lock)
    value = wake.snapshot(db, row)
    native._need(native.expense.digest(value["reservation"]) == plan.target_sha256,
        "wake_target_changed")
    native._need(value["freeze"] is not None, "wake_freeze_required")
    return row, value


def _closure_matches(value: dict, plan: NativeClosurePlan) -> bool:
    from scripts import native_expense_schema27 as native

    marker = value["native_closure"]
    if marker is None:
        return False
    native._need(type(marker) is dict and type(marker.get("after_state")) is dict,
        "wake_native_closure_conflict")
    body = marker["after_state"]
    native._need(set(body) == {"version", "notification_id", "expires_at_ms", "pre_resolution_snapshot_sha256",
            "unresolved_create_begin_sha256", "unresolved_worker_begins", "terminal",
            "evidence_artifact_sha256", "operator_native_identity_sha256"}
        and body["version"] == "security-mail-wake-native-closure-v1"
        and body["notification_id"] == value["notification_id"] and body["expires_at_ms"] == value["expires_at_ms"]
        and body["pre_resolution_snapshot_sha256"] == plan.pre_closure_snapshot_sha256
        and body["evidence_artifact_sha256"] == plan.artifact_sha256
        and body.get("terminal") == plan.terminal.model_dump(mode="json")
        and body.get("operator_native_identity_sha256") == plan.operator_native_identity_sha256
        and marker.get("actor_user_id") is None and marker.get("actor_email") == plan.operator_email
        and marker.get("correlation_id") == plan.nonce, "wake_native_closure_conflict")
    return True


def dry_run_native_closure(db: Session, *, plan: NativeClosurePlan, now: datetime | None = None) -> dict:
    from app.domains.notifications import wake_reconciliation as wake
    from scripts import native_expense_schema27 as native

    plan = _checked_closure(plan)
    stamp = native.expense.service._stamp(now)
    native._need(plan.created_at <= stamp, "wake_closure_plan_in_future")
    row, value = _closure_readback(db, plan, lock=False)
    closed = _closure_matches(value, plan)
    if not closed:
        native._need(wake.snapshot_sha256(db, row) == plan.pre_closure_snapshot_sha256,
            "wake_snapshot_changed")
        wake.require_native_closure(db, row, expected_snapshot_sha256=plan.pre_closure_snapshot_sha256,
            terminal=plan.terminal, artifact_sha256=plan.artifact_sha256, now=stamp)
    native._need(closed or stamp < plan.expires_at, "wake_closure_plan_expired")
    return {"status": "already_native_closed" if closed else "ready_for_operator_review",
        "reservation_id": plan.reservation_id, "money_released": False}


def apply_native_closure(db: Session, *, plan: NativeClosurePlan, now: datetime | None = None) -> dict:
    from app.domains.employer.testing_promotion import Operator
    from app.domains.notifications import wake_reconciliation as wake
    from scripts import native_expense_schema27 as native

    plan = _checked_closure(plan)
    stamp = native.expense.service._stamp(now)
    native._need(plan.created_at <= stamp < plan.expires_at, "wake_closure_plan_expired")
    row, _ = _closure_readback(db, plan, lock=True)
    stamp = native.expense.service._stamp(now)
    native._need(plan.created_at <= stamp < plan.expires_at, "wake_native_closure_plan_expired")
    return wake.native_closure_work(db, row, expected_snapshot_sha256=plan.pre_closure_snapshot_sha256,
        terminal=plan.terminal, artifact_sha256=plan.artifact_sha256,
        actor=Operator(plan.operator_email, plan.operator_native_identity_sha256), nonce=plan.nonce, now=stamp)


def _checked_freeze(plan: FreezePlan) -> FreezePlan:
    from scripts import native_expense_schema27 as native

    native._need(type(plan) is FreezePlan and plan.version == FREEZE_PLAN_VERSION,
        "wake_exact_freeze_plan_required")
    return FreezePlan.model_validate({name: getattr(plan, name) for name in FreezePlan.model_fields})


def capture_freeze(db: Session, *, reservation_id: str, expected_snapshot_sha256: str,
                   actor: Operator, nonce: str, now: datetime | None = None) -> FreezePlan:
    from app.domains.notifications import wake_reconciliation as wake
    from scripts import native_expense_schema27 as native

    actor.validate()
    stamp = native.expense.service._stamp(now)
    identity = native.database_identity(db)
    row = wake.target(db, reservation_id, lock=False)
    value = wake.snapshot(db, row)
    native._need(value["freeze"] is None, "wake_already_frozen")
    native._need(wake.snapshot_sha256(db, row) == expected_snapshot_sha256, "wake_snapshot_changed")
    return FreezePlan(nonce=nonce, database_sha256=identity, reservation_id=reservation_id,
        target_sha256=native.expense.digest(value["reservation"]),
        pre_freeze_snapshot_sha256=expected_snapshot_sha256,
        operator_email=actor.email, operator_native_identity_sha256=actor.native_identity_sha256,
        created_at=stamp, expires_at=stamp + timedelta(hours=24))


def _freeze_readback(db: Session, plan: FreezePlan, *, lock: bool):
    from app.domains.notifications import wake_reconciliation as wake
    from scripts import native_expense_schema27 as native

    native._need(native.database_identity(db) == plan.database_sha256, "wake_database_changed")
    if lock:
        native.expense.admission.lock_money(db)
    row = wake.target(db, plan.reservation_id, lock=lock)
    value = wake.snapshot(db, row)
    native._need(native.expense.digest(value["reservation"]) == plan.target_sha256,
        "wake_target_changed")
    return row, value


def _freeze_matches(value: dict, plan: FreezePlan) -> bool:
    """Read-only replay check; worker FINISH records may legitimately arrive later."""
    from scripts import native_expense_schema27 as native

    marker = value["freeze"]
    if marker is None:
        return False
    native._need(type(marker) is dict, "wake_freeze_conflict")
    body = marker.get("after_state")
    native._need(body == {"version": "security-mail-wake-freeze-v1",
            "notification_id": value["notification_id"], "expires_at_ms": value["expires_at_ms"],
            "pre_freeze_snapshot_sha256": plan.pre_freeze_snapshot_sha256,
            "operator_native_identity_sha256": plan.operator_native_identity_sha256}
        and marker.get("actor_user_id") is None
        and marker.get("actor_email") == plan.operator_email
        and marker.get("correlation_id") == plan.nonce,
        "wake_freeze_conflict")
    return True


def dry_run_freeze(db: Session, *, plan: FreezePlan, now: datetime | None = None) -> dict:
    from app.domains.notifications import wake_reconciliation as wake
    from scripts import native_expense_schema27 as native

    plan = _checked_freeze(plan)
    stamp = native.expense.service._stamp(now)
    native._need(plan.created_at <= stamp, "wake_freeze_plan_in_future")
    row, value = _freeze_readback(db, plan, lock=False)
    frozen = _freeze_matches(value, plan)
    if not frozen:
        native._need(wake.snapshot_sha256(db, row) == plan.pre_freeze_snapshot_sha256,
            "wake_snapshot_changed")
    native._need(frozen or stamp < plan.expires_at, "wake_freeze_plan_expired")
    return {"status": "already_frozen" if frozen else "ready_for_operator_review",
        "reservation_id": plan.reservation_id, "expense_settled": False,
        "native_termination_proved": False}


def apply_freeze(db: Session, *, plan: FreezePlan, now: datetime | None = None) -> dict:
    from app.domains.employer.testing_promotion import Operator
    from app.domains.notifications import wake_reconciliation as wake
    from scripts import native_expense_schema27 as native

    plan = _checked_freeze(plan)
    stamp = native.expense.service._stamp(now)
    native._need(plan.created_at <= stamp < plan.expires_at, "wake_freeze_plan_expired")
    row, _ = _freeze_readback(db, plan, lock=True)
    stamp = native.expense.service._stamp(now)
    native._need(plan.created_at <= stamp < plan.expires_at, "wake_freeze_plan_expired")
    return wake.freeze_work(db, row, expected_snapshot_sha256=plan.pre_freeze_snapshot_sha256,
        actor=Operator(plan.operator_email, plan.operator_native_identity_sha256), nonce=plan.nonce, now=stamp)


def _wake_receipt(receipt, terminal) -> None:
    from scripts import native_expense_schema27 as native

    native._need(receipt.kind == "free_core"
        and re.fullmatch(r"mailwakefund_[a-f0-9]{32}", receipt.target_id) is not None,
        "wake_expense_purpose_required")
    native._need(type(receipt.actual_minor) is int and receipt.actual_minor > 0,
        "wake_positive_measured_expense_required")
    native._need(len(terminal.execution_readback_sha256) >= 2,
        "wake_independent_native_readback_required")


def _closure_artifact(path: Path):
    from scripts import native_expense_schema27 as native
    from scripts.reconcile_native_expenses import _json, private_bytes

    raw = private_bytes(path, 65536)
    terminal = native.expense.TerminalWorkEvidence.model_validate(_json(raw))
    return terminal, hashlib.sha256(raw).hexdigest()


def _arguments(args) -> None:
    from scripts import native_expense_schema27 as native

    phase = args.phase
    inspect = phase == "inspect"
    freezing = phase.startswith("freeze-")
    capturing = phase in {"capture", "freeze-capture", "closure-capture"}
    control_capture = phase in {"freeze-capture", "closure-capture"}
    native._need(args.accepted_reviewed_wake_freeze == (phase == "freeze-apply")
        and args.accepted_reviewed_native_closure == (phase == "closure-apply")
        and args.accepted_reviewed_native_expense == (phase == "apply"),
        "explicit_purpose_acceptance_required")
    native._need((args.snapshot is not None) == inspect and (args.plan is None) == inspect,
        "wake_plan_arguments_invalid")
    native._need((args.reservation_id is not None) == (inspect or control_capture),
        "wake_reservation_arguments_invalid")
    if args.reservation_id is not None:
        native._need(re.fullmatch(r"mailwakefund_[a-f0-9]{32}", args.reservation_id) is not None,
            "wake_expense_purpose_required")
    native._need((args.receipt_review is not None) == (phase == "capture"),
        "wake_receipt_arguments_invalid")
    native._need((args.completion_evidence is not None) == (phase == "closure-capture"),
        "wake_closure_arguments_invalid")
    for value in (args.expected_snapshot_sha256, args.operator_email, args.operator_native_identity_sha256):
        native._need((value is not None) == control_capture, "wake_control_arguments_invalid")
    if control_capture:
        native._need(re.fullmatch(r"[a-f0-9]{64}", args.expected_snapshot_sha256) is not None,
            "wake_snapshot_digest_required")
    if inspect or capturing:
        native._need(args.plan_sha256 is None, "capture_arguments_invalid")
    else:
        native._need(isinstance(args.plan_sha256, str)
            and re.fullmatch(r"[a-f0-9]{64}", args.plan_sha256) is not None, "pinned_plan_required")
    native._need(not freezing or args.receipt_review is None, "wake_freeze_arguments_invalid")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("inspect", "freeze-capture", "freeze-dry-run", "freeze-apply",
        "closure-capture", "closure-dry-run", "closure-apply",
        "capture", "dry-run", "apply"))
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-sha256")
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--reservation-id")
    parser.add_argument("--expected-snapshot-sha256")
    parser.add_argument("--operator-email")
    parser.add_argument("--operator-native-identity-sha256")
    parser.add_argument("--receipt-review", type=Path)
    parser.add_argument("--completion-evidence", type=Path)
    parser.add_argument("--accepted-reviewed-wake-freeze", action="store_true")
    parser.add_argument("--accepted-reviewed-native-closure", action="store_true")
    parser.add_argument("--accepted-reviewed-native-expense", action="store_true")
    args = parser.parse_args()
    writing = args.phase in {"apply", "freeze-apply", "closure-apply"}
    commit_started = False
    denied: tuple[type[Exception], ...] = ()
    try:
        from app.domains.career.evidence_write_fence import EvidenceWriteFenceDenied
        from app.domains.employer.testing_promotion import Operator
        from app.domains.notifications import wake_reconciliation as wake
        from scripts import native_expense_schema27 as native
        from scripts.notification_schema27_contract import Schema27Denied
        from scripts.reconcile_native_expenses import (
            OperatorRefused,
            _json,
            _write,
            private_bytes,
            verify_artifacts,
        )

        denied = (OperatorRefused, native.expense.ReconciliationDenied, Schema27Denied, EvidenceWriteFenceDenied)
        _arguments(args)
        if args.phase == "capture":
            receipt, actor, source, completion, terminal = native._receipt_review(args.receipt_review)
            _wake_receipt(receipt, terminal)
        elif args.phase == "closure-capture":
            closure_terminal, closure_artifact_sha = _closure_artifact(args.completion_evidence)
        elif args.phase in {"dry-run", "apply", "freeze-dry-run", "freeze-apply", "closure-dry-run", "closure-apply"}:
            raw = private_bytes(args.plan, 65536)
            native._need(hashlib.sha256(raw).hexdigest() == args.plan_sha256, "native_plan_changed")
            if args.phase.startswith("freeze-"):
                freeze_plan = _checked_freeze(FreezePlan.model_validate(_json(raw)))
            elif args.phase.startswith("closure-"):
                value = _json(raw)
                native._need(type(value) is dict and set(value) == {"plan", "completion_path"},
                    "wake_closure_plan_fields_invalid")
                closure_plan = _checked_closure(_closure_model().model_validate(value["plan"]))
                closure_completion = Path(value["completion_path"])
                closure_terminal, closure_artifact_sha = _closure_artifact(closure_completion)
                native._need(closure_terminal == closure_plan.terminal
                    and closure_artifact_sha == closure_plan.artifact_sha256,
                    "wake_native_closure_artifact_changed")
            else:
                plan, source, completion = native.decode_plan(raw)
                plan = native._checked_plan(plan)
                terminal = native.expense.TerminalWorkEvidence.model_validate(verify_artifacts(plan.receipt, source, completion))
                native._need(terminal == plan.terminal, "native_terminal_evidence_changed")
                _wake_receipt(plan.receipt, terminal)
        from app.database import SessionLocal

        with SessionLocal() as db:
            native._transport(db)
            if not writing:
                db.connection().exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            if args.phase == "inspect":
                identity = native.database_identity(db)
                row = wake.target(db, args.reservation_id, lock=False)
                value = wake.snapshot(db, row)
                snapshot_sha = wake.snapshot_sha256(db, row)
                db.rollback()
                artifact_sha = _write(args.snapshot, value)
                result = {"status": "security_mail_wake_snapshot_captured", "database_mutations": 0,
                    "database_sha256": identity, "snapshot_sha256": snapshot_sha,
                    "snapshot_artifact_sha256": artifact_sha}
            elif args.phase == "freeze-capture":
                freeze_plan = capture_freeze(db, reservation_id=args.reservation_id,
                    expected_snapshot_sha256=args.expected_snapshot_sha256,
                    actor=Operator(args.operator_email, args.operator_native_identity_sha256), nonce=uuid4().hex)
                db.rollback()
                result = {"status": "security_mail_wake_freeze_plan_captured", "database_mutations": 0,
                    "plan_sha256": _write(args.plan, freeze_plan.model_dump(mode="json"))}
            elif args.phase == "freeze-dry-run":
                result = dry_run_freeze(db, plan=freeze_plan)
                db.rollback()
            elif args.phase == "freeze-apply":
                result = apply_freeze(db, plan=freeze_plan)
                commit_started = True
                db.commit()
            elif args.phase == "closure-capture":
                closure_plan = capture_native_closure(db, reservation_id=args.reservation_id,
                    expected_snapshot_sha256=args.expected_snapshot_sha256, terminal=closure_terminal,
                    artifact_sha256=closure_artifact_sha,
                    actor=Operator(args.operator_email, args.operator_native_identity_sha256), nonce=uuid4().hex)
                db.rollback()
                result = {"status": "security_mail_wake_native_closure_plan_captured", "database_mutations": 0,
                    "plan_sha256": _write(args.plan, {"plan": closure_plan.model_dump(mode="json"),
                        "completion_path": str(args.completion_evidence)})}
            elif args.phase == "closure-dry-run":
                result = dry_run_native_closure(db, plan=closure_plan)
                db.rollback()
            elif args.phase == "closure-apply":
                result = apply_native_closure(db, plan=closure_plan)
                commit_started = True
                db.commit()
            elif args.phase == "capture":
                plan = native.capture(db, receipt=receipt, actor=actor, terminal=terminal, nonce=uuid4().hex)
                db.rollback()
                result = {"status": "security_mail_wake_expense_plan_captured", "database_mutations": 0,
                    "plan_sha256": _write(args.plan, {"plan": plan.model_dump(mode="json"),
                        "source_path": str(source), "completion_path": str(completion)})}
            elif args.phase == "dry-run":
                result = native.dry_run(db, plan=plan)
                db.rollback()
            else:
                result = native.apply(db, plan=plan)
                commit_started = True
                db.commit()
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as error:
        code = (str(error) if type(error) in denied and re.fullmatch(r"[a-z0-9_]{1,80}", str(error))
            else "security_mail_wake_reconciliation_unavailable")
        print(json.dumps({"status": "security_mail_wake_stopped_reconcile_same_plan", "code": code,
            "database_outcome_known": not commit_started, "replay_authorized": False}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
