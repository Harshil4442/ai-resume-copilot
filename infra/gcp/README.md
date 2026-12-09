# GCP employer service infrastructure

Keep the existing GCP project and `us-central1`. This module adds independent bounded
queues and a private application artifact bucket. It does not recreate the current API,
PostgreSQL, Redis, Vercel project or billing account. No secrets belong in Terraform input
files or state; service environments use existing Secret Manager references.

Use a dedicated private GCS Terraform state bucket with versioning and access controls.
The local plan must show additive changes before applying. Do not import a production
resource into a different environment's state or use `force_destroy` for customer storage.

```sh
terraform init -backend-config="bucket=YOUR_PRIVATE_STATE_BUCKET" -backend-config="prefix=hirewiz/production/employer"
terraform plan -out=release.tfplan
terraform apply release.tfplan
```

Supply project, artifact bucket and existing API/worker service-account emails through
protected environment-specific variable files. The checked-in provider lockfile records
the reviewed provider version; commit it after `terraform init -backend=false` validation.
Private worker URL and queue environment values are documented in the deployment runbook.

Cloud Run images are built through the repository Cloud Build configuration. The legacy
`release.sh` starts with an offline source preflight before any cloud call, including
Artifact Registry or backup metadata reads. It requires a Git checkout whose full HEAD
matches the requested release, with clean source and tracked file bytes matching that
commit. It parses local migration declarations without executing them, and accepts only
the single reviewed chain ending at `20261008_0009`. Monetary schema0010, unknown heads,
branches, incomplete ancestry and unverifiable source are refused. No environment flag
or local JSON assertion can waive the refusal. A separate approved monetary cutover entry
point with independently verified legacy-writer fencing is required and is not implemented.

Run this legacy script from the exact clean checked commit. Archive-only workspaces lack
Git identity and are refused; `.gcloudignore` intentionally excludes Git metadata, so an
archive-based Cloud Build deploy step cannot use this entry point unchanged. The parent
integration removes the third `migrate-stage-verify-promote` step from `cloudbuild.yaml`;
Cloud Build now builds and pushes the immutable image only. Migration, staging and
promotion require an explicitly controlled release after exact CI and backup checks.
No source archive can invoke the unsafe monetary cutover automatically. Merely
setting a `COMMIT_SHA` substitution does not verify source identity. Local source checks
also do not bind an already uploaded image to that commit: image provenance, exact CI,
digest verification and serving-release health remain separate required release checks.
This preflight makes no claim that old writer processes or credentials have been retired.
Permitting local schema0009 source does not verify the current database schema or make
this script a safe post0010 rollback entry point. After monetary cutover, rollback must
use the separately approved paused-image/fence procedure with accounting history retained.

For a permitted schema0009 release, build a commit image and resolve its digest, prepare the exact serving
image without startup schema migration, execute one migration job,
release private workers, stage and verify the API, and promote the exact checked revision.
Stage the Vercel production deployment separately and promote it after verification.
The API keeps one service-level minimum instance to reduce idle cold starts, with its
existing request/concurrency cap and a bounded SQL pool. Idle capacity has a recurring
infrastructure cost; private batch workers can still scale to zero. This is not a latency
guarantee, and production Web Vitals are evaluated separately from local mocked checks.
The API also needs an explicit trusted-proxy setting for native account transport.
Cloud Run terminates TLS before forwarding HTTP to the container; Uvicorn only
accepts forwarded protocol headers from configured peers. The peer observed on
21 October was `169.254.169.126`. The reviewed API-only repair sets
`FORWARDED_ALLOW_IPS=127.0.0.1,169.254.169.126`; it keeps the HTTPS, signed-request,
body, path and replay checks intact. Preserve this setting during environment
replacement and fresh provisioning. Stock rolling releases copy and pin the
current API environment. Before promotion, verify the staged HTTPS redirect,
unsigned-request rejection and a fresh signed account-availability request.
Neither provider promises this exact peer permanently: after a platform/network
change, reobserve it and fail closed rather than broadening to a wildcard or
subnet. Workers do not need this API trust setting. See the official
[Uvicorn proxy settings](https://uvicorn.dev/settings/#http) and
[Cloud Run TLS contract](https://docs.cloud.google.com/run/docs/container-contract#transport-layer-encryption-tls).
Serialize releases. The migration preparation refuses an unmatched staged revision,
so operators must resolve a previous candidate before starting another release. Its
direct ASGI command supports older images whose entrypoints ignore `AUTO_DB_MIGRATE`;
the new candidate clears that override. Schema changes must still be backward compatible
with the prepared serving application.
Account-deletion object purge uses exact
object generations. Seven-day GCS soft deletion is part of the declared backup retention.
Protected release database dumps under `releases/` expire after seven days and remain
recoverable in GCS soft deletion for seven additional days. This prefix-specific rule
does not expire active application artifacts and does not provide continuous database recovery.

After releasing the private workers, grant `hirewiz-scheduler` Cloud Run Invoker on
`hirewiz-analysis-worker`, then run `python3 infra/gcp/configure_maintenance.py --apply`.
The default invocation shows a redacted plan. This configures five-minute bounded recovery
with OIDC and reads the defence-in-depth task token directly from Secret Manager in memory.
No task token enters command arguments, local files, Terraform state or console output.
Restrict Scheduler read/edit permissions because its server-side HTTP headers include the
token. The recovery endpoint publishes committed outbox work and requeues unfinished
artifact purges even while job discovery is disabled. Source refresh still respects its flag.
The analysis worker must have explicit Cloud Tasks mode, project, location, queue,
task identity, worker destinations and a matching Secret Manager task-token reference.
It also needs enqueue permission on each target queue and `iam.serviceAccountUser` on
the task identity. Do not rely on its legacy environment to provide publisher settings:
inline maintenance is incompatible with an analysis-only execution scope for employer work.

Authentication contracts:
[Scheduler OIDC](https://docs.cloud.google.com/scheduler/docs/http-target-auth),
[private Cloud Run targets](https://docs.cloud.google.com/run/docs/triggering/using-scheduler).

Official resource contracts:
[Cloud Tasks](https://registry.terraform.io/providers/hashicorp/google/7.27.0/docs/resources/cloud_tasks_queue),
[queue IAM](https://registry.terraform.io/providers/hashicorp/google/7.27.0/docs/resources/cloud_tasks_queue_iam),
[Cloud Run](https://registry.terraform.io/providers/hashicorp/google/7.27.0/docs/resources/cloud_run_v2_service).

Operational alerts use the existing project's Cloud Logging and Monitoring APIs. On
2026-10-21, the two definition metrics and four policies below were created and read back
through the normal retained GCP manager, with the user's selected signed-in account as
the sole email destination. No test notification or synthetic heartbeat was sent.

`document_refresh_alerts.tf` retains opt-in defaults. Before importing these resources
into the reviewed private Terraform state, set `document_refresh_alerts_enabled=true`,
`api_alerts_enabled=true`, and `document_refresh_notification_channels` to
`["projects/ai-resume-parser-482412/notificationChannels/586119582964625421"]`.
Reconcile the resulting plan against these existing resources; applying the full
uninitialized stack is not a monitoring activation procedure. The email channel remains
an external reviewed reference, rather than a second Terraform-managed copy.

| Terraform resource | Existing native resource name |
| --- | --- |
| `google_logging_metric.document_refresh_expiry[0]` | `projects/ai-resume-parser-482412/metrics/hirewiz_document_definition_attention` |
| `google_logging_metric.document_refresh_heartbeat[0]` | `projects/ai-resume-parser-482412/metrics/hirewiz_document_definition_heartbeat` |
| `google_monitoring_alert_policy.document_refresh_expiry[0]` | `projects/ai-resume-parser-482412/alertPolicies/16873482599735560977` |
| `google_monitoring_alert_policy.document_refresh_silent[0]` | `projects/ai-resume-parser-482412/alertPolicies/3488339065445890745` |
| `google_monitoring_alert_policy.api_errors[0]` | `projects/ai-resume-parser-482412/alertPolicies/6821016490474288404` |
| `google_monitoring_alert_policy.api_latency[0]` | `projects/ai-resume-parser-482412/alertPolicies/6821016490474289498` |

The definition policies retain the unchanged three-day validity limit, attention at
24 hours remaining, and a two-hour missing-heartbeat window. After activation, observe
a genuine `hirewiz_document_definition_maintenance_v1` event from the maintenance
workflow and its heartbeat metric. A metric-absence policy needs an initial measurement
before it can detect missing data; never forge an event to arm it. New log metric
descriptors can take time to appear in Monitoring after Logging acknowledges creation.

The API policies use built-in Cloud Run metrics for `ai-resume-parser` in `us-central1`:
at least three 5xx responses in five minutes, and worst-series five-minute p95 latency
above 5,000 milliseconds for ten minutes. The latency threshold is an initial operational
warning to tune against representative traffic, not a published SLO. These policies
monitor runtime health and definition maintenance; deployment-job failures remain in
the deployment workflow's own notification scope.

The selected email channel is enabled. Its default
`VERIFICATION_STATUS_UNSPECIFIED` is different from `UNVERIFIED`; Google did not
request channel verification. Actual prior owner-INBOX receipts establish
scanner-definition attention open/resolved and missing-heartbeat delivery. Fresh
read-only metadata confirms the listed policies and the separate terminal Cloud
Build policy remain enabled and mapped to that same channel. The owner inbox
received a terminal Cloud Build cancellation on October 28 and a failure on
October 31, both matched to native Build records. API 5xx, latency and Vercel
failure delivery remain unverified.

On November 15, the scanner attention incident opened at 08:27 UTC and closed
at 08:37 UTC as the five-minute count went from one to zero. The scheduled
monitor still reported expired definitions. The live attention policy now
explains that transition and directs operators to verify recovery from a new
`fresh` maintenance result. Readback matched the original alert conditions and
email channel after the documentation update. Preserve these settings during
deployments.
See [channel verification semantics](https://docs.cloud.google.com/monitoring/api/ref_v3/rest/v3/projects.notificationChannels)
and [metric-absence behavior](https://docs.cloud.google.com/monitoring/alerts/metric-absence).

`razorpay_webhook_alert.tf` defines an opt-in alert for HTTP 5xx responses to the
direct Razorpay callback. Use the reviewed notification channel and inspect the
plan for just this alert before activation. It matches existing Cloud Run request
logs for the exact route, method, API service and region. It extracts no log
labels and sends at most one notification per hour. Invalid signatures and other
4xx responses are outside this alert. A provider delivery failure that never
reaches Cloud Run still needs Razorpay-side monitoring. When the alert fires,
check Razorpay delivery and reconcile the affected event before taking any
action on the underlying order.

See [Cloud Run request logs](https://docs.cloud.google.com/run/docs/logging)
and [log-based alert behavior](https://docs.cloud.google.com/logging/docs/alerting/log-based-alerts).

`worker_queue_alerts.tf` adds opt-in policies for the four existing analysis and employer
queues and both private Cloud Run workers in `us-central1`. With
`worker_queue_alerts_enabled=true`, the reviewed plan should add four queue policies and
two worker policies using the same `document_refresh_notification_channels` destination.
The opt-in is disabled by default. Confirm policy and channel readback after activation
and record condition-specific delivery when a genuine incident occurs.

Each queue policy checks for more than 20 queued tasks for ten minutes. Queue depth
includes scheduled and retry work, so inspect queue state, recent dispatches and worker
errors before intervening, especially while application admission is paused. The
worker policies sum HTTP 5xx responses across revisions of each worker and alert at
three or more in five minutes. These starting thresholds cover queue depth and HTTP
failures. Task age, application-level failures returned as HTTP success, and periods
without metric samples require separate evidence. See the
[Cloud Tasks metrics](https://docs.cloud.google.com/tasks/docs/monitor) and
[Cloud Run request metrics](https://docs.cloud.google.com/stackdriver/docs/solutions/slo-monitoring/sli-metrics/req-resp-metrics).

`model_generation_alerts.tf` measures completed generation attempts in the API,
analysis worker and résumé coordinator. The application logs only a fixed provider
family, outcome and elapsed milliseconds for each admitted attempt. Elapsed time
includes client work around the provider request. The alert checks whether the
15-minute p95 exceeds 30 seconds for ten minutes. The 15-minute alignment gives
log-based metrics time to ingest late samples. Check ingestion and time-series data
after the instrumented release is serving. Missing samples are expected while
generation is disabled. See [log metric ingestion](https://docs.cloud.google.com/logging/docs/logs-based-metrics/troubleshooting).

`release_observability_dashboard.tf` adds the opt-in HireWiz production operations
dashboard. Its four panels show queue depth, worker HTTP 5xx, generation latency and
Razorpay callback failures. Enable the generation metric with the dashboard. Review
the additive Terraform plan, the existing channel, and current monitoring prices
before activation. Verify the deployed filters and dashboard under the operator's
account. Read actual delivery evidence when an incident occurs.

### Private security link wake

This source-only candidate can wake one password-reset or privacy-erasure link
by fixed notification ID and absolute expiry. Both runtime flags and the Terraform
lane remain default off. Keep immediate delivery and both existing five-minute
maintenance schedules active during qualification. This protocol does not qualify
whole-database idle time or the Free infrastructure budget.

Before creating a task, the API must commit a detached infrastructure reservation
and once-only create intent under the existing shared global money locks. There
is no default `SECURITY_MAIL_WAKE_ENVELOPE_JSON`. A separate reviewed positive-cost
envelope must bind the SHA-256 of the exact current `FREE_CORE_POLICY_JSON`, its
funding period and the `security.mail.wake.v1` route allocation. It funds one
create plus all 64 possible receiver attempts, authentication, worker CPU/memory,
SQL, logs and retained storage, including orphan/unknown/failed work. The
`dispatch_deadline_seconds=60` field is a task deadline, not a process-kill or
billable-instance duration bound. `receiver_attempt_minor` must fund the complete
native-verified startup/boost/request/shutdown, DB/log/auth and cancellation
behavior; that resource and billing envelope remains an activation gate.
The adapter uses the existing `free_core_reservations` table and common global, route, account
and shared-allocation guards; it does not add security mail to the free-core
processing operation catalog or create a `FreeCoreRequest`. `FREE_CORE_ENABLED`
does not authorize or bypass this separate wake allowance.

A fresh successful named-task create acknowledgement then precedes the funded
mail/token/outbox transaction. The exact acknowledgement is recorded atomically
with that transaction using the same ID and expiry, without changing encrypted
mail payload fields. No SQL transaction crosses a task or mail provider call.
Timeout, unknown response, `AlreadyExists` and wrong-name responses never admit
new token/outbox rows. The create intent cannot fund a repeated create, and a
60-second owner cooldown plus the explicit account and global limits bounds new
IDs. All infrastructure holds remain reserved after those outcomes, SQL rollback,
owner deletion and budget rollover; link expiry does not refund incurred or
unknown costs. The existing three-send mail envelope remains separate.

The new authenticated expiry-bearing receiver retries a missing outbox row until
the immutable expiry, so early delivery cannot acknowledge a future commit. It
commits a locked, detached worker BEGIN audit before reading the outbox and
admits at most 64 processing attempts across duplicate/parallel callbacks. A lost
BEGIN acknowledgement remains charged. Exhaustion is recorded and acknowledges
the task without further outbox processing; the unchanged sweep retains accepted
pending-mail obligations. Released or settled holds cannot fund new processing.
The receiver verifies the funded intent and exact task acknowledgement before
sending. Authentication and admission overhead are not claimed free. After
expiry it acknowledges without SQL, including orphan tasks whose final mail
transaction rolled back. The old bodyless exact-ID receiver remains for already
published committed tasks. In-flight leases, unknown-send idempotency and expired
legacy-row cancellation retain their existing behavior. The candidate queue
settings are 64 attempts and a 1200-second retry duration with 30–60 second
backoff; actual retry timing, duplicate/admission overhead and service resource/billing
bounds still need native proof.

Retain the five-minute sweep and current schedules. See
[`SECURITY_MAIL_PRECOMMIT_WAKE_LOCAL_2026-12-09.md`](../../docs/delivery/SECURITY_MAIL_PRECOMMIT_WAKE_LOCAL_2026-12-09.md)
for local evidence, funding and rollout gaps.

The queue requires a separately reviewed, internal-only Cloud Run service named
`hirewiz-security-mail-worker` in the same project and region. Use the default
`run.app` origin with Cloud Run Invoker IAM enabled. Start its reviewed,
digest-pinned image with
`uvicorn app.security_mail_worker:app --host 0.0.0.0 --port 8080 --no-access-log`.
The service entry point exposes only health and exact-ID delivery. Limit its
concurrency to one and its request timeout to less than the 60-second task
deadline. The application emits fixed status codes and receives an opaque outbox ID plus
its absolute expiry for the new route. Cloud Run request logs can contain those
path values.

Prepare the worker runtime separately from the queue caller. Existing outbox
ciphertext needs the current security-email key custody. Delivery needs the
existing approved sender, restricted Resend credential and access to the
outbox, proof, owner, candidate-state and detached mail-budget ledger rows.
Review exact grants and verified database TLS before deployment. Queue Terraform
leaves deployment, database roles, secret grants and credential versions under
the release process. The API publisher receives only `cloudtasks.tasks.create`
on this queue. The caller can invoke only the dedicated service.

With both flags off, bind the service to its project via `GOOGLE_CLOUD_PROJECT`
and set `SERVICE_ROLE=security-mail-worker`. Pin `SECURITY_MAIL_WORKER_AUDIENCE`
to the verified default origin, `SECURITY_MAIL_WORKER_CALLER_EMAIL` to the
queue's caller and `SECURITY_MAIL_WORKER_CALLER_SUBJECT` to that account's
numeric `uniqueId`. The API needs the same project and audience,
`SECURITY_MAIL_TASK_LOCATION` and `SECURITY_MAIL_TASK_QUEUE=hirewiz-security-mail-wake`.
Enable `SECURITY_MAIL_WORKER_ENABLED` in isolated staging and verify that a
real queue-generated OIDC token reaches the exact POST path and an unapproved
caller cannot reach SQL. Use synthetic outbox records and a controlled mail
provider. Verify the existing reservation table, exact audit/hold grants and an
invoice-backed complete wake envelope inside the same current shared funding
allocation. Resolve worker resource bounds, orphan/unknown reconciliation and
retained audit permissions. Turn on `SECURITY_MAIL_TASK_WAKE_ENABLED` only after
those checks and the worker and queue readbacks pass.
