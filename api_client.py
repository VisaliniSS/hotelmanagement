import os
import requests
from typing import Any, Optional


class HotelAPIError(RuntimeError):
    pass


class HotelAPI:
    def __init__(self):
        self.base_url = os.getenv(
            "HOTEL_API_URL",
            "https://ai-interview.azzurrohotels.com/api/hotel/v1"
        ).rstrip("/")
        self.api_key = os.getenv("HOTEL_API_KEY")
        if not self.api_key:
            raise HotelAPIError(
                "HOTEL_API_KEY is missing. Set it as an environment variable."
            )
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        })

    def request(self, method: str, path: str, *, params=None, payload=None) -> dict:
        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            response = self.session.request(
                method,
                url,
                params=params,
                json=payload,
                timeout=15,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            body = ""
            if getattr(exc, "response", None) is not None:
                body = f" | response={exc.response.text[:500]}"
            raise HotelAPIError(f"{method} {path} failed: {exc}{body}") from exc

        if response.status_code == 204 or not response.content:
            return {}
        try:
            data = response.json()
        except ValueError as exc:
            raise HotelAPIError(
                f"{method} {path} returned non-JSON response: {response.text[:300]}"
            ) from exc
        if not isinstance(data, dict):
            raise HotelAPIError(f"{method} {path} returned an unexpected JSON shape.")
        return data

    def status(self):
        return self.request("GET", "/status")

    def rooms(self):
        return self.request("GET", "/rooms")

    def bookings(self):
        return self.request("GET", "/bookings")

    def events(self, after: int):
        return self.request("GET", "/events", params={"after": after})

    def assign(self, booking_id, room):
        return self.request(
            "POST", "/assign",
            payload={"booking_id": booking_id, "room": room}
        )

    def clean(self, room):
        return self.request("POST", "/clean", payload={"room": room})

    def repair(self, room):
        return self.request("POST", "/repair", payload={"room": room})

    def reply(self, message_id, text, topics, escalate):
        return self.request(
            "POST", "/reply",
            payload={
                "message_id": message_id,
                "text": text,
                "topics": topics,
                "escalate": bool(escalate),
            }
        )
