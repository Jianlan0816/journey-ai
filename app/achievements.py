"""
Achievements, streaks, and periodic summaries.

Duolingo-style positive reinforcement:
- Streak badges (7-day, 30-day, 100-day)
- Task milestones (10 done, 50 done, 100 done)
- Monthly "Wrapped" summary
- Yearly recap
"""

from datetime import datetime, timezone, timedelta
from sqlalchemy.orm import Session

from app.models import (
    User, Reminder, ReminderLog, Achievement,
    LogEvent, ReminderCategory
)


# ── Badge definitions ─────────────────────────────────────────────────────────

STREAK_BADGES = [
    (7,   "7-Day Streak",   "One full week without missing a beat. Keep it up!"),
    (30,  "30-Day Streak",  "A whole month of consistency. That's a real habit now."),
    (100, "100-Day Streak", "100 days strong. You're in the top 1%."),
]

TASK_BADGES = [
    (10,  "10 Tasks Done",  "Your butler has been busy — 10 completions logged."),
    (50,  "50 Tasks Done",  "Halfway to a century. You're crushing it."),
    (100, "100 Tasks Done", "100 completions. You are the definition of follow-through."),
]


def evaluate_achievements(user: User, reminder: Reminder, db: Session) -> list[str]:
    """
    Check if the user earned any new badges after completing a reminder.
    Award them and return a list of SMS messages to send.
    """
    messages = []

    streak = _calc_streak(reminder, db)
    total_done = _count_total_done(user, db)

    for days, badge, description in STREAK_BADGES:
        if streak == days and not _has_badge(user, badge, db):
            _award(user, badge, description, db)
            messages.append(f"Achievement: {badge}\n{description}")

    for count, badge, description in TASK_BADGES:
        if total_done == count and not _has_badge(user, badge, db):
            _award(user, badge, description, db)
            messages.append(f"Achievement: {badge}\n{description}")

    return messages


# ── Periodic summaries (Spotify Wrapped style) ────────────────────────────────

def build_summary_message(user: User, period: str, kind: str, db: Session) -> str | None:
    """
    Build a summary SMS for a user covering the given period.
    kind = "monthly" | "yearly"
    period = "2025-03" (monthly) or "2025" (yearly)
    Returns None if the user had no activity.
    """
    start, end = _period_bounds(period, kind)

    logs = (
        db.query(ReminderLog)
        .filter(
            ReminderLog.user_id == user.id,
            ReminderLog.occurred_at >= start,
            ReminderLog.occurred_at < end,
        )
        .all()
    )

    if not logs:
        return None

    total_sent = sum(1 for l in logs if l.event == LogEvent.sent)
    total_done = sum(1 for l in logs if l.event == LogEvent.confirmed)
    total_skip = sum(1 for l in logs if l.event == LogEvent.skipped)

    if total_sent == 0:
        return None

    pct = int((total_done / total_sent) * 100)

    # best streak across all reminders in this period
    best_streak = _best_streak_in_period(user, start, end, db)

    period_label = _period_label(period, kind)

    lines = [
        f"Your {period_label} recap:",
        f"  Reminders completed: {total_done}/{total_sent} ({pct}%)",
        f"  Best streak: {best_streak} days",
    ]

    if pct >= 90:
        lines.append("Outstanding consistency! You're basically a robot (in a good way).")
    elif pct >= 70:
        lines.append("Solid work. A few misses, but you stayed on track overall.")
    else:
        lines.append("Life happens. Want me to adjust your reminder times to fit better?")

    # health category highlight
    health_done = _category_done_count(user, ReminderCategory.health, start, end, db)
    if health_done > 0:
        lines.append(f"  Health reminders completed: {health_done}")

    return "\n".join(lines)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _calc_streak(reminder: Reminder, db: Session) -> int:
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
    streak, prev = 1, logs[0].occurred_at.date()
    for log in logs[1:]:
        curr = log.occurred_at.date()
        if (prev - curr).days == 1:
            streak += 1
            prev = curr
        else:
            break
    return streak


def _count_total_done(user: User, db: Session) -> int:
    return (
        db.query(ReminderLog)
        .filter(ReminderLog.user_id == user.id, ReminderLog.event == LogEvent.confirmed)
        .count()
    )


def _has_badge(user: User, badge: str, db: Session) -> bool:
    return (
        db.query(Achievement)
        .filter(Achievement.user_id == user.id, Achievement.badge == badge)
        .count()
    ) > 0


def _award(user: User, badge: str, description: str, db: Session) -> None:
    db.add(Achievement(user_id=user.id, badge=badge, description=description))
    db.commit()


def _best_streak_in_period(user: User, start: datetime, end: datetime, db: Session) -> int:
    reminders = (
        db.query(Reminder).filter(Reminder.user_id == user.id).all()
    )
    best = 0
    for r in reminders:
        logs = (
            db.query(ReminderLog)
            .filter(
                ReminderLog.reminder_id == r.id,
                ReminderLog.event == LogEvent.confirmed,
                ReminderLog.occurred_at >= start,
                ReminderLog.occurred_at < end,
            )
            .order_by(ReminderLog.occurred_at.asc())
            .all()
        )
        streak, max_s = 1, 1
        for i in range(1, len(logs)):
            prev = logs[i - 1].occurred_at.date()
            curr = logs[i].occurred_at.date()
            if (curr - prev).days == 1:
                streak += 1
                max_s = max(max_s, streak)
            else:
                streak = 1
        best = max(best, max_s)
    return best


def _category_done_count(
    user: User, category: ReminderCategory,
    start: datetime, end: datetime, db: Session
) -> int:
    reminder_ids = [
        r.id for r in db.query(Reminder)
        .filter(Reminder.user_id == user.id, Reminder.category == category)
        .all()
    ]
    if not reminder_ids:
        return 0
    return (
        db.query(ReminderLog)
        .filter(
            ReminderLog.reminder_id.in_(reminder_ids),
            ReminderLog.event == LogEvent.confirmed,
            ReminderLog.occurred_at >= start,
            ReminderLog.occurred_at < end,
        )
        .count()
    )


def _period_bounds(period: str, kind: str):
    if kind == "monthly":
        year, month = int(period[:4]), int(period[5:])
        start = datetime(year, month, 1, tzinfo=timezone.utc)
        if month == 12:
            end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
        else:
            end = datetime(year, month + 1, 1, tzinfo=timezone.utc)
    else:  # yearly
        year = int(period)
        start = datetime(year, 1, 1, tzinfo=timezone.utc)
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    return start, end


def _period_label(period: str, kind: str) -> str:
    if kind == "monthly":
        from calendar import month_name
        year, month = int(period[:4]), int(period[5:])
        return f"{month_name[month]} {year}"
    else:
        return period
