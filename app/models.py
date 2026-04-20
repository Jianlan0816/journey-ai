from datetime import datetime
from sqlalchemy import (
    Column, String, Integer, Boolean, DateTime,
    ForeignKey, Enum, Text
)
from sqlalchemy.orm import relationship, DeclarativeBase
import enum


class Base(DeclarativeBase):
    pass


class ReminderCategory(str, enum.Enum):
    health = "health"
    work = "work"
    social = "social"
    personal = "personal"


class ReminderStatus(str, enum.Enum):
    active = "active"       # scheduled, not yet fired
    reminded = "reminded"   # notification sent, awaiting reply
    done = "done"           # user confirmed completion
    snoozed = "snoozed"     # user asked to remind again later
    cancelled = "cancelled"


class LogEvent(str, enum.Enum):
    sent = "sent"           # reminder SMS sent
    confirmed = "confirmed" # user replied yes/done
    snoozed = "snoozed"     # user replied snooze/later
    skipped = "skipped"     # user replied no/skip
    checkin = "checkin"     # long-term check-in message sent


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    phone = Column(String, unique=True, nullable=False)  # E.164 format: +14155551234
    name = Column(String, nullable=True)
    timezone = Column(String, default="America/Los_Angeles")
    created_at = Column(DateTime, default=datetime.utcnow)

    reminders = relationship("Reminder", back_populates="user")
    logs = relationship("ReminderLog", back_populates="user")
    achievements = relationship("Achievement", back_populates="user")

    # family links where this user is the senior being monitored
    monitored_by = relationship("FamilyLink", foreign_keys="FamilyLink.senior_id", back_populates="senior")
    # family links where this user is the caregiver
    monitoring = relationship("FamilyLink", foreign_keys="FamilyLink.caregiver_id", back_populates="caregiver")


class Reminder(Base):
    __tablename__ = "reminders"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    task = Column(String, nullable=False)               # "take blood pressure pill"
    category = Column(Enum(ReminderCategory), default=ReminderCategory.personal)
    status = Column(Enum(ReminderStatus), default=ReminderStatus.active)

    # scheduling
    next_fire_at = Column(DateTime, nullable=False)     # next scheduled time (UTC)
    recurrence = Column(String, nullable=True)          # "daily" | "weekly" | "monthly" | None
    recurrence_interval_mins = Column(Integer, nullable=True)  # for "every 8 hours" style

    # follow-up loop
    follow_up = Column(Boolean, default=True)
    follow_up_delay_mins = Column(Integer, default=15)  # re-ping if no reply after N mins
    check_in_after_days = Column(Integer, nullable=True)  # long-term check-in (e.g. 30)

    # context for smarter messages
    context_note = Column(Text, nullable=True)          # "after dinner", "with water"

    created_at = Column(DateTime, default=datetime.utcnow)
    last_fired_at = Column(DateTime, nullable=True)

    user = relationship("User", back_populates="reminders")
    logs = relationship("ReminderLog", back_populates="reminder")


class ReminderLog(Base):
    """Every interaction event for a reminder — powers streaks and summaries."""
    __tablename__ = "reminder_logs"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    reminder_id = Column(Integer, ForeignKey("reminders.id"), nullable=False)
    event = Column(Enum(LogEvent), nullable=False)
    note = Column(Text, nullable=True)                  # user's free-text reply
    occurred_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", back_populates="logs")
    reminder = relationship("Reminder", back_populates="logs")


class Achievement(Base):
    """Milestone badges and streak records — shown in periodic summaries."""
    __tablename__ = "achievements"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    badge = Column(String, nullable=False)              # "30-day streak", "100 tasks done"
    description = Column(Text, nullable=True)
    earned_at = Column(DateTime, default=datetime.utcnow)
    period = Column(String, nullable=True)              # "2025-Q1", "2025-01", "2025"

    user = relationship("User", back_populates="achievements")


class FamilyLink(Base):
    """Connects a senior user to a caregiver who can view their adherence."""
    __tablename__ = "family_links"

    id = Column(Integer, primary_key=True)
    senior_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    caregiver_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    can_view_health = Column(Boolean, default=True)
    can_view_all = Column(Boolean, default=False)       # or only health category
    notify_on_miss = Column(Boolean, default=True)      # alert caregiver if senior misses 2+ doses
    created_at = Column(DateTime, default=datetime.utcnow)

    senior = relationship("User", foreign_keys=[senior_id], back_populates="monitored_by")
    caregiver = relationship("User", foreign_keys=[caregiver_id], back_populates="monitoring")
