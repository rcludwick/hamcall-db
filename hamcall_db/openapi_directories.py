"""OpenAPI schemas and paths for echolink.json and the satellite files.

`reflectors.openapi_document` merges these into the one openapi.json. They live apart
because neither is part of the reflector directory: each has its own terms and builder.
"""

from __future__ import annotations

_STRING: dict[str, object] = {"type": "string"}
_DATE: dict[str, object] = {"type": "string", "format": "date"}
_URI: dict[str, object] = {"type": "string", "format": "uri"}
_BOOLEAN: dict[str, object] = {"type": "boolean"}
_COUNT: dict[str, object] = {"type": "integer", "minimum": 0}
_NULLABLE_STRING: dict[str, object] = {"type": ["string", "null"]}


def _object(properties: dict[str, object], description: str | None = None) -> dict[str, object]:
    """An object schema whose every property is required: the builders write them all."""
    schema: dict[str, object] = {
        "type": "object",
        "properties": properties,
        "required": sorted(properties),
    }
    if description:
        schema["description"] = description
    return schema


def _list_of(name: str) -> dict[str, object]:
    return {"type": "array", "items": {"$ref": f"#/components/schemas/{name}"}}


def _hertz(description: str, *, nullable: bool = True) -> dict[str, object]:
    return {"type": ["integer", "null"] if nullable else "integer", "description": description}


def _envelope(meta: dict[str, object], licence: str) -> dict[str, object]:
    """The fields all three documents share."""
    return {
        "api_version": meta["api_version"],
        "schema_version": meta["schema_version"],
        "generated": _DATE | {"description": "The date the data in the file last changed."},
        "client_refresh_days": meta["client_refresh_days"],
        "count": _COUNT,
        "attribution": _STRING | {"description": "The credit line to reproduce."},
        "license": _STRING | {"description": licence},
        "rights": _STRING,
        "modifications": _STRING,
        "sources": {
            "type": "array",
            "items": _object({"name": _STRING, "url": _URI, "fetched": _DATE}),
        },
    }


def schemas(meta: dict[str, object]) -> dict[str, object]:
    echolink_station = _object(
        {
            "node": {"type": "string", "pattern": "^[0-9]+$"},
            "callsign": _STRING,
            "type": {"type": "string", "enum": ["repeater", "link", "conference"]},
            "location": _NULLABLE_STRING,
            "first_seen": _DATE,
            "last_seen": _DATE | {"description": "Accurate to a week."},
        },
        "One EchoLink repeater, link or conference. Users are never listed.",
    )
    transmitter = _object(
        {
            "description": _STRING,
            "service": _STRING | {"description": "As SatNOGS wrote it, often `Unknown`."},
            "type": _STRING,
            "mode": _NULLABLE_STRING,
            "baud": {"type": ["number", "null"]},
            "downlink_low": _hertz("Hertz.", nullable=False),
            "downlink_high": _hertz("Top of a downlink passband, in hertz."),
            "uplink_low": _hertz("Hertz. Null unless the transmitter is amateur."),
            "uplink_high": _hertz("Top of an uplink passband, in hertz."),
            "invert": _BOOLEAN,
            "frequency_violation": _BOOLEAN,
            "amateur": _BOOLEAN | {"description": "Worked out by hamcall-db."},
            "unconfirmed": _BOOLEAN,
            "updated": _DATE,
        },
        "One transmitter SatNOGS marks active and gives a downlink.",
    )
    satellite = _object(
        {
            "norad_id": {"type": "integer", "description": "The catalogue number."},
            "name": _STRING,
            "names": {"type": "array", "items": _STRING},
            "amateur": _BOOLEAN | {"description": "True if any transmitter is amateur."},
            "transmitters": _list_of("SatelliteTransmitter"),
        }
    )
    return {
        "EchoLinkStation": echolink_station,
        "EchoLinkDirectory": _object(
            _envelope(meta, "`none-stated`: EchoLink states no licence.")
            | {"license_url": _URI, "stations": _list_of("EchoLinkStation")}
        ),
        "SatelliteTransmitter": transmitter,
        "Satellite": satellite,
        "SatelliteDirectory": _object(
            _envelope(meta, "`CC BY-SA 4.0`, also for amateur.txt and all.txt.")
            | {
                "license_url": _URI,
                "amateur_count": _COUNT,
                "element_files": {"type": "array", "items": _STRING},
                "satellites": _list_of("Satellite"),
            }
        ),
        "StarlinkDocument": _object(
            _envelope(meta, "`none-stated`: CelesTrak states no licence.")
            | {"url": _STRING | {"description": "The element file, relative to `api/v1/`."}}
        ),
    }


def _get(operation: str, summary: str, description: str, content: dict[str, object]) -> dict:
    return {
        "get": {
            "operationId": operation,
            "summary": summary,
            "responses": {"200": {"description": description, "content": content}},
        }
    }


def _json(schema: str) -> dict[str, object]:
    return {"application/json": {"schema": {"$ref": f"#/components/schemas/{schema}"}}}


def paths() -> dict[str, object]:
    text = {"text/plain": {"schema": {"type": "string"}}}
    found = {
        "/echolink.json": _get(
            "getEchoLinkDirectory",
            "EchoLink repeaters, links and conferences.",
            "The station directory.",
            _json("EchoLinkDirectory"),
        ),
        "/satellites/satellites.json": _get(
            "getSatellites",
            "Satellites with their frequencies (CC BY-SA 4.0).",
            "The satellite directory.",
            _json("SatelliteDirectory"),
        ),
        "/satellites/starlink.json": _get(
            "getStarlink",
            "Date, count and terms of the Starlink elements.",
            "The envelope for starlink.txt.",
            _json("StarlinkDocument"),
        ),
    }
    for name, operation, summary in (
        ("amateur", "getAmateurElements", "Orbital elements of the amateur satellites."),
        ("all", "getAllElements", "Orbital elements of every listed satellite."),
        ("starlink", "getStarlinkElements", "Orbital elements of Starlink, from CelesTrak."),
    ):
        found[f"/satellites/{name}.txt"] = _get(
            operation, summary, "Three-line element text.", text
        )
    return found
