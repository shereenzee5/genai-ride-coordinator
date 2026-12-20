"""Tests for RideCare Coordinator. The AI is faked, so no key or internet is needed.

Run:  pytest -q
"""
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent  # noqa: E402
import app as app_module  # noqa: E402
import tools  # noqa: E402

DAY = datetime(2026, 12, 4, 7, 0)  # a fixed "now": 07:00, before any pickup


@pytest.fixture(autouse=True)
def fresh_store(tmp_path):
    """Every test starts from the sample data, saving to a temporary folder."""
    tools.reset_store(state_dir=tmp_path, now=DAY)
    yield
    tools.reset_store(state_dir=tmp_path, now=DAY)


@pytest.fixture
def client():
    return TestClient(app_module.app)


class FakeAI:
    """Plays back scripted model replies and records what it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def generate(self, system, messages, tool_specs):
        self.calls.append({"system": system, "messages": [dict(m) for m in messages]})
        return self.replies.pop(0) if self.replies else {"text": "Done.", "tool_calls": [], "raw": None}


def tool_call(name, **args):
    return {"text": "", "tool_calls": [{"name": name, "args": args}], "raw": None}


def answer(text):
    return {"text": text, "tool_calls": [], "raw": None}


# ------------------------------------------------------------------ server

def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "ai_key_set" in body


def test_homepage_and_board(client):
    assert client.get("/").status_code == 200
    board = client.get("/api/board").json()
    assert board["date"] == "2026-12-04"
    assert len(board["appointments"]) == 7


def test_reset_restores_sample_rides(client):
    tools.book_ride("A6", "to", "D3")
    assert len(tools.get_store().rides) == 10
    client.post("/api/reset")
    assert len(tools.get_store().rides) == 9


# ------------------------------------------------------------------ tools

def test_list_appointments_today_and_filters():
    assert tools.list_appointments()["count"] == 7
    assert tools.list_appointments("tomorrow")["count"] == 6
    only = tools.list_appointments(patient="novak")
    assert only["count"] == 1 and only["appointments"][0]["appointment_id"] == "A6"
    gh2 = tools.list_appointments(group_home="Sunrise")
    assert {a["patient"] for a in gh2["appointments"]} == {"Ruth Alvarez", "Harold Jenkins", "Frank Moreno"}


def test_get_patient():
    p = tools.get_patient("Harold")
    assert p["mobility"] == "wheelchair"
    assert "lift" in p["accessibility_notes"]
    assert [a["appointment_id"] for a in p["upcoming_appointments"]] == ["A4", "A10"]
    assert "error" in tools.call_tool("get_patient", {"patient": "Nobody Here"})


def test_estimate_trip_uses_travel_table():
    e = tools.estimate_trip("A6", "to")  # GH3 -> C1 is 30 minutes; arrive 15 min early for 14:30
    assert e["pickup_time"] == "13:45" and e["estimated_arrival"] == "14:15"
    home = tools.estimate_trip("A6", "from")
    assert home["pickup_time"] == "15:00" and home["estimated_arrival"] == "15:30"


def test_estimate_refuses_pickup_that_arrives_late():
    result = tools.call_tool("estimate_trip", {"appointment_id": "A6", "leg": "to", "pickup_time": "14:10"})
    assert "error" in result and "14:00" in result["error"]


def test_find_available_drivers_checks_shift_and_bookings():
    r = tools.find_available_drivers("A6", "to")
    assert {d["driver_id"] for d in r["available"]} == {"D1", "D3"}
    reasons = {d["driver_id"]: d["reason"] for d in r["unavailable"]}
    assert "busy" in reasons["D2"]      # Priya has a 14:00 ride
    assert "off shift" in reasons["D4"]  # Elena finishes at 13:00


def test_book_ride_saves_it():
    r = tools.book_ride("A6", "to", "D3")
    assert r["booked"] and r["ride"]["ride_id"] == "R10"
    assert r["ride"]["pickup_time"] == "13:45" and r["ride"]["eta"] == "14:15"
    assert tools.get_store().state_file.exists()


def test_no_double_booking_same_trip():
    tools.book_ride("A6", "to", "D3")
    again = tools.book_ride("A6", "to", "D1")
    assert "error" in again and "already has ride" in again["error"]


def test_no_overbooking_busy_driver():
    r = tools.book_ride("A6", "to", "D2")
    assert "error" in r and "busy" in r["error"]


def test_wheelchair_patient_needs_wheelchair_van():
    r = tools.book_ride("A4", "from", "D2")  # Harold uses a wheelchair; Priya drives a car
    assert "error" in r and "wheelchair" in r["error"]
    assert tools.book_ride("A4", "from", "D3")["booked"]


def test_shared_ride_allowed_until_vehicle_is_full():
    s = tools.get_store()
    # A second Maple Grove patient going to the same clinic at the same time as Dorothy (R1, D1)
    s.appointments["A99"] = {"id": "A99", "patient_id": "P7", "clinic_id": "C1", "date": "2026-12-04",
                             "start": "08:30", "end": "09:15", "reason": "Routine check-up"}
    assert tools.book_ride("A99", "to", "D1")["booked"]


def test_update_ride_status_moves_forward_only():
    assert tools.update_ride_status("R4", "home safe")["ride"]["status"] == "home_safe"
    assert "error" in tools.update_ride_status("R4", "picked_up")
    assert "error" in tools.update_ride_status("R6", "home_safe")  # R6 goes to the clinic, not home


def test_rides_needing_attention():
    r = tools.rides_needing_attention(now="12:30")
    found = {(a["appointment_id"], a["type"]) for a in r["alerts"]}
    assert ("A3", "no_ride_home") in found
    assert ("A4", "no_ride_home") in found
    assert ("A6", "no_ride_to_appointment") in found
    assert ("A2", "not_confirmed_home_safe") in found  # expected home 10:40, still "scheduled"
    assert not any(a["appointment_id"] == "A1" for a in r["alerts"])  # Dorothy is home safe


def test_unknown_tool_and_bad_args():
    assert "error" in tools.call_tool("fly_helicopter", {})
    assert "error" in tools.call_tool("book_ride", {"appointment_id": "A6"})


# ------------------------------------------------------------------ chat (AI faked)

def test_chat_lists_appointments(client, monkeypatch):
    fake = FakeAI(tool_call("list_appointments", date="today"), answer("You have 7 appointments today."))
    monkeypatch.setattr(agent, "make_client", lambda: fake)
    r = client.post("/api/chat", json={"message": "What's on today?"}).json()
    assert r["reply"] == "You have 7 appointments today."
    assert r["tools_used"][0]["name"] == "list_appointments"
    tool_msg = fake.calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["results"][0]["result"]["count"] == 7


def test_chat_books_a_ride(client, monkeypatch):
    fake = FakeAI(
        tool_call("find_available_drivers", appointment_id="A6", leg="to"),
        tool_call("book_ride", appointment_id="A6", leg="to", driver_id="D3"),
        answer("Booked George Novak with Marcus Lee, pickup 13:45 (R10)."),
    )
    monkeypatch.setattr(agent, "make_client", lambda: fake)
    r = client.post("/api/chat", json={"message": "Book George a ride to his appointment"}).json()
    assert "R10" in r["reply"]
    assert any(x["id"] == "R10" for x in tools.get_store().rides)


def test_chat_rules_forbid_medical_advice(client, monkeypatch):
    fake = FakeAI(answer("I can't give medical advice. Please ask the doctor or nurse."))
    monkeypatch.setattr(agent, "make_client", lambda: fake)
    r = client.post("/api/chat", json={"message": "Should Dorothy skip her heart pills?"}).json()
    assert r["tools_used"] == []
    system = fake.calls[0]["system"]
    assert "Never give medical advice" in system
    assert "Never give a false ETA" in system and "Never overbook" in system


def test_chat_passes_history(client, monkeypatch):
    fake = FakeAI(answer("Sure."))
    monkeypatch.setattr(agent, "make_client", lambda: fake)
    history = [{"role": "user", "text": "Hi"}, {"role": "assistant", "text": "Hello!"}]
    client.post("/api/chat", json={"message": "Thanks", "history": history})
    roles = [m["role"] for m in fake.calls[0]["messages"]]
    assert roles == ["user", "assistant", "user"]


def test_chat_stops_after_max_tool_rounds(client, monkeypatch):
    fake = FakeAI(*[tool_call("rides_needing_attention")] * (agent.MAX_TOOL_ROUNDS + 5))
    monkeypatch.setattr(agent, "make_client", lambda: fake)
    r = client.post("/api/chat", json={"message": "loop forever"}).json()
    assert "too many steps" in r["reply"]
    assert len(r["tools_used"]) == agent.MAX_TOOL_ROUNDS


def test_chat_missing_key_is_friendly(client, monkeypatch):
    def no_key():
        raise agent.MissingKeyError()
    monkeypatch.setattr(agent, "make_client", no_key)
    r = client.post("/api/chat", json={"message": "hello"})
    assert r.status_code == 200
    assert r.json()["error"] == "missing_key" and ".env" in r.json()["reply"]


def test_chat_empty_message_rejected(client):
    assert client.post("/api/chat", json={"message": "   "}).status_code == 400


def test_gemini_client_retries_when_busy(monkeypatch):
    class Resp:
        def __init__(self, code, data):
            self.status_code, self._data = code, data

        def json(self):
            return self._data

    replies = [Resp(503, {"error": {"message": "busy"}}),
               Resp(200, {"candidates": [{"content": {"role": "model", "parts": [{"text": "Hello"}]}}]})]
    monkeypatch.setattr(agent, "RETRY_WAITS", [0, 0])
    monkeypatch.setattr(agent.httpx, "post", lambda *a, **k: replies.pop(0))
    out = agent.GeminiClient(api_key="test-key").generate("rules", [{"role": "user", "text": "hi"}], tools.TOOL_SPECS)
    assert out["text"] == "Hello" and replies == []


def test_gemini_client_reads_tool_calls(monkeypatch):
    class Resp:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"role": "model", "parts": [
                {"functionCall": {"name": "list_appointments", "args": {"date": "today"}}}]}}]}

    monkeypatch.setattr(agent.httpx, "post", lambda *a, **k: Resp())
    out = agent.GeminiClient(api_key="test-key").generate("rules", [{"role": "user", "text": "hi"}], tools.TOOL_SPECS)
    assert out["tool_calls"] == [{"name": "list_appointments", "args": {"date": "today"}}]


# ------------------------------------------------------------------ cancelling (week 4 improvement)

def test_cancel_ride_frees_driver_and_reopens_alert():
    before = tools.find_available_drivers("A6", "to")
    assert "D2" not in {d["driver_id"] for d in before["available"]}  # Priya busy with R8 at 14:00
    r = tools.cancel_ride("R8", "Family is driving Betty home")
    assert r["cancelled"] and r["ride"]["status"] == "cancelled"
    assert "no ride home" in r["follow_up"]
    # Betty's ride home is gone, so she shows up as needing one
    alerts = tools.rides_needing_attention(now="12:00")["alerts"]
    assert ("A5", "no_ride_home") in {(a["appointment_id"], a["type"]) for a in alerts}
    # Priya is free again at 14:00
    after = tools.find_available_drivers("A6", "to")
    assert "D2" in {d["driver_id"] for d in after["available"]}


def test_cancelled_trip_can_be_rebooked():
    tools.cancel_ride("R9", "Appointment moved")
    assert tools.book_ride("A7", "to", "D3")["booked"]


def test_cancel_refused_once_patient_is_picked_up():
    tools.update_ride_status("R7", "picked_up")
    r = tools.cancel_ride("R7", "changed mind")
    assert "error" in r and "picked up" in r["error"]


def test_cancel_needs_reason_and_only_once():
    assert "reason" in tools.cancel_ride("R9", "  ")["error"]
    tools.cancel_ride("R9", "Appointment moved")
    assert "already cancelled" in tools.cancel_ride("R9", "again")["error"]
    assert "error" in tools.update_ride_status("R9", "picked_up")
    assert "error" in tools.cancel_ride("R404", "nope")


def test_board_shows_cancelled_ride(client):
    tools.cancel_ride("R9", "Appointment moved")
    frank = next(a for a in client.get("/api/board").json()["appointments"] if a["appointment_id"] == "A7")
    assert frank["ride_to_appointment"] is None
    assert frank["cancelled_to_appointment"]["ride_id"] == "R9"
    assert frank["cancelled_to_appointment"]["reason"] == "Appointment moved"


def test_chat_cancels_a_ride(client, monkeypatch):
    fake = FakeAI(
        tool_call("cancel_ride", ride_id="R9", reason="Appointment rescheduled"),
        answer("Cancelled Frank Moreno's ride (R9). Marcus Lee is free again."),
    )
    monkeypatch.setattr(agent, "make_client", lambda: fake)
    r = client.post("/api/chat", json={"message": "Cancel Frank's ride, his appointment was rescheduled"}).json()
    assert r["tools_used"][0]["name"] == "cancel_ride"
    assert next(x for x in tools.get_store().rides if x["id"] == "R9")["status"] == "cancelled"
    assert "Cancelling" in fake.calls[0]["system"]


# ------------------------------------------------------------------ plan the day (planning + reflection)

def test_plan_day_proposes_every_missing_ride_without_booking():
    before = len(tools.get_store().rides)
    p = tools.plan_day("tomorrow")
    assert p["proposed_count"] == 12 and p["cannot_plan"] == []
    assert len(tools.get_store().rides) == before  # planning books nothing
    by = {(x["appointment_id"], x["leg"]): x for x in p["proposed"]}
    # wheelchair users only get wheelchair vans
    assert by[("A9", "to")]["vehicle"] == "wheelchair van"
    assert by[("A10", "from")]["vehicle"] == "wheelchair van"
    # Evelyn and Walter go from the same home to the same clinic at the same time: one car
    assert by[("A8", "to")]["driver_id"] == by[("A11", "to")]["driver_id"]
    assert "shares" in by[("A11", "to")]["why_this_driver"]


def test_plan_never_double_books_a_driver():
    tools.book_plan("tomorrow", approved=True)
    assert tools.check_schedule("tomorrow")["passed"]


def test_book_plan_needs_approval():
    r = tools.call_tool("book_plan", {"date": "tomorrow", "approved": False})
    assert "error" in r and "approved" in r["error"]
    assert tools.plan_day("tomorrow")["proposed_count"] == 12  # still nothing booked


def test_book_plan_then_check_passes_and_board_is_clear(client):
    b = tools.book_plan("tomorrow", approved=True)
    assert b["booked_count"] == 12 and b["failed"] == []
    c = tools.check_schedule("tomorrow")
    assert c["passed"] and c["rides_checked"] == 12 and len(c["checks_run"]) == 5
    board = client.get("/api/board?date=tomorrow").json()
    assert board["is_today"] is False and board["alerts"] == [] and len(board["appointments"]) == 6
    assert tools.plan_day("tomorrow")["proposed_count"] == 0  # nothing left to plan


def test_check_schedule_finds_problems():
    c = tools.check_schedule("today")
    assert not c["passed"]
    found = {(i["appointment_id"], i["problem"]) for i in c["issues"]}
    assert ("A6", "no ride to the appointment") in found
    # a ride that breaks the rules is caught: Harold (wheelchair) put in Priya's car by hand
    s = tools.get_store()
    s.rides.append({"id": "R50", "appointment_id": "A4", "leg": "from", "driver_id": "D2", "pickup_time": "12:00",
                    "eta": "12:15", "from_place": "C2", "to_place": "GH2", "status": "scheduled"})
    assert any("wheelchair" in i["problem"] for i in tools.check_schedule("today")["issues"])


def test_plan_skips_pickups_that_already_passed():
    tools.reset_store(state_dir=tools.get_store().state_dir, now=datetime(2026, 12, 4, 13, 50))
    p = tools.plan_day("today")
    late = {(x["appointment_id"], x["leg"]) for x in p["cannot_plan"]}
    assert ("A6", "to") in late  # George's suggested 13:45 pickup is gone


def test_board_rejects_bad_date(client):
    assert client.get("/api/board?date=someday").status_code == 400


def test_chat_plans_then_books_then_checks(client, monkeypatch):
    fake = FakeAI(
        tool_call("plan_day", date="tomorrow"),
        answer("Here is tomorrow's plan: 12 rides. Shall I book them?"),
    )
    monkeypatch.setattr(agent, "make_client", lambda: fake)
    r = client.post("/api/chat", json={"message": "Plan tomorrow's rides"}).json()
    assert [t["name"] for t in r["tools_used"]] == ["plan_day"]
    assert "Planning a whole day" in fake.calls[0]["system"]

    fake2 = FakeAI(
        tool_call("book_plan", date="tomorrow", approved=True),
        tool_call("check_schedule", date="tomorrow"),
        answer("Booked 12 rides. Check passed: no problems found."),
    )
    monkeypatch.setattr(agent, "make_client", lambda: fake2)
    r = client.post("/api/chat", json={"message": "Yes, book them"}).json()
    assert [t["name"] for t in r["tools_used"]] == ["book_plan", "check_schedule"]
    assert all(t["ok"] for t in r["tools_used"])
    assert tools.check_schedule("tomorrow")["passed"]


# ------------------------------------------------------------------ staff updates (patients, driver hours, confirmations)

def test_add_patient_then_appointment_then_book():
    r = tools.add_patient("Nora Bell", "Willow", "wheelchair", "Uses a power chair",
                          "Sam Bell", "son", "555-0199")
    assert r["added"] and r["patient"]["patient_id"] == "P9"
    assert r["patient"]["group_home"] == "Willow Creek House"
    a = tools.add_appointment("Nora", "Heart", "tomorrow", "10:00", "10:45", "Follow-up visit")
    assert a["added"] and a["appointment"]["appointment_id"] == "A14"
    assert a["appointment"]["ride_to_appointment"] is None
    # she uses a wheelchair, so only a wheelchair van can take her
    assert "error" in tools.book_ride("A14", "to", "D2")
    assert "off shift" in tools.book_ride("A14", "to", "D3")["error"]  # Marcus starts at 10:00
    assert tools.book_ride("A14", "to", "D1")["booked"]


def test_add_patient_checks_input():
    assert "error" in tools.call_tool("add_patient", {"name": "Dorothy Hayes", "group_home": "GH1", "mobility": "none"})
    assert "error" in tools.call_tool("add_patient", {"name": "New Person", "group_home": "Nowhere", "mobility": "none"})
    assert "error" in tools.call_tool("add_patient", {"name": "New Person", "group_home": "GH1", "mobility": "skates"})


def test_add_appointment_checks_input():
    assert "error" in tools.call_tool("add_appointment", {"patient": "Ruth", "clinic": "C1", "date": "tomorrow",
                                                         "start": "11:00", "end": "10:00"})
    # Ruth already has 10:30-11:15 tomorrow
    assert "error" in tools.call_tool("add_appointment", {"patient": "Ruth", "clinic": "C1", "date": "tomorrow",
                                                         "start": "11:00", "end": "11:30"})
    assert "error" in tools.call_tool("add_appointment", {"patient": "Ruth", "clinic": "C1", "date": "yesterday",
                                                         "start": "11:00", "end": "11:30"})


def test_added_patient_survives_restart_and_reset_clears_it():
    tools.add_patient("Nora Bell", "GH3", "none")
    tools.add_appointment("Nora", "C1", "tomorrow", "09:00", "09:30")
    state = tools.get_store().state_dir
    tools.reset_store(state_dir=state, now=DAY)  # like restarting the app
    assert tools.get_patient("Nora")["name"] == "Nora Bell"
    assert tools.list_appointments("tomorrow", patient="Nora")["count"] == 1
    tools.get_store().reset()
    assert "error" in tools.call_tool("get_patient", {"patient": "Nora"})


def test_rides_for_added_appointments_survive_the_next_day():
    tools.add_patient("Nora Bell", "GH3", "none")
    tools.add_appointment("Nora", "C1", "tomorrow", "09:00", "09:30")
    tools.book_ride("A14", "to", "D2")
    tools.book_ride("A6", "to", "D3")  # a sample appointment: starts fresh tomorrow
    state = tools.get_store().state_dir
    tools.reset_store(state_dir=state, now=datetime(2026, 12, 5, 7, 0))
    ids = {r["appointment_id"] for r in tools.get_store().rides}
    assert "A14" in ids
    assert tools.list_appointments(patient="George")["appointments"][0]["ride_to_appointment"] is None


def test_driver_day_off_blocks_bookings_and_lists_affected_rides():
    tools.book_plan("tomorrow", approved=True)
    r = tools.update_driver_schedule("Priya", "tomorrow", day_off=True)
    assert r["working"] is False and r["shift"] == "day off"
    assert {x["patient"] for x in r["rides_that_no_longer_fit"]} >= {"Evelyn Price", "Walter Kim", "George Novak"}
    assert not tools.check_schedule("tomorrow")["passed"]
    reasons = {d["driver_id"]: d["reason"] for d in tools.find_available_drivers("A13", "to")["unavailable"]}
    assert "day off" in reasons.get("D2", "")
    # back to normal: the schedule is fine again
    tools.update_driver_schedule("D2", "tomorrow", back_to_normal=True)
    assert tools.check_schedule("tomorrow")["passed"]


def test_driver_new_hours():
    r = tools.update_driver_schedule("Elena", "tomorrow", shift_end="17:00")
    assert r["shift"] == "07:00-17:00" and r["usual_shift"] == "07:00-13:00"
    p = tools.plan_day("tomorrow")  # Elena can now take afternoon rides too
    assert p["cannot_plan"] == []
    assert "error" in tools.call_tool("update_driver_schedule", {"driver": "D4", "date": "tomorrow",
                                                                "shift_start": "18:00", "shift_end": "17:00"})
    assert "error" in tools.call_tool("update_driver_schedule", {"driver": "D4", "date": "tomorrow"})


def test_board_shows_driver_changes(client):
    tools.update_driver_schedule("Marcus", "tomorrow", day_off=True)
    board = client.get("/api/board?date=tomorrow").json()
    assert board["driver_notes"] == ["Marcus Lee: day off"]
    assert client.get("/api/board").json()["driver_notes"] == []


def test_confirm_ride_and_appointment(client):
    r = tools.confirm_ride("R4", "Walter's son")
    assert r["confirmed"] and r["ride"]["confirmed_by"] == "Walter's son"
    assert "error" in tools.confirm_ride("R1", "anyone")  # already at the clinic
    assert "error" in tools.call_tool("confirm_ride", {"ride_id": "R4", "confirmed_by": ""})
    a = tools.confirm_appointment("A12", "Springfield Heart Center front desk")
    assert a["confirmed"]
    board = client.get("/api/board?date=tomorrow").json()
    ruth = next(x for x in board["appointments"] if x["appointment_id"] == "A12")
    assert ruth["appointment_confirmed"]["by"] == "Springfield Heart Center front desk"
    walter = next(x for x in client.get("/api/board").json()["appointments"] if x["appointment_id"] == "A2")
    assert walter["ride_home"]["confirmed"] is True


def test_chat_adds_a_patient(client, monkeypatch):
    fake = FakeAI(
        {"text": "", "raw": None, "tool_calls": [{"name": "add_patient", "args": {
            "name": "Nora Bell", "group_home": "Willow Creek", "mobility": "walker"}}]},
        answer("Added Nora Bell at Willow Creek House. Would you like to add an appointment?"),
    )
    monkeypatch.setattr(agent, "make_client", lambda: fake)
    r = client.post("/api/chat", json={"message": "Add Nora Bell, she lives at Willow Creek and uses a walker"}).json()
    assert r["tools_used"][0] == {"name": "add_patient", "args": {"name": "Nora Bell", "group_home": "Willow Creek",
                                                                  "mobility": "walker"}, "ok": True}
    assert "Adding a patient" in fake.calls[0]["system"]


def test_move_affected_rides_needs_approval_then_moves_them():
    tools.book_plan("tomorrow", approved=True)
    assert "error" in tools.move_affected_rides("Priya", "tomorrow")  # not approved: nothing happens
    tools.update_driver_schedule("Priya", "tomorrow", day_off=True)
    r = tools.move_affected_rides("Priya", "tomorrow", approved=True)
    moved = {(m["patient"], m["leg"]) for m in r["moved"]}
    assert ("Evelyn Price", "to appointment") in moved
    assert all(m["driver_id"] != "D2" for m in r["moved"])
    # whatever couldn't be moved keeps its old booking, so it's still visible as a problem
    for s in r["could_not_move"]:
        assert any(x["id"] == s["ride_id"] and x["status"] == "scheduled" for x in tools.get_store().rides)
    issues = tools.check_schedule("tomorrow")["issues"]
    assert len(issues) == len(r["could_not_move"])
    assert not any("no ride" in i["problem"] for i in issues)  # nobody was left without a booking


# ------------------------------------------------------------------ v3: places, drivers, edits, appointment and ride changes

def test_new_home_and_clinic_get_assumed_travel_until_set():
    h = tools.add_group_home("Oak Meadow Home", "9 Oak Lane, Springfield", "555-0109")
    assert h["added"] and h["group_home"]["id"] == "GH4"
    c = tools.add_clinic("Hillside Dental", "77 Hill St, Springfield")
    assert c["added"] and c["clinic"]["id"] == "C5"
    tools.add_patient("John Carter", "Oak Meadow", "none")
    tools.add_appointment("John Carter", "Hillside", "tomorrow", "10:00", "10:30", "Dental check")
    e = tools.estimate_trip("A14", "to")
    assert "ASSUMED" in e["note"] and e["travel_minutes"] == 20
    assert "Oak Meadow Home → Hillside Dental" in tools.list_places()["travel_times_assumed"]
    tools.set_travel_time("Oak Meadow", "Hillside", 12)
    e = tools.estimate_trip("A14", "to")
    assert e["travel_minutes"] == 12 and "ASSUMED" not in e["note"]
    assert "error" in tools.call_tool("add_group_home", {"name": "Sunrise Cottage", "address": "1 Somewhere Rd"})
    assert "error" in tools.call_tool("set_travel_time", {"group_home": "GH1", "clinic": "C1", "minutes": 0})


def test_add_driver_and_they_can_take_rides():
    d = tools.add_driver("Tom Reyes", "van", "06:00", "14:00", phone="555-0205")
    assert d["added"] and d["driver"]["vehicle"] == "wheelchair van" and d["driver"]["wheelchair_spots"] == 1
    names = {x["name"] for x in tools.find_available_drivers("A9", "to", )["available"]}
    assert "Tom Reyes" in names  # Dorothy uses a wheelchair: Tom's van fits
    assert "error" in tools.call_tool("add_driver", {"name": "Sam Ortiz", "vehicle": "car",
                                                    "shift_start": "08:00", "shift_end": "12:00"})
    assert "error" in tools.call_tool("add_driver", {"name": "X Y", "vehicle": "bike",
                                                    "shift_start": "08:00", "shift_end": "12:00"})


def test_update_patient_keeps_changes_and_warns_about_booked_rides():
    r = tools.update_patient("Walter", mobility="wheelchair", family_contact_phone="555-0999")
    assert r["updated"] and r["patient"]["mobility"] == "wheelchair"
    assert r["patient"]["family_contact"]["phone"] == "555-0999"
    assert r["warning"] and "R4" in r["warning"]  # his ride home is in a regular car
    state = tools.get_store().state_dir
    tools.reset_store(state_dir=state, now=DAY)  # survives a restart
    assert tools.get_patient("Walter")["mobility"] == "wheelchair"
    assert "error" in tools.call_tool("update_patient", {"patient": "Walter"})


def test_cancel_appointment_frees_drivers_and_leaves_board_and_plans():
    tools.book_plan("tomorrow", approved=True)
    r = tools.cancel_appointment("A13", "patient unwell")
    assert r["cancelled"] and len(r["rides_cancelled"]) == 2
    assert tools.check_schedule("tomorrow")["passed"]  # no alerts for a cancelled appointment
    assert all(a["appointment_id"] != "A13" for a in tools.list_appointments("tomorrow")["appointments"])
    assert "error" in tools.book_ride("A13", "to", "D2")
    card = next(a for a in tools.board("tomorrow")["appointments"] if a["appointment_id"] == "A13")
    assert card["appointment_cancelled"]["reason"] == "patient unwell"
    assert "error" in tools.cancel_appointment("A1", "x")  # Dorothy is already at the clinic


def test_reschedule_appointment():
    tools.book_ride("A6", "to", "D3")
    r = tools.reschedule_appointment("A6", start="15:30", reason="clinic running late")
    new = r["new_appointment"]
    assert r["rescheduled"] and new["start"] == "15:30" and new["end"] == "16:00"  # same 30-minute length
    assert r["old_rides_cancelled"] == ["R10"]
    assert new["ride_to_appointment"] is None
    free = tools.find_available_drivers(new["appointment_id"], "to")["available"]
    assert tools.book_ride(new["appointment_id"], "to", free[0]["driver_id"])["booked"]
    # a move that clashes with another appointment changes nothing
    bad = tools.reschedule_appointment("A12", start="09:00", date="tomorrow")  # fine: Ruth is free at 9
    assert bad.get("rescheduled")
    clash = tools.reschedule_appointment("A4", date="tomorrow", start="13:30")  # Harold already has A10 then
    assert "error" in clash
    assert any(a["appointment_id"] == "A4" for a in tools.list_appointments()["appointments"])


def test_change_ride_driver_and_time_in_one_step():
    r = tools.change_ride("R4", driver="Sam Ortiz")
    assert r["changed"] and r["ride"]["driver"] == "Sam Ortiz" and r["ride"]["pickup_time"] == "10:30"
    r2 = tools.change_ride(r["ride"]["ride_id"], pickup_time="10:45")
    assert r2["ride"]["pickup_time"] == "10:45"
    bad = tools.change_ride(r2["ride"]["ride_id"], driver="Priya")  # busy at 10:45? either way: nothing lost
    live = [x for x in tools.get_store().rides if x["appointment_id"] == "A2" and x["leg"] == "from"
            and x["status"] != "cancelled"]
    assert len(live) == 1  # always exactly one ride home
    assert "error" in tools.change_ride("R1", driver="Priya")  # already at the clinic
    assert bad.get("changed") or "error" in bad


def test_look_ups():
    drivers = {d["name"]: d for d in tools.list_drivers("today")["drivers"]}
    assert drivers["Sam Ortiz"]["shift"] == "07:00-15:00" and drivers["Sam Ortiz"]["rides"]
    tools.update_driver_schedule("Marcus", "tomorrow", day_off=True)
    assert {d["name"]: d for d in tools.list_drivers("tomorrow")["drivers"]}["Marcus Lee"]["working"] is False
    sunrise = {p["name"] for p in tools.list_patients("Sunrise")["patients"]}
    assert sunrise == {"Ruth Alvarez", "Harold Jenkins", "Frank Moreno"}
    places = tools.list_places()
    assert len(places["group_homes"]) == 3 and len(places["clinics"]) == 4 and places["travel_times_assumed"] == []


def test_reset_clears_everything_added():
    tools.add_group_home("Oak Meadow Home", "9 Oak Lane, Springfield")
    tools.add_driver("Tom Reyes", "car", "08:00", "16:00")
    tools.update_patient("Ruth", mobility="walker")
    tools.cancel_appointment("A13", "test")
    tools.get_store().reset()
    assert len(tools.list_places()["group_homes"]) == 3
    assert len(tools.list_drivers()["drivers"]) == 4
    assert tools.get_patient("Ruth")["mobility"] == "none"
    assert any(a["appointment_id"] == "A13" for a in tools.list_appointments("tomorrow")["appointments"])
