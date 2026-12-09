# Local security-mail precommit wake candidate

This is a local, default-off candidate on `codex/free-idle-mail-20261209`, based on
`df3d06223bd27f643a83d3fdaa0c71710148aed6`. It is independent of the scanner and
closed-pilot rollout. No provider calls, credential access, cloud execution, CI
dispatch, purchases, Git push, deployment or schedule changes were performed.
Original b55/e8a/df3d snapshots and rollout evidence remain untouched.

The relevant contracts are A02 durable transaction/outbox, C02/C03 complete
pre-dispatch funding and attempt bounds, I02/shared operating-budget guidance,
F02 funded free processing and F07 notifications. I03 means expense completeness;
this work does not create or close an I03 idle checkpoint or any release gate.

The source follow-up review confirmed the old commit-to-publication crash gap.
Neon Free autosuspend is fixed at five minutes, and the two every-five-minute
maintenance jobs still prevent a whole-idle claim. A mail protocol alone cannot
justify slowing them or demonstrate the modeled 62 CU-hour cadence.

## Candidate protocol

The API chooses a fixed opaque notification ID and original 15-minute reset or
10-minute erasure expiry. A notifications-only adapter first locks the existing
owner and ordered global money locks. It requires a separately supplied
`SECURITY_MAIL_WAKE_ENVELOPE_JSON` bound to the digest of the exact current
`FREE_CORE_POLICY_JSON`, including its financial authority, execution budgets,
funding period and route allocation. Neither a default budget nor a fabricated
funding authority is supplied. The free-core rollout flag is not a bypass.

The adapter uses `FreeCoreReservation` as the existing detached generic
infrastructure liability; it does not change the free-core processing catalog or
create a free-core customer request. It checks the original common money guard,
shared allocation, global operation count, account quota, a 60-second owner
cooldown and recorded current-review route overruns. A newly reviewed/repriced
envelope can reopen an older review's settled overrun while the original common
guards continue to count every old actual/unknown liability. A positive complete hold and deterministic
once-only create intent bind the ID, expiry, exact task name, worker origin and
reviewed envelope. This short transaction commits before task creation. An
unknown funding commit never authorizes a provider call. Existing IDs never
purchase another create from their original hold.

The envelope must cover one create plus all 64 possible receiver attempts,
authentication, CPU/memory, SQL, failed/unknown requests, logs and retained
evidence/storage. `dispatch_deadline_seconds=60` describes only the Cloud Tasks
deadline. It does not kill the process or bound billable instance lifetime.
`receiver_attempt_minor` must fund a native-verified complete startup/boost/
request/shutdown, DB/log/auth and cancellation envelope. No such native billing
or resource proof is claimed here. It reserves at least the reviewed
create cost + 64 × receiver-attempt cost + retained-storage cost. These are
operator-reviewed cost ceilings, not native resource or billing proof. All holds stay
reserved after failure, unknown create, lost ACK, final mail rejection/rollback,
owner deletion and period rollover. Expiry and an HTTP response do not refund
them. The existing shared guards count these liabilities alongside other work.

Only a fresh successful named-task create ACK can precede final mail admission.
There are no SDK retries or alternate task names within that intent. Timeout,
`AlreadyExists`, unknown/wrong response or expiry aborts token/outbox admission;
the already funded orphan may retry until its original deadline. The final
transaction retains the original funded mail reservation, token and strict
ciphertext payload and adds an append-only task ACK audit with the same ID and
expiry. No schema migration or encrypted mail-payload change is required.

The authenticated new `/internal/security-mail/wake/{notification_id}/{expiry}`
route first locks the detached hold and commits an append-only processing BEGIN.
The validated ordinal ledger permits only 64 processing attempts across duplicate
or parallel callbacks; unknown BEGIN commits consume an attempt. A full ledger
records exhaustion and acknowledges the task without more outbox processing.
The unchanged sweep still owns any accepted pending mail. Released/settled holds
cannot fund new processing, including a zero-cost settlement. Authentication,
HTTP and SQL attempt-admission overhead are not claimed free and must be included
in the native envelope. An admitted attempt returns retry for early missing rows.
Before sending it verifies the held work intent and exact ACK proof. An authenticated expired task returns 204 before
opening SQL. The legacy exact-ID route remains compatible with previously
published committed tasks. Immediate delivery and the existing sweep continue.
Three funded mail-send attempts, claim leases, original token TTLs, provider
idempotency and unknown-send handling are unchanged. Terraform source only now
allows 64 queue attempts and 1200 seconds with the original 30–60 second backoff;
no live queue was changed.

## Focused local validation

The deterministic controls exercise fresh ACK ordering, early delivery, lost task
ACK, `AlreadyExists`/wrong replies, missing/expired/mismatched funding authority,
underfunded envelopes, unknown funding commits, final SQL rollback/lost commit
ACK, exact ID/expiry/task proof, exhausted mail funding, common global headroom,
new-ID cooldown bypass, duplicate delivery, in-flight leases and unknown-send
preservation, default-off behavior and erasure expiry after owner-lock waits.
Task constructors/transports and mail sends are intercepted; SQLite admission is
not native provider or PostgreSQL concurrency evidence.

The final complete five-file focused run passed 206 tests with no deselections or
errors in 15.87 seconds (64 dependency/runtime warnings). It includes all reset
native-data cases and the default-off digest and reset regressions. The command
was `.venv/bin/python -m pytest -q tests/test_security_mail_wake.py
tests/test_security_mail_worker.py tests/test_privacy_erasure_recovery.py
tests/test_mail_budget.py tests/test_email_password_reset.py --disable-warnings
--tb=short`, from `backend` in this checkout.

Ruff passed for all changed Python source and test files; Mypy passed for all eight changed Python source files. `git diff
--check` passed. The separate owned PostgreSQL run passed six cases in 1.45
seconds on PostgreSQL 17.11. It uses a new loopback-only cluster, a dedicated test
database and unique schema per case; it never accesses the configured application
database. It tests same-owner and different-owner concurrent precreates, retained
unknown liabilities across rollover and owner deletion, 70 parallel callbacks
admitting exactly 64 processing attempts, and policy expiry after an actual money
lock wait. The runner stops its own cluster, verifies stopped status and removes only its owned temporary directory.

An initial shared-interpreter check found missing Firestore modules. A separate
candidate-owned `backend/.venv` was then created from the unchanged `uv.lock`
using `uv sync --frozen --all-groups`, including `google-cloud-firestore==2.34.0`.
No shared or frozen environment was modified. The formerly blocked digest lane
and non-emulator default-off reset cases pass in that environment.

The initial full reset run reached ten fixture-setup errors while the authorized
local data emulator was absent. Both local Docker UNIX sockets were unavailable.
The root subsequently started only the local Docker daemon. The cached exact CI
image `gcr.io/google.com/cloudsdktool/google-cloud-cli:573.0.0-emulators` at digest
`sha256:1b083a6a9647024a98d4f38c2b51906a0f61ca36adcba11672b8933544962efe`
was verified as `linux/arm64` on the local `linux/aarch64` daemon. A uniquely named
and owner-labelled container used a random `127.0.0.1`-only port, no host mounts
or credentials, the CI CPU/memory/security restrictions and the synthetic
`hirewiz-local-authority` project. `HIREWIZ_AUTHORITY_EMULATOR_PORT` selected that
endpoint; original no-ambient-credentials/no-cloud fixture guards remained intact.
All ten formerly blocked cases passed in the final 206-case run. The exact owned
container was stopped and removed, and both CID absence and an empty owner-label
container listing were verified. No cloud service or paid native QA ran.

Independent final source reread found no blocking local invariant defect in the
pre-create funding, once-only intent, persisted processing BEGIN, exact proof
joins, reserved-only processing, owner race or fixed-expiry paths. That review
was source-only and does not substitute for the separate native qualification.

Existing PostgreSQL erasure integration is updated for the new candidate but
requires its separate schema/native fixture and is not claimed executed here.

## Remaining qualification

This is ready for source review, not activation. There is no approved production
wake envelope, fresh shared funding allocation, actual monetary settlement or
provider-wide budget proof in this patch. The source-only reconciliation gap is
now implemented and locally verified in the follow-on purpose-bound lane
documented in [SECURITY_MAIL_WAKE_RECONCILIATION.md](SECURITY_MAIL_WAKE_RECONCILIATION.md).
Use its reviewed schema27 wrapper, frozen exact control snapshot and independent
native termination/complete measured-cost evidence. Missing logical FINISH may be
resolved only through the separately reviewed native-closure path; it does not
invent ACK/FINISH or release funds. The generic low-level setter is not an
operator bypass, and the ordinary `FreeCoreRequest` rule is unchanged. There is
no automatic expiry/refund or real settlement evidence.

Verify actual deployed table compatibility and precise API/worker SQL grants,
retained security audit access, private service IAM/OIDC subject and audience,
exact queue configuration, task retry timing, complete worker resource/billing bounds,
provider behavior, receipt loss, rollback and the original 10/15-minute delivery
windows before enabling either runtime flag. Deploy the receiver and funding
reader before admitting expiry-bearing tasks, drain legacy tasks and review
rollback under accepted obligations. No old reader encrypted payload change is
needed, but an old receiver does not support the new route.

Keep all real production schedules and hold/budget/payment flags unchanged.
Whole-idle qualification also needs actual idle intervals/CU-hours, cleanup drain
capacity, security-journal retention, employer freshness, other committed outbox
publication gaps and every other maintenance obligation. No native deployment,
fully qualified idle, all-feature completion or requirements-gate closure is
claimed.
