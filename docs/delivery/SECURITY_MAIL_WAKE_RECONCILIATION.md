# Security-mail wake expense reconciliation

This source-only operator lane settles the complete measured infrastructure
expense of one `mailwakefund_<32 lowercase hex>` reservation. It does not settle
Resend send envelopes, change customer credits, qualify invoices for commercial
activation, enable a budget/feature, change schedules or prove database idle.
No cloud execution, provider inspection or real monetary settlement is claimed
by the existence of this script or runbook. This continues C04, A01/A02 and the
existing Stage 2/8 cost-reconciliation work; it creates no new checkpoint or
change to the original 8/83 status.

The wrapper is `backend/scripts/reconcile_security_mail_wake_schema27.py`. It
delegates settlement to the existing exact-schema27 native-expense engine. Its
strict positive receipt, 24-hour plan, database/native identity, target preimage,
deterministic receipt audit, accounting and same-plan replay rules remain in
force. The wrapper accepts only `kind=free_core` and the wake reservation prefix;
the purpose validator additionally requires the exact operation, route, funded
intent and control ledger. The generic free-core terminal rule is not a
substitute for this purpose-specific validation after account deletion.

## Preconditions and artifact custody

Run from the candidate's `backend` directory using its reviewed Python
environment. Use an already authorized operator SQL connection with verified
TLS, channel binding and exact schema27 catalog/fence compatibility. The script
does not provision a database role, obtain credentials or relax transport checks.
Do not run any step against production until the source, actual grants, native
resource envelope and operator procedure have been separately reviewed.

Use an absolute, canonical directory owned by the operator with mode `0700`.
Every plan, review, source receipt and completion artifact must be a regular file
owned by that operator with mode `0600`; paths must be absolute and their parent
must already resolve to itself. Symlinked parents/files and public directories
are refused. Plan/snapshot output paths must not exist: writes are exclusive,
flushed and synchronized. Retain the original bytes and printed hashes; do not
overwrite a plan to reuse its name.

The examples below use `/absolute/private/wake-review` as a placeholder for that
already prepared canonical directory. Replace reservation, operator and hash
placeholders with reviewed actual values. No value in these examples is funding
or native evidence. Commands create only their stated artifacts except the
explicitly approved apply phases, which write through the authorized operator
connection.

## Inspect and freeze logical wake work

First inspect the exact detached reservation and complete control ledger:

```sh
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py inspect \
  --reservation-id mailwakefund_<32-lowercase-hex> \
  --snapshot /absolute/private/wake-review/before-freeze.json
```

Inspection is read-only. It writes the full validated snapshot and prints both
`snapshot_sha256` (the canonical logical snapshot digest) and
`snapshot_artifact_sha256` (the hash of the saved file bytes, including its final
newline). These hashes serve different purposes. Review the intent, original
expiry, exact task name and worker origin, envelope, optional task ACK,
CREATE BEGIN/FINISH, every worker BEGIN/FINISH and exhaustion state. Unknown or
missing records remain unknown; they are not rewritten as successful outcomes.

Capture a disjoint freeze plan against that reviewed snapshot digest:

```sh
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py freeze-capture \
  --reservation-id mailwakefund_<32-lowercase-hex> \
  --expected-snapshot-sha256 <snapshot_sha256> \
  --operator-email <reviewed-operator-email> \
  --operator-native-identity-sha256 <64-lowercase-hex> \
  --plan /absolute/private/wake-review/freeze-plan.json
```

Capture is read-only and fails if the snapshot changed or work is already frozen.
It produces a new 24-hour plan pinned to the observed database, immutable
reservation identity, original snapshot and operator. Inspect the saved plan,
then use the exact printed `plan_sha256`:

```sh
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py freeze-dry-run \
  --plan /absolute/private/wake-review/freeze-plan.json \
  --plan-sha256 <freeze-plan-file-sha256>
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py freeze-apply \
  --plan /absolute/private/wake-review/freeze-plan.json \
  --plan-sha256 <freeze-plan-file-sha256> \
  --accepted-reviewed-wake-freeze
```

The explicit freeze apply takes the existing ordered money locks followed by the
detached hold lock, rechecks the original reservation and snapshot, and commits
the purpose-bound freeze audit. The hold remains reserved. This fences future
logical create, worker-BEGIN and final-ACK admissions through the same hold
lock; already admitted work may still be running. Freeze is neither process
termination nor expense settlement. Immediate security-mail delivery and the
unchanged sweep retain any accepted mail obligation.

If freeze apply reports an unknown database outcome, retain the same plan and
run `freeze-dry-run` with its exact hash. A matching freeze reports
`already_frozen`, including after legitimate FINISH records arrive. A different
actor, nonce, pre-freeze digest or reservation is a conflict. An expired plan
cannot authorize a fresh write, including after waiting for money/hold locks;
late readback can still recognize its exact
committed freeze. Do not issue a replacement mutation to guess an unknown result.

## Establish physical termination and complete measured cost

Collect independently reviewed native execution readbacks for the publisher and
create call, all worker attempts and descendants, and any future queue work.
Resolve every logical CREATE/worker BEGIN with its matching validated FINISH or
the separately reviewed native-closure procedure below; otherwise missing or
unknown outcomes stay held. The completion reviewer must also prove
physical termination and no future native work. A FINISH record alone cannot
prove instance shutdown, provider cancellation or a final billing boundary.

Task 404, token expiry, HTTP ACK, SQL rollback, no BEGIN, exhaustion and an outbox
row marked sent do not prove complete native termination or zero cost. Never
derive or fabricate `all_native_attempts_terminal` or `no_future_native_work`
from those observations. If sufficient native evidence is unavailable, stop;
keep the complete detached reservation held, equally before and after owner
deletion.

## Resolve unknown logical outcomes with genuine native evidence

A crashed publisher or worker may never have committed FINISH even after its
native execution has ended. Do not manufacture a FINISH or task ACK to make its
ledger appear complete. If genuinely complete native evidence becomes
available, the separate native-closure lane records that evidence against the
exact unresolved BEGIN records. It neither asserts a previously unknown
provider response nor releases any money.

This lane requires the existing freeze. Inspect the current frozen controls to
a new private file and retain its `snapshot_sha256`. Prepare a separate standard
`TerminalWorkEvidence` JSON artifact containing the operator-reviewed actual
native execution findings. Its `kind`, target and reservation must identify this
exact free-core wake hold; `financial_group_id` is null. Set the first
`execution_readback_sha256` entry to this current, pre-resolution snapshot
digest, followed by at least one independent native readback digest. The native
evidence must establish termination of the publisher/create, all worker work
and descendants, and future work for this exact task, worker origin and expiry.
Its dates must cover the SQL controls. Its two native-terminal true fields are
reviewed evidence supplied by the operator, never inferred by the script.

Keep the terminal artifact in a canonical private `0600` file, at most 65,536
bytes. The plan pins its actual byte hash as well as the parsed, strictly
validated terminal model. Capture and dry-run recheck the full evidence without
mutating SQL:

```sh
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py closure-capture \
  --reservation-id mailwakefund_<32-lowercase-hex> \
  --expected-snapshot-sha256 <current-pre-resolution-snapshot-sha256> \
  --completion-evidence /absolute/private/wake-review/native-closure-evidence.json \
  --operator-email <reviewed-operator-email> \
  --operator-native-identity-sha256 <64-lowercase-hex> \
  --plan /absolute/private/wake-review/native-closure-plan.json
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py closure-dry-run \
  --plan /absolute/private/wake-review/native-closure-plan.json \
  --plan-sha256 <native-closure-plan-file-sha256>
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py closure-apply \
  --plan /absolute/private/wake-review/native-closure-plan.json \
  --plan-sha256 <native-closure-plan-file-sha256> \
  --accepted-reviewed-native-closure
```

The disjoint 24-hour closure plan pins database identity, immutable reservation
identity, the complete before-resolution snapshot, terminal artifact and
operator. The explicit apply rechecks these under money-then-hold locks. Its
append-only resolution audit binds the unresolved create-BEGIN digest and each
unresolved worker ordinal/BEGIN digest, original task/origin/expiry controls,
before-resolution digest, genuine terminal model and artifact byte hash. It
leaves the original missing ACK/FINISH records unchanged. The result is
`native_closure_recorded` with `money_released=false`. The bounded plan time is
checked again after money/hold lock waits before recording this write.

On an unknown commit, retain the same plan and evidence bytes and run
`closure-dry-run` with the original plan hash. Exact committed resolution reports
`already_native_closed`; changed evidence, operator, nonce, snapshot or target is
a conflict. An expired plan cannot authorize another write, although exact late
readback can recognize its original commit. Late ledger changes invalidate the
resolution instead of silently extending its authority. Missing or inadequate
native evidence still fails closed and leaves the hold reserved.

Native closure is distinct from cost settlement. After recording it, inspect a
new final snapshot including the resolution audit. Prepare the expense
completion artifact against that new digest, rather than reusing the older
pre-resolution digest. The existing positive measured-expense procedure below
then pins the resolved full snapshot and independently reviewed complete cost.

## Prepare the final expense evidence

After all relevant FINISH records and native evidence are available, capture a
fresh final snapshot. When genuine native closure resolved missing FINISH
records, retain that resolution in the snapshot:

```sh
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py inspect \
  --reservation-id mailwakefund_<32-lowercase-hex> \
  --snapshot /absolute/private/wake-review/final-controls.json
```

Prepare the standard `TerminalWorkEvidence` completion JSON using actual reviewed
evidence. Set `kind` to `free_core`, `target_id` and `reservation_id` to the exact
wake hold, and `financial_group_id` to null. Its first
`execution_readback_sha256` entry must be the final `snapshot_sha256`, not the
snapshot file hash. At least one additional, independent native execution
readback digest is mandatory. Retain those original native readback bytes and
the reviewed correlation; a digest supplies custody, not truth.

Prepare the standard `NativeExpenseReceipt` and receipt-review JSON. The receipt
must bind the exact hold, a strictly positive integer `actual_minor`, INR,
measured usage or reconciled invoice provenance, the original source artifact
SHA-256, completion artifact SHA-256, supported allocation and work state, and
timezone-aware measurement/terminal/review times. The cost window must cover the
original funded create intent through the last relevant terminal work and all
allocated queue/authentication/receiver/SQL/log/storage costs. Include failed,
unknown and orphan work, not merely successful email delivery. Do not alter an
original funding period or hide a measured overrun behind the reserved amount.

The review file has exactly these fields:

```json
{
  "receipt": {"...": "the complete standard NativeExpenseReceipt"},
  "operator_email": "the reviewed operator email",
  "operator_native_identity_sha256": "64 lowercase hex characters",
  "source_path": "/absolute/private/wake-review/measured-cost-source.json",
  "completion_path": "/absolute/private/wake-review/native-completion.json"
}
```

Use the hashes of the actual retained source and completion file bytes in
`receipt.source_sha256` and `receipt.completion_sha256`. Placeholder strings in
the illustration are not accepted values. This version rejects zero, booleans
and negative amounts. Do not invent a positive expense to pass validation. A
genuinely zero measured total remains held until a separately reviewed zero-cost
allocation protocol exists. The low-level generic setter is not a shortcut.

## Capture, review and apply the expense

```sh
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py capture \
  --receipt-review /absolute/private/wake-review/receipt-review.json \
  --plan /absolute/private/wake-review/expense-plan.json
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py dry-run \
  --plan /absolute/private/wake-review/expense-plan.json \
  --plan-sha256 <expense-plan-file-sha256>
.venv/bin/python scripts/reconcile_security_mail_wake_schema27.py apply \
  --plan /absolute/private/wake-review/expense-plan.json \
  --plan-sha256 <expense-plan-file-sha256> \
  --accepted-reviewed-native-expense
```

Capture and dry-run are read-only and verify both retained artifacts. Capture
pins the complete frozen controls through the reviewed completion snapshot; a
changed ledger requires fresh evidence and capture. Apply delegates the exact
validated plan to the established schema27 engine, which rechecks database,
monetary preimage, purpose-specific terminal evidence, receipt conflicts and
expiry under the existing locks. Settlement and its append-only receipt audit
commit together. It does not settle provider email costs or modify credits,
budget/payment/hold activation flags or production schedules.

On a lost settlement commit ACK, run `dry-run` with the same plan and exact file
hash. An exact committed receipt reports `already_reconciled`; conflicts and
unknown results remain closed. Late readback may recognize that original
commit, but an expired plan cannot authorize a new write. Never call the generic
settler directly, change a receipt, switch operator/schema lanes or create a new
plan as a substitute for observing an uncertain transaction.


## Local verification and remaining gates

This component was checked with synthetic receipts and terminal evidence only.
The strict fresh-interpreter groups passed all 206 wake/default-off/native-data
cases and all 136 reconciliation/CLI/existing-engine cases, with no node
exclusions or duplicates. Their union is the same 342 collected cases. Fourteen
owned local PostgreSQL cases passed, including same/conflicting parallel
settlements, account deletion, rollback, freeze versus worker BEGIN and final
ACK, and expiry while waiting for money locks. PostgreSQL execution and row locks
were real; receipt/native-identity ports in those accounting race fixtures were
explicitly synthetic and do not qualify deployed TLS/catalog/native billing.

A preceding combined macOS run retained five strict stderr-empty CLI failures:
gRPC C-core emitted fork-parent poll-list diagnostics after native-data fixtures.
The base pairing fixture closes its own channel, but the V3 publication helper
opens an additional channel and Storage client retained until `atexit`
(`tests/fixtures/gcp_partitioned_publication.py`, lines 38–43 and 132–133).
The scoped fixture invokes that helper. Two new CLI checks and three unchanged
schema27 CLI checks observed these diagnostics. No stderr guard was weakened,
no diagnostic was suppressed and no historical fixture was altered. The prior
Linux CI baseline passed its original composition; this local result does not
claim the new combined/full CI run passed. Full CI remains a release gate.

Ruff passed for all changed Python files and Mypy passed for six source modules.
The core positive receipt, native terminal evidence, plan and all generic engine
definitions except the fixed purpose dispatch are unchanged from the baseline.
The root's actual network-denied OpenAPI export was byte-identical. Direct test
logs, exact commands/node union, immutable-source hashes, independent review and
owned emulator/PG cleanup are retained in the external local verification index.

No production expense was settled, native evidence obtained, funding enabled or
schedule changed. Supplier termination/usage evidence, precise deployed grants,
queue/worker resource and billing envelopes, actual invoice reconciliation and
whole-database idle qualification remain separate work. The original 8/83 status
and all existing feature/budget/payment flags remain unchanged.
