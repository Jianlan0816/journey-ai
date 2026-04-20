"""Twilio SMS client — send messages and build reply-aware message text."""

import os
from twilio.rest import Client
from dotenv import load_dotenv

load_dotenv()

_client = Client(
    os.getenv("TWILIO_ACCOUNT_SID"),
    os.getenv("TWILIO_AUTH_TOKEN"),
)
FROM_NUMBER = os.getenv("TWILIO_PHONE_NUMBER")


def send(to: str, body: str) -> str:
    """Send an SMS. Returns the Twilio message SID."""
    msg = _client.messages.create(body=body, from_=FROM_NUMBER, to=to)
    return msg.sid


# ── Message templates ────────────────────────────────────────────────────────

def reminder_text(task: str, context_note: str | None) -> str:
    note = f" ({context_note})" if context_note else ""
    return f"Hey! Time to: {task}{note}\nReply YES when done, or SNOOZE to remind you in 15 min."


def follow_up_text(task: str) -> str:
    return f"Just checking — did you {task}? Reply YES or SKIP."


def checkin_text(task: str, days: int, streak: int) -> str:
    streak_line = f" You've kept a {streak}-day streak!" if streak > 1 else ""
    return (
        f"It's been {days} days since you started: '{task}'.{streak_line}\n"
        f"How are you feeling? Do you want to keep this reminder going? Reply YES or NO."
    )


def caregiver_miss_alert(senior_name: str, task: str, missed: int) -> str:
    return (
        f"Heads up: {senior_name or 'your family member'} has missed "
        f"'{task}' {missed} time(s) in a row. You may want to check in."
    )


def confirmation_text(task: str) -> str:
    return f"Got it! Reminder set: '{task}'. I'll check in with you when it's time."


def achievement_text(badge: str, description: str) -> str:
    return f"Achievement unlocked: {badge}\n{description}"
