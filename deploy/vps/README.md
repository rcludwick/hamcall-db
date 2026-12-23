# my-vps nightly reflector job

These files are the source of truth for the nightly reflector-directory build
that runs on my-vps (`root@74.208.108.191`). The copies on the box are installed
from here.

## What runs

A systemd timer fires at 05:30 UTC (plus up to 20 minutes of random delay,
`Persistent=true`). It starts the oneshot service, which runs
`/opt/hamcall-db/build.sh`. That script pulls `origin/main`, builds the reflector
directory, runs `verify.py`, then runs four optional steps (AllStar, EchoLink,
SatNOGS satellites, Starlink), and commits and pushes only if the output changed.
Before pushing it
rebases that one commit onto `origin/main`, because the run can last hours.

A run takes about an hour and may take several. DVRef allows 60 requests an hour
but refuses a burst, so the 40 talkgroup lists a night are fetched about a minute
apart, and a throttle is waited out and retried. Three throttles in a row end the
night's talkgroups, and the whole refresh has a 4-hour budget. The service's
`TimeoutStartSec=5h` sits above that.

Each optional step builds and then checks its own files. If either fails,
`build.sh` puts back the committed version of that step's files (or removes them
if they were never committed) and carries on. The reflectors and the other steps
still publish.

| Step | Build command | Check | Its files, under `docs/site/api/v1/` |
|---|---|---|---|
| AllStar | `hamcall-db-allstar` | `verify_allstar.py` | `allstar.json` |
| EchoLink | `hamcall-db-echolink` | `verify_echolink.py` | `echolink.json` |
| SatNOGS | `hamcall-db-satellites` | `verify_satellites.py satnogs` | `satellites/satellites.json`, `amateur.txt`, `all.txt` |
| Starlink | `hamcall-db-starlink` | `verify_satellites.py starlink` | `satellites/starlink.txt`, `starlink.json` |

The EchoLink, SatNOGS and Starlink builds each run under `timeout`, with a limit
of 10 minutes. A normal run takes under two.

### CelesTrak: one query per two hours

CelesTrak's usage policy allows software one query per data update, which is every
two hours. The Starlink step makes one request and never retries it. Before the
request, `build.sh` touches `/opt/hamcall-db/celestrak.stamp`. A run that finds
the stamp less than two hours old, such as a rerun by hand, prints a message,
skips the step and leaves the published files alone. Don't delete the stamp to
force a request.

It runs on this box because DVRef sits behind Cloudflare, which refuses GitHub
runner IP ranges. `build.sh` explains this in full.

## Layout of /opt/hamcall-db on the box

- `build.sh` - the script the service runs (copied from this directory)
- `env` - mode 600, holds `DVREF_API_TOKEN`; never committed
- `celestrak.stamp` - empty file whose date is the last CelesTrak request
- `repo/` - the clone the script builds in and pushes from
- `uv-cache/` - uv's cache (the service sandbox keeps `/root` read-only)

## Installing changes

```
ssh root@74.208.108.191 'install -m 700 /opt/hamcall-db/repo/deploy/vps/build.sh /opt/hamcall-db/build.sh && install -m 644 /opt/hamcall-db/repo/deploy/vps/hamcall-db-reflectors.{service,timer} /etc/systemd/system/ && systemctl daemon-reload'
```

Only `build.sh` and the systemd units are installed. `build.sh` is copied out of
the repo because it runs `git reset --hard` on that repo, which would rewrite it
while it runs. The Python checks (`verify.py`, `verify_allstar.py`,
`verify_echolink.py` and `verify_satellites.py`) run
straight from the repo after the reset (`uv run python deploy/vps/verify.py`), so
a change to any of them takes effect on the next run without reinstalling. The old box
copy `/opt/hamcall-db/verify.py` is no longer used and can be deleted once the new
job has run once.
