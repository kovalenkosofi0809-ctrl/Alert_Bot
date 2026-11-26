import json
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.request import Request, urlopen

MAP_URL = "https://map.ukrainealarm.com/api/v2/data/mapUpdate"
MAX_AGE = 120
# Top-level region IDs from the public map's regions-standard-v1.geojson.
REGIONS = {
    int(uid): name
    for uid, name in json.loads(
        Path(__file__).with_name("ukrainealarm_regions.json").read_text(encoding="utf-8")
    ).items()
}


def decode_snapshot(payload):
    alerts = payload["alerts"]
    revision = payload["actionIndex"]["lastActionIndex"]
    if not isinstance(alerts, list) or not alerts or type(revision) is not int or revision <= 0:
        raise ValueError("Incomplete UkraineAlarm map snapshot")

    states = dict.fromkeys(REGIONS, "N")
    priority = {"N": 0, "Y": 1, "R": 2}
    has_active_alerts = False
    for region in alerts:
        if not isinstance(region["activeAlerts"], list):
            raise ValueError("Missing active alerts for map region")
        for alert in region["activeAlerts"]:
            has_active_alerts = True
            uid = int(alert["regionId"])
            if alert["type"] != "AIR" or uid not in states:
                continue
            if alert["regionType"] != "State":
                raise ValueError("Unexpected type for a top-level region")
            levels = {level["alertLevel"] for level in alert["activeAlertLevels"]}
            if not levels or levels - {"Red", "Yellow"}:
                raise ValueError("Unrecognized level for a top-level air alert")
            state = "R" if "Red" in levels else "Y"
            states[uid] = max(states[uid], state, key=priority.__getitem__)
    if not has_active_alerts:
        raise ValueError("UkraineAlarm snapshot has no active alert records")
    return revision, states


def fetch_snapshot():
    request = Request(MAP_URL, headers={"Accept": "application/json", "User-Agent": "MyDefence/1.0"})
    with urlopen(request, timeout=12) as response:
        modified = parsedate_to_datetime(response.headers["Last-Modified"]).timestamp()
        body = response.read(2_000_001)
    if len(body) > 2_000_000:
        raise ValueError("UkraineAlarm map response exceeds size limit")
    if not -30 <= time.time() - modified < MAX_AGE:
        raise ValueError("UkraineAlarm map response is stale")
    revision, states = decode_snapshot(json.loads(body))
    return revision, states, modified


if __name__ == "__main__":
    _, states, _ = fetch_snapshot()
    print(f"UkraineAlarm: received a fresh snapshot for {len(states)} areas.")
