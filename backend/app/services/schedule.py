"""The clinic's calendar rules: services, dentists, opening hours and holidays. Matches the knowledge base."""

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.config import get_settings

SLOT = timedelta(minutes=30)
MIN_NOTICE = timedelta(hours=2)
MAX_DAYS_AHEAD = 60


@dataclass(frozen=True)
class Service:
    key: str
    name: str
    name_es: str
    minutes: int
    price: str
    dentists: tuple[str, ...]


@dataclass(frozen=True)
class Dentist:
    key: str
    name: str
    weekdays: frozenset[int]  # Monday is 0


DENTISTS = {
    d.key: d
    for d in [
        Dentist("marsh", "Dr. Elena Marsh", frozenset({0, 1, 2, 3})),
        Dentist("tran", "Dr. Owen Tran", frozenset({1, 2, 3, 4})),
        Dentist("nair", "Dr. Priya Nair", frozenset({0, 2, 5})),
    ]
}

SERVICES = {
    s.key: s
    for s in [
        Service("new_patient_exam", "New patient exam, with X-rays", "Primera consulta con radiografías", 60, "$95",
                ("marsh", "tran")),
        Service("checkup", "Regular check-up", "Control de rutina", 30, "$60", ("marsh", "tran")),
        Service("cleaning", "Standard cleaning", "Limpieza dental", 60, "$110", ("marsh", "tran")),
        Service("whitening", "In-office whitening", "Blanqueamiento en el consultorio", 90, "$350", ("tran",)),
        Service("child_checkup", "Child's check-up with cleaning (age 3 to 17)",
                "Control infantil con limpieza (de 3 a 17 años)", 30, "$85", ("nair",)),
    ]
}

# Monday to Thursday 8-18, Friday 8-15, Saturday 9-13.
_HOURS = {**{d: (time(8), time(18)) for d in range(4)}, 4: (time(8), time(15)), 5: (time(9), time(13))}


def timezone() -> ZoneInfo:
    return ZoneInfo(get_settings().business_timezone)


def holidays(year: int) -> dict[date, str]:
    def nth_weekday(month: int, weekday: int, n: int) -> date:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7, weeks=n - 1)

    def last_weekday(month: int, weekday: int) -> date:
        last = date(year, month + 1, 1) - timedelta(days=1)
        return last - timedelta(days=(last.weekday() - weekday) % 7)

    thanksgiving = nth_weekday(11, 3, 4)
    return {
        date(year, 1, 1): "New Year's Day",
        last_weekday(5, 0): "Memorial Day",
        date(year, 7, 4): "Independence Day",
        nth_weekday(9, 0, 1): "Labor Day",
        thanksgiving: "Thanksgiving Day",
        thanksgiving + timedelta(days=1): "the day after Thanksgiving",
        date(year, 12, 24): "December 24",
        date(year, 12, 25): "December 25",
    }


def opening_hours(day: date) -> tuple[time, time] | None:
    if day in holidays(day.year):
        return None
    return _HOURS.get(day.weekday())


def closed_reason(day: date) -> str | None:
    if name := holidays(day.year).get(day):
        return f"closed on {name}"
    return "closed on Sundays" if day.weekday() == 6 else None


def taken_by_demo_patients(dentist: str, start: datetime) -> bool:
    """
    About a third of the hours are taken by fictional patients, so the calendar looks real. It is a fixed
    pattern (a hash of the dentist and the hour), the same for every visitor and every run.
    """
    key = f"{dentist}:{start:%Y-%m-%d %H}".encode()
    return hashlib.sha256(key).digest()[0] < 90


_DAYS_ES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MONTHS_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
              "noviembre", "diciembre"]


def local_label(moment: datetime, language: str = "en") -> str:
    """
    "Monday, December 28, 2026 at 10:00 AM" or "lunes 28 de diciembre de 2026 a las 10:00 a. m.", in the
    clinic's time zone. Built here, without the system locale, so it is the same on every server.
    """
    local = moment.astimezone(timezone())
    hour = local.hour % 12 or 12
    if language == "es":
        suffix = "a. m." if local.hour < 12 else "p. m."
        return (f"{_DAYS_ES[local.weekday()]} {local.day} de {_MONTHS_ES[local.month - 1]} de {local.year} "
                f"a las {hour}:{local:%M} {suffix}")
    return f"{local:%A, %B} {local.day}, {local.year} at {hour}:{local:%M %p}"


def time_label(moment: datetime) -> str:
    local = moment.astimezone(timezone())
    return f"{local.hour % 12 or 12}:{local:%M %p}"


def day_label(day: date) -> str:
    return f"{day:%A, %B} {day.day}"
