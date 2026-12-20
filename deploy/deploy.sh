#!/usr/bin/env bash
# The deploy poller (ADR-0023 "Pull-based deploy on the server", ticket #225). The server pulls
# approved releases, so GitHub holds no credential to it. Started every two minutes by
# ai-trainer-deploy.timer; deploy/RUNBOOK.md, section 10, installs it.
#
# Each run looks at the newest `production` deployment created by github-actions[bot] (the
# `release` job, once the owner approves it). Only when its latest status is `queued` does it:
#   1. verify the image's provenance against release.yml (a failure stops here: nothing pulled);
#   2. mark it `in_progress` and pull the image by digest;
#   3. take a pre-migration backup (backup.sh predeploy, ADR-0023 invariant 5);
#   4. run `migrate`, set the monitor role's password, then start the app and Caddy on the new
#      image;
#   5. poll the app's /health from the Caddy container, never through Cloudflare;
#   6. record the image in app-image and its tag in app-version, start the ingest worker on it
#      (#462) and report `success`; or restore the previous app image with its tag, leaving the
#      ingest worker on the previous image, and report `failure`.
# Compose gives the app the release tag (RELEASE_TAG) as APP_VERSION, its spans'
# `service.version` (#293).
# The database is never rolled back: migrations are expand-only (ADR-0024 invariant 4), so the
# previous release runs on the new schema. Older deployments are never deployed, so an old
# approval can't take production back to an older release.
#
# Settings:
#   SITE_HOST               the host of PUBLIC_BASE_URL (/opt/ai-trainer/deploy.env); the health
#                           check's Host header
#   BACKUP_*, RCLONE_*      backup.sh's settings (/opt/ai-trainer/backup.env)
#   CREDENTIALS_DIRECTORY   set by systemd's LoadCredential=; holds `github-token`, a
#                           fine-grained token for this repository only (Deployments read and
#                           write, Attestations read). It's passed to gh alone, per call.
#   DEPLOY_ROOT             optional; default /opt/ai-trainer
#
# A run that did something ends with its outcome line (ADR-0030, #274), which Alloy ships to
# Grafana Cloud: `deploy: result=ok deployment=<id> image=<short digest>`, or on stderr
# `deploy: result=failed deployment=<id> image=<short digest>` (the reason is the line before)
# and `deploy: result=failed reason=<config|poll> exit=<n>` when it stopped before it knew of a
# queued release. An idle poll, every two minutes, prints nothing. No line holds a secret.
set -euo pipefail

REPO=stanislawK/ai-trainer
IMAGE=ghcr.io/stanislawk/ai-trainer
BOT='github-actions[bot]'
# A release tag, as the tag ruleset admits only admins to create (ADR-0023).
TAG='^v[0-9][0-9A-Za-z.+-]*$'
VERIFY_TRIES=3
VERIFY_INTERVAL=10
WAIT_TIMEOUT=120
HEALTH_POLLS=30
HEALTH_INTERVAL=3

# Until a queued release is found, any non-zero exit says so, `die` and a failed read of the
# deployments included. Replaced by `stopped` below.
reason=config
# shellcheck disable=SC2317  # called from the EXIT trap only
early_exit() {
  local status=$?
  ((status == 0)) || echo "deploy: result=failed reason=$reason exit=$status" >&2
}
trap early_exit EXIT

die() {
  echo "deploy: $*" >&2
  exit 2
}

root=${DEPLOY_ROOT:-/opt/ai-trainer}
[[ -n ${SITE_HOST:-} ]] || die "SITE_HOST is not set"
token_file=${CREDENTIALS_DIRECTORY:-}/github-token
[[ -n ${CREDENTIALS_DIRECTORY:-} && -r $token_file ]] ||
  die "no github-token credential (LoadCredential= in ai-trainer-deploy.service)"
reason=poll

# One run at a time. systemd never starts the unit while it's still running, and this covers a
# run started by hand as well.
exec 9>"$root/.deploy.lock"
if ! flock -n 9; then
  echo "deploy: another deploy is running; nothing to do"
  exit 0
fi

export GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1
# The token is read for each call and given to that gh process only: it's never exported, so
# docker and backup.sh never see it, and nothing here prints it. GH_DEBUG is blanked, so a
# debug setting left in an env file can't put gh's HTTP log in the journal.
gh_() {
  GH_DEBUG='' GH_TOKEN=$(<"$token_file") gh "$@"
}

compose() {
  docker compose --project-directory "$root" -f "$root/compose.prod.yaml" "$@"
}

# The newest deployment the release workflow created, as "<id> <ref> <digest>", where a ref that
# isn't a plain release tag reads `-`. Anyone else's deployment, a user's or another app's, is
# skipped. A failed read (an expired token, GitHub down) fails the unit, so it shows in
# `systemctl --failed`.
newest=$(gh_ api "repos/$REPO/deployments?environment=production&per_page=100" --jq "
  [.[] | select(.creator.login == \"$BOT\" and .creator.type == \"Bot\")] | first
  | select(. != null)
  | \"\(.id) \((.ref | strings | select(test(\"$TAG\"))) // \"-\") \((.payload | objects | .digest) // \"-\")\"")
[[ -n $newest ]] || exit 0
read -r id ref digest <<<"$newest"

# Acted on only while its latest status is the release job's own `queued`: a status anyone else
# posts, including this script's, never starts a deploy.
state=$(gh_ api "repos/$REPO/deployments/$id/statuses?per_page=1" --jq "
  .[0] | select(.creator.login == \"$BOT\") | .state")
[[ $state == queued ]] || exit 0

report() {
  gh_ api --method POST "repos/$REPO/deployments/$id/statuses" \
    -f state="$1" -f description="${2:0:140}" --jq .id >/dev/null
}

finished=
# Set once the digest is known, so the outcome line can name the image.
short=-
outcome() {
  echo "deploy: result=$1 deployment=$id image=$short"
}
fail() {
  # A TERM to the whole unit can kill the failing step first: the trap's exit would then cut
  # this short after `finished` is set, so neither path printed the outcome line (#328).
  trap '' TERM
  echo "deploy: deployment $id: $1" >&2
  finished=1
  # A status that can't be posted (GitHub unreachable, token expired) must not hide the outcome.
  report failure "$1" || echo "deploy: could not report the failure to GitHub" >&2
  outcome failed >&2
  exit 1
}

# Stopped any other way, by TimeoutStartSec= or an unexpected error, the deployment would stay
# `in_progress`, and only a `queued` one is ever picked up again. Once the new app has been
# started, the previous one is started again first.
switched=
previous=
previous_short=
recording_release=

# The two release markers hold the last successful release, even if a new release is
# interrupted between their writes. Preserve the absence of an old or first-deploy marker.
restore_marker() {
  local path=$1 present=$2 value=$3
  if [[ -n $present ]]; then
    printf '%s\n' "$value" >"$path"
  else
    rm -f -- "$path"
  fi
}

# shellcheck disable=SC2317  # called from the EXIT trap only
stopped() {
  trap '' TERM
  local why="deploy.sh stopped before it finished"
  local marker_restore_failed=
  if [[ -n $recording_release ]]; then
    restore_marker "$root/app-image" "$previous_image_present" "$previous" || marker_restore_failed=1
    restore_marker "$root/app-version" "$previous_version_present" "$previous_recorded_version" || marker_restore_failed=1
    if [[ -n $marker_restore_failed ]]; then
      why="$why; marker restore failed"
    fi
  fi
  if [[ -n $switched && -n $previous ]]; then
    if ! APP_IMAGE=$previous RELEASE_TAG=$previous_version compose up -d --wait \
      --wait-timeout "$WAIT_TIMEOUT" --no-deps app; then
      why="$why; rollback to $previous_short unconfirmed (Compose failed)"
    elif healthy_once "$previous"; then
      if [[ -n $marker_restore_failed ]]; then
        why="$why; rollback to $previous_short unconfirmed"
      else
        why="$why; rolled back to $previous_short"
      fi
    else
      why="$why; rollback to $previous_short unconfirmed (health check failed)"
    fi
  fi
  report failure "$why" || echo "deploy: could not report the failure to GitHub" >&2
  outcome failed >&2
}
trap 'exit 143' TERM
trap '[[ -n $finished ]] || stopped' EXIT

echo "deploy: deployment $id is queued"
# Only the owner can create a `v*` tag (ADR-0023). A branch run of an edited release.yml could
# attest an image and create a deployment as github-actions[bot] too, but not from a tag.
[[ $ref =~ $TAG ]] || fail "the deployment's ref is not a release tag"
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || fail "the payload's digest is not a sha256 digest"
image="$IMAGE@$digest"
short=${digest:0:19}
previous_image_present=
if [[ -e $root/app-image ]]; then
  previous_image_present=1
  previous=$(cat "$root/app-image")
fi
previous_short=${previous#"$IMAGE@"}
previous_short=${previous_short:0:19}
previous_version_present=
previous_recorded_version=
if [[ -e $root/app-version ]]; then
  previous_version_present=1
  previous_recorded_version=$(cat "$root/app-version")
fi
previous_version=${previous_recorded_version:-unknown}
# Every compose call from here on runs the new release, unless it sets its own.
export RELEASE_TAG=$ref

# A failed status is final, so a network blip gets two more tries before it ends the release.
for ((try = 1; ; try++)); do
  if verified=$(gh_ attestation verify "oci://$image" -R "$REPO" \
    --signer-workflow "$REPO/.github/workflows/release.yml" --source-ref "refs/tags/$ref" \
    --deny-self-hosted-runners 2>&1); then
    echo "$verified"
    break
  fi
  echo "$verified" >&2
  ((try < VERIFY_TRIES)) || fail "attestation verification failed for $short; not pulled: $(tail -n 1 <<<"$verified")"
  sleep "$VERIFY_INTERVAL"
done

report in_progress "deploying $short"
echo "deploy: deploying $image"

docker pull "$image" || fail "image pull failed for $short; nothing changed"
# Telemetry never holds up a deploy (ADR-0030 invariant 5): no --wait, and a failure only warns.
APP_IMAGE=$image compose up -d --no-deps alloy ||
  echo "deploy: alloy did not start; telemetry is off until it does" >&2
APP_IMAGE=$image compose up -d --wait --wait-timeout "$WAIT_TIMEOUT" db ||
  fail "the database did not start; nothing migrated"
"$(dirname "$0")/backup.sh" predeploy || fail "the pre-deploy backup failed; nothing migrated"
APP_IMAGE=$image compose run --rm migrate || fail "the migration failed; the app is unchanged"
# The monitor role's password, for Alloy's Postgres exporter (ADR-0030, #273). Like Alloy itself,
# it never holds up a deploy: without it only the Postgres metrics are missing. Its own outcome
# line is dropped, so this unit's journal holds only `deploy: result=` lines.
APP_IMAGE=$image "$(dirname "$0")/monitor-password.sh" "$root/alloy.env" \
  docker compose --project-directory "$root" -f "$root/compose.prod.yaml" >/dev/null ||
  echo "deploy: the monitor password was not set; Postgres metrics are off until it is" >&2

# From inside the stack: through Cloudflare, Bot Fight Mode challenges the host's own
# requests (ADR-0023, amended 2026-10-28). The Host header gets past TrustedHostMiddleware.
# /health answers 200 even when Postgres is unreachable, with "database":"unavailable".
# compose.prod.yaml requires APP_IMAGE even for `exec`.
healthy_once() {
  local body
  body=$(APP_IMAGE=$1 compose exec -T caddy wget -qO- -T 10 --header "Host: $SITE_HOST" \
    http://app:8000/health) || return 1
  [[ $body == *'"database":"ok"'* ]]
}

# Polls the app serving image $1. The timeout trap uses only one bounded probe.
healthy() {
  local poll
  for ((poll = 1; poll <= HEALTH_POLLS; poll++)); do
    healthy_once "$1" && return 0
    sleep "$HEALTH_INTERVAL"
  done
  return 1
}

# --no-deps: `migrate` has run already, and Caddy only needs (re)starting on a first deploy.
# --wait-timeout: a crash-looping app goes back to `starting` on each restart, so --wait alone
# would wait for it until the unit's timeout.
switched=1
if APP_IMAGE=$image compose up -d --wait --wait-timeout "$WAIT_TIMEOUT" --no-deps app caddy &&
  healthy "$image"; then
  recording_release=1
  echo "$image" >"$root/app-image"
  echo "$ref" >"$root/app-version"
  finished=1
  # The ingest worker (ADR-0036 invariant 6, #462) switches only now that the release is final,
  # so a failed or stopped release never needs it rolled back: the previous one keeps reading
  # the expand-only schema. Like Alloy, it never holds up chat: no --wait, a failure only warns,
  # and `unless-stopped` keeps trying.
  APP_IMAGE=$image compose up -d --no-deps ingest ||
    echo "deploy: ingest did not start; uploads wait as uploaded until it does" >&2
  # The release is live either way: say so, even if GitHub can't be told.
  report success "deployed $short" || echo "deploy: could not report the success to GitHub" >&2
  echo "deploy: deployment $id succeeded: $image"
  outcome ok
  exit 0
fi

# The previous image's alembic doesn't know the new head, so --no-deps keeps `migrate` out of
# the rollback. The schema stays as migrated.
[[ -n $previous ]] || fail "health check failed for $short; no previous release to roll back to"
if ! APP_IMAGE=$previous RELEASE_TAG=$previous_version compose up -d --wait \
  --wait-timeout "$WAIT_TIMEOUT" --no-deps app; then
  fail "health check failed for $short; rollback to $previous_short unconfirmed (Compose failed)"
fi
if healthy "$previous"; then
  fail "health check failed for $short; rolled back to $previous_short"
fi
fail "health check failed for $short; rollback to $previous_short unconfirmed, unhealthy too"
