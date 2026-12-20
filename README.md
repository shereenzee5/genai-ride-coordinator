> **Change 2026-12-19 (v3):** RideCare now understands casual requests and does multi-step jobs in one go. New: **add group homes, clinics and drivers**, **set real travel times** (new places start with an assumed 20 minutes, always labelled), **edit a patient's details**, **cancel or reschedule appointments** (their rides are cancelled too), **change a ride's driver or pickup time** in one step, and look-ups: **who's working**, **who lives where**, **clinic addresses**. 28 tools in all.
>
> **Change 2026-12-19 (v2):** Staff can now **add patients and appointments**, **change a driver's hours or give them a day off** (RideCare lists the rides that no longer fit and, once you say yes, moves them to other drivers in one step), and **record confirmations**: a ride confirmed with the patient or family, and an appointment confirmed by the clinic. These are saved in `state/custom.json`; **Reset demo** clears them.
>
> **Change 2026-12-10:** Added **Plan the day**. Ask "Plan tomorrow's rides": the agent proposes a driver and times for every missing ride (with a reason for each choice), waits for your approval, books them, then runs a self-check on the finished schedule. The board has a Today / Tomorrow switch, and every reply shows the agent's steps.
>
> **Change 2026-12-04:** Added ride cancelling. Ask RideCare to cancel a ride that hasn't started (a reason is required); the driver is freed, the board shows what was cancelled and why, and the patient is flagged as needing a new ride.

# RideCare Coordinator

An AI assistant that helps **group homes and medical offices coordinate rides** for elderly patients,
so they reach appointments on time and get **home safely** afterwards, without hours of waiting.

Built with GenAI Builder (guided mode) by GenAI Trainings.

## What it does
- **Chat (left):** ask in plain English. RideCare looks up appointments, checks mobility needs,
  finds a suitable driver, books rides there and back, and updates ride status.
- **Today's Rides (right):** every appointment today with its ride there and home, colour-coded status,
  and alerts for anyone **without a ride** or **not yet confirmed home safe**.

### Rules the assistant follows
- No medical advice: it points people to the doctor, nurse or pharmacist.
- No overbooking: drivers can't be double-booked, vehicles can't be overfilled, and wheelchair users only get wheelchair vans.
- No false ETAs: times come only from the travel-time table and booked rides, and are labelled as estimates.

All patients, drivers, clinics and phone numbers in `data/` are **fictional**.

## Try asking
- "Plan tomorrow's rides" (then "Yes, book them")
- "Check today's schedule for problems"
- "What can you do?"
- "We have a new home, Oak Meadow, 9 Oak Lane. New resident John Carter lives there, walks fine. He has a dental check at Hillside Dental (77 Hill St) tomorrow 10am for half an hour, sort his rides"
- "It's about 12 mins from Oak Meadow to Hillside"
- "Who's working tomorrow?"
- "Move Ruth's appointment tomorrow to 2pm, the heart place called"
- "Walter uses a wheelchair now"
- "Give George's ride home to Priya"
- "Add a new patient: Nora Bell, she lives at Willow Creek House and uses a walker"
- "Add an appointment for Nora tomorrow at Riverside Family Clinic, 11:30 to 12:15, and book her rides"
- "Sam Ortiz is off tomorrow" (then "Yes, move them")
- "Elena Brooks can work until 16:00 tomorrow"
- "Nora's son confirmed her ride to the clinic"
- "The Heart Center front desk confirmed Ruth Alvarez's appointment tomorrow"
- "Who still needs a ride today?"
- "Book George Novak a ride to his appointment, and one home."
- "Mark Walter Kim's ride home as home safe."
- "Cancel Frank Moreno's ride to his appointment, it was rescheduled."
- "What are Harold Jenkins's mobility needs?"

## Run it

You need **Python 3.11+** and a **Gemini API key** (free at https://aistudio.google.com/apikey).

1. Copy `.env.example` to `.env` and paste your key after `GEMINI_API_KEY=`. Never share the key or commit `.env`.

**Windows:** double-click `START.bat`. It sets everything up and opens http://localhost:8000.

**Mac:** in Terminal, inside this folder:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app:app --port 8000
```

Then open http://localhost:8000. Next time, you only need the last two commands
(`source .venv/bin/activate` and `uvicorn app:app --port 8000`).

**From the terminal:** `python cli.py "Who is not confirmed home safe?"`

**Tests:** `pytest -q` (the AI is faked, so no key is needed).

**Reset the demo:** click **Reset demo** on the board (resets today's and tomorrow's rides). The sample rides also reset automatically each new day.

## Files
| File | What it is |
|---|---|
| `app.py` | Web server: page, `/api/health`, `/api/chat`, `/api/board` |
| `agent.py` | The AI loop: sends the chat to Gemini and runs the tools it asks for (max 10 rounds) |
| `tools.py` | The 28 actions the AI can take (booking, planning, self-check, patients, places, drivers, appointments, confirmations), with all the booking safety checks |
| `instructions.md` | The assistant's rules, tone and limits |
| `data/` | Fictional sample patients, group homes, clinics, drivers, travel times, appointments, rides |
| `static/index.html` | The chat and the Today's Rides board |
| `cli.py` | The same assistant in the terminal |
| `tests/test_app.py` | Automated tests |
