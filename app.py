"""Smart Campus Surveillance Dashboard.

Sensor nodes publish JSON events over MQTT. This app stores them in SQLite and
serves a dashboard (map, heatmap, analytics, anomaly detection, replay).
"""
import json
import logging
import os
import random
import sqlite3
import threading
from contextlib import closing

import paho.mqtt.client as mqtt
from flask import Flask, abort, jsonify, render_template, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

BROKER = os.environ.get("MQTT_BROKER", "broker.hivemq.com")
BROKER_PORT = int(os.environ.get("MQTT_PORT", "1883"))
TOPIC = os.environ.get("MQTT_TOPIC", "ssn/campus/security")
MQTT_USERNAME = os.environ.get("MQTT_USERNAME")
MQTT_PASSWORD = os.environ.get("MQTT_PASSWORD")
ENABLE_MQTT = os.environ.get("ENABLE_MQTT", "1") != "0"

DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "security_events.db"))
IMAGES_DIR = os.path.join(BASE_DIR, "images")

# Zone coordinates are pixels on a map drawn MAP_WIDTH x MAP_HEIGHT wide.
# They are converted to percentages so markers stay aligned at any display size.
MAP_WIDTH = 950
MAP_HEIGHT = round(MAP_WIDTH * 641 / 1503)  # campus_map.jpg is 1503x641

LEVELS = {"LOW", "MEDIUM", "HIGH"}

# Anomaly rule: at least ANOMALY_MIN_EVENTS in the last ANOMALY_WINDOW_MIN
# minutes AND more than ANOMALY_SHARE of the zone's all-time events.
ANOMALY_WINDOW_MIN = 10
ANOMALY_MIN_EVENTS = 3
ANOMALY_SHARE = 0.3

# An alert banner is shown for HIGH events newer than this many seconds.
ALERT_WINDOW_SEC = 60

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("security-system")

app = Flask(__name__)

images = sorted(f for f in os.listdir(IMAGES_DIR) if f.lower().endswith((".jpg", ".jpeg", ".png"))) \
    if os.path.isdir(IMAGES_DIR) else []

ZONE_COORDS = {
"CSE Department": (641,277),
"CSE Annexure": (635,253),
"Gents Hostel 1": (730,279),
"Gents Hostel 2": (697,280),
"Gents Hostel 3": (737,317),
"Gents Hostel 4": (710,322),
"Gents Hostel 5": (724,348),
"Gents Hostel 6": (763,329),
"Gents Hostel 7": (736,367),
"Gents Hostel 8": (732,388),
"Gents Hostel 9": (695,377),
"Open Air Theatre": (667,273),
"Hostel Ground": (733,254),
"CSE Parking Lot": (655,253),
"Library": (590,274),
"Old ECE Block": (608,305),
"IT Block": (618,268),
"New ECE Block": (590,317),
"ECE Annexure": (578,305),
"Fountain": (570,266),
"Admin Block": (551,257),
"CDC Block": (596,243),
"Ladies Hostel 1": (533,171),
"Ladies Hostel 2": (542,155),
"Ladies Hostel 3": (553,177),
"Ladies Hostel 4": (563,167),
"Ladies Hostel 5": (587,179),
"Ladies Hostel 6": (572,149),
"Ladies Hostel 7": (529,161),
"Clock Tower": (600,210),
"Vama Sundari Park": (643,222),
"Rishabh's Canteen": (548,287),
"The MetroCafe": (518,189),
"Ashwin's Food Court": (611,182),
"Main Canteen": (516,185),
"Food Swingers": (517,182),
"SNU Academic Block 1": (459,231),
"SNU Academic Block 2": (439,259),
"SNU Academic Block 3": (435,231),
"SNU Academic Block 4": (414,238),
"Sports Complex": (490,205),
"Main Gate": (907,263),
"School of Management Block": (715,198),
"School of Advanced Secondary Education Block": (867,229),
"The Temple": (892,244),
"Bus Bay": (917,229),
"Mechanical Bus Bay": (541,230),
"Mechanical Block": (508,250),
"Mechanical Department Workshop": (473,292),
"Mini Auditorium": (492,303),
"Physics Chemistry Block": (478,322),
"EEE Block": (587,377),
"BME Block": (669,374),
"PR Food Court": (626,363),
"Chemical Block": (640,380),
"Civil Block": (614,374),
"HCL Healthcare": (678,392),
"Main Auditorium": (769,208),
"Football Ground": (357,210),
"Cricket Stadium": (303,237),
"Rear Gate": (29,333)
}


def get_db():
    """Open a new connection (SQLite connections must not be shared across threads)."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    with closing(get_db()) as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            zone TEXT,
            motion INTEGER,
            light INTEGER,
            distance REAL,
            sound INTEGER,
            threat INTEGER,
            level TEXT,
            image TEXT
        )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_events_zone ON events(zone)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp)")
        conn.commit()


def pct(zone):
    """Map-relative position (percent) of a zone, or None if unknown."""
    if zone not in ZONE_COORDS:
        return None
    x, y = ZONE_COORDS[zone]
    return round(x / MAP_WIDTH * 100, 2), round(y / MAP_HEIGHT * 100, 2)


def parse_event(payload):
    """Validate an MQTT payload. Returns a dict or raises ValueError."""
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("payload must be a JSON object")
    try:
        zone = str(data["zone"]).strip()
        level = str(data["level"]).strip().upper()
        event = {
            "zone": zone,
            "motion": int(data["motion"]),
            "light": int(data["light"]),
            "distance": float(data["distance"]),
            "sound": int(data["sound"]),
            "threat": int(data["threat"]),
            "level": level,
        }
    except KeyError as exc:
        raise ValueError(f"missing field {exc}") from exc
    except (TypeError, ValueError) as exc:
        raise ValueError(f"bad field value: {exc}") from exc
    if not zone:
        raise ValueError("empty zone")
    if level not in LEVELS:
        raise ValueError(f"level must be one of {sorted(LEVELS)}")
    return event


def store_event(event):
    image = random.choice(images) if event["level"] == "HIGH" and images else None
    with closing(get_db()) as conn:
        conn.execute(
            """INSERT INTO events(zone,motion,light,distance,sound,threat,level,image)
               VALUES(?,?,?,?,?,?,?,?)""",
            (event["zone"], event["motion"], event["light"], event["distance"],
             event["sound"], event["threat"], event["level"], image),
        )
        conn.commit()


def on_connect(client, userdata, flags, rc, *extra):
    # Works with paho-mqtt 1.x (rc) and 2.x (reason_code, properties).
    if getattr(rc, "is_failure", False) or (isinstance(rc, int) and rc != 0):
        log.error("MQTT connection refused: %s", rc)
        return
    log.info("Connected to MQTT broker %s:%s, subscribing to %s", BROKER, BROKER_PORT, TOPIC)
    client.subscribe(TOPIC)  # re-subscribe on every (re)connect


def on_message(client, userdata, msg):
    try:
        store_event(parse_event(msg.payload))
    except ValueError as exc:
        log.warning("Ignoring bad message on %s: %s", msg.topic, exc)
    except Exception:  # never let one message kill the MQTT thread
        log.exception("Failed to store event")


def start_mqtt():
    if hasattr(mqtt, "CallbackAPIVersion"):  # paho-mqtt >= 2.0
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
    else:
        client = mqtt.Client()
    if MQTT_USERNAME:
        client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)
    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    # retry_first_connection keeps retrying if the broker is unreachable at startup.
    client.connect_async(BROKER, BROKER_PORT, 60)
    client.loop_forever(retry_first_connection=True)


_mqtt_started = False
_mqtt_lock = threading.Lock()


def start_background():
    """Start the MQTT subscriber thread once per process."""
    global _mqtt_started
    with _mqtt_lock:
        if _mqtt_started or not ENABLE_MQTT:
            return
        _mqtt_started = True
    threading.Thread(target=start_mqtt, name="mqtt", daemon=True).start()


def detect_anomalies(conn):
    recent = dict(conn.execute(
        """SELECT zone, COUNT(*) FROM events
           WHERE timestamp >= datetime('now', ?)
           GROUP BY zone""",
        (f"-{ANOMALY_WINDOW_MIN} minutes",),
    ).fetchall())
    total = dict(conn.execute("SELECT zone, COUNT(*) FROM events GROUP BY zone").fetchall())

    anomalies = []
    for zone, rcount in recent.items():
        if rcount >= ANOMALY_MIN_EVENTS and rcount > total.get(zone, 0) * ANOMALY_SHARE:
            pos = pct(zone)
            if pos:
                anomalies.append({"zone": zone, "x": pos[0], "y": pos[1], "count": rcount})
    return anomalies


@app.route("/")
def dashboard():
    with closing(get_db()) as conn:
        rows = conn.execute(
            """SELECT timestamp, zone, threat, level, image
               FROM events ORDER BY id DESC LIMIT 50"""
        ).fetchall()

        heat_rows = conn.execute("SELECT zone, COUNT(*) FROM events GROUP BY zone").fetchall()
        stats = conn.execute(
            """SELECT zone, COUNT(*) FROM events
               GROUP BY zone ORDER BY COUNT(*) DESC, zone LIMIT 5"""
        ).fetchall()
        alert_count = conn.execute(
            """SELECT COUNT(*) FROM events
               WHERE level='HIGH' AND timestamp >= datetime('now', ?)""",
            (f"-{ALERT_WINDOW_SEC} seconds",),
        ).fetchone()[0]
        anomalies = detect_anomalies(conn)

    markers = []
    for _, zone, _, level, _ in rows:
        pos = pct(zone)
        if pos:
            markers.append({"zone": zone, "x": pos[0], "y": pos[1], "level": level})

    # Replay walks through recent events oldest -> newest.
    replay = list(reversed(markers))

    max_count = max((c for _, c in heat_rows), default=1)
    heatmap = []
    for zone, count in heat_rows:
        pos = pct(zone)
        if pos:
            # Diameter as % of map width, scaled by relative activity.
            heatmap.append({
                "zone": zone, "x": pos[0], "y": pos[1], "count": count,
                "size": round(2 + 6 * count / max_count, 2),
            })

    return render_template(
        "dashboard.html",
        events=rows,
        markers=markers,
        zones=[s[0] for s in stats],
        counts=[s[1] for s in stats],
        replay=replay,
        heatmap=heatmap,
        anomalies=anomalies,
        alert=alert_count > 0,
        map_aspect=round(MAP_HEIGHT / MAP_WIDTH * 100, 2),
    )


@app.route("/evidence/<path:filename>")
def evidence(filename):
    if filename not in images:
        abort(404)
    return send_from_directory(IMAGES_DIR, filename)


@app.route("/healthz")
def healthz():
    with closing(get_db()) as conn:
        n = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    return jsonify(status="ok", events=n, mqtt=_mqtt_started)


# Runs on import so it also works under gunicorn (`gunicorn app:app`).
init_db()
start_background()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "10000")))
