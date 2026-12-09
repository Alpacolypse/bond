"""Generate case 002's large synthetic source: a building's maintenance portal export.

A property manager's portal keeps every work order and message for the whole building, so the part of it a case needs
(unit 7C's requests about mice, and the manager's one reply) sits among hundreds of entries about other units. It is
the kind of source a system of record holds: long, and mostly about something else. Seeded, so it is the same every
run.

All data is invented. Run with: uv run python fixtures/generate_portal_log.py
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE / "maintenance_portal_case_002.md"
SEED = 2002
START, END = date(2026, 1, 5), date(2026, 9, 28)
UNITS = [f"{floor}{letter}" for floor in range(1, 9) for letter in "ABCDE" if f"{floor}{letter}" != "7C"]

REQUESTS = [
    ("Plumbing", "The kitchen faucet drips constantly, even when fully closed.", "Replaced the cartridge; no further drip."),
    ("Plumbing", "Water pools under the bathroom sink after each use.", "Tightened the trap and replaced a worn washer."),
    ("Plumbing", "The toilet runs for several minutes after flushing.", "Replaced the flapper and adjusted the fill valve."),
    ("Plumbing", "Low water pressure in the shower since last week.", "Cleaned the aerator and shower head; pressure normal."),
    ("Heating", "The radiator in the living room stays cold.", "Bled the radiator; heat restored."),
    ("Heating", "The thermostat does not respond to changes.", "Replaced the thermostat batteries and recalibrated."),
    ("Electrical", "Two outlets in the bedroom stopped working.", "Reset a tripped GFCI in the bathroom; outlets work."),
    ("Electrical", "The hallway light flickers when the door closes.", "Replaced a loose fixture socket."),
    ("Appliance", "The refrigerator is not keeping food cold.", "Cleaned the condenser coils; temperature holding at 37F."),
    ("Appliance", "The oven does not heat past 250 degrees.", "Replaced the bake element."),
    ("Appliance", "The dishwasher leaves standing water.", "Cleared the drain filter and hose."),
    ("Doors and windows", "The bedroom window will not lock.", "Replaced the sash lock."),
    ("Doors and windows", "The front door sticks and is hard to open.", "Planed the door edge and adjusted the hinges."),
    ("Doors and windows", "A draft comes through the living room window frame.", "Replaced weatherstripping."),
    ("Common areas", "The laundry room dryer number 2 does not heat.", "Vendor replaced the igniter."),
    ("Common areas", "The stairwell light on the third floor is out.", "Replaced the bulb and ballast."),
    ("Common areas", "Recycling bins in the courtyard are overflowing.", "Added a second weekly pickup."),
    ("Walls and ceilings", "Paint is peeling on the bathroom ceiling.", "Scraped, primed with mildew-resistant primer, painted."),
    ("Walls and ceilings", "A small crack has appeared above the closet door.", "Patched and painted; monitoring."),
    ("Pests", "Ants along the kitchen counter in the mornings.", "Applied bait stations; tenant reports none since."),
]
MESSAGES = [
    "Thank you, the repair looks good.",
    "Can the technician come after 3 pm? I work mornings.",
    "Please call before entering; there is a dog in the unit.",
    "Following up: is there an update on this request?",
    "The problem came back two days after the visit.",
    "Confirming someone will be home on the scheduled date.",
]
REPLIES = [
    "A technician is scheduled for {date} between 9 am and 1 pm.",
    "We have ordered the part and will schedule the repair when it arrives.",
    "Thank you for letting us know. We will follow up this week.",
    "The vendor will contact you directly to arrange access.",
]

# Unit 7C: the case. The renovation next door, the tenant's two letters and portal message, and the manager's one reply.
CASE = [
    (date(2026, 7, 27), "Building notice", "All units", None, [
        ("Manager", "Unit 7D will be renovated from 07/29/2026 to 08/21/2026. Kitchen and bathroom walls will be "
                    "opened. Expect noise on weekdays between 8 am and 5 pm."),
    ]),
    (date(2026, 8, 25), "WO-2026-0817", "7C", "Pests", [
        ("Tenant", "Mice in the kitchen since the renovation next door. Droppings in the cabinets every morning."),
        ("Tenant", "Written notice mailed today by certified letter, copy attached."),
    ]),
    (date(2026, 8, 27), "WO-2026-0817", "7C", "Pests", [
        ("Manager", "Pest control is included in the building's quarterly service, next scheduled for October. "
                    "Please keep food in sealed containers until then."),
    ]),
    (date(2026, 9, 8), "WO-2026-0817", "7C", "Pests", [
        ("Tenant", "Second letter mailed today. Mice are now in the bedroom too, and my son was bitten. Traps I bought "
                   "myself have not helped."),
    ]),
    (date(2026, 9, 22), "WO-2026-0817", "7C", "Pests", [
        ("Tenant", "No reply to either letter. Droppings every day along the baseboards and under the sink."),
    ]),
]


def entries(rng: random.Random) -> list[tuple[date, str]]:
    out: list[tuple[date, str]] = []
    number = 100
    day = START
    while day < END:
        for _ in range(rng.choice((0, 1, 1, 2))):
            number += 1
            unit = rng.choice(UNITS)
            category, problem, fix = rng.choice(REQUESTS)
            closed = day + timedelta(days=rng.randint(1, 9))
            lines = [f"## WO-2026-{number:04d} · Unit {unit} · {day:%m/%d/%Y}", "",
                     f"Category: {category}. Status: closed {closed:%m/%d/%Y}.", "",
                     f"- Tenant, {day:%m/%d/%Y}: {problem}"]
            if rng.random() < 0.6:
                visit = day + timedelta(days=rng.randint(1, 4))
                lines.append(f"- Manager, {day + timedelta(days=1):%m/%d/%Y}: "
                             + rng.choice(REPLIES).format(date=f"{visit:%m/%d/%Y}"))
            if rng.random() < 0.4:
                lines.append(f"- Tenant, {day + timedelta(days=2):%m/%d/%Y}: {rng.choice(MESSAGES)}")
            lines.append(f"- Technician, {closed:%m/%d/%Y}: {fix}")
            out.append((day, "\n".join(lines)))
        day += timedelta(days=1)
    for when, order, unit, category, messages in CASE:
        heading = f"## {order} · {'Unit ' + unit if unit != 'All units' else unit} · {when:%m/%d/%Y}"
        lines = [heading, ""]
        if category:
            lines += [f"Category: {category}. Status: open.", ""]
        lines += [f"- {who}, {when:%m/%d/%Y}: {text}" for who, text in messages]
        out.append((when, "\n".join(lines)))
    return sorted(out, key=lambda e: e[0])


def main() -> None:
    body = "\n\n".join(text for _, text in entries(random.Random(SEED)))
    OUT.write_text("# Maple Court Apartments: maintenance portal export, 01/05/2026 to 09/28/2026\n\n"
                   "Every work order and message in the building's tenant portal, oldest first.\n\n" + body + "\n",
                   encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
