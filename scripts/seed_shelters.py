"""Seed 6 SIMULATED shelters in 2 zones. DL-CENTRAL is full (0 beds), DL-SOUTH has beds.

    python scripts/seed_shelters.py
    python scripts/seed_shelters.py --reset --staff-chat-id SH#DL-CENTRAL-03=<your chat id>

Every report is stamped now, so all shelters start fresh (6 h window). The names are labelled
"Demo Shelter": none of this is real shelter data, and every item carries data_label=SIMULATED.

--reset  deletes every shelter and incident first, for a clean demo run.
--stale  backdates one shelter's report by 8 h, to show the STALE tag (stale is never "full").
--full   reports 0 free beds for every shelter in a zone, e.g. --full DL-SOUTH for a second demo
         incident (run with the kill switch on to show the TEMPLATE fallback on the board).
Staff chat ids already stored are kept unless --reset is given or a new one is passed.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta

import _common

from rb_shared.models import ReportSource, Shelter, iso_ist
from rb_shared.tripwire import IST

# zone_id, shelter number, capacity, free beds
SEED = [
    ("DL-CENTRAL", 1, 40, 0),
    ("DL-CENTRAL", 2, 40, 0),
    ("DL-CENTRAL", 3, 40, 0),
    ("DL-SOUTH", 1, 30, 6),
    ("DL-SOUTH", 2, 30, 2),
    ("DL-SOUTH", 3, 30, 3),
]
STALE_AGE = timedelta(hours=8)
ZONES = sorted({zone for zone, _, _, _ in SEED})


def build_shelters(
    now: datetime, staff: dict[str, int], stale: set[str], full: frozenset[str] = frozenset()
) -> list[Shelter]:
    shelters = []
    for zone, number, capacity, free in SEED:
        free = 0 if zone in full else free
        sid = f"SH#{zone}-{number:02d}"
        label = "Central" if zone == "DL-CENTRAL" else "South"
        reported = now - STALE_AGE if sid in stale else now
        shelters.append(
            Shelter(
                shelter_id=sid,
                zone_id=zone,
                name=f"Demo Shelter {label}-{number:02d}",
                capacity=capacity,
                free_beds=free,
                reported_at=iso_ist(reported),
                report_source=ReportSource.SEED,
                staff_chat_id=staff.get(sid),
            )
        )
    return shelters


def parse_staff(pairs: list[str]) -> dict[str, int]:
    known = {f"SH#{z}-{n:02d}" for z, n, _, _ in SEED}
    staff: dict[str, int] = {}
    for pair in pairs:
        sid, sep, chat = pair.partition("=")
        if not sep or sid not in known or not chat.lstrip("-").isdigit():
            raise SystemExit(
                f"--staff-chat-id expects SHELTER_ID=CHAT_ID with a seeded shelter, got {pair!r}"
            )
        staff[sid] = int(chat)
    return staff


def _delete_all(table, key: str) -> int:
    count = 0
    scan = {"ProjectionExpression": "#k", "ExpressionAttributeNames": {"#k": key}}
    with table.batch_writer() as batch:
        while True:
            page = table.scan(**scan)
            for item in page.get("Items", []):
                batch.delete_item(Key={key: item[key]})
                count += 1
            if "LastEvaluatedKey" not in page:
                break
            scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return count


def seed(
    shelter_table,
    incident_table,
    *,
    reset: bool,
    staff: dict[str, int],
    stale: set[str],
    now: datetime | None = None,
    full: frozenset[str] = frozenset(),
) -> list[Shelter]:
    now = now or datetime.now(IST)
    if reset:
        print(
            f"deleted {_delete_all(shelter_table, 'shelter_id')} shelters, "
            f"{_delete_all(incident_table, 'incident_id')} incidents"
        )
    else:  # keep staff chat ids that are already registered
        for zone, number, _, _ in SEED:
            sid = f"SH#{zone}-{number:02d}"
            if sid not in staff:
                old = shelter_table.get_item(Key={"shelter_id": sid}).get("Item") or {}
                if old.get("staff_chat_id") is not None:
                    staff[sid] = int(old["staff_chat_id"])
    shelters = build_shelters(now, staff, stale, full)
    with shelter_table.batch_writer() as batch:
        for s in shelters:
            batch.put_item(Item=s.to_item())
    return shelters


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    _common.add_aws_args(parser)
    parser.add_argument("--reset", action="store_true", help="delete all shelters and incidents first")
    parser.add_argument("--staff-chat-id", action="append", default=[], metavar="SHELTER_ID=CHAT_ID")
    parser.add_argument("--stale", action="append", default=[], metavar="SHELTER_ID")
    parser.add_argument("--full", action="append", default=[], metavar="ZONE_ID", choices=ZONES)
    args = parser.parse_args(argv)

    sess = _common.session(args)
    out = _common.stack_outputs(sess, args.stack)
    ddb = sess.resource("dynamodb")
    shelters = seed(
        ddb.Table(out["ShelterStatusTableName"]),
        ddb.Table(out["IncidentsTableName"]),
        reset=args.reset,
        staff=parse_staff(args.staff_chat_id),
        stale=set(args.stale),
        full=frozenset(args.full),
    )
    for s in shelters:
        staff = "staff registered" if s.staff_chat_id else "no staff chat"
        print(
            f"  {s.shelter_id:18} {s.zone_id:11} {s.free_beds:>2}/{s.capacity} free  {s.reported_at}  {staff}"
        )
    print(f"seeded {len(shelters)} SIMULATED shelters")
    return 0


if __name__ == "__main__":
    sys.exit(main())
