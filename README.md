# mirrordash-calendar

Detailed calendar module showing upcoming events for MirrorDash.

## Features
- Supports standard iCalendar (`.ics`) subscriptions from Google Calendar, Apple iCloud, Microsoft Outlook, etc.
- Async parallel fetching of multiple calendars with caching.
- Dynamic color swatches and customizable vector icons for events.
- Recurring events in the list view are shown once, at their next time, with how often they repeat (for example "every day"). The **Recurring events** setting chooses **Next only** or **All** (every time gets its own row).
- Three looks (the **Look** setting, key `layout`; it was `view`, so a saved value falls back to List): **List**, the next events day by day; **Week**, this week Monday to Sunday with times; **Month**, this month as a grid with events over several days as bars and "+N" when a day is full. Want two views? Add the module twice.

## Installation

On the mirror's admin page, open **Modules**: the module is in the list, install it with one click.
Or paste `git+https://github.com/Menturan/mirrordash-calendar.git` under **Modules → Add modules → Install from a Git URL or folder**.

Developing it: `uv run pytest` runs its tests, and `uvx mirrordash-sdk validate .` checks it.

## Screenshot

![Calendar Widget Screenshot](screenshot.png)

The week view:

![Calendar week view](screenshot-week.png)

The month view:

![Calendar month view](screenshot-month.png)

## Troubleshooting

### Calendar events are not showing up
*   The bottom of the card names each calendar that could not be fetched or read. After a short network failure the calendar shows its last events instead, and is named when they are more than a day old.
*   Verify that your calendar URL is public and ends with `.ics`. 
*   Google Calendar private links must be the "Secret address in iCal format" found in your Google Calendar settings. The embed link (`calendar.google.com/calendar/embed…`) is a web page and does not work.

## License
[MIT](LICENSE)
