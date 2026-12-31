import pytest
import datetime
from unittest.mock import MagicMock, AsyncMock, patch
from mirrordash_calendar.plugin import CalendarModule

@pytest.fixture(autouse=True)
def mock_plugin_datetime():
    class DatetimeMeta(type):
        def __instancecheck__(cls, instance):
            return isinstance(instance, datetime.datetime)

    class MockDatetime(datetime.datetime, metaclass=DatetimeMeta):
        @classmethod
        def now(cls, tz=None):
            return datetime.datetime(2026, 6, 3, 8, 0, 0, tzinfo=tz)

    with patch("mirrordash_calendar.plugin.datetime", MockDatetime):
        yield

MOCK_ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp//Example Calendar//EN
BEGIN:VEVENT
UID:event1@example.com
DTSTART:20260603T100000Z
DTEND:20260603T110000Z
SUMMARY:Test Event 1
END:VEVENT
BEGIN:VEVENT
UID:event-all-day@example.com
DTSTART;VALUE=DATE:20260604
DTEND;VALUE=DATE:20260605
SUMMARY:Test All Day
END:VEVENT
BEGIN:VEVENT
UID:event-recurring@example.com
DTSTART:20260603T140000Z
DTEND:20260603T150000Z
RRULE:FREQ=DAILY;COUNT=3
SUMMARY:Daily Meeting
END:VEVENT
END:VCALENDAR"""

@pytest.mark.asyncio
async def test_calendar_timezone_handling_and_parsing():
    config = {
        "globals": {
            "timezone": "Europe/Stockholm",
            "language": "en",
            "time_format": "24h"
        },
        "calendars": [
            {"name": "Work", "url": "http://example.com/work.ics", "color": "#ff0000", "icon": "briefcase"}
        ],
        "max_events": 10,
        "maximum_days": 7
    }
    
    module = CalendarModule(config)
    
    # June 3, 2026 in Europe/Stockholm is UTC+2
    today_date = datetime.date(2026, 6, 3)
    start_dt = datetime.datetime(2026, 6, 3, 0, 0, 0, tzinfo=module.tz)
    end_dt = datetime.datetime(2026, 6, 10, 23, 59, 59, tzinfo=module.tz)
    
    events = module.process_calendar_data(
        MOCK_ICS.encode('utf-8'),
        config["calendars"][0],
        today_date,
        start_dt,
        end_dt
    )
    
    # Events expected:
    # 1. Test Event 1: June 3, Stockholm time: 12:00 - 13:00
    # 2. Daily Meeting (Instance 1): June 3, Stockholm time: 16:00 - 17:00
    # 3. Test All Day: June 4, Stockholm time: All Day
    # 4. Daily Meeting (Instance 2): June 4, Stockholm time: 16:00 - 17:00
    # 5. Daily Meeting (Instance 3): June 5, Stockholm time: 16:00 - 17:00
    
    assert len(events) == 5
    
    # Verify first timed event details
    ev1 = [e for e in events if e["summary"] == "Test Event 1"][0]
    assert ev1["date"] == datetime.date(2026, 6, 3)
    assert ev1["time_str"] == "12:00 - 13:00"
    assert ev1["all_day"] is False
    assert ev1["calendar_name"] == "Work"
    assert ev1["calendar_color"] == "#ff0000"
    assert ev1["calendar_icon"] == "briefcase"
    
    # Verify all-day event details
    ev_ad = [e for e in events if e["summary"] == "Test All Day"][0]
    assert ev_ad["date"] == datetime.date(2026, 6, 4)
    assert ev_ad["all_day"] is True
    assert ev_ad["time_str"] == "All Day"
    
    # Verify recurrence expansion
    meetings = sorted([e for e in events if e["summary"] == "Daily Meeting"], key=lambda x: x["date"])
    assert len(meetings) == 3
    assert meetings[0]["date"] == datetime.date(2026, 6, 3)
    assert meetings[1]["date"] == datetime.date(2026, 6, 4)
    assert meetings[2]["date"] == datetime.date(2026, 6, 5)
    for m in meetings:
        assert m["time_str"] == "16:00 - 17:00"

@pytest.mark.asyncio
async def test_time_format_12h():
    config = {
        "globals": {
            "timezone": "Europe/Stockholm",
            "language": "en",
            "time_format": "12h"
        },
        "calendars": [
            {"name": "Work", "url": "http://example.com/work.ics"}
        ],
        "max_events": 10,
        "maximum_days": 7
    }
    
    module = CalendarModule(config)
    today_date = datetime.date(2026, 6, 3)
    start_dt = datetime.datetime(2026, 6, 3, 0, 0, 0, tzinfo=module.tz)
    end_dt = datetime.datetime(2026, 6, 10, 23, 59, 59, tzinfo=module.tz)
    
    events = module.process_calendar_data(
        MOCK_ICS.encode('utf-8'),
        config["calendars"][0],
        today_date,
        start_dt,
        end_dt
    )
    
    # Check format in 12h: Test Event 1 (10:00Z -> 12:00 Stockholm) -> 12:00 PM - 1:00 PM
    ev1 = [e for e in events if e["summary"] == "Test Event 1"][0]
    assert ev1["time_str"] == "12:00 PM - 1:00 PM"
    
    # Daily Meeting (14:00Z -> 16:00 Stockholm) -> 4:00 PM - 5:00 PM
    meeting = [e for e in events if e["summary"] == "Daily Meeting"][0]
    assert meeting["time_str"] == "4:00 PM - 5:00 PM"

@pytest.mark.asyncio
async def test_resilience_to_feed_fetching_errors():
    config = {
        "globals": {"timezone": "Europe/Stockholm", "language": "en"},
        "calendars": [
            {"name": "Valid Feed", "url": "http://example.com/valid.ics"},
            {"name": "Failing Feed", "url": "http://example.com/fail.ics"}
        ],
        "max_events": 10,
        "maximum_days": 7
    }
    
    module = CalendarModule(config)
    module.render_template = MagicMock(return_value="<div>Rendered</div>")
    
    # Valid Feed answers; Failing Feed is offline with nothing cached
    module.fetch = AsyncMock(side_effect=lambda url, **kw: (MOCK_ICS.encode('utf-8'), None)
                             if "valid.ics" in url else (None, "offline"))
    html = await module.render()
                
    # Verify that template rendering was still called (with events from Valid Feed)
    assert html == "<div>Rendered</div>"
    
    # Inspect arguments passed to render_template
    kwargs = module.render_template.call_args[1]
    grouped = kwargs["grouped_events"]
    # 3 rows from the Valid Feed (the daily meeting is shown once), despite Failing Feed timeout
    total_events = sum(len(g["events"]) for g in grouped)
    assert total_events == 3

@pytest.mark.asyncio
async def test_calendars_config_robustness():
    # Case 1: "[object Object]" invalid string
    config1 = {
        "globals": {"timezone": "Europe/Stockholm"},
        "calendars": "[object Object]"
    }
    mod1 = CalendarModule(config1)
    assert mod1.calendars_cfg == []

    # Case 2: Single string URL
    config2 = {
        "globals": {"timezone": "Europe/Stockholm"},
        "calendars": "https://example.com/single.ics"
    }
    mod2 = CalendarModule(config2)
    assert len(mod2.calendars_cfg) == 1
    assert mod2.calendars_cfg[0]["url"] == "https://example.com/single.ics"
    assert mod2.calendars_cfg[0]["name"] == "Calendar"

    # Case 3: List of mixed strings and dicts
    config3 = {
        "globals": {"timezone": "Europe/Stockholm"},
        "calendars": [
            "https://example.com/string-url.ics",
            {"name": "Dict Calendar", "url": "https://example.com/dict-url.ics", "color": "#00ff00"}
        ]
    }
    mod3 = CalendarModule(config3)
    assert len(mod3.calendars_cfg) == 2
    assert mod3.calendars_cfg[0]["url"] == "https://example.com/string-url.ics"
    assert mod3.calendars_cfg[0]["name"] == "Calendar"
    assert mod3.calendars_cfg[1]["url"] == "https://example.com/dict-url.ics"
    assert mod3.calendars_cfg[1]["name"] == "Dict Calendar"
    assert mod3.calendars_cfg[1]["color"] == "#00ff00"

    # Case 4: JSON string array
    config4 = {
        "globals": {"timezone": "Europe/Stockholm"},
        "calendars": '[{"name": "JSON Cal", "url": "https://example.com/json.ics"}]'
    }
    mod4 = CalendarModule(config4)
    assert len(mod4.calendars_cfg) == 1
    assert mod4.calendars_cfg[0]["name"] == "JSON Cal"
    assert mod4.calendars_cfg[0]["url"] == "https://example.com/json.ics"

    # Case 5: webcal:// (an iCloud shared calendar) is fetched over https://, in every form
    config5 = {
        "globals": {"timezone": "Europe/Stockholm"},
        "calendars": ["webcal://p41-caldav.icloud.com/published/2/a",
                      {"name": "iCloud", "url": " WEBCAL://p41-caldav.icloud.com/published/2/b "}]
    }
    urls = [c["url"] for c in CalendarModule(config5).calendars_cfg]
    assert urls == ["https://p41-caldav.icloud.com/published/2/a", "https://p41-caldav.icloud.com/published/2/b"]
    single = CalendarModule({"globals": {}, "calendars": "webcal://example.com/one.ics"}).calendars_cfg
    assert single[0]["url"] == "https://example.com/one.ics"


@pytest.mark.asyncio
async def test_multiday_allday_event():
    config = {
        "globals": {
            "timezone": "Europe/Stockholm",
            "language": "en",
            "time_format": "24h"
        },
        "calendars": [
            {"name": "Work", "url": "http://example.com/work.ics"}
        ],
        "max_events": 10,
        "maximum_days": 7
    }
    module = CalendarModule(config)
    
    # Today is June 3, 2026.
    today_date = datetime.date(2026, 6, 3)
    start_dt = datetime.datetime(2026, 6, 3, 0, 0, 0, tzinfo=module.tz)
    end_dt = datetime.datetime(2026, 6, 10, 23, 59, 59, tzinfo=module.tz)
    
    ics_data = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:multiday-future@example.com
DTSTART;VALUE=DATE:20260605
DTEND;VALUE=DATE:20260608
SUMMARY:Future Trip
END:VEVENT
BEGIN:VEVENT
UID:multiday-ongoing@example.com
DTSTART;VALUE=DATE:20260602
DTEND;VALUE=DATE:20260605
SUMMARY:Ongoing Trip
END:VEVENT
BEGIN:VEVENT
UID:singleday@example.com
DTSTART;VALUE=DATE:20260604
DTEND;VALUE=DATE:20260605
SUMMARY:Single Day Event
END:VEVENT
END:VCALENDAR"""

    events = module.process_calendar_data(
        ics_data.encode('utf-8'),
        config["calendars"][0],
        today_date,
        start_dt,
        end_dt
    )
    
    # Check that Future Trip appears only once on June 5, with format "Jun 5 - Jun 7"
    future_trips = [e for e in events if e["summary"] == "Future Trip"]
    assert len(future_trips) == 1
    assert future_trips[0]["date"] == datetime.date(2026, 6, 5)
    assert future_trips[0]["time_str"] == "Jun 5 - Jun 7"
    
    # Check that Ongoing Trip appears only once on June 3 (today, since it started June 2), with format "Now - Jun 4"
    # Note: in RFC 5545, DTEND of June 5 for all-day event means it ends on June 5 00:00:00,
    # so end_local_date is June 4. The event spans June 2, 3, 4.
    ongoing_trips = [e for e in events if e["summary"] == "Ongoing Trip"]
    assert len(ongoing_trips) == 1
    assert ongoing_trips[0]["date"] == datetime.date(2026, 6, 3)
    assert ongoing_trips[0]["time_str"] == "Now - Jun 4"
    
    # Check that Single Day Event appears once on June 4, with format "All Day"
    single_events = [e for e in events if e["summary"] == "Single Day Event"]
    assert len(single_events) == 1
    assert single_events[0]["date"] == datetime.date(2026, 6, 4)
    assert single_events[0]["time_str"] == "All Day"

    # Test Swedish language and custom translation translations
    config_sv = {
        "globals": {
            "timezone": "Europe/Stockholm",
            "language": "sv",
            "time_format": "24h"
        },
        "calendars": [
            {"name": "Work", "url": "http://example.com/work.ics"}
        ],
        "translations": {
            "now": "Nu",
            "all_day": "Heldag"
        },
        "max_events": 10,
        "maximum_days": 7
    }
    module_sv = CalendarModule(config_sv)
    
    events_sv = module_sv.process_calendar_data(
        ics_data.encode('utf-8'),
        config_sv["calendars"][0],
        today_date,
        start_dt,
        end_dt
    )
    
    future_trips_sv = [e for e in events_sv if e["summary"] == "Future Trip"]
    assert len(future_trips_sv) == 1
    assert future_trips_sv[0]["time_str"] == "5 juni - 7 juni"
    
    ongoing_trips_sv = [e for e in events_sv if e["summary"] == "Ongoing Trip"]
    assert len(ongoing_trips_sv) == 1
    assert ongoing_trips_sv[0]["time_str"] == "Nu - 4 juni"


GRID_ICS = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:past@example.com
DTSTART:20260601T090000Z
DTEND:20260601T100000Z
SUMMARY:Monday Past
END:VEVENT
BEGIN:VEVENT
UID:trip@example.com
DTSTART;VALUE=DATE:20260605
DTEND;VALUE=DATE:20260610
SUMMARY:Trip
END:VEVENT
BEGIN:VEVENT
UID:overlap@example.com
DTSTART;VALUE=DATE:20260606
DTEND;VALUE=DATE:20260608
SUMMARY:Overlap
END:VEVENT
BEGIN:VEVENT
UID:busy@example.com
DTSTART:20260616T060000Z
DTEND:20260616T063000Z
RRULE:FREQ=HOURLY;COUNT=5
SUMMARY:Busy
END:VEVENT
END:VCALENDAR"""


async def render_grid(view):
    module = CalendarModule({
        "globals": {"timezone": "Europe/Stockholm", "language": "sv"},
        "calendars": [{"name": "Home", "url": "http://example.com/h.ics"}],
        "layout": view,
    })
    module.render_template = MagicMock(return_value="<div></div>")
    module.fetch = AsyncMock(return_value=(GRID_ICS.encode(), None))
    await module.render()
    return module.render_template.call_args[1]


@pytest.mark.asyncio
async def test_week_view_is_monday_to_sunday_and_keeps_past_days():
    kw = await render_grid("week")
    assert kw["layout"] == "week" and kw["title"] == "Week 23"  # no translations here: the default
    assert kw["weekdays"][0].startswith("mån")
    (week,) = kw["weeks"]
    assert [d["date"] for d in week["days"]] == [datetime.date(2026, 6, d) for d in range(1, 8)]
    monday = week["days"][0]
    assert monday["is_past"] and [e["summary"] for e in monday["events"]] == ["Monday Past"]
    assert monday["events"][0]["short_time"] == "11:00"
    assert week["days"][2]["is_today"]
    # Trip (Fri 5 – Tue 9) is clipped to Fri–Sun; Overlap (Sat–Sun) needs a second lane
    assert [[(b["ev"]["summary"], b["col"], b["span"]) for b in lane] for lane in week["lanes"]] == \
        [[("Trip", 5, 3)], [("Overlap", 6, 2)]]


@pytest.mark.asyncio
async def test_month_view_grid_bars_and_more():
    kw = await render_grid("month")
    assert kw["title"] == "juni 2026"
    weeks = kw["weeks"]
    # June 2026 starts on a Monday and ends on a Tuesday: 1 Jun .. 5 Jul, 5 rows
    assert len(weeks) == 5
    assert weeks[0]["days"][0]["date"] == datetime.date(2026, 6, 1)
    assert weeks[-1]["days"][-1]["date"] == datetime.date(2026, 7, 5)
    assert not weeks[-1]["days"][-1]["in_month"]
    # The trip runs over the week boundary: Fri–Sun, then Mon–Tue
    assert [(b["col"], b["span"]) for b in weeks[0]["lanes"][0]] == [(5, 3)]
    assert [(b["ev"]["summary"], b["col"], b["span"]) for b in weeks[1]["lanes"][0]] == [("Trip", 1, 2)]
    # Five events on Tue 16 Jun: two shown and "+3" fill the three rows
    tuesday = weeks[2]["days"][1]
    assert tuesday["date"] == datetime.date(2026, 6, 16)
    assert len(tuesday["events"]) == 2 and tuesday["more"] == 3


def _render_widget(**context):
    from pathlib import Path
    from jinja2 import Environment, FileSystemLoader
    folder = Path(__file__).parent.parent / "mirrordash_calendar" / "templates"
    template = Environment(loader=FileSystemLoader(folder)).get_template("widget.html")
    return template.render(**{"translations": {}, "grouped_events": [], "weeks": [], "weekdays": [], **context})


def test_heading_text_replaces_the_title_in_every_look():
    assert "<h2 class=\"module-header\">Family</h2>" in _render_widget(layout="list", show_header=True, heading="Family")
    assert "<h2 class=\"module-header\">Family</h2>" in _render_widget(layout="month", show_header=True, heading="Family", title="June 2026")
    assert "June 2026</h2>" in _render_widget(layout="month", show_header=True, heading="", title="June 2026")
    assert "module-header" not in _render_widget(layout="list", show_header=False, heading="Family")


def test_the_card_width_is_a_preferred_width_not_a_module_default():
    import json
    from pathlib import Path
    import mirrordash_calendar
    schema = json.loads((Path(mirrordash_calendar.__file__).parent / "config_schema.json").read_text())
    assert schema["preferred_width"] == "24rem"
    assert "width_percent" not in schema["properties"] and "height_percent" not in schema["properties"]


def test_show_time_off_leaves_the_time_out_of_the_list_and_the_week():  # the month shows no times
    ev = {"summary": "Dentist", "time_str": "08:30 - 09:00", "short_time": "08:30", "calendar_color": "#fff",
          "calendar_icon": "calendar", "repeat": False}
    listed = {"grouped_events": [{"day_label": "MONDAY", "events": [ev]}]}
    gridded = {"weeks": [{"days": [{"date": datetime.date(2026, 6, 1), "events": [ev], "more": 0, "in_month": True,
                                    "today": False, "past": False}], "lanes": []}], "weekdays": ["Mon"]}
    for layout, context in (("list", listed), ("week", gridded)):
        assert "08:30" in _render_widget(layout=layout, show_time=True, **context), layout
        shown = _render_widget(layout=layout, show_time=False, **context)
        assert "08:30" not in shown and "Dentist" in shown, layout
    assert CalendarModule({"globals": {}}).show_time is True
    assert CalendarModule({"globals": {}, "show_time": False}).show_time is False


class FetchAnswer(tuple):
    """What the mirror's self.fetch gives: (data, error), and when the data was downloaded."""

    def __new__(cls, data, error, fetched_at=None):
        answer = super().__new__(cls, (data, error))
        answer.fetched_at = fetched_at
        return answer


async def render_with(answers, layout="list", lang="en"):
    """What render() hands the template, with one calendar per answer: {name: answer}."""
    module = CalendarModule({
        "globals": {"timezone": "Europe/Stockholm", "language": lang},
        "calendars": [{"name": name, "url": f"http://example.com/{name}"} for name in answers],
        "layout": layout,
    })
    module.render_template = MagicMock(return_value="<div></div>")
    module.fetch = AsyncMock(side_effect=lambda url, **kw: answers[url.rsplit("/", 1)[1]])
    await module.render()
    return module.render_template.call_args[1]


NOW = datetime.datetime(2026, 6, 3, 8, 0)  # the suite's fixed moment
GOOD = MOCK_ICS.encode()
WEB_PAGE = b"<!DOCTYPE html><html><body>Google Calendar</body></html>"


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["list", "week", "month"])
async def test_a_calendar_that_never_loaded_is_named_in_every_look(layout):
    shown = await render_with({"Work": (GOOD, None), "Girls": (None, "rejected"), "Club": (None, "offline")}, layout)
    assert shown["problems"] == ["Girls: could not be fetched", "Club: could not be fetched"]


@pytest.mark.asyncio
async def test_saved_events_are_shown_quietly_for_a_day():
    hours = lambda n: FetchAnswer(GOOD, "offline", NOW - datetime.timedelta(hours=n))
    fresh = await render_with({"Work": hours(23)})
    assert fresh["problems"] == [] and fresh["grouped_events"]
    old = await render_with({"Work": hours(25)})
    assert old["problems"] == ["Work: could not be fetched"] and old["grouped_events"]


@pytest.mark.asyncio
async def test_an_answer_that_is_not_a_calendar_says_so():
    broken = b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nthis is no property\n"
    empty = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\nEND:VCALENDAR\r\n"
    shown = await render_with({"Page": (WEB_PAGE, None), "Nothing": (b"", None), "Broken": (broken, None),
                               "Empty": (empty, None)})
    assert shown["problems"] == ["Page: the address is not a calendar", "Nothing: the address is not a calendar",
                                 "Broken: could not be read"]  # a calendar without events is fine


@pytest.mark.asyncio
async def test_all_failed_only_when_no_calendar_is_fine():
    assert (await render_with({"A": (None, "offline"), "B": (WEB_PAGE, None)}))["all_failed"] is True
    assert (await render_with({"A": (None, "offline"), "B": (GOOD, None)}))["all_failed"] is False
    assert (await render_with({}))["all_failed"] is False


@pytest.mark.asyncio
async def test_the_log_names_the_calendar_but_not_its_address(caplog):
    await render_with({"Girls": (None, "rejected")})
    assert "Girls" in caplog.text and "example.com" not in caplog.text


def test_problem_rows_come_last_and_replace_the_empty_message():
    ev = {"summary": "Dentist", "calendar_color": "#fff", "calendar_icon": "calendar"}
    card = _render_widget(layout="list", grouped_events=[{"day_label": "MONDAY", "events": [ev]}], problems=["Girls: down"])
    assert card.index("Dentist") < card.index("Girls: down")
    for layout in ("week", "month"):
        assert "Girls: down" in _render_widget(layout=layout, problems=["Girls: down"]), layout
    assert "No upcoming events" in _render_widget(layout="list", problems=["Girls: down"], all_failed=False)
    assert "No upcoming events" not in _render_widget(layout="list", problems=["Girls: down"], all_failed=True)


def test_problem_texts_are_translated():
    import json
    from pathlib import Path
    folder = Path(__file__).parent.parent / "mirrordash_calendar" / "translations"
    for lang in ("en", "sv"):
        texts = json.loads((folder / f"{lang}.json").read_text())
        assert all(texts.get(f"calendar_{key}") for key in ("not_fetched", "wrong_address", "not_readable")), lang


@pytest.mark.asyncio
async def test_a_later_days_heading_and_a_long_event_use_the_mirrors_date_format():
    module = CalendarModule({"globals": {"timezone": "Europe/Stockholm", "language": "en"},
                             "calendars": [{"name": "Home", "url": "http://example.com/h.ics"}]})
    module.format_date = lambda day, weekday=None, month="short", year=False: f"{weekday} {day.day}/{day.month}"
    module.render_template = MagicMock(return_value="")
    module.fetch = AsyncMock(return_value=(b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:trip
DTSTART;VALUE=DATE:20260607
DTEND;VALUE=DATE:20260610
SUMMARY:Trip
END:VEVENT
END:VCALENDAR""", None))
    await module.render()  # on the suite's fixed 3 June (mock_plugin_datetime)
    group = module.render_template.call_args[1]["grouped_events"][0]
    assert group["day_label"] == "LONG 7/6"
    assert group["events"][0]["time_str"] == "None 7/6 - None 9/6"
