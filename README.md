# Azzurro Hotels Autonomous Hotel Agent

## What it does

- Polls the Azzurro Hotels API for status and events.
- Assigns clean, vacant rooms to arriving guests.
- Respects booked room size and step-free ground-floor requirements.
- Uses guest comments for basic room preferences.
- Starts cleaning for dirty vacant rooms, respecting the two-cleaner limit.
- Replies to guest messages once, classifies topics, and escalates safety/refund messages.
- Dispatches the repair person for clear room-problem messages.
- Records actions and event cursor locally so restarts do not replay all handled events.

## Setup

Python 3.10 or newer is recommended.

```bash
python -m venv .venv
```

Windows PowerShell:

```powershell
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:HOTEL_API_KEY="YOUR_PRIVATE_KEY"
```

macOS/Linux:

```bash
source .venv/bin/activate
pip install -r requirements.txt
export HOTEL_API_KEY="YOUR_PRIVATE_KEY"
```

Never commit your real key, `.env` file, or `agent_state.json` to GitHub.

## Start a practice day

1. Click **Start a practice day** on the assessment page.
2. Immediately start the agent:

```bash
python hotel_agent.py
```

3. Leave the terminal running. Optionally open a second terminal and run:

```bash
streamlit run app.py
```

## Final run

1. Practise and review the logs/score first.
2. Start the final 30-minute run on the assessment page.
3. Immediately run `python hotel_agent.py`.
4. Keep the agent running until the API reports the day is finished.
5. Review `hotel_agent.log` and `agent_state.json`.
6. Record the required short explanation video.

## Important limitations to validate during practice

The assessment description does not specify the exact JSON nesting of every event or the exact `/status` response fields. The client supports common response shapes (`events`, `rooms`, `bookings`, and `data`), but compare the first real API responses with the code and adjust if needed.

The notice text is intentionally handled conservatively: room-specific repair/cleaning notices trigger an action when the wording is clear. A notice requiring a different action must be handled by adding a matching rule before the final run.

The API does not document a dedicated cleaner/repair-person availability endpoint. The agent infers cleaner availability from `cleaner_inside` and tracks the repair person's 45 hotel-minute busy period locally. Confirm the API's actual job scheduling behaviour during practice.

Room comment interpretation is keyword-based, not a language model. Add rules for any additional comment patterns observed in practice.

## GitHub

Before pushing:
- Remove `agent_state.json` and `hotel_agent.log`.
- Add them to `.gitignore`.
- Keep the API key in an environment variable only.
