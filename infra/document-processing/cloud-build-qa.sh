#!/bin/bash
# Trusted public-source Build controller. The final candidate image is unchanged.
set -euo pipefail
preflight_refused() { printf 'document_cloud_build_preflight_%s\n' "$1" >&2; exit 1; }
[[ "$#" -ge 2 ]] || preflight_refused arguments
mode="$1"; shift
[[ "${HOSTNAME:-}" =~ ^[a-f0-9]{12,64}$ ]] || preflight_refused hostname
# Preserve the historical Build image/request while using a client compatible
# with every Engine 29 patch in the selected worker release. Only this verified
# static CLI is extracted; no daemon from the distribution is installed/run.
umask 077
cli_scratch="$(/usr/bin/mktemp -d /tmp/hirewiz-build-cli.XXXXXXXX)" || preflight_refused cli_scratch
created=false
cleanup() {
  local result=$?
  trap - EXIT
  if [[ "$created" == true ]]; then
    "$docker" rm --force "$name" >/dev/null 2>&1 || { if [[ "$result" == 0 ]]; then result=1; fi; }
  fi
  /bin/rm -rf -- "$cli_scratch" || { if [[ "$result" == 0 ]]; then result=1; fi; }
  exit "$result"
}
trap cleanup EXIT
(
  # curl 7.68 cannot enforce --max-filesize on a chunked response. Bound writes
  # independently with an 80-MiB file limit, only in this download subprocess.
  ulimit -f 81920 || exit 1
  /usr/bin/curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --tlsv1.2 --max-redirs 3 --retry 0 --connect-timeout 10 --max-time 60 --max-filesize 83886080 \
    --output "$cli_scratch/client.tgz" \
    'https://download.docker.com/linux/static/stable/x86_64/docker-29.10.1.tgz'
) 2>/dev/null || preflight_refused cli_download
printf '%s  %s\n' '061642059fa7f2ed9b2f04a327a951cff4249585cf04b2661c2a6539197c9962' \
  "$cli_scratch/client.tgz" | /usr/bin/sha256sum --check --status 2>/dev/null || preflight_refused cli_archive
/bin/tar --extract --gzip --to-stdout --file "$cli_scratch/client.tgz" -- docker/docker \
  > "$cli_scratch/docker" 2>/dev/null || preflight_refused cli_extract
printf '%s  %s\n' 'f71558dcbb6c2e028fc5c7cf67270ef6fafd9cc865570b73700d405b2c2ebc02' \
  "$cli_scratch/docker" | /usr/bin/sha256sum --check --status 2>/dev/null || preflight_refused cli_binary
/bin/chmod 555 "$cli_scratch/docker" || preflight_refused cli_permissions
docker="$cli_scratch/docker"
builder='gcr.io/cloud-builders/docker@sha256:40c2fb4fcd0ad51376eef166c2e7b2b40a3508d5776e2bf33db3783ab39d0f2e'
self_image="$("$docker" inspect --format '{{.Image}}' "$HOSTNAME" 2>/dev/null)" || preflight_refused self_inspect
builder_image="$("$docker" image inspect --format '{{.Id}}' "$builder" 2>/dev/null)" || preflight_refused builder_inspect
[[ "$self_image" == "$builder_image" ]] || preflight_refused self_builder
native="$("$docker" info --format '{{.Architecture}} {{.OSType}} {{.CgroupVersion}}' 2>/dev/null)" || preflight_refused docker_info
[[ "$native" =~ ^([a-zA-Z0-9_]{1,16})\ ([a-z]{1,16})\ ([0-9]{1,2})$ ]] || preflight_refused runtime_shape
architecture="${BASH_REMATCH[1]}"; operating_system="${BASH_REMATCH[2]}"; cgroup="${BASH_REMATCH[3]}"
[[ "$architecture" == x86_64 || "$architecture" == amd64 ]] || preflight_refused architecture
[[ "$operating_system" == linux ]] || preflight_refused operating_system
[[ "$cgroup" == 2 ]] || preflight_refused cgroup
if [[ "$mode" == build ]]; then
  [[ "$1" == build ]] || preflight_refused build_arguments
  "$docker" "$@"
  exit
fi
[[ "$mode" == qa && "$#" -eq 4 ]]
tag="$1"; nonce="$2"; commit="$3"; qualification="$4"
[[ "$nonce" =~ ^[a-f0-9]{32}$ && "$commit" =~ ^[a-f0-9]{40}$ && "$qualification" =~ ^[a-f0-9]{64}$ ]]
[[ "$tag" == "us-central1-docker.pkg.dev/ai-resume-parser-482412/cloud-run-source-deploy/hirewiz-document-inspector:source-revision-$nonce" ]]
workspace_source="$("$docker" inspect --format '{{range .Mounts}}{{if eq .Destination "/workspace"}}{{println .Source}}{{end}}{{end}}' "$HOSTNAME")"
[[ "$workspace_source" =~ ^/[a-zA-Z0-9_./-]+$ && "$workspace_source" != '/' && "$workspace_source" != *'/../'* ]]
image_id="$("$docker" image inspect --format '{{.Id}}' "$tag")"
[[ "$image_id" =~ ^sha256:[a-f0-9]{64}$ ]]
mkdir -m 755 /workspace/.document-build-qa
install -m 555 "$docker" /workspace/.document-build-qa/docker
mkdir -m 755 /workspace/.document-build-qa/tmp
name="hirewiz-cloudbuild-qa-$nonce"
run_controller() {
  local mode="$1"
  local mounts=(--mount "type=bind,source=$workspace_source,target=/workspace")
  if [[ "$workspace_source" != /workspace ]]; then mounts+=(--mount "type=bind,source=$workspace_source,target=$workspace_source"); fi
  "$docker" create --name "$name" --pull=never --platform=linux/amd64 \
    --user=0:0 --network=none --read-only --cpus=1 --memory=1g --memory-swap=1g --pids-limit=128 \
    --cap-drop=ALL --security-opt=no-new-privileges \
    "${mounts[@]}" \
    --mount type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777 \
    --tmpfs /root:rw,noexec,nosuid,nodev,size=4m,mode=700 \
    --env PATH=/workspace/.document-build-qa:/usr/local/bin:/usr/bin:/bin \
    --env "TMPDIR=$workspace_source/.document-build-qa/tmp" \
    --entrypoint /usr/local/bin/python3 "$image_id" -I -B /workspace/infra/gcp/document_cloud_build_qa.py \
    "$mode" --image-id "$image_id" --tag "$tag" --nonce "$nonce" --commit "$commit" \
    --qualification "$qualification" --workspace-source "$workspace_source" >/dev/null
  created=true
  "$docker" start --attach "$name"
  "$docker" rm --force "$name" >/dev/null
  created=false
}
run_controller check
[[ "$("$docker" image inspect --format '{{.Id}}' "$tag")" == "$image_id" ]]
"$docker" push "$tag"
[[ "$("$docker" image inspect --format '{{.Id}}' "$tag")" == "$image_id" ]]
run_controller emit
