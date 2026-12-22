# Tripsy for Home Assistant

Brings your [Tripsy](https://tripsy.app) itinerary into Home Assistant as a calendar and a few sensors, so automations can react to travel: turn on vacation mode while you're away, or get a reminder on the morning of a flight.

> Unofficial. This project is not affiliated with or endorsed by Tripsy.

## What you get

| Entity | State | Useful attributes |
| --- | --- | --- |
| `calendar.tripsy_itinerary` | On during an event | Trips (all-day), flights and other legs, stays, activities |
| `binary_sensor.tripsy_traveling` | On from leaving on a trip until getting back | |
| `binary_sensor.tripsy_departure_today` | On if a leg departs today | |
| `sensor.tripsy_current_trip` | Trip name | `start_date`, `end_date`, `timezone` |
| `sensor.tripsy_next_trip` | Trip name | `start_date`, `end_date`, `timezone` |
| `sensor.tripsy_next_departure` | Departure time | `name`, `type`, `number`, `carrier`, `origin`, `destination`, `terminal`, `gate`, `seat`, `local_time`, `arrival`, `trip` |
| `sensor.tripsy_next_arrival` | Arrival time | `name`, `type`, `number`, `carrier`, `origin`, `destination`, `terminal`, `gate`, `local_time`, `trip` |
| `sensor.tripsy_current_stay` | Hotel or rental name | `check_in`, `check_out`, `address`, `trip` |
| `sensor.tripsy_home_departure` | When the leg out departs | as for `next_departure` |
| `sensor.tripsy_home_arrival` | When the leg home arrives | as for `next_arrival` |

**Traveling, home departure and home arrival.** These follow your legs on a trip's first and last days, so an errand on the morning of an evening flight doesn't count as traveling.

- The leg out is the first leg departing on, or up to two days before, the trip's first day. `traveling` turns on when it departs, or at midnight starting the first day if there is none, as on a road trip.
- The leg home is the last leg arriving on, or up to two days after, the trip's last day, such as a red-eye. `traveling` turns off when it arrives, or at midnight after the last day if there is none.
- Trips that overlap or touch, such as one that ends by flying on to the next, count as one stretch of traveling: the leg out is the first trip's and the leg home the last trip's.
- `home_departure` is when the leg out of the next stretch still to start departs. `home_arrival` is when the leg home of the next stretch still to end arrives. Both move with delays, and each is unknown when that stretch has no such leg, such as when only the way there is logged.
- On a trip shared with someone, only your own legs count. A leg assigned to guests in the Tripsy app is theirs, whoever logged it, so when one of you logs a flight for both, assign it to both. An unassigned leg is whoever logged it, and when you have none of your own on a trip, the unassigned legs count.
- A trip shared with you that Tripsy says you aren't travelling on, such as one you were invited to follow, doesn't count. Trips still show in the calendar and as the current or next trip.

"Today" means the local day in Home Assistant's time zone. The calendar shows every dated trip. Legs, stays and activities appear for trips that overlap the period from two days ago to 60 days ahead, and for up to a week after it ends, any trip with a leg or stay still under way.

## Installation

1. In HACS, add this repository as a custom repository of type **Integration**.
2. Install **Tripsy** and restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → Tripsy** and sign in on Tripsy's page.

There are no client IDs or API keys to set up. On the first sign-in, your Home Assistant registers its own OAuth client with Tripsy, using Tripsy's open client registration.

## How it works

- **Read-only.** The integration never changes your trips.
- **Polling.** Tripsy has no push updates, so the integration polls:
  - every 5 minutes from 24 hours before a departure until arrival, for at most two days after departure
  - every 30 minutes while a trip is in range
  - hourly otherwise

  States such as "next departure" also move on by themselves between polls.
- **Partial failures.** If part of a trip, such as its activities, fails to update, its last details stay for up to 6 hours and are then left out until Tripsy sends them again. If Tripsy says they're gone or no longer shared with you, they're left out right away. The log says which part failed and why, without quoting your data.
- **Privacy.** Reservation codes are never exposed as attributes. Diagnostics downloads keep only IDs, dates and times, time zones and types; tokens, names, places, notes, prices and every other detail are removed.
- **Who can see it.** Entity states and attributes, such as your seat, hotel address and trip descriptions in the calendar, are visible to every Home Assistant user and kept in history by the recorder. If that matters to you, exclude the Tripsy entities from the recorder.

## Limitations

- Tripsy's API has no live flight status, so gate and terminal are whatever is saved in Tripsy.
- Trips without dates don't appear.
- Shared trips appear whether or not you are travelling on them. Their names and descriptions are written by whoever shares them, and reach anything that reads the calendar, including Assist and LLM-based conversation agents. Only accept shared trips from people you trust, or don't expose the calendar to an agent.

## Development

```bash
uv sync
uv run pytest
uv run ruff check . && uv run mypy custom_components tests
```

To try unreleased aiotripsy changes from a checkout next to this one, run `uv run --with-editable ../aiotripsy pytest`.

The API client lives in [aiotripsy](https://github.com/kuruoujou/aiotripsy).
