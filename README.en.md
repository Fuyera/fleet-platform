# Fleet Platform · Singapore Fleet Operations

**English** · [简体中文 — 杭州](README.md)　|　[Open the Singapore demo](https://fleet.fuyera.com/) · [Quick start](#quick-start) · [Architecture](#architecture) · [Performance](#performance) · [Contact](#contact)

![Animated tour of Fleet Operations: a cargo temperature alert is opened, the timeline is dragged to replay the truck's trip, then a terminal goes offline and its buffered track is recovered as an orange dashed line](docs/en/fleet-tour.gif)

**19-second tour** (simulated data) · [Full-size GIF](docs/en/demo.gif)

*Open a cargo temperature alert, drag the timeline to replay the truck's trip, then watch a terminal go offline and recover its track.*

A refrigerated truck reports a temperature excursion. Was it moving, waiting at a depot or recovering from a lost connection? Fleet Operations lets a dispatcher open the alert, inspect the vehicle’s speed and location, check a geofence visit and replay the trip.

The project includes **36 simulated JT/T 808 terminals, four fleets and seven geofences**. Each terminal opens a TCP connection, registers, authenticates and sends binary location reports. The application processes them through the same gateway, rules engine, database and web interface that you can inspect in this repository. All drivers, vehicles, identifiers and business activity are fictional.

![Singapore live map with a searchable fleet list on the left, vehicle markers across the city, an activity timeline and pending alerts on the right](docs/en/monitor.png)

*The Singapore desktop demo shows 15 vehicles moving at the time of capture. The other vehicles are idling or parked. All screenshots in this guide come from the English application using local Singapore map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).*

## Explore the fleet

Open the [Singapore demo](https://fleet.fuyera.com/) and choose **Enter demo** with the prefilled guest details. The public site is read-only. To send a message, trigger an incident or edit a geofence, run the [local demo](#quick-start) and choose **Administrator**.

| Question | What to do | What to look for |
| --- | --- | --- |
| Where was the vehicle a few minutes ago? | Select a moving vehicle on **Live map**, drag the timeline, then try **Replay**, **Pause** and **Go live**. | The marker, timestamp and speed follow the selected moment. Live updates resume when you leave replay. |
| Can a dispatcher investigate an incident? | Locally, select a moving vehicle and choose **Simulated data → Driver fatigue**. Open the alert, send a driver message and record the outcome. | Review speed around the event and the terminal acknowledgement. The simulator acknowledges the message without playing audio. |
| What happens in a tunnel? | Locally, select **Go offline for 45 seconds, then sync**. | The terminal appears offline after roughly 30 seconds of silence. On reconnection, an orange dashed segment identifies the recovered track. |
| Has a delivery left the depot? | Open **Geofences**, select a delivery hub and compare its visits with the vehicle’s timeline. | Check vehicles currently inside, recent departures and dwell times. |
| Can one dispatcher see every fleet? | Sign out locally and choose **Dispatcher**. | The sample dispatcher has two fleets. Map data, alerts, reports, exports and live events follow that scope. |

Driving scenarios require a speed above 3 km/h. With no vehicle selected, the simulator chooses a moving one. **Auto tour** provides a hands-free overview.

## A dispatcher’s workflow

### Investigate alerts

Filter **Alerts** by date, status, severity, type, fleet, plate, driver or road. Select an incident to inspect its location and the speed trace before and after it. Authorized users can review alerts individually or in batches, record a decision and export CSV data.

![English alert queue with Singapore roads, severity, driver, speed and pending status. The table includes zone speeding and a cargo temperature alert.](docs/en/events.png)

*The queue brings together platform rules and terminal events. For example, the platform can compare a vehicle’s speed with a zone limit, while a driver monitoring device can report fatigue directly.*

### Check depot visits

A geofence can be a circle or a polygon. Choose which fleets it covers, whether to report entry and exit, and whether a local speed limit applies. A transition takes two consecutive valid fixes on the other side of the boundary. This reduces repeated arrivals when a vehicle is stationary near the edge.

![East Delivery Hub geofence on the Singapore map with its circular boundary, arrival count, median dwell time and recent departures](docs/en/geofence.png)

*East Delivery Hub has no vehicles inside at this moment. The right panel still lists vehicles that left earlier. This makes it possible to distinguish an empty depot from a depot with no activity.*

Changing a name or severity preserves visits. Changing a boundary recalculates visits from the current day’s track. Disabling the zone closes open visits.

### Compare trips and replay a route

Use **Trips → By vehicle** to compare distance, driving time, trip count, top speed and alerts. Select **Trip details** to inspect one leg. Open the same vehicle on **Live map** for a time-based replay.

![Singapore trip report comparing fleet vehicles by distance, driver, fleet, active days, trips, driving time, top speed and alerts](docs/en/trips.png)

*The 5,141 km total is a snapshot of simulated activity for that day. It changes as the fleet moves and when the demo resets.*

![A short Singapore trip for CC-1245 with a blue route, endpoint markers, time, distance, duration and top speed](docs/en/route.png)

*CC-1245 left Ubi Road 1 at 14:33. The latest point is on MacPherson Road one minute later. Use the replay timeline to inspect the intervening movement.*

### Review safety and fleet records

The **Safety** page compares events per 100 km, event categories and activity by hour and weekday. It also computes driver scores. Distance matters when comparing fleets. Ten incidents over 2,000 km give 0.5 incidents per 100 km, while ten over 500 km give 2.

![English safety dashboard with a seven-day chart of events per 100 km, an event-type breakdown and an hourly heat map](docs/en/safety.png)

**Fleet** holds vehicle and driver records, terminal identifiers, inspection dates, insurance, licence renewals and service intervals. It supports bulk import and registration of previously unknown terminals. Disabled vehicles leave the live view and cannot receive new commands. Their historical incidents remain available. Administrators can configure rules, accounts, integrations, audit history and data retention under **Settings**.

## Quick start

Install Python 3.11 or later and [uv](https://docs.astral.sh/uv/). Use a modern browser with WebGL support. The first run downloads Python dependencies. The Singapore road graph, map layers, fonts and browser libraries ship with the checkout. You can run the local demo without a map API key or an npm build.

```bash
git clone https://github.com/Fuyera/fleet-platform.git
cd fleet-platform
uv run --locked --no-dev python start_english.py
```

Wait for **Ready**, then visit [http://127.0.0.1:8609](http://127.0.0.1:8609/). Choose **Administrator**, **Dispatcher** or **Guest**. Stop the process with `Ctrl+C`.

| Instance | Local HTTP / terminal TCP | Database |
| --- | --- | --- |
| Singapore demo, `python start_english.py` | 8609 / 7609 | `data/demo-en.db` |
| Hangzhou demo, `python -m demo.run` | 8608 / 7608 | `data/demo-v2.db` |
| Empty English instance, command below | 8610 / 7610 as configured below | `data/viot-en.db` |

**Each successful demo start rebuilds that demo’s database.** The two demos have separate cookies and data files and can run side by side. Startup checks port availability and refuses to replace an existing unmarked database. If a port is busy, check whether your previous instance is still running.

For a persistent English instance with no simulated fleet, run this command in a POSIX shell. Open [port 8610](http://127.0.0.1:8610/) and create the first administrator. Both listeners default to loopback.

```bash
VIOT_LANG=en VIOT_HTTP_PORT=8610 VIOT_TCP_PORT=7610 uv run --locked --no-dev python -m viot.app
```

`VIOT_DB` selects the persistent database. `VIOT_DEMO_DB` selects a disposable demo database. Give each instance its own file.

## Architecture

An asynchronous TCP gateway and a FastAPI application share one Python process. Terminals speak binary JT/T 808. Browsers query snapshots and reports over HTTP, then subscribe to server-sent events (SSE). SQLite stores positions, current vehicle state, alerts, visits, trip summaries and outgoing notifications.

```mermaid
flowchart TD
    A["36 simulated terminals"] <-->|"TCP · JT/T 808"| B["Async gateway and codec"]
    B <--> C["Hub · positions, commands, events"]
    C --> D["Rules and geofences"]
    C --> E[("SQLite · WAL")]
    D --> E
    E --> F["Trip summaries and safety metrics"]
    E --> G["Webhook outbox"]
    G -->|"Signed HTTP"| H["External receiver"]
    F --> I["FastAPI"]
    C <--> I
    I <-->|"HTTP queries and actions"| J["Browser · MapLibre"]
    I -->|"SSE updates"| J
```

### How a report reaches the map

1. **Connect.** Each [simulated terminal](demo/run.py) registers with `0x0100`, receives `0x8100` and authenticates with `0x0102`. The [gateway](viot/gateway.py) handles sessions, timeouts, fragment reassembly and acknowledgements. The [codec](viot/jt808.py) understands both 2013 and 2019 headers. Simulated terminals use the 2019 format.
2. **Decode and deduplicate.** A single location uses `0x0200`. Batch reports use `0x0704`. After reconnecting, the simulator sends up to 20 cached points at a time, dropping them from its buffer only after acknowledgement. [Hub](viot/hub.py) recognizes repeated report bodies from the same vehicle with a valid terminal time. Different observations in the same second are preserved.
3. **Update state.** Current fixes update the vehicle and run the rules. Late points fill in the history without moving the live marker backwards or replaying live geofence transitions. Recorded safety events arriving late remain marked as such. When a fix is invalid, the display retains the last valid coordinates.
4. **Notify listeners.** The [SSE endpoint](viot/app.py) keeps the newest pending position for each vehicle and queues alerts individually. A slow client reconnects and refreshes its snapshot if its queue fills. The service saves the alert and its outgoing notification in the same transaction. A [background sender](viot/push.py) handles delivery.
5. **Confirm commands.** `0x8300` delivers a text message. A location query (`0x8201`) is complete only when the matching `0x0201` location reply arrives. The vehicle diagnostics view helps distinguish communications failures from missing fixes.

### How the Singapore map works

The [fleet model](demo/world.py) runs East Delivery (11 vehicles), West Delivery (9), Cold Chain (8) and Shuttle Services (8). The fleets have different schedules, stop durations and vehicle models. Electric vehicles report charge levels and refrigerated trucks report cargo temperature.

The simulator uses a directed [Singapore road graph](demo/graph-sg.json). A* search weighs segment length, nominal speed and an intersection penalty. A route cache avoids recalculating common journeys between the same endpoints. The browser uses [MapLibre](web/js/map.js) to render five local layers — roads, water, green space, buildings and place names. Some building heights are estimated. This is a city simulation for fleet demonstrations, unsuitable for navigation.

To regenerate the Singapore assets, start from a [BBBike Singapore extract](https://download.bbbike.org/osm/bbbike/Singapore/) and review [the conversion script](demo/singapore.py). The optional dependencies are only needed for this operation. It replaces the generated graph and map layers in your checkout.

```bash
uv run --with osmium --with shapely python -m demo.singapore /path/to/Singapore.osm.pbf
```

The Chinese hosted instance uses a separate browser-side Tianditu route projection. The Singapore profile uses its own graph and layers and has no dependency on that service.

### How to read the reports

| Metric | Calculation |
| --- | --- |
| Reporting day and trip boundaries | Singapore time (UTC+8). Trips split at midnight, after a five-minute stop or after a ten-minute gap in reports. Movements under 0.3 km are excluded from trips. |
| Trip report | Sum elapsed time across individual trips, including short stops. Distance uses the first and last odometer readings of each trip, falling back to distances between fixes if a reading is missing. |
| Daily operating totals | Count distinct minutes with a valid fix above 3 km/h. Daily distance is the highest odometer reading minus the lowest. Odometer resets are not automatically detected. |
| Late reports and retention | Backfill marks the affected vehicle and day for recalculation. Persistent instances keep raw positions for 90 days by default. Trips and alerts are stored separately. |
| Safety and driver attribution | Recorded totals retain false alarms. Rates, hourly distribution and scores exclude them. Driver attribution uses the incident record. On a shared driving day, only mileage supported by archived trips is assigned to an individual. |

See [rules.py](viot/rules.py), [trips.py](viot/trips.py), [stats.py](viot/stats.py) and [db.py](viot/db.py) for the underlying calculations.

## Integrations

On a local instance, use **Settings → Integrations** as an administrator to issue a read-only API key. Limit its fleet access as needed. Supply the key through the local `VIOT_API_KEY` environment variable. These examples use the Singapore demo.

```bash
base=http://127.0.0.1:8609
curl -fsS -H "Authorization: Bearer $VIOT_API_KEY" "$base/api/overview"
curl -N -H "Authorization: Bearer $VIOT_API_KEY" "$base/api/stream"
```

| GET endpoint | Usage |
| --- | --- |
| `/api/overview` | Read current fleet state. Pick a vehicle ID from `vehicles`. |
| `/api/vehicles/{vid}/track` | Supply `start` and `end` as Unix milliseconds. The default limit is 20,000 points. Narrow the window if `truncated` is true. |
| `/api/vehicles/{vid}/diagnosis` | Inspect a vehicle’s status and diagnostics. |
| `/api/events` and `/api/trips` | Supply dates in `YYYY-MM-DD` format. Use `/api/events.csv` or `/api/trips.csv` for CSV. |
| `/api/zones` and `/api/zones/{zid}/visits` | List geofences and inspect arrivals and departures. |
| `/api/stream` | Keep an SSE connection open for vehicle and incident updates within the permitted fleets. |

**Webhook delivery.** The sender includes Unix seconds in `X-Viot-Time`. Compute HMAC-SHA256 with the subscription secret over the timestamp bytes, a newline and the unmodified body. Compare the hexadecimal digest with `X-Viot-Sign`. Deduplicate by alert `id` and return a 2xx response on success. Retry delays are 10 seconds, 1 minute, 5 minutes, 30 minutes and 2 hours. A critical-only subscription may receive the original ID when a warning first escalates to critical.

## Performance

The simulator advances in two-second steps. The following benchmark measures how quickly the application processes prepared reports and reads a complete track. It uses temporary databases and never connects to either hosted site.

| Measurement | Local result |
| --- | ---: |
| 36 vehicles × 500 positions per run | 18,000 persisted reports |
| Alerts generated per run across seven circular geofences | 525 |
| Median sequential throughput across three runs | **21,510 reports/s** |
| Median latency across 300 warm-cache queries returning 500 points each | **0.343 ms** |
| P95 latency for those queries | **0.373 ms** |

The test ran on Darwin 27.3.0, ARM64, Python 3.12.14 and SQLite 3.53.1 with WAL and `synchronous=NORMAL`. Each run used a fresh database and committed each report separately. Timings cover frame decoding, location parsing, duplicate checks, current state updates, default rules and geofence evaluation. Track queries include conversion to Python dictionaries. See the [raw measurements](docs/benchmark.json) and [benchmark code](tools/benchmark.py).

```bash
uv run --locked --no-dev python tools/benchmark.py
```

**What the numbers mean.** This is sequential processing in one process. The measurement excludes TCP, authentication, HTTP serialization, SSE delivery, mapping and browser rendering. The gateway’s 5,000-session guard is a configured ceiling. Sizing a deployment requires a separate test with the intended hardware, reporting cadence, query mix and reconnection patterns.

## Docker and tests

The two hosted demos share one codebase and one versioned image. Separate profiles supply the map inputs, language and resource settings. Each site has its own container, sessions and database. Public demo data resets at 04:10 UTC+8, on container restart or when less than 48 MiB remains on the temporary data volume. Sign in again after a reset.

```bash
python3 deploy/build.py --unified
```

This writes an archive and SHA-256 checksum. See the [Docker build and site input guide](deploy/PACKAGING.md) for image construction, profile examples, map mounts and reverse proxy requirements. The repository excludes live credentials, certificates and running databases.

The [test suite](tests/) covers protocol framing, terminals, permission checks, reports, geofences, delayed uploads, replay boundaries and package isolation. Python integration tests need loopback sockets. Browser logic tests use the built-in Node.js test runner.

```bash
uv run --locked pytest -q
node --test tests/*.mjs
uv run --locked ruff check .
uv run --locked ruff format --check .
```

## Scope and licensing

This project is intended for demonstrations, protocol learning and integration prototypes. It has not been validated with physical vehicle terminals. Video streaming (JT/T 1078), upstream regulatory integration (JT/T 809) and multi-host failover are outside the current implementation. Before connecting equipment, check its authentication, temperature, battery and driver-assistance fields against the vendor specification.

Some feature ideas were inspired by [vehicle-hub](https://github.com/xiaowu-iot/vehicle-hub). The implementation, simulated fleet, test messages and interface were developed independently.

Original software is released under the [Apache License 2.0](LICENSE). Map databases, MapLibre, fonts and brand assets have distinct terms. See [third-party notices](THIRD_PARTY_NOTICES.md).

## Contact

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/en/fuyera-reverse.svg">
  <img src="docs/en/fuyera.svg" width="164" alt="Fuyera">
</picture>

**Fuyera Intelligence Limited**

For device integration, fleet software or private deployment enquiries, send us your terminal model, protocol version, fleet size and reporting interval. These details help us assess compatibility and suggest a pilot.

[WhatsApp +852 6580 5266](https://wa.me/85265805266) · [hello@fuyera.com](mailto:hello@fuyera.com) · [fuyera.com](https://fuyera.com/)

[LinkedIn · Fu Ye, founder](https://www.linkedin.com/in/ye-fu-408380418) · [Facebook](https://www.facebook.com/FuyeraAI) · [YouTube](https://www.youtube.com/@FuyeraAI) · [X](https://x.com/FuyeraAI)

<a href="https://wa.me/85265805266"><img src="docs/en/whatsapp.png" width="148" alt="Scan to contact Fuyera on WhatsApp"></a>
