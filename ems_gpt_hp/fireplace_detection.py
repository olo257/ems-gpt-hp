"""Observational shadow detector, independent of calibration and irradiance.

Only contiguous directly observed quarters of two day sensors and three
independent room sensors. No absolute delta trigger, clock schedule, or future
observations. This is a local thermal signature, not a flame sensor. The
features are deliberately NOT passed to forecast or calibration holdout.
"""
from datetime import timedelta
from statistics import median
from .data import SLOT
from .multizone import zone_values

HISTORY_HOURS = 48
LOOKBACK = 4            # 1 h difference of closed quarter means
PERSISTENCE = 2         # two consecutive confirmations
MAX_EPISODE = 32        # max 8 h of retained-heat signature without fresh rise


def detect_fireplace(measurements, ids, settings, end):
    """Return bounded UTC history including gaps and the latest closed slot.

    end is exclusive. Rebuilt on each read to incorporate recovered quarters;
    historical results are retrospective observations, not issued forecasts.
    """
    start = end - timedelta(hours=HISTORY_HOURS)
    rows = []
    previous = []
    rise_count = fall_count = 0
    anchor = None
    age = 0
    t = start - LOOKBACK * SLOT
    while t < end:
        values = [measurements.get(t, {}).get(k) for k in ids[:5]]
        day, rooms, *_ = zone_values(values + [None, None], settings.room_areas)
        row = dict(slot_start_utc=t.isoformat(), day_c=day, rooms_c=rooms,
                   delta_c=day-rooms if day is not None and rooms is not None else None,
                   state="INSUFFICIENT_DATA")
        if day is None or rooms is None:
            previous.clear()
            rise_count = fall_count = 0
            anchor = None
        else:
            previous.append((values, day, rooms))
            if len(previous) > LOOKBACK + 1:
                previous.pop(0)
            if len(previous) == LOOKBACK + 1:
                old, old_day, old_rooms = previous[0]
                day_change = day - old_day
                room_change = rooms - old_rooms
                relative = day_change - room_change
                individual = [a-b for a,b in zip(values,old)]
                # Require absolute day heating AND agreement of salon/dining,
                # not just cooling of one room; the median room change is a
                # second check alongside the physical area-weighted average.
                vs_typical_room = day_change - median(individual[2:])
                rising = (day_change >= .30 and min(individual[:2]) >= .10
                          and relative >= .35 and vs_typical_room >= .30
                          and day_change - max(individual[2:]) >= .30)
                falling = (day_change <= -.30 and max(individual[:2]) <= -.10
                           and relative <= -.35 and vs_typical_room <= -.30
                           and day_change - min(individual[2:]) <= -.30)
                rise_count = rise_count + 1 if rising else 0
                fall_count = fall_count + 1 if falling else 0
                row.update(day_change_1h_c=day_change, rooms_change_1h_c=room_change,
                           relative_change_1h_c=relative, state="NO_LOCAL_SIGNAL")
                if (day_change >= .30 and min(individual[:2]) >= .10 and relative >= .35
                        and not rising):
                    row["state"]="MIXED_HEATING"
                if fall_count >= PERSISTENCE:
                    row["state"] = "LOCAL_COOLING"
                    anchor = None
                elif rise_count >= PERSISTENCE:
                    if anchor is None:
                        # Gap before the rise, not an absolute room temperature.
                        anchor = old_day-old_rooms
                    age = 0
                    row["state"] = "LOCAL_HEATING"
                elif row["state"]=="MIXED_HEATING":
                    anchor = None
                elif anchor is not None:
                    age += 1
                    if row["delta_c"] >= anchor + .25 and age <= MAX_EPISODE:
                        row["state"] = "RETAINED_HEAT"
                    else:
                        anchor = None
        if t >= start:
            rows.append(row)
        t += SLOT
    return dict(research_only=True, actuation=False, contract="LOCAL_HEAT_SIGNATURE_V1",
                latest=rows[-1], points=rows,
                complete_quarters=sum(r["delta_c"] is not None for r in rows))
