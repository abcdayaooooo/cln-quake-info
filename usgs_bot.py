
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL_USGS", "")
MIN_MAGNITUDE = float(os.environ.get("MIN_MAGNITUDE", "4.5"))

SEEN_FILE = "seen_usgs.json"
MAX_POSTS_PER_RUN = 10
HEADERS = {"User-Agent": "USGS-Discord-Earthquake-Bot/2.0"}


def feed_url():
    if MIN_MAGNITUDE >= 4.5:
        name = "4.5_day"
    elif MIN_MAGNITUDE >= 2.5:
        name = "2.5_day"
    elif MIN_MAGNITUDE >= 1.0:
        name = "1.0_day"
    else:
        name = "all_day"

    return (
        "https://earthquake.usgs.gov/earthquakes/feed/v1.0/"
        f"summary/{name}.geojson"
    )


def get_earthquakes():
    r = requests.get(
        feed_url(),
        headers=HEADERS,
        timeout=60
    )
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


def build_embed(f):
    p = f["properties"]
    lon, lat, depth = f["geometry"]["coordinates"][:3]

    mag = p["mag"]
    when = datetime.fromtimestamp(
        p["time"] / 1000,
        tz=timezone.utc
    ).isoformat()

    fields = [
        {
            "name": "Magnitude",
            "value": str(mag),
            "inline": True
        },
        {
            "name": "Depth",
            "value": f"{depth:.1f} km",
            "inline": True
        },
        {
            "name": "Coordinates",
            "value": f"{lat:.2f}, {lon:.2f}",
            "inline": True
        }
    ]

    if p.get("tsunami") == 1:
        fields.append({
            "name": "Tsunami indicator",
            "value": "⚠️ Check official tsunami advisories.",
            "inline": False
        })

    if p.get("alert"):
        fields.append({
            "name": "USGS PAGER alert",
            "value": p["alert"].title(),
            "inline": True
        })

    return {
        "title": f"🌍 Magnitude {mag} Earthquake",
        "description": p.get("place") or "Unknown location",
        "url": p.get("url"),
        "color": color_for(mag),
        "fields": fields,
        "timestamp": when,
        "footer": {
            "text": "Source: USGS"
        }
    }


def post_to_discord(embed):
    payload = {
        "username": "USGS Earthquake Information",
        "embeds": [embed]
    }

    for attempt in range(3):
        r = requests.post(
            WEBHOOK_URL,
            json=payload,
            timeout=15
        )

        if r.status_code == 429:
            retry_after = r.json().get("retry_after", 2)
            time.sleep(float(retry_after) + 0.5)
            continue

        r.raise_for_status()
        return

    raise RuntimeError("Discord rate limit exceeded after retries.")


def save_seen(ids):
    temp_file = SEEN_FILE + ".tmp"

    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(sorted(ids), f)

    os.replace(temp_file, SEEN_FILE)


def main():
    if not WEBHOOK_URL:
        print("Missing DISCORD_WEBHOOK_URL_USGS secret.")
        sys.exit(1)

    quakes = get_earthquakes()

    if not os.path.exists(SEEN_FILE):
        # First run: establish baseline without posting old earthquakes.
        initial_ids = {f["id"] for f in quakes}
        save_seen(initial_ids)

        print("USGS earthquake monitoring initialized.")
        print(f"Minimum magnitude: {MIN_MAGNITUDE}")
        print(f"Feed: {feed_url()}")
        print(f"Baseline earthquakes recorded: {len(initial_ids)}")
        return

    with open(SEEN_FILE, "r", encoding="utf-8") as f:
        seen = set(json.load(f))

    new = [
        f for f in quakes
        if f["id"] not in seen
        and f["properties"].get("mag") is not None
        and f["properties"]["mag"] >= MIN_MAGNITUDE
    ]

    # Oldest first, so the backlog is processed chronologically.
    new.sort(key=lambda f: f["properties"]["time"])

    posted = set()

    for f in new[:MAX_POSTS_PER_RUN]:
        post_to_discord(build_embed(f))

        posted.add(f["id"])

        print(
            f"Posted: M{f['properties']['mag']} "
            f"{f['properties'].get('place')}"
        )

        time.sleep(1.5)

    # Only mark successfully posted earthquakes as seen.
    save_seen(seen | posted)

    print(f"Done. {len(posted)} alert(s) sent.")


if __name__ == "__main__":
    main()
