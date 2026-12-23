# Satellites

*Last reviewed: 2026-12-22. The examples and counts on this page were read on
2026-12-22 from files built that evening. Their `generated` field reads
2026-12-23, which is the date in UTC.*

This command downloads the satellite list and prints the amateur transmitters
on the International Space Station (ISS):

```bash
curl -s https://rcludwick.github.io/hamcall-db/api/v1/satellites/satellites.json \
  | jq -c '.satellites[] | select(.norad_id == 25544) | .transmitters[]
           | select(.amateur) | {description, mode, downlink_low, uplink_low}'
```

```json
{"description":"Mode V Imaging","mode":"SSTV","downlink_low":145800000,"uplink_low":null}
{"description":"Mode V/V FM (crew R1)","mode":"FM","downlink_low":145800000,"uplink_low":145200000}
{"description":"Mode V/V FM (crew R2+3)","mode":"FM","downlink_low":145800000,"uplink_low":144490000}
{"description":"Mode V APRS","mode":"AFSK","downlink_low":145825000,"uplink_low":145825000}
{"description":"Mode U - SSTV - Robot-36","mode":"SSTV","downlink_low":437550000,"uplink_low":null}
{"description":"IORS Telemetry","mode":"FSK","downlink_low":437800000,"uplink_low":null}
{"description":"Mode U - SSTV","mode":"SSTV","downlink_low":437800000,"uplink_low":null}
{"description":"Mode V/U FM - Voice Repeater CTCSS 67.0 Hz","mode":"FM","downlink_low":437800000,"uplink_low":145990000}
{"description":"Mode U APRS test","mode":"AFSK","downlink_low":437825000,"uplink_low":437825000}
```

A **downlink** is the frequency a satellite transmits on, so it is what you
tune to hear it. An **uplink** is the frequency it listens on. Frequencies are
in hertz, so `145800000` is 145.800 MHz.

To know where to point an antenna you also need **orbital elements**: a few
numbers that describe an orbit, from which a tracking program works out where
the satellite is at any moment. The usual text form, called a **TLE** (two-line
element set), has a name line and two lines of figures:

```bash
curl -s https://rcludwick.github.io/hamcall-db/api/v1/satellites/amateur.txt \
  | grep -A2 '^ISS$'
```

```text
ISS
1 25544U 98067A   26356.54333064  .00006623  00000-0  12407-3 0  9994
2 25544  51.6323  87.8343 0006760 155.6488 204.4821 15.49957443600953
```

## The files

All are under
[`api/v1/satellites/`](https://rcludwick.github.io/hamcall-db/api/v1/satellites/satellites.json).
There is no API key and no query.

| File | What it holds | Size (2026-12-22) | From |
|---|---|--:|---|
| `satellites.json` | 1,417 satellites and their frequencies | 1,479,552 bytes | SatNOGS |
| `amateur.txt` | Elements of the 190 amateur satellites | 28,399 bytes | SatNOGS |
| `all.txt` | Elements of all 1,417, amateur ones included | 213,124 bytes | SatNOGS |
| `starlink.txt` | Elements of 11,137 Starlink satellites | 1,727,009 bytes | CelesTrak |
| `starlink.json` | Date, count and terms for `starlink.txt` | under 1 KB | CelesTrak |

**For the ISS, load `amateur.txt`.** It is in `all.txt` too.

Users of [Gpredict](https://github.com/csete/gpredict), a tracking program,
describe these steps for adding a file. Open Edit, Preferences, General, TLE
Update. Add the file's web address as a TLE source, such as
`https://rcludwick.github.io/hamcall-db/api/v1/satellites/amateur.txt`. Tick
"add new satellites to local database", or satellites that Gpredict does not
already know will not appear. The author has not tested these files in
Gpredict. [Catalogue numbers](#catalogue-numbers) above 99999, written in
Alpha-5, may not work there.

[SatNOGS](https://db.satnogs.org/) is a satellite database and ground station
network run under the Libre Space Foundation.
[CelesTrak](https://celestrak.org/) publishes orbital elements. Starlink is a
separate file because of its size, about eight times `all.txt`. It has no
frequencies, and its terms differ from the SatNOGS files.

## Try a rotator on something you can hear

A **rotator** is the motor that turns an antenna. The satellites outside the
amateur service are here so that you can aim one at them and see whether you
hear anything. This lists their downlinks between 137 and 138 MHz, the most
recently updated first:

```bash
curl -s https://rcludwick.github.io/hamcall-db/api/v1/satellites/satellites.json \
  | jq -r '[.satellites[] | select(.amateur | not) | . as $s | .transmitters[]
            | select(.downlink_low >= 137000000 and .downlink_low <= 138000000)
            | [.updated, $s.norad_id, $s.name, .downlink_low, .mode]]
           | sort | reverse | .[:4][] | @tsv'
```

```text
2026-11-24	35865	METEOR M-1	137097000	LRPT
2026-08-08	6235	NOAA-2	137620000	UNKNOWN
2026-06-18	66756	Mauve	137925000	LoRa
2026-05-23	11416	NOAA 6	137500000	CW
```

Then load `all.txt` into your tracking program and wait for a pass.

!!! warning "Listening is not permission to transmit"

    A frequency in these files says where a satellite has been reported to
    transmit or listen. It gives you no right to transmit there. Transmit only
    where your licence allows.

## What "active" means

The files list transmitters that SatNOGS marks **active**. That is SatNOGS's
word, kept up to date by its contributors. It is not proof that a signal is
there today. For example, the file built on 2026-12-22 still lists NOAA 15 as
having an active transmitter, in a record last updated on 2022-09-10. Check
each transmitter's `updated` date, and expect some silent passes.

## How long elements stay good

Orbits change, so elements age. As a working rule they are good for about a
week. After that a tracking program's predictions drift. The files are rebuilt
nightly, and `client_refresh_days` is `1`.

The build leaves out a satellite whose elements are more than 30 days old, or
dated more than 2 days in the future (`MAX_AGE_DAYS` and `MAX_AHEAD_DAYS` in
`hamcall_db/build_satellites.py`).

## Catalogue numbers

Every object in orbit that is tracked has a **catalogue number**. It is
`norad_id` in the JSON and columns 3 to 7 of both element lines.

Numbers from 100000 up do not fit in five digits. The text files write them in
**Alpha-5**, where a letter stands for the first two digits: `A` is 10, `B` is
11, and so on, leaving out `I` and `O` (`hamcall_db/tle.py`). So 100144 is
written `A0144`:

```text
Object B
1 A0144U 26170B   26356.28500421  .00000708  00000-0  50229-4 0  9996
```

Older tracking software can't read Alpha-5 and may skip these satellites.
`satellites.json` always has the full number. On 2026-12-22, 70 satellites in
`satellites.json` and 605 in `starlink.txt` had numbers of this kind.

A number can be **shared**: SatNOGS sometimes has two satellites whose element
lines carry the same number, such as objects launched together that have not
been told apart. Only one is listed. The build picks the one with the newer
elements, then the one SatNOGS files under that number, then an amateur one.
If all of that is equal the choice is arbitrary but the same every night
(`select_satellites` in `hamcall_db/build_satellites.py`).

SatNOGS also gives some new satellites a temporary number of its own. The files
use the number in the element lines, so `satellites.json` and the `.txt` files
always join.

## Which transmitters count as amateur

`service` is the radio service as SatNOGS wrote it. Many amateur transmitters
are filed as `Unknown`, including SO-50's voice repeater, so filtering on
`service` would lose them. Each transmitter therefore also has an `amateur`
value, true or false, that this project works out:

1. `service` is `Amateur`: true.
2. `service` is `Unknown`: true only when all of these hold.
    - SatNOGS has not flagged a `frequency_violation`.
    - The downlink is inside one of the amateur-satellite bands below.
    - Either the uplink is inside one of those bands, or SatNOGS says the
      transmitter is IARU coordinated. The IARU (International Amateur Radio
      Union) coordinates amateur satellite frequencies.
3. Any other `service`: false.

A satellite's `amateur` value is true when any of its transmitters is. The
bands are these (`AMATEUR_SATELLITE_BANDS` in
`hamcall_db/build_satellites.py`):

| MHz | MHz |
|---|---|
| 7.000 to 7.100 | 435 to 438 |
| 14.000 to 14.250 | 1260 to 1270 |
| 18.068 to 18.168 | 2400 to 2450 |
| 21.000 to 21.450 | 5650 to 5670 |
| 24.890 to 24.990 | 5830 to 5850 |
| 28.000 to 29.700 | 10450 to 10500 |
| 144 to 146 | 24000 to 24050 |

**Uplinks are published for amateur transmitters only.** For an `Unknown`
service the uplink also has to be inside one of those bands, so an IARU
coordinated transmitter with an uplink elsewhere is marked amateur and has a
null uplink. Everything else gives downlinks only.

## The fields of `satellites.json`

| Field | Meaning |
|---|---|
| `schema_version` | `1`. |
| `api_version` | `"v1"`. |
| `generated` | The date the satellites or their frequencies last changed. New elements alone do not move it. |
| `client_refresh_days` | `1`. |
| `count` | Number of satellites. |
| `amateur_count` | Number with `amateur` true. |
| `attribution` | The credit line to reproduce. |
| `license` | `CC BY-SA 4.0`. |
| `license_url` | The licence's address. |
| `rights` | Which files the licence covers. |
| `modifications` | What the build changed. |
| `element_files` | `amateur.txt` and `all.txt`. |
| `sources` | One entry with `name`, `url` and `fetched`. |
| `satellites` | The satellites, sorted by catalogue number. |

Each satellite:

| Field | Meaning |
|---|---|
| `norad_id` | Catalogue number, as an integer. |
| `name` | The main name. |
| `names` | Other names. May be empty. |
| `amateur` | True if any transmitter is amateur. |
| `transmitters` | Its active transmitters that have a downlink. |

Each transmitter:

| Field | Meaning |
|---|---|
| `description` | SatNOGS's label for it. |
| `service` | Radio service, as SatNOGS wrote it. |
| `type` | SatNOGS's kind: `Transmitter`, `Transceiver` or `Transponder`. |
| `mode` | Modulation, such as `FM`, or null. |
| `baud` | Data rate, or null. |
| `downlink_low` | Downlink frequency, or the bottom of a passband. |
| `downlink_high` | Top of a downlink passband, or null. For a single frequency it can equal `downlink_low` or be null. |
| `uplink_low` | Uplink frequency, or the bottom of a passband. Null unless published. |
| `uplink_high` | Top of an uplink passband, or null. |
| `invert` | True for an inverting transponder, which flips the passband: a higher uplink comes out as a lower downlink. |
| `frequency_violation` | SatNOGS's flag that the transmitter's frequency breaks the allocation rules. |
| `amateur` | See [above](#which-transmitters-count-as-amateur). |
| `unconfirmed` | SatNOGS's flag that the entry has not been confirmed. Treat it with extra doubt. |
| `updated` | The day SatNOGS last changed the record. |

## The fields of `starlink.json`

`starlink.json` describes `starlink.txt` and lists no satellites of its own.

| Field | Meaning |
|---|---|
| `schema_version` | `1`. |
| `api_version` | `"v1"`. |
| `generated` | The date the elements last changed. |
| `client_refresh_days` | `1`. |
| `count` | Number of satellites in `starlink.txt`. |
| `url` | The element file, relative to `api/v1/`. |
| `attribution` | The credit line. |
| `license` | `none-stated`. |
| `rights` | The terms, in words. |
| `modifications` | What the build changed. |
| `sources` | One entry with `name`, `url` and `fetched`. |

## How the files are built

The nightly job runs two separate steps (`deploy/vps/build.sh`). A failed
download or check leaves that step's published files as they were.

- The SatNOGS step refuses fewer than 100 amateur or 800 satellites in all, or
  a drop of more than a third (`hamcall_db/build_satellites.py`).
- The Starlink step asks CelesTrak once a night and never retries. It refuses
  fewer than 5,000 satellites or a drop of more than a third
  (`hamcall_db/build_starlink.py`).

## Licence and credit

`satellites.json`, `amateur.txt` and `all.txt` are
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) (NOTICE 30).
You may use them commercially. You must credit the source, and if you publish
an adapted version you must release it under the same licence. The text files
hold only element lines, so the licence statement for them is in
`satellites.json`. Credit:

> Satellite data from the SatNOGS database (https://db.satnogs.org/), Libre Space Foundation.

`starlink.txt` and `starlink.json` are not under that licence. No licence for
republishing CelesTrak's data was found, so they are labelled `none-stated`
(NOTICE 31). Keep them apart from the SatNOGS files when you redistribute.
Credit:

> Starlink orbital elements from CelesTrak (https://celestrak.org/).
