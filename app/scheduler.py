"""
APScheduler engine.

Responsibilities:
1. Fire reminder SMS at scheduled time
2. Fire follow-up SMS if user doesn't reply within N minutes
3. Fire long-term check-in after N days
4. Alert caregivers when a senior misses multiple doses
5. Schedule monthly / yearly achievement summaries
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.orm import Session

from app.models import (
    Reminder, ReminderLog, ReminderStatus, LogEvent,
    FamilyLink, User
)
from app import sms as SMS
from app.achievements import evaluate_achievements

scheduler = BackgroundScheduler(timezone="UTC")


# ── Public API ────────────────────────────────────────────────────────────────

def schedule_reminder(reminder: Reminder, db: Session) -> None:
    """Add a reminder's first fire to the scheduler."""
    scheduler.add_job(
        _fire_reminder,
        trigger=DateTrigger(run_date=reminder.next_fire_at),
        args=[reminder.id],
        id=f"reminder_{reminder.id}",
        replace_existing=True,
    )


def schedule_follow_up(reminder: Reminder, delay_mins: int) -> None:
    fire_at = datetime.now(timezone.utc) + timedelta(minutes=delay_mins)
    scheduler.add_job(
        _fire_follow_up,
        trigger=DateTrigger(run_date=fire_at),
        args=[reminder.id],
        id=f"followup_{reminder.id}",
        replace_existing=True,
    )


def cancel_reminder_jobs(reminder_id: int) -> None:
    for job_id in [f"reminder_{reminder_id}", f"followup_{reminder_id}"]:
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)


def start(db_factory) -> None:
    """Start the scheduler. db_factory is a callable that returns a Session."""
    global _db_factory
    _db_factory = db_factory

    # monthly achievement summaries: 1st of each month at 10am UTC
    scheduler.add_job(
        _send_monthly_summaries,
        trigger=CronTrigger(day=1, hour=10, minute=0),
        id="monthly_summaries",
        replace_existing=True,
    )

    # yearly wrap-up: Jan 1 at noon UTC
    scheduler.add_job(
        _send_yearly_summaries,
        trigger=CronTrigger(month=1, day=1, hour=12, minute=0),
        id="yearly_summaries",
        replace_existing=True,
    )

    scheduler.start()


# ── Internal jobs ─────────────────────────────────────────────────────────────

def _fire_reminder(reminder_id: int) -> None:
    db = _db_factory()
    try:
        reminder = db.get(Reminder, reminder_id)
        if not reminder or reminder.status == ReminderStatus.cancelled:
            return

        user = reminder.user
        SMS.send(user.phone, SMS.reminder_text(reminder.task, reminder.context_note))

        reminder.status = ReminderStatus.reminded
        reminder.last_fired_at = datetime.now(timezone.utc)
        db.add(ReminderLog(user_id=user.id, reminder_id=reminder_id, event=LogEvent.sent))
        db.commit()

        # schedule follow-up if configured
        if reminder.follow_up and reminder.follow_up_delay_mins:
            schedule_follow_up(reminder, reminder.follow_up_delay_mins)

        # schedule check-in if this is a health reminder
        if reminder.check_in_after_days:
            _schedule_checkin(reminder)

        # schedule next recurrence
        _schedule_next_recurrence(reminder, db)

    finally:
        db.close()


def _fire_follow_up(reminder_id: int) -> None:
    db = _db_factory()
    try:
        reminder = db.get(Reminder, reminder_id)
        if not reminder or reminder.status != ReminderStatus.reminded:
            return  # user already replied

        user = reminder.user
        SMS.send(user.phone, SMS.follow_up_text(reminder.task))
        db.add(ReminderLog(user_id=user.id, reminder_id=reminder_id, event=LogEvent.sent))
        db.commit()

    finally:
        db.close()


def _schedule_checkin(reminder: Reminder) -> None:
    fire_at = datetime.now(timezone.utc) + timedelta(days=reminder.check_in_after_days)
    scheduler.add_job(
        _fire_checkin,
        trigger=DateTrigger(run_date=fire_at),
        args=[reminder.id, reminder.check_in_after_days],
        id=f"checkin_{reminder.id}",
        replace_existing=True,
    )


def _fire_checkin(reminder_id: int, days: int) -> None:
    db = _db_factory()
    try:
        reminder = db.get(Reminder, reminder_id)
        if not reminder:
            return

        user = reminder.user
        streak = _calc_streak(reminder, db)
        SMS.send(user.phone, SMS.checkin_text(reminder.task, days, streak))
        db.add(ReminderLog(user_id=user.id, reminder_id=reminder_id, event=LogEvent.checkin))
        db.commit()

        # alert caregivers if streak is broken
        _alert_caregivers_if_needed(user, reminder, db)

    finally:
        db.close()


def _schedule_next_recurrence(reminder: Reminder, db: Session) -> None:
    if not reminder.recurrence or reminder.recurrence == "once":
        return

    delta = {
        "daily": timedelta(days=1),
        "weekly": timedelta(weeks=1),
        "monthly": timedelta(days=30),
    }.get(reminder.recurrence)

    if not delta:
        return

    reminder.next_fire_at = reminder.next_fire_at + delta
    reminder.status = ReminderStatus.active
    db.commit()

    scheduler.add_job(
        _fire_reminder,
        trigger=DateTrigger(run_date=reminder.next_fire_at),
        args=[reminder.id],
        id=f"reminder_{reminder.id}",
        replace_existing=True,
    )


def _calc_streak(reminder: Reminder, db: Session) -> int:
    """Count consecutive days the user confirmed this reminder."""
    logs = (
        db.query(ReminderLog)
        .filter(
            ReminderLog.reminder_id == reminder.id,
            ReminderLog.event == LogEvent.confirmed,
        )
        .order_by(ReminderLog.occurred_at.desc())
        .all()
    )
    if not logs:
        return 0

    streak = 1
    prev = logs[0].occurred_at.date()
    for log in logs[1:]:
        curr = log.occurred_at.date()
        if (prev - curr).days == 1:
            streak += 1
            prev = curr
        else:
            break
    return streak


def _alert_caregivers_if_needed(user: User, reminder: Reminder, db: Session) -> None:
    """If a senior missed 2+ doses, notify their linked caregivers."""
    recent_logs = (
        db.query(ReminderLog)
        .filter(
            ReminderLog.reminder_id == reminder.id,
            ReminderLog.event.in_([LogEvent.confirmed, LogEvent.skipped]),
        )
        .order_by(ReminderLog.occurred_at.desc())
        .limit(3)
        .all()
    )
    consecutive_misses = sum(1 for l in recent_logs if l.event == LogEvent.skipped)

    if consecutive_misses >= 2:
        links: list[FamilyLink] = (
            db.query(FamilyLink)
            .filter(FamilyLink.senior_id == user.id, FamilyLink.notify_on_miss == True)
            .all()
        )
        for link in links:
            caregiver = db.get(User, link.caregiver_id)
            if caregiver:
                SMS.send(
                    caregiver.phone,
                    SMS.caregiver_miss_alert(user.name, reminder.task, consecutive_misses),
                )


# ── Summary jobs ──────────────────────────────────────────────────────────────

def _send_monthly_summaries() -> None:
    from calendar import month_name
    from datetime import date
    db = _db_factory()
    try:
        now = datetime.now(timezone.utc)
        period_label = f"{now.year}-{now.month - 1 or 12:02d}"  # previous month
        users = db.query(User).all()
        for user in users:
            _send_period_summary(user, period_label, "monthly", db)
    finally:
        db.close()


def _send_yearly_summaries() -> None:
    db = _db_factory()
    try:
        now = datetime.now(timezone.utc)
        period_label = str(now.year - 1)
        users = db.query(User).all()
        for user in users:
            _send_period_summary(user, period_label, "yearly", db)
    finally:
        db.close()


def _send_period_summary(user: User, period: str, kind: str, db: Session) -> None:
    from app.achievements import build_summary_message
    msg = build_summary_message(user, period, kind, db)
    if msg:
        SMS.send(user.phone, msg)


_db_factory = None
