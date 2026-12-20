"""Tools the RideCare agent can call.

Every tool returns a plain dict that can be turned into JSON. When something
is not allowed (overbooking, the wrong vehicle, impossible timing) the tool
returns {"error": "..."} instead of crashing, so the agent can explain why.

ETAs come only from the travel-time table in data/travel_times.json and the
booked pickup times. Nothing here guesses or uses live traffic.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).parent

EARLY_ARRIVAL_MIN = 15  # aim to arrive this many minutes before an appointment
BOARDING_MIN = 10       # driver time to help the patient in and out of the vehicle
PICKUP_GRACE_MIN = 10   # flag a pickup that is this late without being confirmed

STATUS_FLOW = {
    "to": ["scheduled", "picked_up", "dropped_off"],
    "from": ["scheduled", "picked_up", "home_safe"],
}
STATUS_LABELS = {
    "scheduled": "Scheduled",
    "picked_up": "Picked up",
    "dropped_off": "At clinic",
    "home_safe": "Home safe",
    "cancelled": "Cancelled",
}


# ---------------------------------------------------------------- time helpers

def _to_min(hhmm: str) -> int:
    try:
        h, m = str(hhmm).strip().split(":")
        h, m = int(h), int(m)
    except (ValueError, AttributeError):
        raise ValueError(f"'{hhmm}' is not a time. Use 24-hour HH:MM, for example 14:30.")
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"'{hhmm}' is not a valid time.")
    return h * 60 + m


def _fmt(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


# ---------------------------------------------------------------- data store

# What staff can add or change, saved in state/custom.json (cleared by Reset demo).
CUSTOM_EMPTY = {
    "group_homes": [], "clinics": [], "drivers": [], "travel_times": [],
    "patients": [], "patient_edits": {}, "appointments": [], "cancelled_appointments": {},
    "driver_changes": {}, "appointment_confirmations": {},
}

class Store:
    """Loads the sample data and keeps today's rides.

    Rides booked or updated in the app are saved to state/rides.json. That file
    is only used on the day it was written, so the demo starts fresh each day.
    """

    def __init__(self, data_dir=None, state_dir=None, now: datetime | None = None):
        self.data_dir = Path(data_dir or os.environ.get("RIDECARE_DATA_DIR") or BASE / "data")
        self.state_dir = Path(state_dir or os.environ.get("RIDECARE_STATE_DIR") or BASE / "state")
        self._fixed_now = now
        self.today = (now or datetime.now()).date()
        self.lock = threading.RLock()

        self.custom = self._load_custom()
        self._load_all()
        self.rides = self._load_rides()

    def _load_all(self):
        """The sample data, plus everything staff added or changed (state/custom.json)."""
        c = self.custom
        self.homes = self._index("group_homes")
        self.homes.update({h["id"]: h for h in c["group_homes"]})
        self.clinics = self._index("clinics")
        self.clinics.update({x["id"]: x for x in c["clinics"]})
        self.drivers = self._index("drivers")
        self.drivers.update({d["id"]: d for d in c["drivers"]})
        self.travel = {(t["home_id"], t["clinic_id"]): t["minutes"] for t in self._load("travel_times")}
        self.assumed_travel = set()
        for t in c["travel_times"]:
            self.travel[(t["home_id"], t["clinic_id"])] = t["minutes"]
            if t.get("assumed"):
                self.assumed_travel.add((t["home_id"], t["clinic_id"]))
            else:
                self.assumed_travel.discard((t["home_id"], t["clinic_id"]))
        self.patients = self._index("patients")
        for p in c["patients"]:
            self.patients[p["id"]] = p
        for pid, edits in c["patient_edits"].items():
            if pid in self.patients:
                self.patients[pid] = {**self.patients[pid], **edits}
        self.appointments = {}
        for a in self._load("appointments"):
            a = dict(a)
            a["date"] = (self.today + timedelta(days=a.pop("day"))).isoformat()
            self.appointments[a["id"]] = a
        for a in self.custom["appointments"]:
            self.appointments[a["id"]] = dict(a)

    def now(self) -> datetime:
        return self._fixed_now or datetime.now()

    def now_min(self) -> int:
        n = self.now()
        return n.hour * 60 + n.minute

    def _load(self, name):
        return json.loads((self.data_dir / f"{name}.json").read_text(encoding="utf-8"))

    def _index(self, name):
        return {x["id"]: x for x in self._load(name)}

    @property
    def state_file(self) -> Path:
        return self.state_dir / "rides.json"

    @property
    def custom_file(self) -> Path:
        return self.state_dir / "custom.json"

    def _load_custom(self) -> dict:
        """Things staff added or changed that last beyond one day: new patients and
        appointments, driver schedule changes, and appointment confirmations."""
        try:
            saved = json.loads(self.custom_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        return {k: type(v)(saved.get(k, v)) for k, v in CUSTOM_EMPTY.items()}

    def _load_rides(self):
        sample = [dict(r) for r in self._load("rides")]
        if self.state_file.exists():
            try:
                saved = json.loads(self.state_file.read_text(encoding="utf-8"))
                if saved.get("date") == self.today.isoformat():
                    return saved["rides"]
                # A new day: the sample appointments move to new dates, so their rides start fresh.
                # Rides for appointments staff added keep their real dates, so keep the upcoming ones.
                added = {a["id"] for a in self.custom["appointments"] if a["date"] >= self.today.isoformat()}
                return sample + [r for r in saved["rides"] if r["appointment_id"] in added]
            except (ValueError, KeyError, TypeError):
                pass
        return sample

    def save(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"date": self.today.isoformat(), "rides": self.rides}, indent=2), encoding="utf-8")
        tmp.replace(self.state_file)
        tmp = self.custom_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.custom, indent=2), encoding="utf-8")
        tmp.replace(self.custom_file)

    def reset(self):
        """Back to the sample data: added patients, schedule changes and confirmations go too."""
        with self.lock:
            self.custom = {k: type(v)() for k, v in CUSTOM_EMPTY.items()}
            self._load_all()
            self.rides = [dict(r) for r in self._load("rides")]
            self.save()


_store: Store | None = None
_store_lock = threading.Lock()


def get_store() -> Store:
    """The shared store. Rebuilt automatically when the date changes."""
    global _store
    with _store_lock:
        if _store is None or (_store._fixed_now is None and _store.today != date.today()):
            _store = Store()
        return _store


def reset_store(**kwargs) -> Store:
    """Replace the shared store (used by tests)."""
    global _store
    with _store_lock:
        _store = Store(**kwargs)
        return _store


# ---------------------------------------------------------------- lookups

def _day(value) -> str:
    s = get_store()
    v = str(value or "today").strip().lower()
    if v == "today":
        return s.today.isoformat()
    if v == "tomorrow":
        return (s.today + timedelta(days=1)).isoformat()
    if v == "yesterday":
        return (s.today - timedelta(days=1)).isoformat()
    try:
        return date.fromisoformat(v).isoformat()
    except ValueError:
        raise ValueError(f"'{value}' is not a date. Use today, tomorrow or YYYY-MM-DD.")


def _one_patient(query: str) -> dict:
    s = get_store()
    q = str(query).strip()
    if q.upper() in s.patients:
        return s.patients[q.upper()]
    matches = [p for p in s.patients.values() if q.lower() in p["name"].lower()]
    if not matches:
        raise ValueError(f"No patient found matching '{query}'.")
    if len(matches) > 1:
        names = ", ".join(p["name"] for p in matches)
        raise ValueError(f"More than one patient matches '{query}': {names}. Please be more specific.")
    return matches[0]


def _appt(appointment_id) -> dict:
    a = get_store().appointments.get(str(appointment_id).strip().upper())
    if not a:
        raise ValueError(f"No appointment with id '{appointment_id}'. Use list_appointments to find it.")
    return a


def _leg(leg) -> str:
    v = str(leg).strip().lower().replace(" ", "_")
    if v in ("to", "to_appointment", "there", "outbound"):
        return "to"
    if v in ("from", "home", "return", "back", "from_appointment", "to_home"):
        return "from"
    raise ValueError("leg must be 'to' (to the appointment) or 'from' (back home).")


def _place_name(place_id: str) -> str:
    s = get_store()
    return (s.homes.get(place_id) or s.clinics.get(place_id) or {}).get("name", place_id)


def _current_ride(appointment_id: str, leg: str):
    for r in get_store().rides:
        if r["appointment_id"] == appointment_id and r["leg"] == leg and r["status"] != "cancelled":
            return r
    return None


def _ride_date(r) -> str:
    a = get_store().appointments.get(r["appointment_id"])
    return a["date"] if a else ""


def _route(a, leg):
    s = get_store()
    home = s.patients[a["patient_id"]]["group_home_id"]
    clinic = a["clinic_id"]
    minutes = s.travel.get((home, clinic))
    if minutes is None:
        raise ValueError("There is no travel time on record for this trip, so I can't give an ETA.")
    return (home, clinic, minutes) if leg == "to" else (clinic, home, minutes)


def _travel_assumed(a) -> bool:
    s = get_store()
    return (s.patients[a["patient_id"]]["group_home_id"], a["clinic_id"]) in s.assumed_travel


def _plan(a, leg, pickup_time=None) -> dict:
    """Work out pickup and arrival times from the travel table only."""
    start, end = _to_min(a["start"]), _to_min(a["end"])
    frm, to, travel = _route(a, leg)
    if leg == "to":
        latest = start - travel
        pickup = _to_min(pickup_time) if pickup_time else start - travel - EARLY_ARRIVAL_MIN
        if pickup > latest:
            raise ValueError(
                f"A {_fmt(pickup)} pickup would arrive at {_fmt(pickup + travel)}, after the "
                f"{a['start']} appointment starts. The latest pickup is {_fmt(latest)}."
            )
    else:
        pickup = _to_min(pickup_time) if pickup_time else end
        if pickup < end:
            raise ValueError(f"The ride home can't leave before the appointment is expected to end ({a['end']}).")
    eta = pickup + travel
    if eta >= 24 * 60:
        raise ValueError("That trip would run past midnight.")
    return {"from_place": frm, "to_place": to, "pickup": pickup, "eta": eta, "travel_minutes": travel}


def _shift(d, date_iso):
    """A driver's working hours on a day as (start, end), or None if they have the day off."""
    change = get_store().custom["driver_changes"].get(date_iso, {}).get(d["id"])
    if change and change.get("day_off"):
        return None
    if change:
        return change.get("shift_start", d["shift_start"]), change.get("shift_end", d["shift_end"])
    return d["shift_start"], d["shift_end"]


def _driver_problem(d, a, plan, rides=None):
    """Return why this driver can't take the ride, or None if they can.

    rides: the rides to check against (default: everything booked). The planner
    passes booked rides plus its own proposals; the checker leaves out the ride
    it is checking.
    """
    s = get_store()
    rides = s.rides if rides is None else rides
    patient = s.patients[a["patient_id"]]
    shift = _shift(d, a["date"])
    if shift is None:
        return "has the day off"
    if plan["pickup"] < _to_min(shift[0]) or plan["eta"] > _to_min(shift[1]):
        return f"off shift (works {shift[0]}-{shift[1]})"
    if patient["mobility"] == "wheelchair" and d["wheelchair_spots"] < 1:
        return "no wheelchair space (regular car)"

    new_start, new_end = plan["pickup"], plan["eta"] + BOARDING_MIN
    same_trip = (plan["from_place"], plan["to_place"], _fmt(plan["pickup"]))
    sharing = []
    for r in rides:
        if r["driver_id"] != d["id"] or r["status"] == "cancelled" or _ride_date(r) != a["date"]:
            continue
        r_start, r_end = _to_min(r["pickup_time"]), _to_min(r["eta"]) + BOARDING_MIN
        if new_start < r_end and r_start < new_end:
            if (r["from_place"], r["to_place"], r["pickup_time"]) == same_trip:
                sharing.append(r)  # same trip at the same time: patients can ride together
            else:
                return f"busy with ride {r['id']} ({r['pickup_time']}-{r['eta']})"
    if sharing:
        riders = [s.patients[s.appointments[r["appointment_id"]]["patient_id"]] for r in sharing] + [patient]
        if len(riders) > d["seats"]:
            return f"vehicle full ({d['seats']} seats)"
        if sum(1 for p in riders if p["mobility"] == "wheelchair") > d["wheelchair_spots"]:
            return f"no wheelchair space left ({d['wheelchair_spots']} spot(s))"
    return None


# ---------------------------------------------------------------- views

def _ride_view(r):
    if not r:
        return None
    d = get_store().drivers.get(r["driver_id"], {})
    return {
        "ride_id": r["id"],
        "leg": "to appointment" if r["leg"] == "to" else "home",
        "driver": d.get("name", r["driver_id"]),
        "driver_id": r["driver_id"],
        "driver_phone": d.get("phone"),
        "vehicle": d.get("vehicle"),
        "pickup_time": r["pickup_time"],
        "eta": r["eta"],
        "from": _place_name(r["from_place"]),
        "to": _place_name(r["to_place"]),
        "status": r["status"],
        "status_label": STATUS_LABELS.get(r["status"], r["status"]),
        "confirmed": bool(r.get("confirmed_by")),
        "confirmed_by": r.get("confirmed_by"),
        "confirmed_at": r.get("confirmed_at"),
    }


def _appt_view(a):
    s = get_store()
    p = s.patients[a["patient_id"]]
    clinic = s.clinics[a["clinic_id"]]
    return {
        "appointment_id": a["id"],
        "date": a["date"],
        "start": a["start"],
        "end": a["end"],
        "reason": a["reason"],
        "patient": p["name"],
        "patient_id": p["id"],
        "mobility": p["mobility"],
        "group_home": s.homes[p["group_home_id"]]["name"],
        "clinic": clinic["name"],
        "clinic_address": clinic["address"],
        "ride_to_appointment": _ride_view(_current_ride(a["id"], "to")),
        "ride_home": _ride_view(_current_ride(a["id"], "from")),
        "appointment_confirmed": s.custom["appointment_confirmations"].get(f"{a['id']}|{a['date']}"),
        "appointment_cancelled": _appt_cancelled(a),
        "travel_time_assumed": _travel_assumed(a),
        "cancelled_to_appointment": _last_cancelled(a["id"], "to"),
        "cancelled_home": _last_cancelled(a["id"], "from"),
    }


def _last_cancelled(appointment_id: str, leg: str):
    """The most recent cancelled ride for this leg, so the board can show what happened."""
    for r in reversed(get_store().rides):
        if r["appointment_id"] == appointment_id and r["leg"] == leg and r["status"] == "cancelled":
            return {"ride_id": r["id"], "reason": r.get("cancel_reason", ""), "cancelled_at": r.get("cancelled_at", "")}
    return None


def _appt_cancelled(a):
    """Why an appointment was cancelled, or None if it is still on."""
    return get_store().custom["cancelled_appointments"].get(f"{a['id']}|{a['date']}")


def _sorted_appts(include_cancelled: bool = False):
    appts = sorted(get_store().appointments.values(), key=lambda a: (a["date"], a["start"]))
    return appts if include_cancelled else [a for a in appts if not _appt_cancelled(a)]


# ---------------------------------------------------------------- tools

def list_appointments(date: str = "today", patient: str | None = None, group_home: str | None = None) -> dict:
    s = get_store()
    day = _day(date)
    out = []
    for a in _sorted_appts():
        if a["date"] != day:
            continue
        p = s.patients[a["patient_id"]]
        if patient and patient.strip().lower() not in p["name"].lower() and patient.strip().upper() != p["id"]:
            continue
        if group_home:
            h = s.homes[p["group_home_id"]]
            if group_home.strip().lower() not in h["name"].lower() and group_home.strip().upper() != h["id"]:
                continue
        out.append(_appt_view(a))
    return {"date": day, "count": len(out), "appointments": out}


def get_patient(patient: str) -> dict:
    s = get_store()
    p = _one_patient(patient)
    home = s.homes[p["group_home_id"]]
    upcoming = [
        _appt_view(a) for a in _sorted_appts()
        if a["patient_id"] == p["id"] and a["date"] >= s.today.isoformat()
    ]
    return {
        "patient_id": p["id"],
        "name": p["name"],
        "mobility": p["mobility"],
        "accessibility_notes": p["accessibility_notes"],
        "group_home": home["name"],
        "group_home_address": home["address"],
        "group_home_phone": home["phone"],
        "family_contact": p["family_contact"],
        "upcoming_appointments": upcoming,
    }


def estimate_trip(appointment_id: str, leg: str, pickup_time: str | None = None) -> dict:
    a = _appt(appointment_id)
    leg = _leg(leg)
    plan = _plan(a, leg, pickup_time)
    return {
        "appointment_id": a["id"],
        "leg": "to appointment" if leg == "to" else "home",
        "from": _place_name(plan["from_place"]),
        "to": _place_name(plan["to_place"]),
        "travel_minutes": plan["travel_minutes"],
        "pickup_time": _fmt(plan["pickup"]),
        "estimated_arrival": _fmt(plan["eta"]),
        "appointment_start": a["start"],
        "appointment_end": a["end"],
        "note": ("Estimate from the standard travel time on record. It is not live tracking; traffic can change it."
                 if not _travel_assumed(a) else
                 "This uses an ASSUMED 20-minute travel time because no real one is on record for this trip yet. "
                 "Say so, and suggest setting the real time with set_travel_time."),
    }


def find_available_drivers(appointment_id: str, leg: str, pickup_time: str | None = None) -> dict:
    s = get_store()
    a = _appt(appointment_id)
    leg = _leg(leg)
    plan = _plan(a, leg, pickup_time)
    available, unavailable = [], []
    for d in s.drivers.values():
        problem = _driver_problem(d, a, plan)
        info = {"driver_id": d["id"], "name": d["name"], "vehicle": d["vehicle"]}
        if problem:
            unavailable.append({**info, "reason": problem})
        else:
            available.append(info)
    return {
        "appointment_id": a["id"],
        "patient": s.patients[a["patient_id"]]["name"],
        "mobility": s.patients[a["patient_id"]]["mobility"],
        "leg": "to appointment" if leg == "to" else "home",
        "pickup_time": _fmt(plan["pickup"]),
        "estimated_arrival": _fmt(plan["eta"]),
        "available": available,
        "unavailable": unavailable,
    }


def book_ride(appointment_id: str, leg: str, driver_id: str, pickup_time: str | None = None) -> dict:
    s = get_store()
    with s.lock:
        a = _appt(appointment_id)
        leg = _leg(leg)
        existing = _current_ride(a["id"], leg)
        if existing:
            return {"error": f"Appointment {a['id']} already has ride {existing['id']} for this leg "
                             f"({existing['pickup_time']} with {_ride_view(existing)['driver']}). Not booking a second one."}
        if _appt_cancelled(a):
            return {"error": f"Appointment {a['id']} was cancelled, so it doesn't need a ride."}
        d = s.drivers.get(str(driver_id).strip().upper())
        if not d:
            return {"error": f"No driver with id '{driver_id}'."}
        plan = _plan(a, leg, pickup_time)
        if a["date"] < s.today.isoformat():
            return {"error": "That appointment is in the past."}
        if a["date"] == s.today.isoformat() and plan["pickup"] < s.now_min():
            return {"error": f"The pickup time {_fmt(plan['pickup'])} has already passed."}
        problem = _driver_problem(d, a, plan)
        if problem:
            return {"error": f"{d['name']} can't take this ride: {problem}."}
        next_id = max((int(r["id"][1:]) for r in s.rides), default=0) + 1
        ride = {
            "id": f"R{next_id}",
            "appointment_id": a["id"],
            "leg": leg,
            "driver_id": d["id"],
            "pickup_time": _fmt(plan["pickup"]),
            "eta": _fmt(plan["eta"]),
            "from_place": plan["from_place"],
            "to_place": plan["to_place"],
            "status": "scheduled",
        }
        s.rides.append(ride)
        s.save()
        return {"booked": True, "ride": _ride_view(ride)}


def update_ride_status(ride_id: str, status: str) -> dict:
    s = get_store()
    with s.lock:
        r = next((x for x in s.rides if x["id"] == str(ride_id).strip().upper()), None)
        if not r:
            return {"error": f"No ride with id '{ride_id}'."}
        if r["status"] == "cancelled":
            return {"error": f"Ride {r['id']} was cancelled."}
        new = str(status).strip().lower().replace(" ", "_").replace("-", "_")
        new = {"at_clinic": "dropped_off", "arrived": "dropped_off" if r["leg"] == "to" else "home_safe",
               "home": "home_safe"}.get(new, new)
        flow = STATUS_FLOW[r["leg"]]
        if new not in flow:
            return {"error": f"'{status}' isn't valid for this ride. Use one of: {', '.join(flow)}."}
        if flow.index(new) <= flow.index(r["status"]):
            return {"error": f"Ride {r['id']} is already '{r['status']}'. Status can only move forward."}
        r["status"] = new
        s.save()
        return {"updated": True, "ride": _ride_view(r)}


def cancel_ride(ride_id: str, reason: str) -> dict:
    """Cancel a ride that hasn't started yet. Frees the driver and re-opens the alert."""
    s = get_store()
    with s.lock:
        r = next((x for x in s.rides if x["id"] == str(ride_id).strip().upper()), None)
        if not r:
            return {"error": f"No ride with id '{ride_id}'."}
        if r["status"] == "cancelled":
            return {"error": f"Ride {r['id']} is already cancelled."}
        if r["status"] != "scheduled":
            return {"error": f"Ride {r['id']} can't be cancelled: the patient is already "
                             f"'{STATUS_LABELS[r['status']].lower()}'. Contact the driver directly."}
        reason = str(reason or "").strip()
        if not reason:
            return {"error": "Please give a reason for cancelling (for example: appointment rescheduled)."}
        r["status"] = "cancelled"
        r["cancel_reason"] = reason[:200]
        r["cancelled_at"] = _fmt(s.now_min())
        s.save()
        a = s.appointments.get(r["appointment_id"], {})
        patient = s.patients.get(a.get("patient_id"), {}).get("name", "the patient")
        return {
            "cancelled": True,
            "ride": _ride_view(r),
            "reason": r["cancel_reason"],
            "follow_up": f"{patient} now has no ride {'to the appointment' if r['leg'] == 'to' else 'home'} "
                         f"for appointment {r['appointment_id']}. Book a new one unless the appointment itself is off.",
        }


def rides_needing_attention(now: str | None = None) -> dict:
    """Today's problems: missing rides, unconfirmed pickups, patients not confirmed home."""
    s = get_store()
    cur = _to_min(now) if now else s.now_min()
    today = s.today.isoformat()
    alerts = []
    for a in _sorted_appts():
        if a["date"] != today:
            continue
        name = s.patients[a["patient_id"]]["name"]
        to, back = _current_ride(a["id"], "to"), _current_ride(a["id"], "from")
        base = {"appointment_id": a["id"], "patient": name}
        if not to and cur < _to_min(a["start"]):
            alerts.append({**base, "type": "no_ride_to_appointment", "severity": "high",
                           "message": f"{name} has no ride to the {a['start']} appointment."})
        if to and to["status"] == "scheduled" and cur > _to_min(to["pickup_time"]) + PICKUP_GRACE_MIN:
            alerts.append({**base, "type": "pickup_not_confirmed", "severity": "medium",
                           "message": f"Pickup for {name} at {to['pickup_time']} hasn't been marked as picked up."})
        if not back:
            alerts.append({**base, "type": "no_ride_home", "severity": "high",
                           "message": f"{name} has no ride home booked after the {a['start']} appointment."})
        elif back["status"] != "home_safe" and cur > _to_min(back["eta"]):
            alerts.append({**base, "type": "not_confirmed_home_safe", "severity": "high",
                           "message": f"{name} was expected home at {back['eta']} but isn't confirmed home safe."})
    return {"date": today, "checked_at": _fmt(cur), "count": len(alerts), "alerts": alerts}


# ---------------------------------------------------------------- staff updates
# Adding patients and appointments, changing driver schedules, and recording
# confirmations. These are saved in state/custom.json and cleared by Reset demo.

MOBILITY = {"none": "none", "independent": "none", "no": "none", "walks": "none",
            "walker": "walker", "cane": "none", "wheelchair": "wheelchair", "power wheelchair": "wheelchair"}


def _find(items: dict, query: str, kind: str) -> dict:
    q = str(query or "").strip()
    if q.upper() in items:
        return items[q.upper()]
    matches = [x for x in items.values() if q and q.lower() in x["name"].lower()]
    if len(matches) == 1:
        return matches[0]
    names = ", ".join(x["name"] for x in (matches or items.values()))
    if not matches:
        raise ValueError(f"No {kind} matches '{query}'. Choose one of: {names}.")
    raise ValueError(f"More than one {kind} matches '{query}': {names}. Please be more specific.")


def _next_id(prefix: str, ids) -> str:
    nums = [int(i[len(prefix):]) for i in ids if i.startswith(prefix) and i[len(prefix):].isdigit()]
    return f"{prefix}{max(nums, default=0) + 1}"


def _stamp() -> str:
    return get_store().now().strftime("%Y-%m-%d %H:%M")


def add_patient(name: str, group_home: str, mobility: str = "none", accessibility_notes: str = "",
                family_contact_name: str = "", family_contact_relation: str = "", family_contact_phone: str = "") -> dict:
    s = get_store()
    with s.lock:
        name = " ".join(str(name or "").split())[:80]
        if len(name) < 2:
            return {"error": "Please give the patient's full name."}
        if any(p["name"].lower() == name.lower() for p in s.patients.values()):
            return {"error": f"There is already a patient called {name}. Use get_patient to see them."}
        home = _find(s.homes, group_home, "group home")
        mob = MOBILITY.get(str(mobility or "none").strip().lower())
        if not mob:
            return {"error": "Mobility must be none, walker or wheelchair."}
        patient = {
            "id": _next_id("P", s.patients),
            "name": name,
            "group_home_id": home["id"],
            "mobility": mob,
            "accessibility_notes": str(accessibility_notes or "").strip()[:300] or "None noted",
            "family_contact": {"name": str(family_contact_name or "").strip()[:80],
                               "relation": str(family_contact_relation or "").strip()[:40],
                               "phone": str(family_contact_phone or "").strip()[:30]},
            "added_by_staff": _stamp(),
        }
        s.custom["patients"].append(patient)
        s.patients[patient["id"]] = patient
        s.save()
    return {"added": True, "patient": get_patient(patient["id"]),
            "next_step": "Offer to add an appointment for this patient with add_appointment."}


def add_appointment(patient: str, clinic: str, date: str, start: str, end: str, reason: str = "Appointment") -> dict:
    s = get_store()
    with s.lock:
        p = _one_patient(patient)
        c = _find(s.clinics, clinic, "clinic")
        day = _day(date)
        if day < s.today.isoformat():
            return {"error": "That date is in the past."}
        st, en = _to_min(start), _to_min(end)
        if en <= st:
            return {"error": "The appointment has to end after it starts."}
        if (p["group_home_id"], c["id"]) not in s.travel:
            return {"error": f"There is no travel time on record from {p['name']}'s home to {c['name']}, so rides can't be planned."}
        for a in s.appointments.values():
            if _appt_cancelled(a):
                continue
            if a["patient_id"] == p["id"] and a["date"] == day and st < _to_min(a["end"]) and _to_min(a["start"]) < en:
                return {"error": f"{p['name']} already has an appointment {a['start']}-{a['end']} that day ({a['id']})."}
        appt = {"id": _next_id("A", s.appointments), "patient_id": p["id"], "clinic_id": c["id"], "date": day,
                "start": _fmt(st), "end": _fmt(en), "reason": str(reason or "Appointment").strip()[:80]}
        s.custom["appointments"].append(appt)
        s.appointments[appt["id"]] = dict(appt)
        s.save()
    return {"added": True, "appointment": _appt_view(s.appointments[appt["id"]]),
            "next_step": "This appointment has no rides yet. Offer to book a ride there and home."}


def update_driver_schedule(driver: str, date: str, shift_start: str | None = None, shift_end: str | None = None,
                           day_off: bool = False, back_to_normal: bool = False) -> dict:
    s = get_store()
    with s.lock:
        d = _find(s.drivers, driver, "driver")
        day = _day(date)
        if day < s.today.isoformat():
            return {"error": "That date is in the past."}
        changes = s.custom["driver_changes"].setdefault(day, {})
        if back_to_normal:
            changes.pop(d["id"], None)
        elif day_off:
            changes[d["id"]] = {"day_off": True}
        elif shift_start or shift_end:
            old = _shift(d, day) or (d["shift_start"], d["shift_end"])
            new_start = _fmt(_to_min(shift_start)) if shift_start else old[0]
            new_end = _fmt(_to_min(shift_end)) if shift_end else old[1]
            if _to_min(new_end) <= _to_min(new_start):
                return {"error": f"The shift has to end after it starts ({new_start}-{new_end})."}
            changes[d["id"]] = {"shift_start": new_start, "shift_end": new_end}
        else:
            return {"error": "Say the new hours (shift_start and/or shift_end), day_off, or back_to_normal."}
        if not changes:
            s.custom["driver_changes"].pop(day, None)
        s.save()

        # Which rides that driver already has that day no longer fit?
        affected = []
        for r in s.rides:
            a = s.appointments.get(r["appointment_id"])
            if r["driver_id"] != d["id"] or r["status"] != "scheduled" or not a or a["date"] != day:
                continue
            plan = {"from_place": r["from_place"], "to_place": r["to_place"],
                    "pickup": _to_min(r["pickup_time"]), "eta": _to_min(r["eta"])}
            problem = _driver_problem(d, a, plan, [x for x in s.rides if x is not r])
            if problem:
                affected.append({"ride_id": r["id"], "patient": s.patients[a["patient_id"]]["name"],
                                 "pickup_time": r["pickup_time"], "problem": problem})
    shift = _shift(d, day)
    return {
        "updated": True,
        "driver": d["name"],
        "date": day,
        "working": shift is not None,
        "shift": f"{shift[0]}-{shift[1]}" if shift else "day off",
        "usual_shift": f"{d['shift_start']}-{d['shift_end']}",
        "rides_that_no_longer_fit": affected,
        "next_step": ("These rides need a new driver: cancel each one (reason: driver schedule change) "
                      "and book again, or run plan_day for that date." if affected else "No booked rides are affected."),
    }


def move_affected_rides(driver: str, date: str, approved: bool = False) -> dict:
    """Give every booked ride that no longer fits a driver's schedule to another driver, in one step."""
    if not approved:
        return {"error": "Moving rides hasn't been approved. Tell the user which rides are affected and ask first."}
    s = get_store()
    with s.lock:
        d = _find(s.drivers, driver, "driver")
        day = _day(date)
        moved, stuck = [], []
        for r in list(s.rides):
            a = s.appointments.get(r["appointment_id"])
            if r["driver_id"] != d["id"] or r["status"] != "scheduled" or not a or a["date"] != day:
                continue
            plan = {"from_place": r["from_place"], "to_place": r["to_place"],
                    "pickup": _to_min(r["pickup_time"]), "eta": _to_min(r["eta"])}
            others = [x for x in s.rides if x is not r]
            if not _driver_problem(d, a, plan, others):
                continue  # still fits: leave it
            name = s.patients[a["patient_id"]]["name"]
            p = _propose(a, r["leg"], others)
            if "problem" in p:
                stuck.append({"ride_id": r["id"], "patient": name, "reason": p["problem"]})
                continue  # keep the old booking so the problem stays visible
            cancel_ride(r["id"], f"driver schedule change ({d['name']})")
            b = book_ride(a["id"], r["leg"], p["driver"]["id"], _fmt(p["plan"]["pickup"]))
            if b.get("booked"):
                moved.append({"patient": name, "old_ride": r["id"], "why_this_driver": p["why"], **b["ride"]})
            else:
                stuck.append({"ride_id": r["id"], "patient": name, "reason": b.get("error")})
    return {"date": day, "moved_count": len(moved), "moved": moved, "could_not_move": stuck,
            "next_step": "Tell the user who now drives each patient and the new times. For anything in "
                         "could_not_move, say plainly that the patient still needs a ride."}


def confirm_ride(ride_id: str, confirmed_by: str) -> dict:
    s = get_store()
    with s.lock:
        r = next((x for x in s.rides if x["id"] == str(ride_id).strip().upper()), None)
        if not r:
            return {"error": f"No ride with id '{ride_id}'."}
        if r["status"] != "scheduled":
            return {"error": f"Ride {r['id']} is '{STATUS_LABELS.get(r['status'], r['status']).lower()}', so there is nothing to confirm."}
        who = str(confirmed_by or "").strip()[:80]
        if not who:
            return {"error": "Who confirmed it? For example: the patient, a family member's name, or group home staff."}
        r["confirmed_by"], r["confirmed_at"] = who, _stamp()
        s.save()
        return {"confirmed": True, "ride": _ride_view(r)}


def confirm_appointment(appointment_id: str, confirmed_by: str) -> dict:
    s = get_store()
    with s.lock:
        a = _appt(appointment_id)
        if a["date"] < s.today.isoformat():
            return {"error": "That appointment is in the past."}
        who = str(confirmed_by or "").strip()[:80]
        if not who:
            return {"error": "Who confirmed it? For example: the clinic's front desk."}
        s.custom["appointment_confirmations"][f"{a['id']}|{a['date']}"] = {"by": who, "at": _stamp()}
        s.save()
        return {"confirmed": True, "appointment": _appt_view(a)}


def driver_schedule_notes(day: str) -> list:
    """Schedule changes for a day, for the board."""
    s = get_store()
    out = []
    for did, ch in sorted(s.custom["driver_changes"].get(day, {}).items()):
        d = s.drivers.get(did)
        if d:
            out.append(f"{d['name']}: day off" if ch.get("day_off")
                       else f"{d['name']}: working {ch['shift_start']}-{ch['shift_end']} (usually {d['shift_start']}-{d['shift_end']})")
    return out


# ---------------------------------------------------------------- places, people and changes

ASSUMED_TRAVEL_MIN = 20  # used for a new place until staff set the real travel time
VEHICLES = {"car": "car", "sedan": "car", "regular car": "car", "van": "wheelchair van",
            "wheelchair van": "wheelchair van", "accessible van": "wheelchair van"}


def _clean(value, limit=120) -> str:
    return " ".join(str(value or "").split())[:limit]


def _new_place_travel(home_ids, clinic_ids):
    """Give every new home-clinic pair an assumed travel time, flagged so nobody mistakes it for a real one."""
    s = get_store()
    for h in home_ids:
        for c in clinic_ids:
            if (h, c) not in s.travel:
                s.custom["travel_times"].append({"home_id": h, "clinic_id": c, "minutes": ASSUMED_TRAVEL_MIN, "assumed": True})
                s.travel[(h, c)] = ASSUMED_TRAVEL_MIN
                s.assumed_travel.add((h, c))


def add_group_home(name: str, address: str, phone: str = "") -> dict:
    s = get_store()
    with s.lock:
        name = _clean(name, 80)
        if len(name) < 3:
            return {"error": "Please give the group home's name."}
        if any(h["name"].lower() == name.lower() for h in s.homes.values()):
            return {"error": f"{name} is already on the list."}
        if len(_clean(address)) < 5:
            return {"error": "Please give the group home's address."}
        home = {"id": _next_id("GH", s.homes), "name": name, "address": _clean(address), "phone": _clean(phone, 30)}
        s.custom["group_homes"].append(home)
        s.homes[home["id"]] = home
        _new_place_travel([home["id"]], list(s.clinics))
        s.save()
    return {"added": True, "group_home": home,
            "travel_times": f"Set to an assumed {ASSUMED_TRAVEL_MIN} minutes to every clinic until real times are given.",
            "next_step": "Say the travel times are assumed and offer to set real ones with set_travel_time."}


def add_clinic(name: str, address: str, phone: str = "", accessibility: str = "") -> dict:
    s = get_store()
    with s.lock:
        name = _clean(name, 80)
        if len(name) < 3:
            return {"error": "Please give the clinic's name."}
        if any(c["name"].lower() == name.lower() for c in s.clinics.values()):
            return {"error": f"{name} is already on the list."}
        if len(_clean(address)) < 5:
            return {"error": "Please give the clinic's address."}
        clinic = {"id": _next_id("C", s.clinics), "name": name, "address": _clean(address), "phone": _clean(phone, 30),
                  "accessibility": _clean(accessibility, 200) or "Not recorded"}
        s.custom["clinics"].append(clinic)
        s.clinics[clinic["id"]] = clinic
        _new_place_travel(list(s.homes), [clinic["id"]])
        s.save()
    return {"added": True, "clinic": clinic,
            "travel_times": f"Set to an assumed {ASSUMED_TRAVEL_MIN} minutes from every group home until real times are given.",
            "next_step": "Say the travel times are assumed and offer to set real ones with set_travel_time."}


def set_travel_time(group_home: str, clinic: str, minutes: int) -> dict:
    s = get_store()
    with s.lock:
        h = _find(s.homes, group_home, "group home")
        c = _find(s.clinics, clinic, "clinic")
        try:
            minutes = int(minutes)
        except (TypeError, ValueError):
            return {"error": "Minutes must be a whole number, for example 25."}
        if not 1 <= minutes <= 180:
            return {"error": "Travel time must be between 1 and 180 minutes."}
        s.custom["travel_times"] = [t for t in s.custom["travel_times"]
                                    if (t["home_id"], t["clinic_id"]) != (h["id"], c["id"])]
        s.custom["travel_times"].append({"home_id": h["id"], "clinic_id": c["id"], "minutes": minutes})
        s.travel[(h["id"], c["id"])] = minutes
        s.assumed_travel.discard((h["id"], c["id"]))
        s.save()
    return {"updated": True, "from": h["name"], "to": c["name"], "minutes": minutes,
            "note": "Rides already booked keep their times. New bookings use this travel time."}


def add_driver(name: str, vehicle: str, shift_start: str, shift_end: str, seats: int = 3,
               wheelchair_spots: int = 0, phone: str = "") -> dict:
    s = get_store()
    with s.lock:
        name = _clean(name, 80)
        if len(name) < 2:
            return {"error": "Please give the driver's full name."}
        if any(d["name"].lower() == name.lower() for d in s.drivers.values()):
            return {"error": f"There is already a driver called {name}."}
        kind = VEHICLES.get(_clean(vehicle).lower())
        if not kind:
            return {"error": "Vehicle must be a car or a wheelchair van."}
        try:
            seats, spots = int(seats), int(wheelchair_spots)
        except (TypeError, ValueError):
            return {"error": "Seats and wheelchair spots must be whole numbers."}
        if kind == "wheelchair van" and spots < 1:
            spots = 1
        if kind == "car":
            spots = 0
        if not 1 <= seats <= 12 or not 0 <= spots <= 4:
            return {"error": "Seats must be 1 to 12 and wheelchair spots 0 to 4."}
        st, en = _to_min(shift_start), _to_min(shift_end)
        if en <= st:
            return {"error": "The shift has to end after it starts."}
        d = {"id": _next_id("D", s.drivers), "name": name, "vehicle": kind, "seats": seats, "wheelchair_spots": spots,
             "shift_start": _fmt(st), "shift_end": _fmt(en), "phone": _clean(phone, 30)}
        s.custom["drivers"].append(d)
        s.drivers[d["id"]] = d
        s.save()
    return {"added": True, "driver": d}


def update_patient(patient: str, name: str | None = None, group_home: str | None = None, mobility: str | None = None,
                   accessibility_notes: str | None = None, family_contact_name: str | None = None,
                   family_contact_relation: str | None = None, family_contact_phone: str | None = None) -> dict:
    s = get_store()
    with s.lock:
        p = _one_patient(patient)
        edits, changed = {}, []
        if name:
            new = _clean(name, 80)
            if any(x["name"].lower() == new.lower() and x["id"] != p["id"] for x in s.patients.values()):
                return {"error": f"Another patient is already called {new}."}
            edits["name"] = new; changed.append("name")
        if group_home:
            edits["group_home_id"] = _find(s.homes, group_home, "group home")["id"]; changed.append("group home")
        if mobility:
            mob = MOBILITY.get(_clean(mobility).lower())
            if not mob:
                return {"error": "Mobility must be none, walker or wheelchair."}
            edits["mobility"] = mob; changed.append("mobility")
        if accessibility_notes is not None and _clean(accessibility_notes):
            edits["accessibility_notes"] = _clean(accessibility_notes, 300); changed.append("accessibility notes")
        contact = dict(p.get("family_contact") or {})
        for key, val in (("name", family_contact_name), ("relation", family_contact_relation), ("phone", family_contact_phone)):
            if val is not None and _clean(val):
                contact[key] = _clean(val, 80); changed.append(f"family contact {key}")
        if contact != (p.get("family_contact") or {}):
            edits["family_contact"] = contact
        if not edits:
            return {"error": "Nothing to change. Say what should be updated."}
        if p["id"] in {x["id"] for x in s.custom["patients"]}:
            for x in s.custom["patients"]:
                if x["id"] == p["id"]:
                    x.update(edits)
        else:
            s.custom["patient_edits"].setdefault(p["id"], {}).update(edits)
        s.patients[p["id"]] = {**p, **edits}
        s.save()
        warning = None
        if "mobility" in edits or "group_home_id" in edits:
            booked = [r["id"] for r in s.rides if r["status"] == "scheduled"
                      and s.appointments.get(r["appointment_id"], {}).get("patient_id") == p["id"]]
            if booked:
                warning = (f"Rides already booked ({', '.join(booked)}) were arranged for the old details. "
                           "Run check_schedule for their dates, and change any that no longer fit.")
    return {"updated": True, "changed": changed, "patient": get_patient(p["id"]), "warning": warning}


def cancel_appointment(appointment_id: str, reason: str) -> dict:
    s = get_store()
    with s.lock:
        a = _appt(appointment_id)
        if _appt_cancelled(a):
            return {"error": f"Appointment {a['id']} is already cancelled."}
        reason = _clean(reason, 200)
        if not reason:
            return {"error": "Please give a reason (for example: rescheduled by the clinic, patient unwell)."}
        started = [r for r in s.rides if r["appointment_id"] == a["id"] and r["status"] in ("picked_up", "dropped_off")]
        if started:
            return {"error": f"The patient is already on the way or at the clinic (ride {started[0]['id']}). "
                             "Don't cancel the appointment now; call the clinic and the driver directly."}
        freed = []
        for r in list(s.rides):
            if r["appointment_id"] == a["id"] and r["status"] == "scheduled":
                cancel_ride(r["id"], f"appointment cancelled: {reason}")
                freed.append(r["id"])
        s.custom["cancelled_appointments"][f"{a['id']}|{a['date']}"] = {"reason": reason, "at": _stamp()}
        s.save()
    return {"cancelled": True, "appointment_id": a["id"], "patient": _patient_of(a)["name"], "reason": reason,
            "rides_cancelled": freed, "note": "Those drivers are free again."}


def reschedule_appointment(appointment_id: str, date: str | None = None, start: str | None = None,
                           end: str | None = None, clinic: str | None = None, reason: str = "rescheduled") -> dict:
    s = get_store()
    with s.lock:
        a = _appt(appointment_id)
        if _appt_cancelled(a):
            return {"error": f"Appointment {a['id']} was cancelled. Add a new one instead."}
        if not any([date, start, end, clinic]):
            return {"error": "Say the new date, time or clinic."}
        length = _to_min(a["end"]) - _to_min(a["start"])
        new_start = start or a["start"]
        new_end = end or (_fmt(_to_min(new_start) + length) if start else a["end"])
        had_rides = [r["id"] for r in s.rides if r["appointment_id"] == a["id"] and r["status"] == "scheduled"]
        new_clinic = clinic or a["clinic_id"]
        # Make the new appointment first; only cancel the old one if that worked.
        old_key = f"{a['id']}|{a['date']}"
        s.custom["cancelled_appointments"][old_key] = {"reason": "moving", "at": _stamp()}  # so it doesn't clash with itself
        made = add_appointment(a["patient_id"], new_clinic, date or a["date"], new_start, new_end, a["reason"])
        if "error" in made:
            del s.custom["cancelled_appointments"][old_key]
            return made
        del s.custom["cancelled_appointments"][old_key]
        cancel_appointment(a["id"], f"rescheduled to {made['appointment']['date']} {made['appointment']['start']} "
                                    f"({made['appointment']['appointment_id']}): {_clean(reason, 120)}")
    return {"rescheduled": True, "old_appointment_id": a["id"], "new_appointment": made["appointment"],
            "old_rides_cancelled": had_rides,
            "next_step": "The new appointment has no rides yet. Offer to book rides there and home"
                         + (" (the old ones were cancelled)." if had_rides else ".")}


def change_ride(ride_id: str, driver: str | None = None, pickup_time: str | None = None,
                reason: str = "changed by staff") -> dict:
    """Give a booked ride to another driver and/or a new pickup time, in one step. Keeps the old one if the new one won't work."""
    s = get_store()
    with s.lock:
        r = next((x for x in s.rides if x["id"] == str(ride_id).strip().upper()), None)
        if not r:
            return {"error": f"No ride with id '{ride_id}'."}
        if r["status"] != "scheduled":
            return {"error": f"Ride {r['id']} has already started or was cancelled, so it can't be changed."}
        if not driver and not pickup_time:
            return {"error": "Say the new driver, the new pickup time, or both."}
        a = s.appointments[r["appointment_id"]]
        d = _find(s.drivers, driver, "driver") if driver else s.drivers[r["driver_id"]]
        plan = _plan(a, r["leg"], pickup_time or r["pickup_time"])
        if a["date"] == s.today.isoformat() and plan["pickup"] < s.now_min():
            return {"error": f"A {_fmt(plan['pickup'])} pickup has already passed."}
        problem = _driver_problem(d, a, plan, [x for x in s.rides if x is not r])
        if problem:
            return {"error": f"{d['name']} can't take it: {problem}. The ride was not changed."}
        cancel_ride(r["id"], _clean(reason, 120) or "changed by staff")
        b = book_ride(a["id"], r["leg"], d["id"], _fmt(plan["pickup"]))
        if not b.get("booked"):  # shouldn't happen, but never leave the patient without a ride
            r["status"] = "scheduled"; r.pop("cancel_reason", None); r.pop("cancelled_at", None); s.save()
            return {"error": f"Couldn't change it ({b.get('error')}). The original ride {r['id']} is still booked."}
    return {"changed": True, "old_ride_id": r["id"], "ride": b["ride"]}


def list_drivers(date: str = "today") -> dict:
    s = get_store()
    day = _day(date)
    out = []
    for d in s.drivers.values():
        shift = _shift(d, day)
        rides = sorted((_ride_view(r) for r in s.rides if r["driver_id"] == d["id"]
                        and r["status"] != "cancelled" and _ride_date(r) == day), key=lambda x: x["pickup_time"])
        out.append({"driver_id": d["id"], "name": d["name"], "vehicle": d["vehicle"], "seats": d["seats"],
                    "wheelchair_spots": d["wheelchair_spots"], "phone": d.get("phone"),
                    "working": shift is not None, "shift": f"{shift[0]}-{shift[1]}" if shift else "day off",
                    "rides": [{k: x[k] for k in ("ride_id", "pickup_time", "eta", "from", "to")} for x in rides]})
    return {"date": day, "drivers": out}


def list_patients(group_home: str | None = None) -> dict:
    s = get_store()
    home = _find(s.homes, group_home, "group home") if group_home else None
    out = [{"patient_id": p["id"], "name": p["name"], "mobility": p["mobility"],
            "group_home": s.homes.get(p["group_home_id"], {}).get("name", p["group_home_id"])}
           for p in s.patients.values() if not home or p["group_home_id"] == home["id"]]
    return {"count": len(out), "patients": sorted(out, key=lambda x: x["name"])}


def list_places() -> dict:
    s = get_store()
    return {
        "group_homes": [{"id": h["id"], "name": h["name"], "address": h["address"], "phone": h.get("phone")}
                        for h in s.homes.values()],
        "clinics": [{"id": c["id"], "name": c["name"], "address": c["address"], "phone": c.get("phone"),
                     "accessibility": c.get("accessibility")} for c in s.clinics.values()],
        "travel_times_assumed": [f"{s.homes[h]['name']} → {s.clinics[c]['name']}" for h, c in sorted(s.assumed_travel)
                                 if h in s.homes and c in s.clinics],
    }


# ---------------------------------------------------------------- planning agent
# Three tools that work as a team, following the course's design patterns:
#   plan_day       -> PLANNING: proposes every missing ride for a day (books nothing)
#   book_plan      -> ACTION: books the plan, only after a person approves it
#   check_schedule -> REFLECTION: audits the finished schedule and reports problems
# The timing and driver maths stays in code (deterministic); the AI decides when to
# call each step and explains the results.

def _patient_of(a) -> dict:
    return get_store().patients[a["patient_id"]]


def _shares_trip(d, plan, date_iso, rides) -> list:
    """Rides this driver already has for the exact same trip and time (patients can ride together)."""
    key = (plan["from_place"], plan["to_place"], _fmt(plan["pickup"]))
    return [r for r in rides if r["driver_id"] == d["id"] and r["status"] != "cancelled"
            and _ride_date(r) == date_iso and (r["from_place"], r["to_place"], r["pickup_time"]) == key]


def _propose(a, leg, rides) -> dict:
    """Pick the best driver for one leg, given the rides booked or proposed so far."""
    s = get_store()
    patient = _patient_of(a)
    try:
        plan = _plan(a, leg)
    except ValueError as e:
        return {"problem": str(e)}
    if a["date"] == s.today.isoformat() and plan["pickup"] < s.now_min():
        return {"problem": f"the suggested pickup time {_fmt(plan['pickup'])} has already passed"}

    wheelchair = patient["mobility"] == "wheelchair"
    candidates, reasons = [], []
    for d in s.drivers.values():
        problem = _driver_problem(d, a, plan, rides)
        if problem:
            reasons.append(f"{d['name']}: {problem}")
            continue
        sharing = _shares_trip(d, plan, a["date"], rides)
        # Prefer: sharing a trip already going there > a car for patients who don't need a van
        # (keeps wheelchair vans free) > driver id order.
        score = (0 if sharing else 1, 0 if wheelchair else d["wheelchair_spots"], d["id"])
        candidates.append((score, d, sharing))
    if not candidates:
        return {"problem": "no driver is free. " + "; ".join(reasons)}

    _, d, sharing = min(candidates, key=lambda c: c[0])
    if sharing:
        others = ", ".join(_patient_of(s.appointments[r["appointment_id"]])["name"] for r in sharing)
        why = f"shares the same trip with {others}, so one vehicle does both"
    elif wheelchair:
        why = f"wheelchair van with space ({patient['name']} uses a wheelchair)"
    elif d["wheelchair_spots"] == 0:
        why = "regular car, keeps the wheelchair vans free for patients who need them"
    else:
        why = "the only suitable driver free at that time"
    return {"driver": d, "plan": plan, "why": why}


def plan_day(date: str = "tomorrow") -> dict:
    """PLANNING step: propose a ride for every leg that has none. Books nothing."""
    s = get_store()
    with s.lock:
        day = _day(date)
        if day < s.today.isoformat():
            return {"error": "That day is in the past, so there is nothing to plan."}
        rides = list(s.rides)  # booked rides + proposals made so far in this plan
        proposed, cannot, already = [], [], 0
        for a in _sorted_appts():
            if a["date"] != day:
                continue
            for leg in ("to", "from"):
                if _current_ride(a["id"], leg):
                    already += 1
                    continue
                label = "to appointment" if leg == "to" else "home"
                base = {"appointment_id": a["id"], "patient": _patient_of(a)["name"], "leg": leg, "leg_label": label}
                p = _propose(a, leg, rides)
                if "problem" in p:
                    cannot.append({**base, "reason": p["problem"]})
                    continue
                d, plan = p["driver"], p["plan"]
                rides.append({"id": f"PLAN{len(proposed) + 1}", "appointment_id": a["id"], "leg": leg,
                              "driver_id": d["id"], "pickup_time": _fmt(plan["pickup"]), "eta": _fmt(plan["eta"]),
                              "from_place": plan["from_place"], "to_place": plan["to_place"], "status": "scheduled"})
                proposed.append({**base, "driver": d["name"], "driver_id": d["id"], "vehicle": d["vehicle"],
                                 "pickup_time": _fmt(plan["pickup"]), "eta": _fmt(plan["eta"]),
                                 "from": _place_name(plan["from_place"]), "to": _place_name(plan["to_place"]),
                                 "why_this_driver": p["why"]})
    return {
        "date": day,
        "rides_already_booked": already,
        "proposed_count": len(proposed),
        "proposed": proposed,
        "cannot_plan": cannot,
        "booked_anything": False,
        "next_step": "Show this plan to the user and ask them to approve it. Only call book_plan after a clear yes.",
    }


def book_plan(date: str = "tomorrow", approved: bool = False) -> dict:
    """ACTION step: book every ride plan_day proposes. Needs the user's approval."""
    if not approved:
        return {"error": "The plan hasn't been approved. Show it to the user and ask before booking."}
    plan = plan_day(date)
    if "error" in plan:
        return plan
    booked, failed = [], []
    for p in plan["proposed"]:
        r = book_ride(p["appointment_id"], p["leg"], p["driver_id"], p["pickup_time"])
        if r.get("booked"):
            booked.append({"patient": p["patient"], **r["ride"]})
        else:
            failed.append({"patient": p["patient"], "appointment_id": p["appointment_id"],
                           "leg": p["leg_label"], "error": r.get("error")})
    return {
        "date": plan["date"],
        "booked_count": len(booked),
        "booked": booked,
        "failed": failed,
        "cannot_plan": plan["cannot_plan"],
        "next_step": "Now call check_schedule for this date to verify the finished schedule.",
    }


def check_schedule(date: str = "tomorrow") -> dict:
    """REFLECTION step: audit every ride on a day and report anything wrong."""
    s = get_store()
    day = _day(date)
    issues, checked = [], 0
    for a in _sorted_appts():
        if a["date"] != day:
            continue
        name = _patient_of(a)["name"]
        for leg in ("to", "from"):
            r = _current_ride(a["id"], leg)
            where = "to the appointment" if leg == "to" else "home"
            if not r:
                issues.append({"appointment_id": a["id"], "patient": name, "problem": f"no ride {where}"})
                continue
            checked += 1
            d = s.drivers.get(r["driver_id"])
            plan = {"from_place": r["from_place"], "to_place": r["to_place"],
                    "pickup": _to_min(r["pickup_time"]), "eta": _to_min(r["eta"])}
            others = [x for x in s.rides if x is not r]
            problem = _driver_problem(d, a, plan, others) if d else "driver not found"
            if problem:
                issues.append({"appointment_id": a["id"], "patient": name, "ride_id": r["id"],
                               "problem": f"ride {where} with {d['name'] if d else r['driver_id']}: {problem}"})
            if leg == "to" and plan["eta"] > _to_min(a["start"]):
                issues.append({"appointment_id": a["id"], "patient": name, "ride_id": r["id"],
                               "problem": f"arrives {r['eta']}, after the {a['start']} start"})
            if leg == "from" and plan["pickup"] < _to_min(a["end"]):
                issues.append({"appointment_id": a["id"], "patient": name, "ride_id": r["id"],
                               "problem": f"leaves {r['pickup_time']}, before the appointment ends at {a['end']}"})
    return {
        "date": day,
        "passed": not issues,
        "rides_checked": checked,
        "issues": issues,
        "checks_run": [
            "every appointment has a ride there and a ride home",
            "every patient arrives before the appointment starts",
            "no ride home leaves before the appointment ends",
            "no driver is double-booked or working outside their shift",
            "wheelchair users are only in wheelchair vans, and no vehicle is overfilled",
        ],
    }


def board(date: str = "today") -> dict:
    """Everything the rides panel shows for one day (not an agent tool)."""
    s = get_store()
    today = s.today.isoformat()
    day = _day(date)
    appts = [a for a in _sorted_appts(include_cancelled=True) if a["date"] == day]
    if day == today:
        alerts = rides_needing_attention()["alerts"]
    else:  # a future day: only missing rides matter yet
        alerts = []
        for a in appts:
            if _appt_cancelled(a):
                continue
            name = _patient_of(a)["name"]
            for leg, kind, text in (("to", "no_ride_to_appointment", f"has no ride to the {a['start']} appointment."),
                                    ("from", "no_ride_home", f"has no ride home after the {a['start']} appointment.")):
                if not _current_ride(a["id"], leg):
                    alerts.append({"appointment_id": a["id"], "patient": name, "type": kind,
                                   "severity": "high", "message": f"{name} {text}"})
    return {
        "date": day,
        "is_today": day == today,
        "now": _fmt(s.now_min()),
        "appointments": [_appt_view(a) for a in appts],
        "alerts": alerts,
        "driver_notes": driver_schedule_notes(day),
    }


# ---------------------------------------------------------------- tool registry

_LEG = {"type": "string", "enum": ["to", "from"],
        "description": "'to' = ride to the appointment, 'from' = ride back home afterwards."}
_APPT = {"type": "string", "description": "Appointment id, e.g. A6 (get it from list_appointments)."}
_TIME = {"type": "string", "description": "Optional 24-hour HH:MM pickup time. Leave out to use the suggested time."}

TOOL_SPECS = [
    {"name": "list_appointments",
     "description": "List appointments for a day with patient, clinic, times and the rides booked to and from each one.",
     "parameters": {"type": "object", "properties": {
         "date": {"type": "string", "description": "today, tomorrow, or YYYY-MM-DD. Default today."},
         "patient": {"type": "string", "description": "Optional patient name (or part of it) to filter by."},
         "group_home": {"type": "string", "description": "Optional group home name (or part of it) to filter by."}}}},
    {"name": "get_patient",
     "description": "Look up a patient's mobility needs, accessibility notes, group home, family contact and upcoming appointments.",
     "parameters": {"type": "object", "properties": {
         "patient": {"type": "string", "description": "Patient name (or part of it) or id like P3."}},
         "required": ["patient"]}},
    {"name": "estimate_trip",
     "description": "Suggested pickup time and estimated arrival for a ride, from the standard travel-time table.",
     "parameters": {"type": "object", "properties": {"appointment_id": _APPT, "leg": _LEG, "pickup_time": _TIME},
                    "required": ["appointment_id", "leg"]}},
    {"name": "find_available_drivers",
     "description": "Which drivers can take a ride: checks shift hours, wheelchair space, and existing bookings. Also says why others can't.",
     "parameters": {"type": "object", "properties": {"appointment_id": _APPT, "leg": _LEG, "pickup_time": _TIME},
                    "required": ["appointment_id", "leg"]}},
    {"name": "book_ride",
     "description": "Book a ride with a driver. Refuses double-booking, overbooking, the wrong vehicle, or a pickup that would arrive late.",
     "parameters": {"type": "object", "properties": {
         "appointment_id": _APPT, "leg": _LEG,
         "driver_id": {"type": "string", "description": "Driver id, e.g. D3 (from find_available_drivers)."},
         "pickup_time": _TIME},
         "required": ["appointment_id", "leg", "driver_id"]}},
    {"name": "update_ride_status",
     "description": "Move a ride forward. To-appointment rides: scheduled > picked_up > dropped_off. Rides home: scheduled > picked_up > home_safe.",
     "parameters": {"type": "object", "properties": {
         "ride_id": {"type": "string", "description": "Ride id, e.g. R4."},
         "status": {"type": "string", "enum": ["picked_up", "dropped_off", "home_safe"]}},
         "required": ["ride_id", "status"]}},
    {"name": "cancel_ride",
     "description": "Cancel a ride that is still 'scheduled' (not yet picked up). Needs a reason. Frees the driver.",
     "parameters": {"type": "object", "properties": {
         "ride_id": {"type": "string", "description": "Ride id, e.g. R9."},
         "reason": {"type": "string", "description": "Why it's cancelled, e.g. 'appointment rescheduled' or 'family is driving'."}},
         "required": ["ride_id", "reason"]}},
    {"name": "rides_needing_attention",
     "description": "Today's alerts: appointments with no ride there or home, pickups not confirmed, and patients not yet confirmed home safe.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "add_patient",
     "description": "Add a new patient. Needs their name, group home and mobility (none, walker or wheelchair).",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string", "description": "Full name."},
         "group_home": {"type": "string", "description": "Group home name (or part of it) or id like GH2."},
         "mobility": {"type": "string", "enum": ["none", "walker", "wheelchair"]},
         "accessibility_notes": {"type": "string", "description": "Anything the driver should know, e.g. 'hard of hearing'."},
         "family_contact_name": {"type": "string"}, "family_contact_relation": {"type": "string"},
         "family_contact_phone": {"type": "string"}},
         "required": ["name", "group_home", "mobility"]}},
    {"name": "add_appointment",
     "description": "Add a medical appointment for a patient at a clinic. Rides are booked separately afterwards.",
     "parameters": {"type": "object", "properties": {
         "patient": {"type": "string", "description": "Patient name (or part of it) or id."},
         "clinic": {"type": "string", "description": "Clinic name (or part of it) or id like C2."},
         "date": {"type": "string", "description": "today, tomorrow, or YYYY-MM-DD."},
         "start": {"type": "string", "description": "24-hour HH:MM."},
         "end": {"type": "string", "description": "24-hour HH:MM."},
         "reason": {"type": "string", "description": "e.g. 'Eye exam'. No medical details beyond the visit type."}},
         "required": ["patient", "clinic", "date", "start", "end"]}},
    {"name": "update_driver_schedule",
     "description": "Change a driver's hours for one day, give them the day off, or put them back to their usual shift. Lists booked rides that no longer fit.",
     "parameters": {"type": "object", "properties": {
         "driver": {"type": "string", "description": "Driver name (or part of it) or id like D3."},
         "date": {"type": "string", "description": "today, tomorrow, or YYYY-MM-DD."},
         "shift_start": {"type": "string", "description": "New start, 24-hour HH:MM."},
         "shift_end": {"type": "string", "description": "New end, 24-hour HH:MM."},
         "day_off": {"type": "boolean", "description": "true if the driver isn't working that day."},
         "back_to_normal": {"type": "boolean", "description": "true to undo a change and use the usual shift."}},
         "required": ["driver", "date"]}},
    {"name": "move_affected_rides",
     "description": "After a driver schedule change: give every booked ride that no longer fits to another suitable driver, in one step. Only after the user approves.",
     "parameters": {"type": "object", "properties": {
         "driver": {"type": "string", "description": "The driver whose schedule changed."},
         "date": {"type": "string", "description": "today, tomorrow, or YYYY-MM-DD."},
         "approved": {"type": "boolean", "description": "true only if the user said yes to moving the rides."}},
         "required": ["driver", "date", "approved"]}},
    {"name": "confirm_ride",
     "description": "Record that a booked ride was confirmed with the patient, family or group home.",
     "parameters": {"type": "object", "properties": {
         "ride_id": {"type": "string", "description": "Ride id, e.g. R12."},
         "confirmed_by": {"type": "string", "description": "Who confirmed, e.g. 'Maria Alvarez (daughter)' or 'Sunrise Cottage staff'."}},
         "required": ["ride_id", "confirmed_by"]}},
    {"name": "confirm_appointment",
     "description": "Record that the clinic confirmed an appointment is still on.",
     "parameters": {"type": "object", "properties": {
         "appointment_id": _APPT,
         "confirmed_by": {"type": "string", "description": "Who confirmed, e.g. 'Lakeside Eye Care front desk'."}},
         "required": ["appointment_id", "confirmed_by"]}},
    {"name": "add_group_home",
     "description": "Add a new group home (where patients live). Travel times start as an assumed 20 minutes until set.",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string"}, "address": {"type": "string"}, "phone": {"type": "string"}},
         "required": ["name", "address"]}},
    {"name": "add_clinic",
     "description": "Add a new clinic or medical office. Travel times start as an assumed 20 minutes until set.",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string"}, "address": {"type": "string"}, "phone": {"type": "string"},
         "accessibility": {"type": "string", "description": "e.g. 'ramp at side entrance'."}},
         "required": ["name", "address"]}},
    {"name": "set_travel_time",
     "description": "Set the real driving time in minutes between a group home and a clinic.",
     "parameters": {"type": "object", "properties": {
         "group_home": {"type": "string"}, "clinic": {"type": "string"}, "minutes": {"type": "integer"}},
         "required": ["group_home", "clinic", "minutes"]}},
    {"name": "add_driver",
     "description": "Add a new driver with their vehicle and usual shift.",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string"},
         "vehicle": {"type": "string", "enum": ["car", "wheelchair van"]},
         "shift_start": {"type": "string", "description": "24-hour HH:MM."},
         "shift_end": {"type": "string", "description": "24-hour HH:MM."},
         "seats": {"type": "integer", "description": "Passenger seats. Default 3."},
         "wheelchair_spots": {"type": "integer", "description": "Wheelchair spaces (vans only). Default 1 for a van."},
         "phone": {"type": "string"}},
         "required": ["name", "vehicle", "shift_start", "shift_end"]}},
    {"name": "update_patient",
     "description": "Change a patient's details: name, group home, mobility, accessibility notes or family contact. Only send what changes.",
     "parameters": {"type": "object", "properties": {
         "patient": {"type": "string", "description": "Who to change: name (or part of it) or id."},
         "name": {"type": "string"}, "group_home": {"type": "string"},
         "mobility": {"type": "string", "enum": ["none", "walker", "wheelchair"]},
         "accessibility_notes": {"type": "string"}, "family_contact_name": {"type": "string"},
         "family_contact_relation": {"type": "string"}, "family_contact_phone": {"type": "string"}},
         "required": ["patient"]}},
    {"name": "cancel_appointment",
     "description": "Cancel an appointment that is off. Its booked rides are cancelled too, freeing the drivers.",
     "parameters": {"type": "object", "properties": {
         "appointment_id": _APPT, "reason": {"type": "string"}},
         "required": ["appointment_id", "reason"]}},
    {"name": "reschedule_appointment",
     "description": "Move an appointment to a new date, time or clinic. Old rides are cancelled; offer to book new ones.",
     "parameters": {"type": "object", "properties": {
         "appointment_id": _APPT,
         "date": {"type": "string", "description": "New date: today, tomorrow or YYYY-MM-DD. Leave out to keep."},
         "start": {"type": "string", "description": "New start HH:MM. Leave out to keep."},
         "end": {"type": "string", "description": "New end HH:MM. Leave out to keep the same length."},
         "clinic": {"type": "string", "description": "New clinic. Leave out to keep."},
         "reason": {"type": "string"}},
         "required": ["appointment_id"]}},
    {"name": "change_ride",
     "description": "Give a booked ride to a different driver and/or a new pickup time, in one step. If the change won't work, the original ride stays.",
     "parameters": {"type": "object", "properties": {
         "ride_id": {"type": "string"}, "driver": {"type": "string", "description": "New driver name or id."},
         "pickup_time": {"type": "string", "description": "New pickup HH:MM."},
         "reason": {"type": "string"}},
         "required": ["ride_id"]}},
    {"name": "list_drivers",
     "description": "Every driver for a day: vehicle, seats, phone, whether they're working, their hours and the rides they have.",
     "parameters": {"type": "object", "properties": {
         "date": {"type": "string", "description": "today, tomorrow or YYYY-MM-DD. Default today."}}}},
    {"name": "list_patients",
     "description": "All patients, or those at one group home, with their mobility.",
     "parameters": {"type": "object", "properties": {
         "group_home": {"type": "string", "description": "Optional group home name to filter by."}}}},
    {"name": "list_places",
     "description": "All group homes and clinics with addresses and phone numbers, and which travel times are only assumed.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "plan_day",
     "description": "PLANNING: propose a driver and times for every ride still missing on a day, and say why each driver was chosen. Books nothing.",
     "parameters": {"type": "object", "properties": {
         "date": {"type": "string", "description": "today, tomorrow, or YYYY-MM-DD. Default tomorrow."}}}},
    {"name": "book_plan",
     "description": "Book every ride plan_day proposes for a day. Only call after the user has seen the plan and clearly approved it.",
     "parameters": {"type": "object", "properties": {
         "date": {"type": "string", "description": "The same day that was planned: today, tomorrow, or YYYY-MM-DD."},
         "approved": {"type": "boolean", "description": "true only if the user clearly said yes to the plan."}},
         "required": ["date", "approved"]}},
    {"name": "check_schedule",
     "description": "REFLECTION: audit every ride on a day (missing rides, late arrivals, double-booked drivers, shifts, wheelchair fit) and list any problems.",
     "parameters": {"type": "object", "properties": {
         "date": {"type": "string", "description": "today, tomorrow, or YYYY-MM-DD. Default tomorrow."}}}},
]

TOOLS = {
    "list_appointments": list_appointments,
    "get_patient": get_patient,
    "estimate_trip": estimate_trip,
    "find_available_drivers": find_available_drivers,
    "book_ride": book_ride,
    "update_ride_status": update_ride_status,
    "cancel_ride": cancel_ride,
    "rides_needing_attention": rides_needing_attention,
    "add_patient": add_patient,
    "add_appointment": add_appointment,
    "update_driver_schedule": update_driver_schedule,
    "move_affected_rides": move_affected_rides,
    "confirm_ride": confirm_ride,
    "confirm_appointment": confirm_appointment,
    "add_group_home": add_group_home,
    "add_clinic": add_clinic,
    "set_travel_time": set_travel_time,
    "add_driver": add_driver,
    "update_patient": update_patient,
    "cancel_appointment": cancel_appointment,
    "reschedule_appointment": reschedule_appointment,
    "change_ride": change_ride,
    "list_drivers": list_drivers,
    "list_patients": list_patients,
    "list_places": list_places,
    "plan_day": plan_day,
    "book_plan": book_plan,
    "check_schedule": check_schedule,
}


def call_tool(name: str, args: dict | None) -> dict:
    fn = TOOLS.get(name)
    if not fn:
        return {"error": f"Unknown tool '{name}'."}
    if name == "rides_needing_attention":
        args = {}  # the agent always checks against the real clock
    try:
        return fn(**(args or {}))
    except TypeError as e:
        return {"error": f"Bad arguments for {name}: {e}"}
    except (ValueError, KeyError) as e:
        return {"error": str(e).strip("'\"")}
