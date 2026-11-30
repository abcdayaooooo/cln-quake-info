import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL_USGS", "")
MIN_MAGNITUDE = float(os.environ.get("MIN_MAGNITUDE", "4.5"))

SEEN_FILE = "seen_usgs.json"
MAX_POSTS_PER_RUN = 10
HEADERS = {"User-Agent": "usgs-discord-webhook/1.0"}
PH_TIME = timezone(timedelta(hours=8))


def feed_url():
    # USGS offers ready-made feeds; pick the smallest one that covers our limit.
    if MIN_MAGNITUDE >= 4.5:
        name = "4.5_day"
    elif MIN_MAGNITUDE >= 2.5:
        name = "2.5_day"
    elif MIN_MAGNITUDE >= 1.0:
        name = "1.0_day"
    else:
        name = "all_day"
    return f"https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/{name}.geojson"


def get_earthquakes():
    r = requests.get(feed_url(), headers=HEADERS, timeout=60)
    r.raise_for_status()
    return r.json()["features"]


def color_for(mag):
    if mag < 4:
        return 0x57F287
    if mag < 5:
        return 0xFEE75C
    if mag < 6:
        return 0xE67E22
    return 0xED4245


def when_text(f):
    dt = datetime.fromtimestamp(f["properties"]["time"] / 1000, tz=timezone.utc).astimezone(PH_TIME)
    time_text = f"{dt.hour % 12 or 12}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"
    date_text = f"{dt.day} {dt.strftime('%B')} {dt.year}"
    return time_text, date_text


def depth_km(f):
    return round(f["geometry"]["coordinates"][2])


def place_text(f):
    return f["properties"].get("place") or "Unknown location"


def summary_sentence(f):
    time_text, date_text = when_text(f)
    depth = depth_km(f)
    unit = "kilometer" if depth == 1 else "kilometers"
    return (
        f"An earthquake occurred at around {time_text} this {date_text}, "
        f"with its epicenter at {place_text(f)}. "
        f"The depth of the hypocenter is estimated to be {depth} {unit}, "
        f"and the earthquake's magnitude is estimated at M{f['properties']['mag']}."
    )


def build_embed(f):
    p = f["properties"]
    time_text, date_text = when_text(f)
    fields = [
        {"name": "Date and time", "value": f"{date_text}, {time_text}", "inline": False},
        {"name": "Magnitude", "value": str(p["mag"]), "inline": False},
        {"name": "Location", "value": place_text(f), "inline": False},
        {"name": "Depth", "value": f"{depth_km(f)} km", "inline": False},
    ]
    if p.get("tsunami") == 1:
        fields.append(
            {"name": "Tsunami", "value": "Check official tsunami warnings", "inline": False}
        )
    if p.get("alert"):
        fields.append(
            {"name": "Impact alert (PAGER)", "value": p["alert"].title(), "inline": False}
        )
    return {
        "title": "CLN Earthquake Information",
        "description": summary_sentence(f),
        "url": p.get("url"),
        "color": color_for(p["mag"]),
        "fields": fields,
        "timestamp": datetime.fromtimestamp(p["time"] / 1000, tz=timezone.utc).isoformat(),
        "footer": {"text": "Source: USGS"},
    }


def post_to_discord(embed):
    payload = {"username": "USGS Quake Alerts", "embeds": [embed]}
    for _ in range(3):
        r = requests.post(WEBHOOK_URL, json=payload, timeout=15)
        if r.status_code == 429:
            time.sleep(r.json().get("retry_after", 2) + 0.5)
            continue
        r.raise_for_status()
        return
    raise RuntimeError("Discord kept rate-limiting us.")


def save_seen(ids):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(ids), f)


def main():
    if not WEBHOOK_URL:
        print("Missing DISCORD_WEBHOOK_URL_USGS secret.")
        sys.exit(1)

    quakes = get_earthquakes()
    feed_ids = {f["id"] for f in quakes}

    if not os.path.exists(SEEN_FILE):
        save_seen(feed_ids)
        post_to_discord(
            {
                "title": "✅ USGS earthquake alerts are on",
                "description": f"I'll post new worldwide earthquakes of magnitude "
                f"**{MIN_MAGNITUDE}** and above.",
                "color": 0x5865F2,
            }
        )
        print("First run done.")
        return

    with open(SEEN_FILE, "r", encoding="utf-8") as f:
        seen = set(json.load(f))

    new = [
        f
        for f in quakes
        if f["id"] not in seen
        and f["properties"].get("mag") is not None
        and f["properties"]["mag"] >= MIN_MAGNITUDE
    ]
    new.sort(key=lambda f: f["properties"]["time"])

    posted = set()
    for f in new[-MAX_POSTS_PER_RUN:]:
        post_to_discord(build_embed(f))
        posted.add(f["id"])
        print(f"Posted: M{f['properties']['mag']} {f['properties'].get('place')}")
        time.sleep(1.5)

    save_seen(feed_ids | posted)
    print(f"Done. {len(posted)} alert(s) sent.")


if __name__ == "__main__":
    main()
