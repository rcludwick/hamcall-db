#!/usr/bin/env bash
# ============================================================================
# Nightly reflector-directory build for hamcall-db, run on my-vps.
#
# WHY THIS RUNS HERE AND NOT IN GITHUB ACTIONS
# --------------------------------------------
# DVRef sits behind Cloudflare, which refuses GitHub-hosted runner IP ranges: a
# valid token and a correct User-Agent still get a 403 HTML block page from the
# edge, before the API authenticates anything. Verified 2026-08-26 — the same
# token returns 200 from this box and from a workstation, and a genuinely bad
# token returns a JSON 401, so it is the origin being refused, not the
# credential.
#
# The XLX registry (D-Star) is NOT behind Cloudflare and works fine from
# Actions. But a GitHub-side build would rebuild D-Star from XLX alone (892
# rows) and drop DVRef's 61 XRF entries — a 6% shrink, which passes the shrink
# guard and would silently undo this build. So the data build happens ONLY
# here, and GitHub's job is to render the site and deploy Pages on push.
#
# WHY IT COMMITS OUTPUT AND NOT THE RAW CACHE
# -------------------------------------------
# DVRef responses carry a `generated_at` that changes on every request, so
# caching raw upstream JSON in git would churn ~1.3 MB a day forever. The built
# output is content-derived and byte-stable by design: a night with no upstream
# change produces identical files and no commit at all.
# ============================================================================
set -euo pipefail

# The HDB_* variables are for tests/test_vps_deploy.py, which runs this script
# against a scratch repository with stand-ins for uv and timeout. The service
# sets none of them.
REPO=${HDB_REPO:-/opt/hamcall-db/repo}
ENV_FILE=${HDB_ENV:-/opt/hamcall-db/env}
# When CelesTrak was last asked. Outside the repo and the work dir, so it
# survives from one run to the next.
CELESTRAK_STAMP=${HDB_CELESTRAK_STAMP:-/opt/hamcall-db/celestrak.stamp}
export PATH="${HDB_BIN:-/root/.local/bin}:$PATH"
export HOME=${HDB_HOME:-/root}

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

cd "$REPO"
git fetch -q origin main
git reset -q --hard origin/main

# A fresh work dir every run. download() reuses a same-day cached file by
# design, which is right for politeness but means a warm cache silently skips
# the network — the exact trap that hid this whole problem for a while.
WORK=$(mktemp -d)
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

uv sync -q
uv run hamcall-db-reflectors --out docs/site/api/v1 --work-dir "$WORK" --dist /tmp/hdb-dist

# Refuse to publish a build that lost a network. The command already keeps
# last-good on a per-network fetch failure, so reaching here with a network
# missing entirely means something worse went wrong and should not be pushed.
uv run python deploy/vps/verify.py

# Everything below is optional. Each step has its own `if`, so a failure never
# blocks the reflectors or another step, and puts back only its own files.
API=docs/site/api/v1

# The committed version of each file, or no file if it was never committed. One
# path at a time: `git checkout` with several restores none if one is unknown.
restore() {
  local path
  for path in "$@"; do
    if git cat-file -e "HEAD:$path" 2>/dev/null; then
      git checkout -q HEAD -- "$path"
    else
      rm -f -- "$path"
    fi
  done
}

# AllStar directory.
if ! { uv run hamcall-db-allstar --out "$API" --work-dir "$WORK" \
       && uv run python deploy/vps/verify_allstar.py; }; then
  echo "WARNING: allstar step failed; publishing the reflectors without it" >&2
  restore "$API/allstar.json"
fi

# The three steps below each normally take under two minutes. `timeout` allows
# ten, so a server that trickles its answer can't eat the night; all three at
# their limit still fit in the hour the service has beyond the 4-hour
# talkgroup budget (TimeoutStartSec=5h).

# EchoLink directory.
if ! { timeout -k 30s 10m uv run hamcall-db-echolink --out "$API" \
       && uv run python deploy/vps/verify_echolink.py; }; then
  echo "WARNING: echolink step failed; publishing without its update" >&2
  restore "$API/echolink.json"
fi

# Satellites from SatNOGS. Starlink shares the folder, so name each file.
if ! { timeout -k 30s 10m uv run hamcall-db-satellites --out "$API" \
       && uv run python deploy/vps/verify_satellites.py satnogs; }; then
  echo "WARNING: satnogs step failed; publishing without its update" >&2
  restore "$API/satellites/satellites.json" "$API/satellites/amateur.txt" \
    "$API/satellites/all.txt"
fi

# Starlink from CelesTrak, whose usage policy allows one query per update, every
# two hours. One request a run, never retried, and a rerun by hand inside two
# hours makes none. The stamp is written first: no stamp, no request.
# A skipped step puts its files back too: a killed run may have left unchecked ones.
STARLINK=("$API/satellites/starlink.txt" "$API/satellites/starlink.json")
if [ -n "$(find "$CELESTRAK_STAMP" -mmin -120 2>/dev/null)" ]; then
  echo "starlink: CelesTrak was asked less than 2 hours ago; skipping"
  restore "${STARLINK[@]}"
elif ! touch "$CELESTRAK_STAMP"; then
  echo "WARNING: cannot write $CELESTRAK_STAMP; skipping starlink" >&2
  restore "${STARLINK[@]}"
elif ! { timeout -k 30s 10m uv run hamcall-db-starlink --out "$API" \
         && uv run python deploy/vps/verify_satellites.py starlink; }; then
  echo "WARNING: starlink step failed; publishing without its update" >&2
  restore "${STARLINK[@]}"
fi

if [ -z "$(git status --porcelain -- docs/site/api)" ]; then
  echo "no upstream change — nothing to commit"
  exit 0
fi

git add docs/site/api
git commit -q -m "reflectors: refresh directory ($(date -u +%F))"
# The build can run for hours now (DVRef's talkgroups are fetched about a minute
# apart), so main may have moved since the reset above. Replay this one data
# commit on top of it rather than lose the night to a refused push. A conflict
# means someone hand-edited the API files meanwhile: stop and leave it for a person.
git pull -q --rebase origin main || { git rebase --abort 2>/dev/null || true; echo "rebase onto main failed; not pushing" >&2; exit 1; }
git push -q origin main
echo "pushed $(git rev-parse --short HEAD)"
