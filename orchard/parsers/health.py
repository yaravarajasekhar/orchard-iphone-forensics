"""Health: step counts and workouts (HealthDomain Health/healthdb_secure.sqlite, encrypted backups only).

Follows iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/health.py): steps are `samples` rows with
data_type 7 joined to quantity_samples, objects and data_provenances (origin_product_type is the recording
device model); workouts are workout_activities joined to workouts (or the workouts table alone on older iOS),
distance in workouts.total_distance as stored (iLEAPP reads it as kilometres). Times are Mac absolute time.
Activity names are the HKWorkoutActivityType member names iLEAPP takes from Apple's HealthKit headers; any
other code is shown as stored. Location series (routes) are not read yet.
"""
from __future__ import annotations

from ..util import has_table, mac_to_unix, open_sqlite_working, table_columns
from .common import raw_row, select_list

ACTIVITY = {1: "American Football", 2: "Archery", 3: "Australian Football", 4: "Badminton", 5: "Baseball",
    6: "Basketball", 7: "Bowling", 8: "Boxing", 9: "Climbing", 10: "Cricket", 11: "Cross Training",
    12: "Curling", 13: "Cycling", 14: "Dance", 15: "Dance Inspired Training", 16: "Elliptical",
    17: "Equestrian Sports", 18: "Fencing", 19: "Fishing", 20: "Functional Strength Training", 21: "Golf",
    22: "Gymnastics", 23: "Handball", 24: "Hiking", 25: "Hockey", 26: "Hunting", 27: "Lacrosse",
    28: "Martial Arts", 29: "Mind And Body", 30: "Mixed Metabolic Cardio Training", 31: "Paddle Sports",
    32: "Play", 33: "Preparation And Recovery", 34: "Racquetball", 35: "Rowing", 36: "Rugby", 37: "Running",
    38: "Sailing", 39: "Skating Sports", 40: "Snow Sports", 41: "Soccer", 42: "Softball", 43: "Squash",
    44: "Stair Climbing", 45: "Surfing Sports", 46: "Swimming", 47: "Table Tennis", 48: "Tennis",
    49: "Track And Field", 50: "Traditional Strength Training", 51: "Volleyball", 52: "Walking",
    53: "Water Fitness", 54: "Water Polo", 55: "Water Sports", 56: "Wrestling", 57: "Yoga", 58: "Barre",
    59: "Core Training", 60: "Cross Country Skiing", 61: "Downhill Skiing", 62: "Flexibility",
    63: "High Intensity Interval Training", 64: "Jump Rope", 65: "Kickboxing", 66: "Pilates",
    67: "Snowboarding", 68: "Stairs", 69: "Step Training", 70: "Wheelchair Walk Pace",
    71: "Wheelchair Run Pace", 72: "Tai Chi", 73: "Mixed Cardio", 74: "Hand Cycling", 75: "Disc Sports",
    76: "Fitness Gaming", 77: "Cardio Dance", 78: "Social Dance", 79: "Pickleball", 80: "Cooldown",
    82: "Swim Bike Run", 83: "Transition", 84: "Underwater Diving", 3000: "Other"}
FIELDS = {
    "health_steps": [
        ("start", "Start", "time"),
        ("end", "End", "time"),
        ("steps", "Steps", "num"),
        ("device", "Recorded by (origin_product_type)", "mono"),
    ],
    "health_workout": [
        ("start", "Start", "time"),
        ("end", "End", "time"),
        ("activity", "Activity", None),
        ("activity_type", "activity_type (as stored)", "raw"),
        ("duration", "Duration (seconds)", "num"),
        ("distance", "total_distance (as stored)", "num"),
        ("location_type", "location_type (as stored)", "raw"),
    ],
}


def parse(backup, sink) -> None:
    bf = backup.find("HealthDomain", "Health/healthdb_secure.sqlite")
    if not bf:
        for aid, label in (("health_steps", "Health steps"), ("health_workouts", "Health workouts")):
            if backup.encrypted:
                sink.artifact(aid, label, "missing", 0, "healthdb_secure.sqlite is not in this backup.")
            else:
                sink.artifact(aid, label, "needs_encrypted", 0, "Apple only includes Health data in encrypted backups.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source("health", bf, path)
    con = open_sqlite_working(path)
    try:
        for aid, label, fn in (("health_steps", "Health steps", _steps), ("health_workouts", "Health workouts", _workouts)):
            try:
                sink.artifact(aid, label, "parsed", fn(con, sink, src), "")
            except Exception as e:
                sink.artifact(aid, label, "error", 0, f"{type(e).__name__}: {e}")
    finally:
        con.close()


def _steps(con, sink, src) -> int:
    if not all(has_table(con, t) for t in ("samples", "quantity_samples", "objects", "data_provenances")):
        return 0
    prov = "p.origin_product_type" if "origin_product_type" in table_columns(con, "data_provenances") else "NULL"
    n = 0
    for r in con.execute(f"""SELECT s.data_id, s.start_date, s.end_date, q.quantity, {prov} AS device
            FROM samples s JOIN quantity_samples q ON q.data_id = s.data_id JOIN objects o ON o.data_id = s.data_id
            LEFT JOIN data_provenances p ON p.ROWID = o.provenance WHERE s.data_type = 7 ORDER BY s.start_date"""):
        data = {"start": mac_to_unix(r["start_date"]), "end": mac_to_unix(r["end_date"]), "steps": r["quantity"],
                "device": r["device"], "raw": raw_row(r)}
        steps = r["quantity"]
        sink.item("health_steps", data["start"], "Steps counted",
                  f"{int(steps):,} steps" if isinstance(steps, (int, float)) else "Steps", r["device"], None, (), data,
                  None, src, "samples", r["data_id"])
        n += 1
    return n


def _workouts(con, sink, src) -> int:
    n = 0
    if has_table(con, "workout_activities"):
        ac = table_columns(con, "workout_activities")
        wc = table_columns(con, "workouts")
        sel = select_list(ac, ("ROWID", "owner_id", "start_date", "end_date", "activity_type", "duration", "location_type"), "a")
        sel += ", " + ("w.total_distance" if "total_distance" in wc else "NULL") + " AS total_distance"
        join = "LEFT JOIN workouts w ON w.data_id = a.owner_id" if "data_id" in wc else ""
        q, table = f"SELECT {sel} FROM workout_activities a {join} ORDER BY a.start_date", "workout_activities"
    elif has_table(con, "workouts") and has_table(con, "samples"):
        wc = table_columns(con, "workouts")
        sel = select_list(wc, ("data_id", "activity_type", "duration", "total_distance"), "w")
        q = (f"SELECT w.data_id AS ROWID, s.start_date, s.end_date, NULL AS location_type, {sel} FROM workouts w "
             f"LEFT JOIN samples s ON s.data_id = w.data_id ORDER BY s.start_date")
        table = "workouts"
    else:
        return 0
    for r in con.execute(q):
        row = dict(r)
        code = row["activity_type"]
        activity = ACTIVITY.get(code, f"code {code}" if code is not None else None)
        data = {"start": mac_to_unix(row["start_date"]), "end": mac_to_unix(row["end_date"]), "activity": activity,
                "activity_type": code, "duration": row["duration"], "distance": row["total_distance"],
                "location_type": row["location_type"], "raw": raw_row(r)}
        sink.item("health_workout", data["start"], "Workout started", activity or "Workout", None, None, (), data, None,
                  src, table, row["ROWID"])
        n += 1
    return n
