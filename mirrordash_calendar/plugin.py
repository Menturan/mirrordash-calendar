import asyncio
import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import recurring_ical_events
from babel import Locale
from babel.dates import format_date as babel_format_date
from babel.dates import get_day_names
from icalendar import Calendar

from .recurrence_text import describe_rrule

logger = logging.getLogger("mirrordash.modules.mirrordash_calendar")

# ponytail: fixed rows per day cell (bars count too), the rest becomes "+N"; a setting if owners ask
DAY_CAP = {"week": 6, "month": 3}

# A calendar that can't be fetched shows its last answer; older than this, the card says so
STALE_AFTER = timedelta(days=1)

def feed_url(url: str) -> str:
    """The address to fetch: webcal:// (what iCloud and others hand out to subscribe) is https:// underneath."""
    url = url.strip()
    for scheme in ("webcal://", "webcals://"):
        if url.lower().startswith(scheme):
            return "https://" + url[len(scheme):]
    return url

def format_date(d: date, lang: str) -> str:
    """Format a date string in an elegant, localized way using Babel."""
    pattern = "EEEE d MMM" if lang == "sv" else "EEEE, MMM d"
    try:
        formatted = babel_format_date(d, format=pattern, locale=lang)
        return formatted.upper()
    except Exception as e:
        logger.warning(f"Babel format failed for locale '{lang}': {e}. Using fallback.")
        return d.strftime("%A, %B %d").upper()

class CalendarModule:
    def __init__(self, config):
        self.config = config
        self.name = "mirrordash_calendar"
        self.interval = config.get("interval", 300)
        
        # Writable directories
        self.data_dir = config.get("data_dir")
        
        # Translations
        self.translations = config.get("translations", {})
        
        # Event Bus
        self.event_bus = config.get("event_bus")
        
        # Resolve config parameters
        global_cfg = config.get("globals", {})
        self.lang = global_cfg.get("language", "en")
        self.time_format = config.get("time_format") or global_cfg.get("time_format", "24h")
        self.max_events = config.get("max_events", 10)
        self.maximum_days = config.get("maximum_days", 7)
        self.layout = config.get("layout", "list")
        if self.layout not in ("list", "week", "month"):
            self.layout = "list"
        self.show_time = config.get("show_time", True) is not False
        self.recurring = config.get("recurring", "next")
        if self.recurring not in ("next", "all"):
            self.recurring = "next"
        # Resolve calendars config safely
        self.calendars_cfg = []
        raw_calendars = config.get("calendars", [])
        
        if isinstance(raw_calendars, str):
            raw_calendars = raw_calendars.strip()
            if raw_calendars.startswith("[") or raw_calendars.startswith("{"):
                try:
                    import json
                    raw_calendars = json.loads(raw_calendars)
                except Exception:
                    logger.warning("Failed to parse calendars string as JSON")
                    raw_calendars = []
            elif feed_url(raw_calendars).startswith(("http://", "https://")):
                raw_calendars = [{"name": "Calendar", "url": raw_calendars}]
            else:
                logger.warning("Invalid calendars config string: '%s'", raw_calendars)
                raw_calendars = []
                
        if isinstance(raw_calendars, list):
            for cal in raw_calendars:
                if isinstance(cal, str):
                    cal = feed_url(cal)
                    if cal.startswith(("http://", "https://")):
                        self.calendars_cfg.append({
                            "name": "Calendar",
                            "url": cal,
                            "color": "#ffffff",
                            "icon": "calendar"
                        })
                elif isinstance(cal, dict):
                    url = cal.get("url")
                    if url and isinstance(url, str):
                        self.calendars_cfg.append({
                            "name": cal.get("name", "Calendar"),
                            "url": feed_url(url),
                            "color": cal.get("color", "#ffffff"),
                            "icon": cal.get("icon", "calendar")
                        })
        else:
            logger.warning("Calendars config must be a list of sources or a single URL string")

        
        # Timezone
        timezone_name = global_cfg.get("timezone", "Europe/Stockholm")
        try:
            self.tz = ZoneInfo(timezone_name)
            logger.info("CalendarModule timezone set to %s", timezone_name)
        except Exception as e:
            self.tz = ZoneInfo("UTC")
            logger.warning("Invalid timezone '%s': %s. Falling back to UTC.", timezone_name, e)
            
        logger.info("Initializing CalendarModule: language=%s, time_format=%s, max_events=%d, lookahead_days=%d", 
                    self.lang, self.time_format, self.max_events, self.maximum_days)

    def translate(self, key: str, default: str = None) -> str:
        if not hasattr(self, "translations") or not self.translations:
            return default if default is not None else key
        val = self.translations.get(key)
        if val is not None:
            return val
        return default if default is not None else key

    def process_calendar_data(self, ics_data: bytes, cal_cfg: dict, today_date: date, start_dt: datetime, end_dt: datetime,
                              cal_idx: int = 0) -> list[dict] | None:
        """Parse raw ICS data, expand recurring rules, and structure events list; None when it can't be read.

        today_date is the window's first day (today in the list, the grid's first cell otherwise); the
        window runs to end_dt's day. Only the list drops events that have ended."""
        window_days = (end_dt.date() - today_date).days
        if not ics_data:
            return []
            
        try:
            cal = Calendar.from_ical(ics_data)
        except Exception as e:
            logger.error(f"Failed to parse iCalendar data: {e}")
            return None
            
        # Repeating series by UID, from their master VEVENT: (RRULE or None, DTSTART)
        collapse = self.layout == "list" and self.recurring == "next"
        masters, moved_uids = {}, set()
        if collapse:
            for comp in cal.walk("VEVENT"):
                if not comp.get("uid"):
                    continue
                if comp.get("recurrence-id"):
                    moved_uids.add(str(comp.get("uid")))  # a single occurrence that was changed
                elif comp.get("dtstart") and (comp.get("rrule") or comp.get("rdate")):
                    masters[str(comp.get("uid"))] = (comp.get("rrule"), comp["dtstart"].dt)

        events = []
        try:
            # Expand recurring events between start_dt and end_dt
            occurrences = recurring_ical_events.of(cal).between(start_dt, end_dt)
        except Exception as e:
            logger.error(f"Error expanding recurring events: {e}")
            return None
            
        for event in occurrences:
            dtstart = event.get('dtstart')
            dtend = event.get('dtend')
            
            if not dtstart:
                continue
                
            summary = str(event.get('summary', ''))

            # Part of a repeating series? (events without a UID are never collapsed)
            series, rule_text = None, None
            uid = str(event.get('uid', '')) if event.get('uid') else ""
            if collapse and uid and (uid in masters or uid in moved_uids):
                series = (cal_idx, uid)
                rrule, master_start = masters.get(uid, (None, None))
                if rrule:
                    rule_text = describe_rrule(rrule, master_start, self.lang, self.translate)
            
            # Determine start & end datetime objects in self.tz timezone
            ev_start = dtstart.dt
            if dtend:
                ev_end = dtend.dt
            else:
                # If dtend is missing, default to 1 hour after start (or same day for all-day)
                if isinstance(ev_start, datetime):
                    ev_end = ev_start + timedelta(hours=1)
                else:
                    ev_end = ev_start + timedelta(days=1)
                    
            all_day = False
            
            # Convert start and end to datetime.datetime in self.tz
            if isinstance(ev_start, datetime):
                # Timed event
                if ev_start.tzinfo is None:
                    # Naive datetime: assume it is in configured local timezone
                    start_aware = ev_start.replace(tzinfo=self.tz)
                else:
                    start_aware = ev_start.astimezone(self.tz)
                    
                if ev_end.tzinfo is None:
                    end_aware = ev_end.replace(tzinfo=self.tz)
                else:
                    end_aware = ev_end.astimezone(self.tz)
            else:
                # All-day event (represented as datetime.date)
                all_day = True
                start_aware = datetime.combine(ev_start, time.min, tzinfo=self.tz)
                end_aware = datetime.combine(ev_end, time.min, tzinfo=self.tz)
                
            # Filter out events that have already ended
            now_tz = datetime.now(self.tz)
            if self.layout == "list" and end_aware <= now_tz:
                continue
                
            # Find which local dates (in self.tz) this event intersects
            # Local window dates: [today_date, today_date + maximum_days]
            start_local_date = start_aware.date()
            if all_day:
                # All-day event ends at midnight of ev_end. Date range is [ev_start, ev_end)
                end_local_date = ev_end - timedelta(days=1)
            else:
                # For timed events, the date range spans from start to end date.
                # If the end is exactly at midnight, we exclude the end day.
                if end_aware.time() == time.min and end_aware > start_aware:
                    end_local_date = (end_aware - timedelta(days=1)).date()
                else:
                    end_local_date = end_aware.date()
                    
            # Determine if this is a multi-day all-day event
            is_multiday_allday = all_day and (end_local_date > start_local_date)
            
            # Loop through dates in lookahead window and check for intersections
            s_time = start_aware.strftime("%H:%M") if self.time_format == "24h" else start_aware.strftime("%I:%M %p").lstrip('0')
            short_time = self.translate("all_day", "All Day") if all_day else s_time
            for d_idx in range(window_days + 1):
                d = today_date + timedelta(days=d_idx)
                if start_local_date <= d <= end_local_date:
                    if is_multiday_allday:
                        # For multi-day all-day events, only display once on the first active day in the lookahead window
                        first_active_date = max(start_local_date, today_date)
                        if d != first_active_date:
                            continue
                            
                        # Format the end date elegantly
                        end_pattern = "d MMM" if self.lang == "sv" else "MMM d"
                        try:
                            end_str = babel_format_date(end_local_date, format=end_pattern, locale=self.lang)
                        except Exception:
                            end_str = end_local_date.strftime("%b %d")
                            
                        if start_local_date <= today_date:
                            # Currently ongoing
                            now_translation = self.translate("now", "Now")
                            time_str = f"{now_translation} - {end_str}"
                        else:
                            # Future multi-day event
                            try:
                                start_str = babel_format_date(start_local_date, format=end_pattern, locale=self.lang)
                            except Exception:
                                start_str = start_local_date.strftime("%b %d")
                            time_str = f"{start_str} - {end_str}"
                    else:
                        # Format time strings
                        if all_day:
                            time_str = self.translate("all_day", "All Day")
                        else:
                            # Event starts at start_aware, ends at end_aware.
                            # Check if start/end happens on this exact day d
                            e_time = end_aware.strftime("%H:%M") if self.time_format == "24h" else end_aware.strftime("%I:%M %p").lstrip('0')
                            
                            if start_local_date == d and end_local_date == d:
                                time_str = f"{s_time} - {e_time}"
                            elif start_local_date == d:
                                # Starts today, ends tomorrow
                                time_str = f"{s_time} →"
                            elif end_local_date == d:
                                # Started yesterday, ends today
                                time_str = f"→ {e_time}"
                            else:
                                # Ongoing multi-day event
                                time_str = self.translate("all_day", "All Day")
                            
                    events.append({
                        "summary": summary,
                        "start_dt": start_aware,
                        "end_dt": end_aware,
                        "all_day": all_day,
                        "calendar_name": cal_cfg.get("name"),
                        "calendar_color": cal_cfg.get("color", "#ffffff"),
                        "calendar_icon": cal_cfg.get("icon", "calendar"),
                        "date": d,
                        "time_str": time_str,
                        "short_time": short_time,
                        "first_day": start_local_date,
                        "last_day": end_local_date,
                        **({"series": series, "rule_text": rule_text} if series else {}),
                    })
                    
        return events

    @staticmethod
    def collapse_series(events: list[dict]) -> list[dict]:
        """Keep the first (sorted) event of each repeating series and mark it as repeating."""
        seen, kept = set(), []
        for ev in events:
            series = ev.get("series")
            if series is None:
                kept.append(ev)
            elif series not in seen:
                seen.add(series)
                kept.append({**ev, "repeat": True, "repeat_text": ev.get("rule_text")})
        return kept

    def first_week_day(self) -> int:
        """0 = Monday … 6 = Sunday, as the language's calendars start the week (Monday in Swedish)."""
        try:
            return Locale.parse(self.lang).first_week_day
        except Exception:
            return 0

    def grid_window(self, today: date) -> tuple[date, date]:
        """First and last cell of the grid: this week, or the whole weeks that hold this month."""
        fwd = self.first_week_day()
        week_start = lambda d: d - timedelta(days=(d.weekday() - fwd) % 7)  # noqa: E731
        if self.layout == "week":
            start = week_start(today)
            return start, start + timedelta(days=6)
        first = today.replace(day=1)
        last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        return week_start(first), week_start(last) + timedelta(days=6)

    def build_grid(self, events: list[dict], start: date, end: date, today: date) -> list[dict]:
        """Lay events out in weeks of 7 cells: multi-day events as bars in lanes, the rest in their day."""
        cap = DAY_CAP[self.layout]
        singles, bars = {}, {}
        for ev in events:
            if ev["last_day"] > ev["first_day"]:
                # A timed event over several days comes once per day; one bar is enough
                bars.setdefault((ev["summary"], ev["start_dt"], ev["calendar_name"]), ev)
            else:
                singles.setdefault(ev["date"], []).append(ev)
        bars = sorted(bars.values(), key=lambda b: (b["first_day"], b["first_day"] - b["last_day"], b["summary"]))

        weeks = []
        for w in range(((end - start).days + 1) // 7):
            ws = start + timedelta(days=7 * w)
            we = ws + timedelta(days=6)
            lanes = []  # greedy: a bar goes in the first lane whose last bar ended before it starts
            for ev in bars:
                if ev["last_day"] < ws or ev["first_day"] > we:
                    continue
                c0, c1 = max(0, (ev["first_day"] - ws).days), min(6, (ev["last_day"] - ws).days)
                lane = next((lane for lane in lanes if lane["end"] < c0), None)
                if lane is None:
                    lane = {"end": -1, "bars": []}
                    lanes.append(lane)
                lane["end"] = c1
                lane["bars"].append({"ev": ev, "col": c0 + 1, "span": c1 - c0 + 1,
                                     "past": ws + timedelta(days=c1) < today})
            used, hidden = [0] * 7, [0] * 7
            for i, lane in enumerate(lanes):
                for bar in lane["bars"]:
                    for c in range(bar["col"] - 1, bar["col"] - 1 + bar["span"]):
                        (used if i < cap else hidden)[c] += 1
            days = []
            for i in range(7):
                d = ws + timedelta(days=i)
                evs = singles.get(d, [])
                room = cap - used[i]
                shown = evs if len(evs) <= room and not hidden[i] else evs[:max(0, room - 1)]
                days.append({"date": d, "num": d.day, "is_today": d == today, "is_past": d < today,
                             "in_month": self.layout == "week" or d.month == today.month,
                             "events": shown, "more": len(evs) - len(shown) + hidden[i]})
            weeks.append({"days": days, "lanes": [lane["bars"] for lane in lanes[:cap]]})
        return weeks

    def calendar_problem(self, answer: tuple, events: list[dict] | None) -> str | None:
        """What is wrong with a calendar, in words for the card; None when it is fine.

        answer is what self.fetch gave; events is None when its data couldn't be read."""
        data, error = answer
        fetched_at = getattr(answer, "fetched_at", None)
        stale = fetched_at is not None and datetime.now() - fetched_at > STALE_AFTER
        if error and (data is None or stale):
            return self.translate("calendar_not_fetched", "could not be fetched")
        if b"BEGIN:VCALENDAR" not in (data or b"").upper():  # a web page, such as Google's embed link
            return self.translate("calendar_wrong_address", "the address is not a calendar")
        if events is None:
            return self.translate("calendar_not_readable", "could not be read")
        return None

    async def render(self) -> str:
        """Fetch feeds, parse occurrences, group, and render; the mirror shows it every interval."""
        # 1. Fetch all feeds in parallel; a feed that is down gives its last answer, or nothing
        answers = await asyncio.gather(*(self.fetch(cal.get("url")) for cal in self.calendars_cfg))

        # 2. Process all events
        now_tz = datetime.now(self.tz)
        today_date = now_tz.date()

        # The list: today .. today + maximum_days; the grid: whole weeks around today or this month
        if self.layout == "list":
            first_day, last_day = today_date, today_date + timedelta(days=self.maximum_days)
        else:
            first_day, last_day = self.grid_window(today_date)
        window_start = datetime.combine(first_day, time.min, tzinfo=self.tz)
        window_end = datetime.combine(last_day, time.max, tzinfo=self.tz)

        all_events, problems = [], []
        for idx, (cal_cfg, answer) in enumerate(zip(self.calendars_cfg, answers, strict=True)):
            cal_events = self.process_calendar_data(
                answer[0] or b"",
                cal_cfg,
                first_day,
                window_start,
                window_end,
                idx
            )
            all_events.extend(cal_events or [])
            problem = self.calendar_problem(answer, cal_events)
            if problem:
                name = cal_cfg.get("name") or "Calendar"
                problems.append(f"{name}: {problem}")
                logger.warning("Calendar '%s': %s", name, problem)  # never the address: it can hold a key

        # 3. Sort events
        # Rule: Sort by local event date, then all-day events first, then start time, then title
        # To sort all-day first, we map all_day to 0, timed to 1.
        all_events.sort(key=lambda x: (
            x["date"],
            0 if x["all_day"] else 1,
            x["start_dt"],
            x["summary"]
        ))
        
        if self.layout != "list":
            fwd = self.first_week_day()
            names = get_day_names("abbreviated", locale=self.lang)
            if self.layout == "week":
                week_no = (first_day + timedelta(days=3)).isocalendar().week
                title = f"{self.translate('week', 'Week')} {week_no}"
            else:
                title = babel_format_date(today_date, format="LLLL y", locale=self.lang)
            return self.render_template(
                "widget.html",
                layout=self.layout,
                title=title,
                show_time=self.show_time,
                weekdays=[names[(fwd + i) % 7] for i in range(7)],
                weeks=self.build_grid(all_events, first_day, last_day, today_date),
                problems=problems,
            )

        # 4. Show each repeating series once, at its next time; then limit to max_events
        if self.recurring == "next":
            all_events = self.collapse_series(all_events)
        display_events = all_events[:self.max_events]
        
        # 5. Group by local date
        grouped_events = []
        current_date = None
        current_group = None
        
        for ev in display_events:
            ev_date = ev["date"]
            if ev_date != current_date:
                current_date = ev_date
                
                # Determine day label
                diff_days = (ev_date - today_date).days
                if diff_days == 0:
                    day_label = self.translate("today", "Today").upper()
                elif diff_days == 1:
                    day_label = self.translate("tomorrow", "Tomorrow").upper()
                else:
                    day_label = format_date(ev_date, self.lang)
                    
                current_group = {
                    "day_label": day_label,
                    "events": []
                }
                grouped_events.append(current_group)
                
            current_group["events"].append(ev)
            
        # 6. Render dynamic HTML using Jinja2 template
        html = self.render_template(
            "widget.html",
            layout="list",
            grouped_events=grouped_events,
            show_time=self.show_time,
            problems=problems,
            all_failed=bool(problems) and len(problems) == len(self.calendars_cfg),
        )
        logger.info(f"Rendering {self.name} with {len(display_events)} upcoming events")
        return html
