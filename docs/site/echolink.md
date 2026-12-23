# EchoLink directory

*Last reviewed: 2026-12-22. The example and every count on this page were read
from `echolink.json` as built on 2026-12-22.*

This command downloads the EchoLink directory and picks out the audio test
server:

```bash
curl -s https://rcludwick.github.io/hamcall-db/api/v1/echolink.json \
  | jq '.stations[] | select(.callsign == "*ECHOTEST*")'
```

```json
{
  "callsign": "*ECHOTEST*",
  "first_seen": "2026-12-22",
  "last_seen": "2026-12-22",
  "location": "Audio test server",
  "node": "9999",
  "type": "conference"
}
```

[EchoLink](https://www.echolink.org/) links radio stations and computers over
the internet. Everything on it has a **node number** that others dial to
connect. `echolink.json` lists three kinds of node:

- A **repeater** node is a repeater on the air that is connected to EchoLink.
  Its callsign ends in `-R`.
- A **link** node is a single-frequency (simplex) station connected to
  EchoLink. Its callsign ends in `-L`.
- A **conference** node is a server that many stations connect to at once, so
  they all hear each other. Its name is written between asterisks.

On 2026-12-22 the file held 2,730 repeaters, 2,853 links and 234 conferences,
5,817 stations in 1,124,588 bytes. It is at
[`https://rcludwick.github.io/hamcall-db/api/v1/echolink.json`](https://rcludwick.github.io/hamcall-db/api/v1/echolink.json).
There is no API key and no query: you download the whole file and search it
yourself.

## Users are left out

EchoLink's [Current Logins page](https://www.echolink.org/logins.jsp), which
the file is built from, also lists **users**: people connected from a computer
or phone, under their bare callsign. The file leaves them out on purpose. A
list of which people were online, night after night, is a record of their
habits. The build counts the user rows, to tell a whole page from a cut one,
and does not read them or write the page to disk
(`hamcall_db/build_echolink.py`).

## The file

The envelope, with `stations` cut to the test server:

```json
{
  "api_version": "v1",
  "attribution": "EchoLink station list from EchoLink (https://www.echolink.org/).",
  "client_refresh_days": 7,
  "count": 5817,
  "generated": "2026-12-22",
  "license": "none-stated",
  "license_url": "https://github.com/rcludwick/hamcall-db/blob/main/NOTICE",
  "modifications": "Users are left out. Connection counts, connection status and online status removed; locations that look like street addresses removed; email addresses removed. Sightings are merged over time: first_seen and last_seen are added, last_seen is accurate to a week, and a station not seen for 90 days is dropped.",
  "rights": "A factual listing of repeaters, links and conferences seen on EchoLink's public Current Logins page, whose publisher states no licence. No rights are granted beyond those the upstream provides.",
  "schema_version": 1,
  "sources": [
    {
      "fetched": "2026-12-22",
      "name": "echolink",
      "url": "https://www.echolink.org/logins.jsp"
    }
  ],
  "stations": [
    {
      "callsign": "*ECHOTEST*",
      "first_seen": "2026-12-22",
      "last_seen": "2026-12-22",
      "location": "Audio test server",
      "node": "9999",
      "type": "conference"
    }
  ]
}
```

Every field below is always present (`EchoLinkDirectory` in
[`openapi.json`](https://rcludwick.github.io/hamcall-db/api/v1/openapi.json)):

| Field | Meaning |
|---|---|
| `schema_version` | `1`. |
| `api_version` | `"v1"`. |
| `generated` | The date the stations last changed. |
| `client_refresh_days` | How many days to wait between downloads: `7`. |
| `count` | Number of stations. Equals the length of `stations`. |
| `stations` | The stations, sorted by node number. |
| `license` | `none-stated`. See [Licence and credit](#licence-and-credit). |
| `license_url` | The project's NOTICE file, which records the terms. |
| `attribution` | The credit line to reproduce. |
| `rights` | What the project may and may not grant, in words. |
| `modifications` | What the build changed. |
| `sources` | One entry: the upstream's `name`, its `url`, and `fetched`, the date of the read that produced these rows. |

## One station

| Field | Type | Meaning |
|---|---|---|
| `node` | string | The node number, as digits. A string, not an integer, with leading zeros removed. |
| `callsign` | string | `W1AW-R` for a repeater, `W1AW-L` for a link, `*NAME*` for a conference. |
| `type` | string | `repeater`, `link` or `conference`. |
| `location` | string or null | What the owner typed, after the removals below. Null on 472 stations on 2026-12-22. |
| `first_seen` | date | The first day this project's build saw the station. |
| `last_seen` | date | The last day it was seen, accurate to a week. |

The build removes these from `location` (`_clean_location` in
`hamcall_db/build_echolink.py`):

- the connection count at the end, such as `[0/20]`;
- the status that a busy station shows in place of its location, such as
  "In Conference" or "Connected to";
- anything that looks like a street address, with the same check the
  [AllStar file](allstar.md#locations-that-look-like-street-addresses-are-blanked)
  uses;
- email addresses, replaced with `[email removed]`.

The address check errs towards blanking, so a location such as a frequency
followed by a town can come out null. It can also miss an address written in
an unusual way.

## What `last_seen` tells you

EchoLink's page shows only who is logged on at that moment. A repeater that is
switched off when the build runs is missing from the page, so each build merges
what it sees into the file already published:

- A station stays in the file until it has not been seen for 90 days.
- `last_seen` moves only when it is 7 or more days old. This keeps the file
  from changing on every row every night, and means the date can be up to a
  week behind.
- A node number that comes back under a different callsign starts again with a
  new `first_seen`.

The file has no online status. A `last_seen` of today does not mean the station
is on the air now.

The build keeps the published file as it is when the download fails, when the
page is cut off or has changed shape, or when it holds fewer than 3,000
stations, 1,000 repeaters, 1,000 links or 100 conferences (`MIN_STATIONS` and
`MIN_BY_TYPE` in `hamcall_db/build_echolink.py`). The build runs nightly with
the [reflector directory](reflectors/index.md) (`deploy/vps/build.sh`).

## Licence and credit

No licence or terms for this list were found, so the file says
`"license": "none-stated"`. It is redistributed as a factual listing, with
credit, under the project's policy for openly published data (NOTICE 29). No
rights pass to you beyond those EchoLink provides.

If you redistribute the data, reproduce this line, which the file also carries
in its `attribution` field:

> EchoLink station list from EchoLink (https://www.echolink.org/).
