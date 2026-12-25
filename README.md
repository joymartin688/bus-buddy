# Bus Buddy prototype

A phone-style bus tracker with its own backend: accounts, live buses, arrival times, alerts, a journey planner and a driver mode.

## Start it on a Mac

1. Unzip `bus-buddy.zip`.
2. Open **Terminal** (press Command+Space, type `Terminal`, press Return).
3. Type `python3` and a space, drag the file `server.py` from the unzipped folder into the Terminal window, then press Return.
4. Your browser opens Bus Buddy at `http://localhost:8000`. Keep the Terminal window open while you use it. Press Control+C to stop.

If the Mac offers to install "command line developer tools", accept, wait for it to finish, and do step 3 again. That installs Python. If it asks whether Terminal may open files in Downloads, choose Allow.

On Windows: install Python from python.org, then run `python server.py` in the folder.

The street map needs internet. Everything else works without it.

## Show it in five minutes

1. **Track:** pick a stop, tap a bus. See the countdown, delay and crowd level.
2. **Plan:** choose From and To, open an option, tap **Set alerts for this journey**.
3. **Me:** set the demo clock to **30x**. The arrival alert, "Your bus is here" and the full-screen "Get off" alert follow.
4. Set the clock back to **Real time**. In a private window, log in with the **Driver** button and start a trip.
5. In the first window, open that bus and tap **Tell me if this bus is delayed**. In the driver window, report a breakdown. The rider is told within a few seconds.

| Demo account | Email | Password |
|---|---|---|
| Rider | rider@demo.bus | busbuddy123 |
| Driver | driver@demo.bus | busbuddy123 |

New driver accounts need the driver code `TRANSIT`.

## Bright or dark

Bus Buddy opens in the bright look. To switch, open **Me** and pick **Bright** or **Dark** under Look.

## Use it on a phone

Add ` --phone` after `server.py` in step 3. Terminal then shows an `https://` address to open on a phone that uses the same Wi-Fi. The phone warns about the certificate because your computer made it; choose to continue. A driver can then share the phone's real GPS. Use this only on a network you trust, because the demo passwords are public.

## Features, sorted by the slides

| Group in the slides | Feature | Where it is |
|---|---|---|
| Final selection | Live Bus Tracking | Track, and the page of each bus |
| Final selection | Estimated Arrival Time | Every stop on every bus |
| Final selection | Delay Notifications | "Tell me if this bus is delayed", driver reports |
| Wow | Custom Arrival Alerts | The 2, 5, 10, 15 and 20 min circles |
| Now | Route Finder | Plan |
| Now | Nearby Bus Stops | Nearby |
| Now | Bus Arrival Countdown | The large minutes |
| Now | Smart Stop Reminder | "Remind me to get off" |
| How | Traffic-Based ETA | Times stretch at busy hours |
| How | Crowd Level Indicator | Estimate, replaced by rider reports |
| How | Alternative Bus Suggestions | Shown when a bus is late or very full |
| How | Smart Journey Planner | Up to two changes, with when to leave home |

Also included: driver mode (the driver in the personas), SOS, trip rating, log in and register.

## What is real and what is not

- **Real:** the server, database, accounts, alerts, reports, ratings, planner, and GPS when a driver shares it.
- **Made up for the prototype:** the timetable, bus movement, traffic pattern and crowd estimates. Buses run all night so a demo always works. B1 to B7 are not official route numbers.
- Alerts reach you while Bus Buddy is open in a browser. A closed app would need a push service.
- SOS opens the phone's dialler or a text message. It never contacts anyone by itself.

## Files

| File | What it does |
|---|---|
| `server.py` | Web server, accounts, alerts, driver mode |
| `transit.py` | Stops, lines, timetable, bus positions, arrival times, planner. Edit `STOPS` and `LINES` here |
| `public/` | The app you see |
| `tests.py` | Checks for the backend: `python3 tests.py` |
| `data/busbuddy.db` | Created on first start. Delete it to start fresh |

Forgot a password: `python3 server.py --reset-password someone@example.com`

Map © OpenStreetMap contributors, road shapes from OSRM. Leaflet and the Space Grotesk font are included with their licences.
