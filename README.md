# Smart Campus Surveillance Dashboard

A real-time campus security monitor. Sensor nodes publish events over MQTT, a Flask backend stores them in SQLite, and a web dashboard shows threats on a campus map with a heatmap, analytics, anomaly detection and an intrusion replay.

## Features

- **Live ingestion**: subscribes to an MQTT topic, validates each message and stores it in SQLite. Malformed messages are logged and ignored. The client reconnects and re-subscribes automatically.
- **Campus map**: events are plotted on `static/campus_map.jpg` using coordinates for 61 named zones (hostels, academic blocks, canteens, gates, etc.). Positions are percentage-based, so markers stay aligned at any screen size.
- **Threat markers**: the 50 most recent events, coloured by level (`HIGH` red and blinking, `MEDIUM` orange, `LOW` green).
- **Heatmap**: per-zone event totals drawn as translucent circles scaled by relative activity.
- **Anomaly detection**: a zone is flagged (purple pulse) when it has at least 3 events in the last 10 minutes *and* those are more than 30% of its all-time events.
- **Analytics**: bar chart (Chart.js) and list of the top 5 zones by event count.
- **Intrusion replay**: animates a marker through the recent events, oldest to newest.
- **Alert banner**: shown when a `HIGH` event arrived within the last 60 seconds.
- **Evidence images**: each `HIGH` event is assigned one of the sample images in `images/`, shown as a clickable thumbnail in the events table.
- **Auto-refresh**: the dashboard reloads every 5 seconds (paused during a replay).

## Project structure

```
.
├── app.py                    # Flask app, MQTT subscriber, SQLite, anomaly logic
├── templates/dashboard.html  # Dashboard UI
├── static/campus_map.jpg     # Campus map background (1503x641)
├── images/                   # Sample intruder images served at /evidence/<file>
├── requirements.txt          # Flask, gunicorn, paho-mqtt
├── Procfile                  # gunicorn start command for PaaS hosts
└── .python-version           # Python 3.11.9
```

## Getting started

Requires Python 3.11+.

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Open <http://localhost:10000>. The SQLite database (`security_events.db`) is created on first run.

### Send a test event

No hardware needed. With [Mosquitto](https://mosquitto.org/) installed:

```bash
mosquitto_pub -h broker.hivemq.com -t ssn/campus/security \
  -m '{"zone":"Library","motion":1,"light":300,"distance":30.5,"sound":1,"threat":90,"level":"HIGH"}'
```

Or with Python (paho-mqtt is already installed):

```bash
python - <<'EOF'
import json, paho.mqtt.publish as publish
publish.single("ssn/campus/security", json.dumps({
    "zone": "Library", "motion": 1, "light": 300, "distance": 30.5,
    "sound": 1, "threat": 90, "level": "HIGH"}), hostname="broker.hivemq.com")
EOF
```

Publish a few events for the same zone within 10 minutes to see the anomaly marker.

## MQTT message format

Topic: `ssn/campus/security` (default). Payload: a JSON object with all of these fields:

| Field      | Type    | Description                                          |
|------------|---------|------------------------------------------------------|
| `zone`     | string  | Must match a key in `ZONE_COORDS` (`app.py`) to appear on the map |
| `motion`   | integer | Motion sensor reading                                |
| `light`    | integer | Light sensor reading                                 |
| `distance` | number  | Distance sensor reading                              |
| `sound`    | integer | Sound sensor reading                                 |
| `threat`   | integer | Computed threat score                                |
| `level`    | string  | `LOW`, `MEDIUM` or `HIGH` (case-insensitive)         |

Messages that are not valid JSON, miss a field, have a non-numeric value or an unknown `level` are skipped with a warning in the log. Events for zones that are not in `ZONE_COORDS` are stored and counted but not drawn on the map.

## Database

SQLite table `events`:

`id, timestamp (UTC), zone, motion, light, distance, sound, threat, level, image`

## Configuration

All settings are optional environment variables.

| Variable        | Default                | Purpose                                   |
|-----------------|------------------------|-------------------------------------------|
| `MQTT_BROKER`   | `broker.hivemq.com`    | MQTT broker host                          |
| `MQTT_PORT`     | `1883`                 | MQTT broker port                          |
| `MQTT_TOPIC`    | `ssn/campus/security`  | Topic to subscribe to                     |
| `MQTT_USERNAME` | unset                  | Broker username (if the broker needs auth)|
| `MQTT_PASSWORD` | unset                  | Broker password                           |
| `ENABLE_MQTT`   | `1`                    | Set to `0` to run the dashboard without the MQTT subscriber |
| `DB_PATH`       | `./security_events.db` | SQLite file location                      |
| `PORT`          | `10000`                | Port used by `python app.py`              |

Anomaly and alert thresholds are constants near the top of `app.py` (`ANOMALY_WINDOW_MIN`, `ANOMALY_MIN_EVENTS`, `ANOMALY_SHARE`, `ALERT_WINDOW_SEC`).

## Endpoints

| Route                | Description                                   |
|----------------------|-----------------------------------------------|
| `/`                  | Dashboard                                     |
| `/evidence/<file>`   | Evidence image from `images/` (404 otherwise) |
| `/healthz`           | JSON health check: `{"status","events","mqtt"}` |

## Deployment

The `Procfile` runs:

```
gunicorn app:app --workers 1 --threads 4 --bind 0.0.0.0:${PORT:-10000}
```

Keep **one worker**: the MQTT subscriber runs as a background thread inside each worker process, so more workers would each subscribe and store every event multiple times. Threads handle concurrent page loads.

Things to know before going to production:

- The default broker, `broker.hivemq.com`, is public. Anyone can read and publish on the topic. Use a private broker with credentials (`MQTT_USERNAME` / `MQTT_PASSWORD`) and a unique topic.
- SQLite lives on local disk. On hosts with an ephemeral filesystem (e.g. Render free tier, Heroku) the data is lost on restart. Point `DB_PATH` at a persistent volume.
- The dashboard has no authentication. Put it behind your host's access control or a reverse proxy if the data is sensitive.
- Chart.js is loaded from the jsDelivr CDN, so the analytics chart needs internet access in the browser. The rest of the dashboard works without it.
- Evidence images are randomly picked samples, not real camera captures.
