"""
Claude-powered intent parser.

Turns a free-form SMS like "remind me to take my pill every day at 8pm after dinner"
into a structured ReminderIntent that the scheduler can act on.
"""

import json
import os
from datetime import datetime, date
from typing import Optional
from pydantic import BaseModel
import anthropic
from dotenv import load_dotenv

load_dotenv()

client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

SYSTEM_PROMPT = """You are the intent parser for a personal reminder butler called JourneyAI.
Users text you in casual, natural language. Your job is to extract structured intent from their message.

Today's date: {today}
User's current time: {current_time}

Return ONLY valid JSON matching this schema — no explanation, no markdown:

{{
  "intent": one of ["set_reminder", "cancel_reminder", "snooze", "reply_done", "reply_skip", "list_reminders", "family_link", "unknown"],
  "task": "short description of what to do (null if not a set_reminder)",
  "category": one of ["health", "work", "social", "personal"] or null,
  "fire_datetime": "ISO 8601 datetime string for first reminder, null if unclear",
  "recurrence": one of ["once", "daily", "weekly", "monthly"] or null,
  "follow_up_delay_mins": integer minutes before follow-up ping (default 15, null if once),
  "check_in_after_days": integer days for long-term check-in (e.g. 30 for medicine, null otherwise),
  "context_note": "any extra context like 'after dinner', 'with water' — or null",
  "family_phone": "phone number mentioned for family linking, or null",
  "reply_text": "if the user is just chatting or confirming, capture their reply here"
}}

Rules:
- "remind me to call mom Sunday" → intent=set_reminder, recurrence=once, fire on next Sunday
- "yes", "done", "took it", "called" → intent=reply_done
- "not yet", "skip", "no" → intent=reply_skip
- "snooze", "remind me in 30 min", "later" → intent=snooze
- Medicine/health tasks: default check_in_after_days=30
- If time is ambiguous (e.g. "morning"), default to 09:00
- If date is ambiguous (e.g. "next week"), pick the soonest Monday
- Always return UTC-aware ISO strings for fire_datetime
"""

class ReminderIntent(BaseModel):
    intent: str
    task: Optional[str] = None
    category: Optional[str] = None
    fire_datetime: Optional[str] = None
    recurrence: Optional[str] = None
    follow_up_delay_mins: Optional[int] = 15
    check_in_after_days: Optional[int] = None
    context_note: Optional[str] = None
    family_phone: Optional[str] = None
    reply_text: Optional[str] = None


def parse_message(user_message: str, user_timezone: str = "America/Los_Angeles") -> ReminderIntent:
    """Parse a user's SMS into a structured ReminderIntent."""
    import pytz
    tz = pytz.timezone(user_timezone)
    now_local = datetime.now(tz)

    prompt = SYSTEM_PROMPT.format(
        today=now_local.strftime("%A, %B %d, %Y"),
        current_time=now_local.strftime("%I:%M %p %Z"),
    )

    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=512,
        system=prompt,
        messages=[{"role": "user", "content": user_message}],
    )

    raw = response.content[0].text.strip()

    # strip markdown code fences if model adds them
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]

    data = json.loads(raw)
    return ReminderIntent(**data)
