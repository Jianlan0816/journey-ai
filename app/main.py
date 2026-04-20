"""
JourneyAI — Personal Butler via SMS
FastAPI app + Twilio webhook handler.

Flow:
  1. User texts the Twilio number
  2. Twilio POSTs to /webhook/sms
  3. Claude parses the intent
  4. We store the reminder and schedule it
  5. APScheduler fires the reminder and follow-up loop
"""

from datetime import datetime, timezone
from fastapi import FastAPI, Form, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.database import init_db, get_db, SessionLocal
from app.models import (
    User, Reminder, ReminderLog, ReminderStatus,
    LogEvent, ReminderCategory, FamilyLink
)
from app.ai.parser import parse_message, ReminderIntent
from app import sms as SMS
from app import scheduler as Scheduler
from app.achievements import evaluate_achievements

app = FastAPI(title="JourneyAI")


@app.on_event("startup")
def startup():
    init_db()
    Scheduler.start(db_factory=SessionLocal)


# ── Twilio webhook ─────────────────────────────────────────────────────────────

@app.post("/webhook/sms", response_class=PlainTextResponse)
async def sms_webhook(
    From: str = Form(...),
    Body: str = Form(...),
    db: Session = Depends(get_db),
):
    """Twilio calls this for every incoming SMS."""
    user = _get_or_create_user(From, db)
    message = Body.strip()

    intent = parse_message(message, user.timezone)

    if intent.intent == "set_reminder":
        reply = _handle_set_reminder(intent, user, db)

    elif intent.intent in ("reply_done", "reply_skip", "snooze"):
        reply = _handle_reply(intent, user, db)

    elif intent.intent == "cancel_reminder":
        reply = _handle_cancel(user, db)

    elif intent.intent == "list_reminders":
        reply = _handle_list(user, db)

    elif intent.intent == "family_link":
        reply = _handle_family_link(intent, user, db)

    else:
        reply = (
            "I'm your personal reminder butler! Try:\n"
            "  'Remind me to take my pill every day at 8pm'\n"
            "  'Remind me to call mom on Sunday'\n"
            "  'What reminders do I have?'"
        )

    return reply


# ── Intent handlers ────────────────────────────────────────────────────────────

def _handle_set_reminder(intent: ReminderIntent, user: User, db: Session) -> str:
    fire_at = _parse_datetime(intent.fire_datetime)
    if not fire_at:
        return "I couldn't figure out when to remind you. Try 'remind me to X at 3pm today'."

    category = ReminderCategory(intent.category) if intent.category else ReminderCategory.personal

    reminder = Reminder(
        user_id=user.id,
        task=intent.task,
        category=category,
        next_fire_at=fire_at,
        recurrence=intent.recurrence if intent.recurrence != "once" else None,
        follow_up=True,
        follow_up_delay_mins=intent.follow_up_delay_mins or 15,
        check_in_after_days=intent.check_in_after_days,
        context_note=intent.context_note,
    )
    db.add(reminder)
    db.commit()
    db.refresh(reminder)

    Scheduler.schedule_reminder(reminder, db)

    time_str = fire_at.strftime("%I:%M %p UTC")
    recur_str = f" ({intent.recurrence})" if intent.recurrence and intent.recurrence != "once" else ""
    return f"Got it! I'll remind you to '{intent.task}' at {time_str}{recur_str}. Reply YES when done or SNOOZE for later."


def _handle_reply(intent: ReminderIntent, user: User, db: Session) -> str:
    # find the most recent reminded reminder for this user
    reminder = (
        db.query(Reminder)
        .filter(
            Reminder.user_id == user.id,
            Reminder.status == ReminderStatus.reminded,
        )
        .order_by(Reminder.last_fired_at.desc())
        .first()
    )

    if not reminder:
        return "No active reminder found. I'll keep an eye out for you!"

    if intent.intent == "reply_done":
        reminder.status = ReminderStatus.done if not reminder.recurrence else ReminderStatus.active
        db.add(ReminderLog(user_id=user.id, reminder_id=reminder.id, event=LogEvent.confirmed))
        db.commit()

        # check for achievement badges
        badges = evaluate_achievements(user, reminder, db)
        for badge_msg in badges:
            SMS.send(user.phone, badge_msg)

        return f"Nice work! '{reminder.task}' marked done."

    elif intent.intent == "reply_skip":
        reminder.status = ReminderStatus.active if reminder.recurrence else ReminderStatus.cancelled
        db.add(ReminderLog(user_id=user.id, reminder_id=reminder.id, event=LogEvent.skipped))
        db.commit()
        return "Skipped. I'll remind you next time."

    elif intent.intent == "snooze":
        reminder.status = ReminderStatus.active
        db.commit()
        Scheduler.schedule_follow_up(reminder, delay_mins=15)
        return "No problem — I'll remind you again in 15 minutes."

    return "Got it!"


def _handle_cancel(user: User, db: Session) -> str:
    active = (
        db.query(Reminder)
        .filter(Reminder.user_id == user.id, Reminder.status != ReminderStatus.cancelled)
        .all()
    )
    if not active:
        return "You have no active reminders to cancel."

    # cancel most recent one for simplicity; could add disambiguation
    latest = sorted(active, key=lambda r: r.created_at, reverse=True)[0]
    latest.status = ReminderStatus.cancelled
    Scheduler.cancel_reminder_jobs(latest.id)
    db.commit()
    return f"Cancelled reminder: '{latest.task}'."


def _handle_list(user: User, db: Session) -> str:
    active = (
        db.query(Reminder)
        .filter(
            Reminder.user_id == user.id,
            Reminder.status.in_([ReminderStatus.active, ReminderStatus.reminded]),
        )
        .order_by(Reminder.next_fire_at)
        .all()
    )
    if not active:
        return "You have no active reminders. Want to set one up?"

    lines = ["Your active reminders:"]
    for r in active:
        t = r.next_fire_at.strftime("%b %d %I:%M %p UTC")
        recur = f" [{r.recurrence}]" if r.recurrence else ""
        lines.append(f"  • {r.task}{recur} — {t}")
    return "\n".join(lines)


def _handle_family_link(intent: ReminderIntent, user: User, db: Session) -> str:
    if not intent.family_phone:
        return (
            "To link a family member, say:\n"
            "'Link +14155551234 as my caregiver'\n"
            "They'll be notified if you miss reminders."
        )

    caregiver = _get_or_create_user(intent.family_phone, db)
    existing = (
        db.query(FamilyLink)
        .filter(FamilyLink.senior_id == user.id, FamilyLink.caregiver_id == caregiver.id)
        .first()
    )
    if existing:
        return f"{intent.family_phone} is already linked as your caregiver."

    db.add(FamilyLink(senior_id=user.id, caregiver_id=caregiver.id))
    db.commit()

    # notify the caregiver
    SMS.send(
        caregiver.phone,
        f"You've been linked as a caregiver in JourneyAI for {user.name or user.phone}. "
        f"You'll receive alerts if they miss health reminders.",
    )
    return f"Done! {intent.family_phone} will be notified if you miss reminders."


# ── Utilities ─────────────────────────────────────────────────────────────────

def _get_or_create_user(phone: str, db: Session) -> User:
    user = db.query(User).filter(User.phone == phone).first()
    if not user:
        user = User(phone=phone)
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def _parse_datetime(iso_str: str | None) -> datetime | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None
