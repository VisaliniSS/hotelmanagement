
import json
from pathlib import Path

import pandas as pd
import streamlit as st

from api_client import HotelAPI, HotelAPIError

st.set_page_config(
    page_title="Azzurro Hotel Agent",
    page_icon="🏨",
    layout="wide",
)

STATE_FILE = Path("agent_state.json")
LOG_FILE = Path("hotel_agent.log")

st.title("Azzurro Hotels | Autonomous Operations")
st.caption("Live monitor for the Python hotel operations agent")

st.info(
    "Run `python hotel_agent.py` in a separate terminal after starting the "
    "practice or final hotel day. This dashboard monitors the agent; it does "
    "not replace the autonomous worker."
)

col_a, col_b = st.columns(2)
with col_a:
    st.code("python hotel_agent.py", language="bash")
with col_b:
    st.code("streamlit run app.py", language="bash")

state = {}
if STATE_FILE.exists():
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        st.error("Agent state file is unreadable.")

actions = state.get("actions", [])
status = state.get("last_status", {})
c1, c2, c3 = st.columns(3)
c1.metric("Events processed", len(state.get("handled_events", [])))
c2.metric("Messages answered", len(state.get("replied_messages", [])))
c3.metric("Hotel time", str(state.get("last_hotel_time") or "Waiting for API"))

st.subheader("Hotel API status")
if st.button("Refresh API status"):
    try:
        api = HotelAPI()
        status = api.status()
        st.json(status)
    except HotelAPIError as exc:
        st.error(str(exc))
else:
    if status:
        st.json(status)
    else:
        st.caption("No status received yet. Start the agent to populate this panel.")

st.subheader("Agent activity")
if actions:
    st.dataframe(
        pd.DataFrame(list(reversed(actions[-100:]))),
        use_container_width=True,
        hide_index=True,
    )
else:
    st.info("No agent actions recorded yet.")

st.subheader("Latest log output")
if LOG_FILE.exists():
    lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    st.code("\n".join(lines[-80:]), language="text")
else:
    st.caption("hotel_agent.log will appear after the agent starts.")

st.caption(
    "Keep the agent terminal running throughout the hotel day. "
    "Do not share your API key or upload it to GitHub."
)
