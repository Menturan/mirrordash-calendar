import pytest
from babel.dates import format_date

from mirrordash_calendar.plugin import CalendarModule


def mirrors_format_date(self, day, weekday=None, month="short", year=False):
    """The mirror's self.format_date on its "Automatic" date format, as far as these tests need it (sv and en)."""
    pattern = "d MMM" if self.lang == "sv" else "MMM d"
    if weekday:
        pattern = "EEEE d MMM" if self.lang == "sv" else "EEEE, MMM d"
    return format_date(day, pattern, locale=self.lang)


@pytest.fixture(autouse=True)
def _the_mirrors_helpers(monkeypatch):
    monkeypatch.setattr(CalendarModule, "format_date", mirrors_format_date, raising=False)
