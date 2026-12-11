"""Last-known tank counts shared by internal counting and external bulletins.

A full hall count establishes the complete baseline.  Later patrol reports contain
only tanks that were recounted; omitted tanks keep their previous value and an
explicit zero is stored as zero.  All state lives in SQLite, so a consistent
database snapshot can be moved to another machine and used for typesetting.
"""
import json
import re

from ..codec import encode, payload_hash
from ..errors import ServiceError

COUNT_MAX = 1_000_000_000
MAX_TANKS = 64
MAX_COUNT_ROWS = 512
IDENT_RE = re.compile(r"^[\w.\-:一-鿿]{1,80}\Z", re.UNICODE)

SESSION_ALIASES = ("session_id", "count_session_id", "count_id", "round_id", "baseline_id")
COUNT_ALIASES = ("counts", "tank_counts", "counts_by_tank", "values", "numbers")
TANK_ALIASES = ("tank", "tank_id", "tank_identity")
COUNT_VALUE_ALIASES = ("count", "fish_count", "tails", "number", "value")
AT_ALIASES = ("counted_at", "observed_at", "reported_at", "at", "timestamp")


def ident(value, name="identifier", default=None):
    if value is None:
        if default is not None:
            return default
        raise ValueError(f"{name} is required")
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValueError(f"{name} must be a short stable string")
    value = value.strip()
    if not IDENT_RE.fullmatch(value):
        raise ValueError(f"{name} must use 1–80 letters, digits, '_', '.', '-', ':' or Chinese characters")
    return value


def count_value(value, name="count"):
    if type(value) is not int or isinstance(value, bool):
        raise ValueError(f"{name} must be a non-negative integer")
    if not 0 <= value <= COUNT_MAX:
        raise ValueError(f"{name} must be between 0 and {COUNT_MAX}")
    return value


def first_mapping(data, keys):
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def parse_id_list(raw, name):
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_TANKS:
        raise ValueError(f"{name} must be a list of 1–{MAX_TANKS} tank identifiers")
    result = [ident(item, name) for item in raw]
    if len(set(result)) != len(result):
        raise ValueError(f"{name} contains duplicate tank identifiers")
    return result


def coerce_count_map(raw, tank_ids=None):
    """Normalize a mapping, row list, or ``[tank, count]`` pairs to a map."""
    if isinstance(raw, dict):
        result = {}
        for tank, value in raw.items():
            tank = ident(tank, "tank identifier")
            result[tank] = count_value(value, f"count for {tank}")
        return result
    if isinstance(raw, list):
        if not 1 <= len(raw) <= MAX_COUNT_ROWS:
            raise ValueError(f"count report must contain 1–{MAX_COUNT_ROWS} rows")
        result = {}
        for row in raw:
            if isinstance(row, (list, tuple)) and len(row) == 2:
                tank, value = row
            elif isinstance(row, dict):
                tank = first_mapping(row, TANK_ALIASES + ("id", "identity"))
                value = first_mapping(row, COUNT_VALUE_ALIASES)
            else:
                raise ValueError("Each count row must be an object with tank and count")
            tank = ident(tank, "tank identifier")
            if tank in result:
                raise ValueError(f"Duplicate count for tank {tank}")
            result[tank] = count_value(value, f"count for {tank}")
        return result
    raise ValueError("counts must be an object or a list of tank/count rows")


def extract_counts(data, *, complete=False):
    raw = first_mapping(data, COUNT_ALIASES)
    singular_tank = first_mapping(data, TANK_ALIASES)
    singular_count = first_mapping(data, COUNT_VALUE_ALIASES)
    if raw is None and singular_tank is not None and singular_count is not None:
        counts = {ident(singular_tank, "tank"): count_value(singular_count, "count")}
    elif raw is not None:
        counts = coerce_count_map(raw)
    else:
        raise ValueError("A count report needs counts or tank/count")
    if not counts:
        raise ValueError("A count report must contain at least one tank")
    return counts


def normalize_tank_ids(data, counts):
    explicit = parse_id_list(first_mapping(data, ("tanks", "tank_ids", "tank_order")), "tanks")
    if explicit is not None:
        unknown = sorted(set(counts) - set(explicit))
        if unknown:
            raise ValueError(f"Counts refer to unknown tanks: {', '.join(unknown)}")
        return explicit
    ids = list(counts)
    if len(ids) > MAX_TANKS:
        raise ValueError(f"A session can contain at most {MAX_TANKS} tanks")
    return ids


def optional_revision(data):
    value = data.get("revision", data.get("sequence"))
    if value is None:
        return None
    if type(value) is not int or isinstance(value, bool) or not 1 <= value <= 2**62:
        raise ValueError("revision must be a positive integer")
    return value


def optional_at(data):
    value = first_mapping(data, AT_ALIASES)
    if value is None:
        return None
    if type(value) is not int or isinstance(value, bool) or not 0 <= value <= 4102444799:
        raise ValueError("counted_at must be a Unix timestamp")
    return value


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS aquarium_count_sessions (
            session_id TEXT PRIMARY KEY,
            tank_ids TEXT NOT NULL,
            counts TEXT NOT NULL,
            revision INTEGER NOT NULL,
            counted_at INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS aquarium_count_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL REFERENCES aquarium_count_sessions(session_id),
            revision INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('full', 'partial')),
            reported TEXT NOT NULL,
            merged TEXT NOT NULL,
            counted_at INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(session_id, revision)
        )
    """)


def load_session(db, session_id):
    return db.execute("SELECT * FROM aquarium_count_sessions WHERE session_id=?",
                      (session_id,)).fetchone()


def session_dict(row):
    if row is None:
        return None
    return {
        "session_id": row["session_id"],
        "tank_ids": json.loads(row["tank_ids"]),
        "counts": json.loads(row["counts"]),
        "revision": row["revision"],
        "counted_at": row["counted_at"],
        "updated_at": row["updated_at"],
        "baseline_digest": payload_hash(json.loads(row["counts"])),
    }


def latest_session(db):
    row = db.execute(
        "SELECT * FROM aquarium_count_sessions ORDER BY updated_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    return session_dict(row)


def start_full_count(db, data):
    if not isinstance(data, dict):
        raise ValueError("Request must be a JSON object")
    session_id = ident(first_mapping(data, SESSION_ALIASES), "session_id", "default-aquarium")
    counts = extract_counts(data, complete=True)
    tank_ids = normalize_tank_ids(data, counts)
    missing = [tank for tank in tank_ids if tank not in counts]
    if missing:
        raise ValueError(f"Full count is missing tanks: {', '.join(missing)}")
    extra = sorted(set(counts) - set(tank_ids))
    if extra:
        raise ValueError(f"Full count contains undeclared tanks: {', '.join(extra)}")
    ordered_counts = {tank: counts[tank] for tank in tank_ids}
    revision = optional_revision(data) or 1
    counted_at = optional_at(data)

    existing = load_session(db, session_id)
    if existing is not None:
        old = session_dict(existing)
        if old["tank_ids"] != tank_ids or old["counts"] != ordered_counts or old["revision"] != revision:
            raise ServiceError(409, "count_session_conflict",
                               "Count session already has a different full baseline")
        return {**old, "event": "full", "already_recorded": True, "reported": ordered_counts}

    db.execute(
        "INSERT INTO aquarium_count_sessions(session_id,tank_ids,counts,revision,counted_at) "
        "VALUES(?,?,?,?,?)",
        (session_id, encode(tank_ids), encode(ordered_counts), revision, counted_at),
    )
    db.execute(
        "INSERT INTO aquarium_count_events(session_id,revision,kind,reported,merged,counted_at) "
        "VALUES(?,?, 'full', ?, ?, ?)",
        (session_id, revision, encode(ordered_counts), encode(ordered_counts), counted_at),
    )
    row = load_session(db, session_id)
    return {**session_dict(row), "event": "full", "already_recorded": False,
            "reported": ordered_counts}


def report_patrol_counts(db, data):
    if not isinstance(data, dict):
        raise ValueError("Request must be a JSON object")
    session_id = ident(first_mapping(data, SESSION_ALIASES), "session_id", "default-aquarium")
    update = extract_counts(data)
    row = load_session(db, session_id)
    if row is None:
        raise ServiceError(404, "count_session_unknown",
                           "Start a full hall count before submitting patrol recounts")
    current = json.loads(row["counts"])
    tank_ids = json.loads(row["tank_ids"])
    unknown = sorted(set(update) - set(tank_ids))
    if unknown:
        raise ValueError(f"Reported tanks are not in the counted hall: {', '.join(unknown)}")

    supplied_revision = optional_revision(data)
    if supplied_revision is not None:
        event = db.execute(
            "SELECT reported,merged FROM aquarium_count_events WHERE session_id=? AND revision=?",
            (session_id, supplied_revision),
        ).fetchone()
        if event is not None:
            prior_reported = json.loads(event["reported"])
            if prior_reported == update:
                return {**session_dict(row), "event": "partial", "already_recorded": True,
                        "reported": update, "updated_tanks": sorted(update),
                        "retained_tanks": sorted(set(current) - set(update))}
            raise ServiceError(409, "count_revision_conflict",
                               "Revision already reports different tank counts")
        revision = supplied_revision
    else:
        revision = row["revision"] + 1

    # The merge is the whole rule: absence means "not recounted", never zero.
    merged = dict(current)
    merged.update(update)
    ordered_merged = {tank: merged[tank] for tank in tank_ids}
    counted_at = optional_at(data)

    db.execute(
        "UPDATE aquarium_count_sessions SET counts=?, revision=?, counted_at=COALESCE(?, counted_at), "
        "updated_at=CURRENT_TIMESTAMP WHERE session_id=?",
        (encode(ordered_merged), revision, counted_at, session_id),
    )
    db.execute(
        "INSERT INTO aquarium_count_events(session_id,revision,kind,reported,merged,counted_at) "
        "VALUES(?,?,'partial',?,?,?)",
        (session_id, revision, encode(update), encode(ordered_merged), counted_at),
    )
    refreshed = session_dict(load_session(db, session_id))
    return {
        **refreshed,
        "event": "partial",
        "already_recorded": False,
        "reported": update,
        "updated_tanks": sorted(update),
        "zero_reported_tanks": sorted(tank for tank, value in update.items() if value == 0),
        "retained_tanks": sorted(tank for tank in tank_ids if tank not in update),
    }


def get_baseline(db, data):
    if not isinstance(data, dict):
        raise ValueError("Request must be a JSON object")
    raw_id = first_mapping(data, SESSION_ALIASES)
    if raw_id is None:
        session = latest_session(db)
        if session is None:
            raise ServiceError(404, "count_session_unknown", "No aquarium count baseline exists")
        return session
    session_id = ident(raw_id, "session_id")
    session = session_dict(load_session(db, session_id))
    if session is None:
        raise ServiceError(404, "count_session_unknown", "No aquarium count baseline for this session")
    return session


def list_sessions(db, data):
    limit = data.get("limit", 25) if isinstance(data, dict) else 25
    if type(limit) is not int or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    rows = db.execute(
        "SELECT session_id,tank_ids,counts,revision,counted_at,updated_at FROM "
        "aquarium_count_sessions ORDER BY updated_at DESC, rowid DESC LIMIT ?", (limit,),
    ).fetchall()
    return {"sessions": [session_dict(row) for row in rows]}


# Action names are explicit and also provide short aliases for operators.
ACTIONS = {
    "start-aquarium-full-count": start_full_count,
    "start-aquarium-tank-count": start_full_count,
    "begin-aquarium-full-count": start_full_count,
    "count-aquarium-full-hall": start_full_count,
    "count-aquarium-tanks": start_full_count,
    "record-aquarium-patrol-counts": report_patrol_counts,
    "record-aquarium-tank-count": report_patrol_counts,
    "report-aquarium-tank-counts": report_patrol_counts,
    "report-aquarium-tank-count": report_patrol_counts,
    "submit-aquarium-tank-counts": report_patrol_counts,
    "submit-aquarium-tank-count": report_patrol_counts,
    "get-aquarium-count-baseline": get_baseline,
    "get-aquarium-tank-baseline": get_baseline,
    "inspect-aquarium-count-baseline": get_baseline,
    "list-aquarium-count-sessions": list_sessions,
}
