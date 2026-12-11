"""Issue-wide range conventions for outside aquarium count announcements.

An issue has immutable candidate base sheets (complete tank count vectors).
Two exhibition halls each request a range containing their group's total and
state the largest permitted endpoint difference.  The service selects a
Pareto-nondominated per-sheet pair of ranges.  Every trial pair must leave at
least two possible reserve-pool counts among the candidate sheets.

A later supplement uses new hall groups/tolerances but the same sheets.  Its
ranges are additionally filtered against the immutable first-print ranges so
that the two publications together still hide the reserve count.
"""
import json
import time

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import aquarium_count as counts

MAX_SHEETS = 200
MAX_GAP = 10_000
SCHEMA = "aquarium-bulletin-convention/v1"

ISSUE_ID_ALIASES = ("issue_id", "period_id", "issue_number", "issue_no", "issue", "period", "期号")
SHEET_ALIASES = ("sheets", "base_sheets", "base_orders", "candidate_sheets", "candidates",
                 "base_lists", "orders", "底单")
TANK_ALIASES = ("tanks", "tank_ids", "tank_order", "all_tanks")
RESERVE_ALIASES = ("reserve_tank", "reserve_tank_id", "reserve", "secret_tank",
                   "reserved_tank", "retention_tank", "保留池")
RESERVE_LIST_ALIASES = ("reserve_tanks", "reserve_tank_ids", "secret_tanks", "保留池")
HALL_ALIASES = ("halls", "hall_groups", "groups", "hall_requests", "exhibition_halls",
                "hall_reports", "reports", "展厅")
HALL_ID_ALIASES = ("hall_id", "hall", "id", "name", "group_id", "hall_name")
HALL_TANK_ALIASES = ("tanks", "tank_ids", "group_tanks", "members", "group", "tank")
GAP_ALIASES = ("max_gap", "max_difference", "max_endpoint_difference", "endpoint_limit",
               "tolerance", "allowance", "max_width", "max_span", "width_limit", "spread",
               "max_diff", "差几尾", "宽限")
ACTUAL_SHEET_ALIASES = ("actual_sheet_id", "actual_id", "selected_sheet_id", "chosen_sheet_id",
                         "actual_base_sheet_id")
SESSION_ALIASES = counts.SESSION_ALIASES
PRINT_ID_ALIASES = ("print_id", "publication_id", "edition_id", "刊印id")


class Unprintable(ServiceError):
    def __init__(self, message, code="bulletin_unprintable"):
        super().__init__(422, code, message)


def _ident(value, name, default=None):
    return counts.ident(value, name, default)


def _int(value, name, minimum, maximum):
    if type(value) is not int or isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _first(data, keys):
    return counts.first_mapping(data, keys)


def _id_list(raw, name):
    return counts.parse_id_list(raw, name)


def _parse_sheet(item, index, explicit_tanks):
    auto_id = f"sheet-{index + 1}"
    if isinstance(item, (list, tuple)):
        if len(item) == 2 and isinstance(item[0], str) and isinstance(item[1], (list, dict)):
            sheet_id = _ident(item[0], "sheet_id", auto_id)
            raw_counts = item[1]
        else:
            sheet_id = auto_id
            raw_counts = list(item)
    elif isinstance(item, dict):
        sheet_id = _ident(_first(item, ("sheet_id", "id", "code", "label", "name", "number", "底单号")),
                          "sheet_id", auto_id)
        raw_counts = _first(item, ("counts", "tank_counts", "counts_by_tank", "values",
                                   "fish_counts", "numbers", "尾数"))
        if raw_counts is None:
            metadata = {"sheet_id", "id", "code", "label", "name", "number", "底单号",
                        "tanks", "tank_ids", "reserve_tank"}
            remaining = {k: v for k, v in item.items() if k not in metadata}
            if remaining and all(type(v) is int and not isinstance(v, bool) for v in remaining.values()):
                raw_counts = remaining
    else:
        raise ValueError(f"Base sheet {index + 1} must be an object or an array")

    if isinstance(raw_counts, dict):
        result = counts.coerce_count_map(raw_counts)
    elif isinstance(raw_counts, list):
        rows = raw_counts
        if explicit_tanks is not None and all(isinstance(v, int) and not isinstance(v, bool) for v in rows):
            if len(rows) != len(explicit_tanks):
                raise ValueError(f"Sheet {sheet_id} has {len(rows)} values for {len(explicit_tanks)} tanks")
            result = {tank: counts.count_value(value, f"count for {tank}")
                      for tank, value in zip(explicit_tanks, rows)}
        else:
            mapped = counts.coerce_count_map(rows)
            if explicit_tanks is not None and set(mapped) != set(explicit_tanks):
                raise ValueError(f"Sheet {sheet_id} does not cover every declared tank")
            result = mapped
    else:
        raise ValueError(f"Sheet {sheet_id} needs a counts object or ordered values")
    return sheet_id, result


def parse_halls(raw, tank_ids):
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError("Exactly two exhibition hall groups are required")
    halls = []
    seen_ids = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"Hall {index + 1} must be an object")
        default_id = f"hall-{index + 1}"
        hall_id = _ident(_first(item, HALL_ID_ALIASES), "hall_id", default_id)
        if hall_id in seen_ids:
            raise ValueError(f"Duplicate hall identifier {hall_id}")
        seen_ids.add(hall_id)
        tank_raw = _first(item, HALL_TANK_ALIASES)
        tanks = _id_list(tank_raw if tank_raw is not None else hall_id, f"halls[{index}].tanks")
        # A bare string was converted to a one-element list by parse_id_list.
        unknown = sorted(set(tanks) - set(tank_ids))
        if unknown:
            raise ValueError(f"Hall {hall_id} references unknown tanks: {', '.join(unknown)}")
        gap_raw = _first(item, GAP_ALIASES)
        max_gap = 0 if gap_raw is None else _int(gap_raw, "max_gap", 0, MAX_GAP)
        halls.append({"hall_id": hall_id, "tanks": tanks, "max_gap": max_gap})
    return halls


def parse_reserve_tanks(data, tank_ids, halls):
    raw_list = _first(data, RESERVE_LIST_ALIASES)
    raw_single = _first(data, RESERVE_ALIASES)
    if raw_list is not None:
        secret = _id_list(raw_list, "reserve_tanks")
    elif raw_single is not None:
        secret = _id_list(raw_single, "reserve_tank")
    else:
        secret = []
        lowered = {tank.lower(): tank for tank in tank_ids}
        for needle in ("reserve", "reserved", "retention", "keep", "baoliu", "保留"):
            matches = [original for lowered_id, original in lowered.items() if needle in lowered_id.lower()]
            if matches:
                secret = matches
                break
        if not secret:
            reported = {tank for hall in halls for tank in hall["tanks"]}
            secret = [tank for tank in tank_ids if tank not in reported]
    if not secret:
        raise ValueError("A reserve pool tank must be designated")
    unknown = sorted(set(secret) - set(tank_ids))
    if unknown:
        raise ValueError(f"Reserve pool references unknown tanks: {', '.join(unknown)}")
    reported = {tank for hall in halls for tank in hall["tanks"]}
    overlap = sorted(set(secret) & reported)
    if overlap:
        raise ValueError(f"Reserve pool count must not be reported by a hall group: {', '.join(overlap)}")
    return secret


def parse_issue_spec(data, *, issue_id=None):
    if not isinstance(data, dict):
        raise ValueError("Request must be a JSON object")
    source = data
    for nested_key in ("issue", "bulletin", "publication", "print_request", "convention_request"):
        nested = data.get(nested_key)
        if isinstance(nested, dict) and _first(nested, SHEET_ALIASES) is not None:
            source = nested
            break

    explicit_tanks = _id_list(_first(source, TANK_ALIASES), "tanks")
    raw_sheets = _first(source, SHEET_ALIASES)
    if not isinstance(raw_sheets, list) or not 1 <= len(raw_sheets) <= MAX_SHEETS:
        raise ValueError(f"sheets must be a list of 1–{MAX_SHEETS} base orders")

    parsed_sheets = []
    seen_sheet_ids = set()
    inferred_orders = []
    for index, item in enumerate(raw_sheets):
        sheet_id, counts = _parse_sheet(item, index, explicit_tanks)
        if sheet_id in seen_sheet_ids:
            raise ValueError(f"Duplicate base sheet identifier {sheet_id}")
        seen_sheet_ids.add(sheet_id)
        parsed_sheets.append({"sheet_id": sheet_id, "counts": counts})
        inferred_orders.append(list(counts.keys()))

    if explicit_tanks is not None:
        tank_ids = explicit_tanks
        for sheet in parsed_sheets:
            if set(sheet["counts"]) != set(tank_ids):
                raise ValueError(f"Base sheet {sheet['sheet_id']} must write every declared tank")
            sheet["counts"] = {tank: sheet["counts"][tank] for tank in tank_ids}
    else:
        first_order = inferred_orders[0]
        if all(order == first_order for order in inferred_orders):
            tank_ids = first_order
        else:
            tank_ids = sorted({tank for order in inferred_orders for tank in order})
        for sheet in parsed_sheets:
            missing = [tank for tank in tank_ids if tank not in sheet["counts"]]
            if missing:
                raise ValueError(f"Base sheet {sheet['sheet_id']} is missing tanks: {', '.join(missing)}")
            sheet["counts"] = {tank: sheet["counts"][tank] for tank in tank_ids}

    halls = parse_halls(_first(source, HALL_ALIASES), tank_ids)
    secret_tanks = parse_reserve_tanks(source, tank_ids, halls)

    requested_id = issue_id or _first(source, ISSUE_ID_ALIASES) or _first(data, ISSUE_ID_ALIASES)
    if requested_id is None:
        core_for_id = {"tank_ids": tank_ids, "secret_tanks": secret_tanks, "sheets": parsed_sheets}
        issue_id = "issue-" + payload_hash(core_for_id)[:16]
    else:
        issue_id = _ident(requested_id, "issue_id")

    core = {
        "issue_id": issue_id,
        "tank_ids": tank_ids,
        "secret_tanks": secret_tanks,
        "sheets": parsed_sheets,
    }
    spec = {**core, "halls": halls}
    spec["core_digest"] = payload_hash(core)
    spec["digest"] = payload_hash({**core, "halls": halls})
    return spec


def core_digest(spec):
    return payload_hash({
        "issue_id": spec["issue_id"],
        "tank_ids": spec["tank_ids"],
        "secret_tanks": spec["secret_tanks"],
        "sheets": spec["sheets"],
    })


def _group_totals(spec, halls=None):
    halls = halls or spec["halls"]
    return [[sum(sheet["counts"][tank] for tank in hall["tanks"]) for sheet in spec["sheets"]]
            for hall in halls]


def _interval_options(total, max_gap, candidate_values):
    options = []
    seen = set()
    for low in candidate_values:
        if low > total:
            continue
        for high in candidate_values:
            if high < total:
                continue
            span = high - low
            if span > max_gap or low < 0:
                continue
            key = (low, high)
            if key not in seen:
                seen.add(key)
                options.append({"low": low, "high": high, "span": span})
    options.sort(key=lambda item: (item["span"], item["low"], item["high"]))
    return options


def _interval_mask(options, totals):
    masks = []
    for option in options:
        mask = 0
        low, high = option["low"], option["high"]
        for index, total in enumerate(totals):
            if low <= total <= high:
                mask |= 1 << index
        masks.append(mask)
    return masks


def _secret_masks(spec):
    groups = {}
    for index, sheet in enumerate(spec["sheets"]):
        key = tuple(sheet["counts"][tank] for tank in spec["secret_tanks"])
        groups.setdefault(key, 0)
        groups[key] |= 1 << index
    return list(groups.values())


def _has_two_secret_values(mask, secret_masks):
    found = 0
    for secret_mask in secret_masks:
        if mask & secret_mask:
            found += 1
            if found >= 2:
                return True
    return False


def _prior_compatibility_mask(prior, sheet_index, spec):
    """Candidate sheets explained by one trial pair in the first edition."""
    mask = (1 << len(spec["sheets"])) - 1
    prior_halls = prior.get("halls", [])
    prior_rows = prior.get("ranges_by_sheet", [])
    if sheet_index >= len(prior_rows):
        return mask
    row = prior_rows[sheet_index]
    prior_ranges = row.get("ranges", []) if isinstance(row, dict) else row
    prior_totals = _group_totals(spec, prior_halls)
    for hall_index, interval in enumerate(prior_ranges):
        if hall_index >= len(prior_halls):
            break
        low, high = _range_bounds(interval)
        hall_totals = prior_totals[hall_index]
        for candidate_index, total in enumerate(hall_totals):
            if not (low <= total <= high):
                mask &= ~(1 << candidate_index)
    return mask


def _range_bounds(value):
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return int(value[0]), int(value[1])
    if isinstance(value, dict):
        for low_key, high_key in (("low", "high"), ("lower", "upper"), ("min", "max"),
                                  ("start", "end"), ("left", "right")):
            if low_key in value and high_key in value:
                return int(value[low_key]), int(value[high_key])
        if "range" in value and isinstance(value["range"], (list, tuple)) and len(value["range"]) == 2:
            return int(value["range"][0]), int(value["range"][1])
    raise ValueError("Stored range is malformed")


def plan_convention(spec, prior=None, edition=1, kind="first"):
    """Return a selected Pareto-safe convention or raise Unprintable."""
    sheets = spec["sheets"]
    halls = spec["halls"]
    sheet_count = len(sheets)
    totals = _group_totals(spec)
    candidate_values = [sorted(set(column)) for column in totals]
    options = []
    masks = []
    for hall_index, hall in enumerate(halls):
        hall_options = []
        hall_masks = []
        for sheet_index in range(sheet_count):
            opts = _interval_options(totals[hall_index][sheet_index], hall["max_gap"],
                                     candidate_values[hall_index])
            hall_options.append(opts)
            hall_masks.append(_interval_mask(opts, totals[hall_index]))
        options.append(hall_options)
        masks.append(hall_masks)

    secret_masks = _secret_masks(spec)
    valid_by_sheet = []
    for sheet_index in range(sheet_count):
        prior_mask = ((1 << sheet_count) - 1 if prior is None
                      else _prior_compatibility_mask(prior, sheet_index, spec))
        choices = []
        for option0_index, option0 in enumerate(options[0][sheet_index]):
            mask0 = masks[0][sheet_index][option0_index]
            for option1_index, option1 in enumerate(options[1][sheet_index]):
                compatible = mask0 & masks[1][sheet_index][option1_index] & prior_mask
                if not _has_two_secret_values(compatible, secret_masks):
                    continue
                choices.append({
                    "w0": option0["span"], "w1": option1["span"],
                    "r0": option0, "r1": option1,
                })
        if not choices:
            label = sheets[sheet_index].get("sheet_id", sheet_index + 1)
            if prior is None:
                raise Unprintable(
                    f"No allowed pair of ranges can hide the reserve count for base sheet {label}")
            raise Unprintable(
                f"No supplement ranges can preserve reserve ambiguity with the first print "
                f"for base sheet {label}", code="supplement_unprintable")
        valid_by_sheet.append(choices)

    def select_priority(first_hall_index):
        second = 1 - first_hall_index
        minima = []
        for choices in valid_by_sheet:
            minima.append(min(choice[f"w{first_hall_index}"] for choice in choices))
        primary_max = max(minima)
        selected = []
        secondary_max = 0
        for sheet_index, choices in enumerate(valid_by_sheet):
            allowed = [choice for choice in choices
                       if choice[f"w{first_hall_index}"] <= primary_max]
            choice = min(allowed, key=lambda item: (
                item[f"w{second}"], item[f"w{first_hall_index}"],
                item[f"r{first_hall_index}"]["low"], item[f"r{first_hall_index}"]["high"],
                item[f"r{second}"]["low"], item[f"r{second}"]["high"],
            ))
            selected.append(choice)
            secondary_max = max(secondary_max, choice[f"w{second}"])
        primary_actual = max(choice[f"w{first_hall_index}"] for choice in selected)
        return selected, [primary_actual, secondary_max] if first_hall_index == 0 else [
            secondary_max, primary_actual]

    selected, margins = select_priority(0)
    _, reverse_margins = select_priority(1)

    ranges_by_sheet = []
    for sheet_index, sheet in enumerate(sheets):
        choice = selected[sheet_index]
        ranges = []
        for hall_index, range_key in ((0, "r0"), (1, "r1")):
            interval = choice[range_key]
            ranges.append({
                "hall_id": halls[hall_index]["hall_id"],
                "low": interval["low"],
                "high": interval["high"],
                "span": interval["span"],
            })
        ranges_by_sheet.append({"sheet_id": sheet["sheet_id"], "ranges": ranges})

    return {
        "schema": SCHEMA,
        "issue_id": spec["issue_id"],
        "edition": edition,
        "kind": kind,
        "halls": [dict(hall) for hall in halls],
        "tank_ids": list(spec["tank_ids"]),
        "selection": {
            "policy": "ordered-hall-priority",
            "hall_order": [hall["hall_id"] for hall in halls],
            "max_spans": margins,
            "priority_frontier": [
                {"priority": halls[0]["hall_id"], "max_spans": margins},
                {"priority": halls[1]["hall_id"], "max_spans": reverse_margins},
            ],
            "pareto_optimal": True,
        },
        "privacy": {"required_distinct_reserve_values": 2, "checked_sheets": sheet_count},
        "ranges_by_sheet": ranges_by_sheet,
    }


def configure(db):
    counts.configure(db)
    db.execute("""
        CREATE TABLE IF NOT EXISTS bulletin_issues (
            issue_id TEXT PRIMARY KEY,
            tank_ids TEXT NOT NULL,
            secret_tanks TEXT NOT NULL,
            sheets TEXT NOT NULL,
            spec_digest TEXT NOT NULL,
            actual_sheet_id TEXT,
            actual_counts TEXT,
            count_session_id TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS bulletin_prints (
            print_id TEXT PRIMARY KEY,
            issue_id TEXT NOT NULL REFERENCES bulletin_issues(issue_id),
            edition INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('first', 'supplement')),
            request_digest TEXT NOT NULL,
            halls TEXT NOT NULL,
            convention TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            UNIQUE(issue_id, edition)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS bulletin_print_issue ON bulletin_prints(issue_id, edition)
    """)


def now():
    return int(time.time())


def issue_row(db, issue_id, *, required=True):
    row = db.execute("SELECT * FROM bulletin_issues WHERE issue_id=?", (issue_id,)).fetchone()
    if row is None and required:
        raise ServiceError(404, "bulletin_issue_unknown", f"No bulletin issue {issue_id}")
    return row


def print_row(db, issue_id, edition=None, print_id=None):
    if print_id is not None:
        row = db.execute("SELECT * FROM bulletin_prints WHERE print_id=?", (print_id,)).fetchone()
        if row is None:
            raise ServiceError(404, "bulletin_print_unknown", f"No bulletin print {print_id}")
        if row["issue_id"] != issue_id:
            raise ServiceError(404, "bulletin_print_unknown", "Print does not belong to issue")
        return row
    if edition is not None:
        row = db.execute("SELECT * FROM bulletin_prints WHERE issue_id=? AND edition=?",
                          (issue_id, edition)).fetchone()
        if row is None:
            raise ServiceError(404, "bulletin_edition_unknown",
                               f"Issue {issue_id} has no edition {edition}")
        return row
    return db.execute("SELECT * FROM bulletin_prints WHERE issue_id=? ORDER BY edition ASC LIMIT 1",
                      (issue_id,)).fetchone()


def stored_spec(row):
    return {
        "issue_id": row["issue_id"],
        "tank_ids": json.loads(row["tank_ids"]),
        "secret_tanks": json.loads(row["secret_tanks"]),
        "sheets": json.loads(row["sheets"]),
    }


def resolve_actual(db, spec, data):
    sheet_id = _first(data, ACTUAL_SHEET_ALIASES)
    session_id = _first(data, SESSION_ALIASES)
    if session_id is not None:
        session = counts.load_session(db, counts.ident(session_id, "session_id"))
        if session is None:
            raise ServiceError(404, "count_session_unknown",
                               "The linked count baseline does not exist")
        current = json.loads(session["counts"])
        matches = [sheet["sheet_id"] for sheet in spec["sheets"] if sheet["counts"] == current]
        if not matches:
            raise Unprintable("The shared count baseline is not one of the listed base sheets",
                              code="actual_baseline_mismatch")
        if sheet_id is not None and sheet_id not in matches:
            raise ServiceError(409, "actual_baseline_conflict",
                               "Requested actual sheet disagrees with the shared count baseline")
        return matches[0], encode(current), str(session_id)
    if sheet_id is not None:
        sheet = next((item for item in spec["sheets"] if item["sheet_id"] == sheet_id), None)
        if sheet is None:
            raise ServiceError(404, "base_sheet_unknown", f"No base sheet {sheet_id}")
        return sheet_id, encode(sheet["counts"]), None
    return None, None, None


def public_ranges(convention, actual_sheet_id):
    row = next((item for item in convention["ranges_by_sheet"]
                if item["sheet_id"] == actual_sheet_id), None)
    if row is None:
        raise ServiceError(409, "actual_sheet_missing_from_convention",
                           "The actual base sheet has no printed ranges")
    return [{"hall_id": item["hall_id"], "low": item["low"], "high": item["high"]}
            for item in row["ranges"]]


def announcement_for(db, issue, print):
    if not issue["actual_sheet_id"]:
        raise ServiceError(409, "bulletin_actual_not_revealed",
                           "The actual base sheet has not been linked to this issue")
    convention = json.loads(print["convention"])
    return {
        "issue_id": issue["issue_id"],
        "edition": print["edition"],
        "ranges": public_ranges(convention, issue["actual_sheet_id"]),
    }


def result_for(db, issue, print_row, *, created=False):
    convention = json.loads(print_row["convention"])
    announcement = None
    if issue["actual_sheet_id"]:
        announcement = announcement_for(db, issue, print_row)
    return {
        "issue_id": issue["issue_id"],
        "period": issue["issue_id"],
        "edition": print_row["edition"],
        "kind": print_row["kind"],
        "print_id": print_row["print_id"],
        "status": "published",
        "created": created,
        "convention": convention,
        "announcement": announcement,
    }


def _normalize_print_request(data, spec):
    return payload_hash({"issue": {
        "issue_id": spec["issue_id"], "tank_ids": spec["tank_ids"],
        "secret_tanks": spec["secret_tanks"], "sheets": spec["sheets"],
    }, "halls": spec["halls"]})


def publish_first(db, data):
    spec = parse_issue_spec(data)
    issue = issue_row(db, spec["issue_id"], required=False)
    request_digest = _normalize_print_request(data, spec)
    print_id_raw = _first(data, PRINT_ID_ALIASES)

    if issue is not None:
        existing_core = stored_spec(issue)
        if payload_hash(existing_core) != spec["core_digest"]:
            raise ServiceError(409, "bulletin_issue_conflict",
                               "Issue number already uses different tanks or candidate base sheets")
        first = db.execute("SELECT * FROM bulletin_prints WHERE issue_id=? AND edition=1",
                           (spec["issue_id"],)).fetchone()
        if first is None:
            # Defensive: issue exists without its first print is not possible through this API.
            raise ServiceError(409, "bulletin_issue_incomplete", "Issue has no first print")
        same_digest = first["request_digest"] == request_digest
        requested_print_id = _ident(print_id_raw, "print_id") if print_id_raw is not None else None
        same_print = requested_print_id is not None and first["print_id"] == requested_print_id
        if same_print and not same_digest:
            raise ServiceError(409, "print_id_conflict",
                               "Print identifier already names a different print request")
        if same_digest or same_print:
            return result_for(db, issue, first, created=False)
        raise ServiceError(409, "first_print_conflict",
                           "The first print convention is immutable; submit changed groups as a supplement")

    convention = plan_convention(spec, prior=None, edition=1, kind="first")
    actual_id, actual_counts, session_id = resolve_actual(db, spec, data)
    timestamp = now()
    default_print_id = f"{spec['issue_id']}:first"
    print_id = _ident(print_id_raw, "print_id", default_print_id)
    if db.execute("SELECT 1 FROM bulletin_prints WHERE print_id=?", (print_id,)).fetchone():
        raise ServiceError(409, "print_id_conflict", "Print identifier is already used")

    db.execute(
        "INSERT INTO bulletin_issues(issue_id,tank_ids,secret_tanks,sheets,spec_digest,"
        "actual_sheet_id,actual_counts,count_session_id,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (spec["issue_id"], encode(spec["tank_ids"]), encode(spec["secret_tanks"]),
         encode(spec["sheets"]), spec["core_digest"], actual_id, actual_counts, session_id,
         timestamp, timestamp),
    )
    db.execute(
        "INSERT INTO bulletin_prints(print_id,issue_id,edition,kind,request_digest,halls,convention,created_at) "
        "VALUES(?,?,1,'first',?,?,?,?)",
        (print_id, spec["issue_id"], request_digest, encode(spec["halls"]),
         encode(convention), timestamp),
    )
    issue = issue_row(db, spec["issue_id"])
    first = print_row(db, spec["issue_id"], edition=1)
    return result_for(db, issue, first, created=True)


def publish_supplement(db, data):
    if not isinstance(data, dict):
        raise ValueError("Request must be a JSON object")
    issue_id = _ident(_first(data, ISSUE_ID_ALIASES) or data.get("issue"), "issue_id")
    issue = issue_row(db, issue_id)
    first = print_row(db, issue_id, edition=1)
    first_convention = json.loads(first["convention"])

    core = stored_spec(issue)
    source = data
    nested = data.get("supplement") if isinstance(data.get("supplement"), dict) else None
    if nested is not None and _first(nested, HALL_ALIASES) is not None:
        source = nested
    new_halls_raw = _first(source, HALL_ALIASES)
    if new_halls_raw is None and _first(data, HALL_ALIASES) is None:
        raise ValueError("A supplement requires the new two hall group requests")
    # Reuse the immutable issue core; only the hall request is replaced.
    supplement_data = {
        "issue_id": issue_id,
        "tanks": core["tank_ids"],
        "reserve_tanks": core["secret_tanks"],
        "sheets": core["sheets"],
        "halls": new_halls_raw,
    }
    spec = parse_issue_spec(supplement_data)
    if spec["core_digest"] != issue["spec_digest"]:
        raise ServiceError(409, "bulletin_issue_conflict",
                           "A supplement must reuse the same tanks and candidate base sheets")

    request_digest = payload_hash({"issue_id": issue_id, "halls": spec["halls"]})
    print_id_raw = _first(data, PRINT_ID_ALIASES)
    requested_print_id = _ident(print_id_raw, "print_id") if print_id_raw is not None else None
    existing = db.execute(
        "SELECT * FROM bulletin_prints WHERE issue_id=? AND kind='supplement' "
        "AND (request_digest=? OR (? IS NOT NULL AND print_id=?)) "
        "ORDER BY edition DESC LIMIT 1",
        (issue_id, request_digest, requested_print_id, requested_print_id),
    ).fetchone()
    if existing is not None:
        if (existing["request_digest"] != request_digest and requested_print_id is not None
                and existing["print_id"] == requested_print_id):
            raise ServiceError(409, "print_id_conflict",
                               "Print identifier already names a different supplement request")
        return result_for(db, issue, existing, created=False)

    convention = plan_convention(spec, prior=first_convention,
                                edition=(db.execute("SELECT COALESCE(MAX(edition),0)+1 FROM bulletin_prints WHERE issue_id=?",
                                                   (issue_id,)).fetchone()[0]),
                                kind="supplement")
    edition = convention["edition"]
    timestamp = now()
    default_print_id = f"{issue_id}:supplement:{edition}"
    print_id = _ident(print_id_raw, "print_id", default_print_id)
    db.execute(
        "INSERT INTO bulletin_prints(print_id,issue_id,edition,kind,request_digest,halls,convention,created_at) "
        "VALUES(?,?,?,'supplement',?,?,?,?)",
        (print_id, issue_id, edition, request_digest, encode(spec["halls"]),
         encode(convention), timestamp),
    )
    return result_for(db, issue, print_row(db, issue_id, edition=edition), created=True)


def get_convention(db, data):
    issue_id = _ident(_first(data, ISSUE_ID_ALIASES), "issue_id")
    issue = issue_row(db, issue_id)
    edition = data.get("edition", data.get("print_edition"))
    if edition is None:
        if data.get("supplement") is True or data.get("kind") == "supplement":
            print = db.execute("SELECT * FROM bulletin_prints WHERE issue_id=? AND kind='supplement' "
                               "ORDER BY edition DESC LIMIT 1").fetchone()
            if print is None:
                raise ServiceError(404, "bulletin_supplement_unknown", "Issue has no supplement")
        else:
            print = print_row(db, issue_id, edition=1)
    else:
        edition = _int(edition, "edition", 1, 1000)
        print = print_row(db, issue_id, edition=edition)
    convention = json.loads(print["convention"])
    return {"issue_id": issue_id, "edition": print["edition"], "kind": print["kind"],
            "print_id": print["print_id"], "convention": convention}


def query_announcement(db, data):
    if not isinstance(data, dict):
        raise ValueError("Request must be a JSON object")
    issue_id = _ident(_first(data, ISSUE_ID_ALIASES), "issue_id")
    issue = issue_row(db, issue_id)
    edition = data.get("edition", data.get("print_edition"))
    print_id = _first(data, PRINT_ID_ALIASES)
    if print_id is not None:
        print = print_row(db, issue_id, print_id=_ident(print_id, "print_id"))
    elif edition is not None:
        edition = _int(edition, "edition", 1, 1000)
        print = print_row(db, issue_id, edition=edition)
    elif data.get("supplement") is True or data.get("kind") == "supplement":
        print = db.execute("SELECT * FROM bulletin_prints WHERE issue_id=? AND kind='supplement' "
                           "ORDER BY edition DESC LIMIT 1").fetchone()
        if print is None:
            raise ServiceError(404, "bulletin_supplement_unknown", "Issue has no supplement")
    else:
        # The original issue number always names the first printed pair.
        print = print_row(db, issue_id, edition=1)
    return announcement_for(db, issue, print)


def reveal_actual(db, data):
    issue_id = _ident(_first(data, ISSUE_ID_ALIASES), "issue_id")
    issue = issue_row(db, issue_id)
    actual_id, actual_counts, session_id = resolve_actual(db, stored_spec(issue), data)
    if actual_id is None:
        raise ValueError("Provide actual_sheet_id or a linked count_session_id")
    if issue["actual_sheet_id"] is not None:
        if issue["actual_sheet_id"] != actual_id or issue["actual_counts"] != actual_counts:
            raise ServiceError(409, "actual_already_sealed",
                               "The issue already shares a frozen actual base sheet")
    else:
        db.execute("UPDATE bulletin_issues SET actual_sheet_id=?, actual_counts=?, "
                   "count_session_id=COALESCE(count_session_id, ?), updated_at=? WHERE issue_id=?",
                   (actual_id, actual_counts, session_id, now(), issue_id))
        issue = issue_row(db, issue_id)
    first = print_row(db, issue_id, edition=1)
    return {"issue_id": issue_id, "actual_sheet_id": actual_id,
            "counts": json.loads(issue["actual_counts"]),
            "announcement": announcement_for(db, issue, first)}


def list_issues(db, data):
    limit = data.get("limit", 25) if isinstance(data, dict) else 25
    if type(limit) is not int or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    rows = db.execute("SELECT * FROM bulletin_issues ORDER BY created_at DESC, rowid DESC LIMIT ?",
                      (limit,)).fetchall()
    result = []
    for row in rows:
        prints = db.execute("SELECT edition,kind,print_id,created_at FROM bulletin_prints "
                            "WHERE issue_id=? ORDER BY edition", (row["issue_id"],)).fetchall()
        result.append({
            "issue_id": row["issue_id"],
            "tank_ids": json.loads(row["tank_ids"]),
            "sheet_count": len(json.loads(row["sheets"])),
            "actual_revealed": row["actual_sheet_id"] is not None,
            "prints": [dict(print_row) for print_row in prints],
        })
    return {"issues": result}


ACTIONS = {
    # Count baseline actions are implemented in aquarium_count and re-exported here
    # for modules that import bulletin.ACTIONS.
    **counts.ACTIONS,
    "prepare-bulletin-issue": publish_first,
    "create-bulletin-issue": publish_first,
    "create-aquarium-count-issue": publish_first,
    "publish-bulletin-convention": publish_first,
    "publish-aquarium-count-bulletin": publish_first,
    "publish-aquarium-count-announcement": publish_first,
    "publish-aquarium-count-notice": publish_first,
    "print-aquarium-count-bulletin": publish_first,
    "publish-bulletin-first-print": publish_first,
    "build-bulletin-convention": publish_first,
    "publish-bulletin-supplement": publish_supplement,
    "publish-bulletin-addendum": publish_supplement,
    "publish-aquarium-count-addendum": publish_supplement,
    "issue-bulletin-supplement": publish_supplement,
    "issue-aquarium-count-addendum": publish_supplement,
    "add-bulletin-addendum": publish_supplement,
    "get-bulletin-convention": get_convention,
    "inspect-bulletin-convention": get_convention,
    "query-bulletin-announcement": query_announcement,
    "get-bulletin-announcement": query_announcement,
    "query-aquarium-announcement": query_announcement,
    "get-aquarium-announcement": query_announcement,
    "query-aquarium-count-announcement": query_announcement,
    "get-aquarium-count-announcement": query_announcement,
    "query-aquarium-count-notice": query_announcement,
    "query-outside-count-notice": query_announcement,
    "read-bulletin-public-notice": query_announcement,
    "query-aquarium-count-bulletin": query_announcement,
    "publish-aquarium-announcement": publish_first,
    "create-aquarium-announcement": publish_first,
    "issue-aquarium-count-bulletin": publish_first,
    "reveal-bulletin-actual": reveal_actual,
    "seal-bulletin-actual-sheet": reveal_actual,
    "select-bulletin-actual-sheet": reveal_actual,
    "list-bulletin-issues": list_issues,
}
