"""
Autonomous Azzurro Hotels agent.

Run:
    python hotel_agent.py

Set HOTEL_API_KEY before running. The key is intentionally not stored in source.
The agent polls the API, assigns rooms, starts cleaning/repairs, and replies to
guest messages. Keep this process running throughout the hotel day.
"""

import json
import logging
import os
import re
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from api_client import HotelAPI, HotelAPIError

STATE_FILE = Path("agent_state.json")
LOG_FILE = Path("hotel_agent.log")
POLL_SECONDS = float(os.getenv("POLL_SECONDS", "2"))
BOOKING_REFRESH_SECONDS = 25

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("hotel-agent")

STOP = False


def stop_handler(_signum, _frame):
    global STOP
    STOP = True


signal.signal(signal.SIGINT, stop_handler)
signal.signal(signal.SIGTERM, stop_handler)


def parse_hotel_time(value):
    if not value:
        return None
    if isinstance(value, (int, float)):
        # The API may return Unix seconds.
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        except ValueError:
            return None
    return None


def room_number(room):
    try:
        return int(room.get("room"))
    except (TypeError, ValueError, AttributeError):
        return None


def room_rank(value):
    text = str(value or "").strip().lower()
    ranks = {
        "single": 1,
        "double": 2,
        "family": 3,
    }
    return ranks.get(text, 1)


def room_rank_from_number(number):
    last = int(number) % 10
    if last in (1, 2):
        return 1
    if last in (3, 4):
        return 2
    return 3


def as_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "y")


def default_state():
    return {
        "after": 0,
        "handled_events": [],
        "bookings": {},
        "arrival_times": {},
        "replied_messages": [],
        "repair_busy_until": None,
        "notice_history": [],
        "last_booking_refresh": 0,
        "last_hotel_time": None,
        "last_status": {},
        "actions": [],
    }


def load_state():
    if not STATE_FILE.exists():
        return default_state()
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        state = default_state()
        state.update(data)
        return state
    except Exception:
        logger.exception("Could not read state file; starting with a fresh local state.")
        return default_state()


def save_state(state):
    temp = STATE_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
    temp.replace(STATE_FILE)


class HotelAgent:
    def __init__(self):
        self.api = HotelAPI()
        self.state = load_state()
        self.latest_hotel_time = None

    def record(self, message):
        logger.info(message)
        self.state["actions"].append({
            "time": datetime.now().isoformat(timespec="seconds"),
            "message": message,
        })
        self.state["actions"] = self.state["actions"][-250:]
        save_state(self.state)

    def update_hotel_time(self, data):
        value = data.get("hotel_time") if isinstance(data, dict) else None
        parsed = parse_hotel_time(value)
        if parsed:
            self.latest_hotel_time = parsed
            self.state["last_hotel_time"] = value
            return parsed
        return self.latest_hotel_time

    def hotel_now(self):
        return self.latest_hotel_time

    def fetch_rooms(self):
        data = self.api.rooms()
        self.update_hotel_time(data)
        rooms = data.get("rooms", data.get("data", []))
        if isinstance(rooms, dict):
            rooms = rooms.get("rooms", [])
        return rooms if isinstance(rooms, list) else []

    def refresh_bookings(self, force=False):
        now = time.time()
        if not force and now - self.state["last_booking_refresh"] < BOOKING_REFRESH_SECONDS:
            return
        data = self.api.bookings()
        self.update_hotel_time(data)
        rows = data.get("bookings", data.get("data", []))
        if isinstance(rows, dict):
            rows = rows.get("bookings", [])
        if isinstance(rows, list):
            for booking in rows:
                if isinstance(booking, dict) and booking.get("booking_id") is not None:
                    self.state["bookings"][str(booking["booking_id"])] = booking
        self.state["last_booking_refresh"] = now
        save_state(self.state)

    @staticmethod
    def event_data(event):
        data = event.get("data", {})
        return data if isinstance(data, dict) else {}

    def process_event(self, event):
        event_id = event.get("event_id")
        if event_id is None:
            return
        event_key = str(event_id)
        if event_key in set(map(str, self.state["handled_events"])):
            return

        event_type = str(event.get("type", "")).lower()
        data = self.event_data(event)

        # Keep booking details from event payloads, which can be fresher than
        # the hourly booking report.
        if event_type == "booking.created":
            booking_id = data.get("booking_id")
            if booking_id is not None:
                self.state["bookings"][str(booking_id)] = data
                self.record(f"New booking observed: {booking_id}")

        elif event_type == "booking.changed":
            booking_id = data.get("booking_id")
            if booking_id is not None and str(booking_id) in self.state["bookings"]:
                self.state["bookings"][str(booking_id)].update(data)
                self.record(f"Booking changed: {booking_id}")

        elif event_type == "booking.cancelled":
            booking_id = data.get("booking_id")
            if booking_id is not None:
                cached = self.state["bookings"].get(str(booking_id), {})
                cached["status"] = "cancelled"
                self.state["bookings"][str(booking_id)] = cached
                self.record(f"Booking cancelled: {booking_id}")

        elif event_type == "guest.arrived":
            booking_id = data.get("booking_id")
            if booking_id is not None:
                self.state["arrival_times"][str(booking_id)] = (
                    event.get("occurred_at") or self.state.get("last_hotel_time")
                )
                self.record(f"Guest arrival detected for booking {booking_id}")
                self.assign_arrival(booking_id)

        elif event_type == "guest.checked_out":
            room = data.get("room")
            if room is not None:
                self.record(f"Departure detected from room {room}; scheduling cleaning.")
                self.try_start_cleaning(room)

        elif event_type == "message.received":
            self.handle_message(data)

        elif event_type == "notice":
            text = str(data.get("text", data.get("message", "")))
            self.handle_notice(text, data)

        elif event_type in ("cleaning.finished", "repair.finished"):
            self.record(f"{event_type}: {data}")

        self.state["handled_events"].append(event_key)
        self.state["handled_events"] = self.state["handled_events"][-2000:]
        save_state(self.state)

    def booking_for(self, booking_id):
        key = str(booking_id)
        booking = self.state["bookings"].get(key)
        if booking:
            return booking
        self.refresh_bookings(force=True)
        return self.state["bookings"].get(key)

    def comment_preferences(self, comment):
        text = str(comment or "").lower()
        prefs = {
            "step_free": any(k in text for k in (
                "step-free", "step free", "wheelchair", "mobility",
                "ground floor", "no stairs", "accessible"
            )),
            "quiet": any(k in text for k in (
                "quiet", "noise-sensitive", "away from noise", "peaceful"
            )),
            "near_lift": any(k in text for k in (
                "near lift", "near elevator", "close to lift", "close to elevator"
            )),
            "away_lift": any(k in text for k in (
                "away from lift", "away from elevator"
            )),
            "non_smoking": "non-smoking" in text or "non smoking" in text,
        }
        return prefs

    def choose_room(self, booking, rooms):
        required_rank = room_rank(booking.get("room_type"))
        step_free = as_bool(booking.get("step_free"))
        prefs = self.comment_preferences(booking.get("comment"))

        candidates = []
        for room in rooms:
            number = room_number(room)
            if number is None:
                continue
            occupied = room.get("occupied_by")
            clean = as_bool(room.get("clean"))
            cleaner_inside = as_bool(room.get("cleaner_inside"))

            if occupied not in (None, "", False):
                continue
            if not clean or cleaner_inside:
                continue

            floor = int(room.get("floor", number // 100))
            rank = room_rank(room.get("type")) or room_rank_from_number(number)
            if rank < required_rank:
                continue
            if step_free and floor != 1:
                continue
            if prefs["step_free"] and floor != 1:
                continue

            # Score: exact room size first; honour explicit floor/access needs.
            score = (rank - required_rank) * 100
            if prefs["quiet"]:
                # Prefer rooms away from the lift/core; heuristic only.
                score += 0 if number % 10 in (1, 5) else 5
            if prefs["near_lift"]:
                score += 0 if number % 10 in (1, 2) else 4
            if prefs["away_lift"]:
                score += 0 if number % 10 in (5, 3, 4) else 4
            candidates.append((score, number, room))

        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1]))
        return candidates[0][2]

    def assign_arrival(self, booking_id):
        booking = self.booking_for(booking_id)
        if not booking:
            self.record(f"Cannot yet find details for arriving booking {booking_id}; will retry.")
            return

        if str(booking.get("status", "")).lower() in ("cancelled", "canceled"):
            self.record(f"Booking {booking_id} was cancelled; no room assigned.")
            return

        rooms = self.fetch_rooms()
        selected = self.choose_room(booking, rooms)
        if selected is None:
            self.record(
                f"No suitable clean room currently available for booking {booking_id}; "
                "will retry until the guest's 30 hotel-minute waiting window expires."
            )
            return

        number = room_number(selected)
        try:
            self.api.assign(booking_id, number)
            self.record(
                f"Assigned room {number} to booking {booking_id} "
                f"(requested type: {booking.get('room_type')}; comment: "
                f"{booking.get('comment', '')!r})."
            )
        except HotelAPIError as exc:
            self.record(f"Room assignment failed for booking {booking_id}: {exc}")

    def retry_waiting_arrivals(self):
        for booking_id, arrival_value in list(self.state["arrival_times"].items()):
            booking = self.state["bookings"].get(str(booking_id), {})
            status = str(booking.get("status", "")).lower()
            if status in ("cancelled", "canceled", "checked_in", "in_house"):
                continue

            arrival_time = parse_hotel_time(arrival_value)
            now = self.hotel_now()
            if arrival_time and now and now - arrival_time > timedelta(minutes=30):
                self.record(
                    f"Booking {booking_id} has passed the 30 hotel-minute arrival window; "
                    "no suitable room was available during retries."
                )
                self.state["arrival_times"].pop(str(booking_id), None)
                continue

            self.assign_arrival(booking_id)

    def try_start_cleaning(self, room_number_value):
        rooms = self.fetch_rooms()
        target = None
        for room in rooms:
            if str(room.get("room")) == str(room_number_value):
                target = room
                break
        if not target:
            self.record(f"Cannot find room {room_number_value} for cleaning.")
            return

        if target.get("occupied_by") not in (None, "", False):
            self.record(f"Skipped cleaning room {room_number_value}: guest is still inside.")
            return
        if as_bool(target.get("clean")):
            return
        if as_bool(target.get("cleaner_inside")):
            return

        active_cleaners = sum(as_bool(r.get("cleaner_inside")) for r in rooms)
        if active_cleaners >= 2:
            self.record(f"Cleaning queue: room {room_number_value}; both cleaners are busy.")
            return

        try:
            self.api.clean(int(room_number_value))
            self.record(f"Started cleaning room {room_number_value}.")
        except HotelAPIError as exc:
            self.record(f"Could not start cleaning room {room_number_value}: {exc}")

    def schedule_dirty_rooms(self):
        rooms = self.fetch_rooms()
        active_cleaners = sum(as_bool(r.get("cleaner_inside")) for r in rooms)
        slots = max(0, 2 - active_cleaners)
        for room in rooms:
            if slots <= 0:
                break
            if (not as_bool(room.get("clean"))
                and room.get("occupied_by") in (None, "", False)
                and not as_bool(room.get("cleaner_inside"))):
                try:
                    self.api.clean(int(room["room"]))
                    self.record(f"Started cleaning dirty vacant room {room['room']}.")
                    slots -= 1
                except (HotelAPIError, KeyError, ValueError) as exc:
                    self.record(f"Cleaning request failed for room {room.get('room')}: {exc}")

    def infer_topics(self, message):
        text = str(message or "").lower()
        topics = []
        patterns = {
            "room_problem": (
                "broken", "not working", "doesn't work", "doesnt work",
                "leak", "water", "air conditioning", "ac ", "heater",
                "light", "toilet", "shower", "door", "window"
            ),
            "noise": ("noise", "noisy", "loud", "music", "shouting"),
            "late_arrival": ("late arrival", "arriving late", "late tonight", "delayed"),
            "early_checkin": ("early check-in", "early checkin", "arrive early"),
            "refund": ("refund", "money back", "reimburse", "compensation"),
            "lost_property": ("lost", "missing", "left my", "forgot my", "lost property"),
            "safety": (
                "hurt", "injury", "injured", "danger", "unsafe", "fire",
                "smoke", "electric shock", "sparking", "medical", "emergency",
                "threat", "allergic"
            ),
        }
        for topic, words in patterns.items():
            if any(word in text for word in words):
                topics.append(topic)
        if not topics:
            topics.append("question")
        return topics

    def room_for_booking(self, booking_id):
        booking = self.state["bookings"].get(str(booking_id), {})
        assigned = booking.get("room")
        if assigned:
            return assigned
        rooms = self.fetch_rooms()
        for room in rooms:
            if str(room.get("occupied_by", "")) == str(booking.get("guest", "")):
                return room.get("room")
        return None

    def handle_message(self, data):
        message_id = data.get("message_id")
        booking_id = data.get("booking_id")
        message = str(data.get("text", "")).strip()
        if message_id is None or str(message_id) in set(map(str, self.state["replied_messages"])):
            return

        topics = self.infer_topics(message)
        safety = "safety" in topics
        refund = "refund" in topics
        escalate = safety or refund

        if "room_problem" in topics:
            room = self.room_for_booking(booking_id)
            if room is not None:
                self.request_repair(room)

        if safety:
            reply_text = (
                "Thank you for telling us. Your safety is our priority. "
                "I have escalated this to the hotel manager immediately. "
                "If there is immediate danger, please move to a safe place "
                "and contact local emergency services."
            )
        elif refund:
            reply_text = (
                "I am sorry for the inconvenience. I have referred your refund "
                "request to the hotel manager for review. Only the manager can "
                "approve a refund, so I cannot promise an outcome."
            )
        elif "room_problem" in topics:
            reply_text = (
                "Thank you for reporting this. I have requested our repair "
                "team to attend to the room. We will update you once it has "
                "been checked."
            )
        elif "noise" in topics:
            reply_text = (
                "I am sorry about the disturbance. We will look into the noise "
                "and ask the relevant guests or team to resolve it."
            )
        elif "late_arrival" in topics:
            reply_text = (
                "Thank you for letting us know. We have noted your late arrival. "
                "Your reservation details remain on our arrival list."
            )
        elif "early_checkin" in topics:
            reply_text = (
                "Thank you for your message. Early check-in depends on room "
                "availability and housekeeping. We will check availability "
                "when you arrive."
            )
        elif "lost_property" in topics:
            reply_text = (
                "Thank you for informing us. We have recorded your lost-property "
                "request. Please share a description and the last place you saw it."
            )
        else:
            reply_text = (
                "Thank you for your message. We have received it and will check "
                "the details with the hotel team."
            )

        try:
            self.api.reply(message_id, reply_text, topics, escalate)
            self.state["replied_messages"].append(str(message_id))
            self.record(
                f"Replied to message {message_id}; topics={topics}; escalate={escalate}."
            )
        except HotelAPIError as exc:
            self.record(f"Reply failed for message {message_id}: {exc}")

    def request_repair(self, room):
        now = self.hotel_now()
        busy_until = parse_hotel_time(self.state.get("repair_busy_until"))
        if busy_until and now and now < busy_until:
            self.record(
                f"Repair request for room {room} queued; repair person busy until {busy_until}."
            )
            return
        try:
            self.api.repair(int(room))
            if now:
                self.state["repair_busy_until"] = (now + timedelta(minutes=45)).isoformat()
            self.record(f"Dispatched repair person to room {room}.")
        except (HotelAPIError, ValueError) as exc:
            self.record(f"Repair request failed for room {room}: {exc}")

    def handle_notice(self, notice_text, data=None):
        notice_text = str(notice_text or "").strip()
        if not notice_text:
            return
        if notice_text in self.state["notice_history"]:
            return
        self.state["notice_history"].append(notice_text)
        self.record(f"URGENT HOTEL NOTICE: {notice_text}")

        # Notice wording is not known in advance. Apply safe, explicit actions
        # when a room number and a clear operational instruction are present.
        matches = re.findall(r"\b(?:room\s*)?(\d{3})\b", notice_text, flags=re.I)
        room = int(matches[0]) if matches else None
        lower = notice_text.lower()

        if room is not None:
            if any(word in lower for word in (
                "broken", "not working", "repair", "leak", "fault",
                "air conditioning", "heater", "electrical"
            )):
                self.request_repair(room)
            if any(word in lower for word in ("dirty", "needs cleaning", "unclean")):
                self.try_start_cleaning(room)

        # Do not claim the notice is resolved unless the API accepted an action.
        self.record(
            "Notice reviewed. Applied any clearly identified room repair/cleaning "
            "action; inspect the notice text and API response in the log."
        )

    def process_events(self):
        data = self.api.events(self.state["after"])
        self.update_hotel_time(data)
        events = data.get("events", [])
        if not isinstance(events, list):
            events = []
        for event in events:
            if not isinstance(event, dict):
                continue
            self.process_event(event)
            if event.get("event_id") is not None:
                try:
                    self.state["after"] = max(
                        int(self.state["after"]), int(event["event_id"])
                    )
                except (TypeError, ValueError):
                    pass
        save_state(self.state)

    def run_once(self):
        status = self.api.status()
        self.update_hotel_time(status)
        self.state["last_status"] = status
        self.refresh_bookings()
        self.process_events()
        self.retry_waiting_arrivals()
        self.schedule_dirty_rooms()
        save_state(self.state)

        # Stop only when the API explicitly reports the day is finished.
        finished = (
            status.get("finished") is True
            or str(status.get("status", "")).lower() in ("finished", "complete", "completed")
            or status.get("day_finished") is True
        )
        if finished:
            self.record("Hotel day reported finished by API.")
            return False
        return True

    def run_forever(self):
        self.record("Autonomous hotel agent started.")
        while not STOP:
            started = time.monotonic()
            try:
                keep_running = self.run_once()
                if not keep_running:
                    break
            except HotelAPIError as exc:
                self.record(f"API error; will retry: {exc}")
            except Exception:
                logger.exception("Unexpected agent error; continuing after retry delay.")
            elapsed = time.monotonic() - started
            time.sleep(max(0.25, POLL_SECONDS - elapsed))
        self.record("Autonomous hotel agent stopped.")


if __name__ == "__main__":
    try:
        HotelAgent().run_forever()
    except HotelAPIError as exc:
        logger.error(str(exc))
        raise SystemExit(1)
