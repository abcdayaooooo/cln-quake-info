import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "")
MIN_MAGNITUDE = float(os.environ.get("MIN_MAGNITUDE", "4.0"))

API_URL = "https://data.garbinwx.org/api/earthquakes.json"
SEEN_FILE = "seen_quakes.json"
MAX_POSTS_PER_RUN = 10
HEADERS = {"User-Agent": "earthquake-discord-webhook/1.0"}
PH_TIME = timezone(timedelta(hours=8))


def quake_id(q):
    return f"{q['timestamp_iso']}|{q['latitude']}|{q['longitude']}"


def get_earthquakes():
    r = requests.get(API_URL, headers=HEADERS, timeout=60)
    r.raise_for_status()
    return r.json()["earthquakes"]


def color_for(mag):
    if mag < 4:
        return 0x57F287
    if mag < 5:
        return 0xFEE75C
    if mag < 6:
        return 0xE67E22
    return 0xED4245


def when_text(q):
    dt = datetime.fromisoformat(q["timestamp_iso"]).astimezone(PH_TIME)
    time_text = f"{dt.hour % 12 or 12}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"
    date_text = f"{dt.day} {dt.strftime('%B')} {dt.year}"
    return time_text, date_text


def clean_place(q):
    return re.sub(r"^0+(\d)", r"\1", q["location"])


def is_final(q):
    # PHIVOLCS bulletin links end in _B2F.html when it is the final information.
    url = q["bulletin_url"].replace("\\", "/")
    return re.search(r"_B\d+F\.html$", url) is not None


def image_url(q):
    # The epicentral map sits next to the bulletin page: same name, .jpg
    url = q["bulletin_url"].replace("\\", "/")
    return re.sub(r"\.html$", ".jpg", url)


def download_image(q):
    """Returns the map image as bytes, or None if it is not available."""
    try:
        r = requests.get(image_url(q), headers=HEADERS, timeout=20)
        ok = r.status_code == 200 and r.headers.get("Content-Type", "").startswith("image")
        if ok and 1000 < len(r.content) < 8_000_000:
            return r.content
    except Exception as e:
        print(f"No map image ({e})")
    return None


def summary_sentence(q):
    time_text, date_text = when_text(q)
    depth = q["depth_km"]
    unit = "kilometer" if depth == 1 else "kilometers"
    return (
        f"An earthquake occurred at around {time_text} this {date_text}, "
        f"with its epicenter at {clean_place(q)}. "
        f"The depth of the hypocenter is estimated to be {depth} {unit}, "
        f"and the earthquake's magnitude is estimated at M{q['magnitude']}."
    )


def build_embed(q):
    time_text, date_text = when_text(q)
    fields = [
        {"name": "Date and time", "value": f"{date_text}, {time_text}", "inline": False},
        {"name": "Magnitude", "value": str(q["magnitude"]), "inline": False},
        {"name": "Location", "value": clean_place(q), "inline": False},
        {"name": "Depth", "value": f"{q['depth_km']} km", "inline": False},
    ]
    if is_final(q):
        fields.append({"name": "Status", "value": "Final", "inline": False})
    return {
        "title": "CLN Earthquake Information",
        "description": summary_sentence(q),
        "url": q["bulletin_url"].replace("\\", "/"),
        "color": color_for(q["magnitude"]),
        "fields": fields,
        "timestamp": q["timestamp_iso"],
        "footer": {"text": "Source: PHIVOLCS via GarbinWx API"},
    }


def post_to_discord(embed, image=None):
    payload = {"username": "Quake Alerts", "embeds": [embed]}
    for _ in range(3):
        if image:
            embed["image"] = {"url": "attachment://map.jpg"}
            r = requests.post(
                WEBHOOK_URL,
                data={"payload_json": json.dumps(payload)},
                files={"files[0]": ("map.jpg", image, "image/jpeg")},
                timeout=30,
            )
        else:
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
        print("Missing DISCORD_WEBHOOK_URL secret.")
        sys.exit(1)

    quakes = get_earthquakes()
    feed_ids = {quake_id(q) for q in quakes}

    if not os.path.exists(SEEN_FILE):
        save_seen(feed_ids)
        post_to_discord(
            {
                "title": "✅ Earthquake alerts are on",
                "description": f"I'll post new earthquakes of magnitude "
                f"**{MIN_MAGNITUDE}** and above.",
                "color": 0x5865F2,
            }
        )
        print("First run done.")
        return

    with open(SEEN_FILE, "r", encoding="utf-8") as f:
        seen = set(json.load(f))

    new = [
        q
        for q in quakes
        if quake_id(q) not in seen and q["magnitude"] >= MIN_MAGNITUDE
    ]
    new.sort(key=lambda q: q["timestamp_iso"])

    posted = set()
    for q in new[-MAX_POSTS_PER_RUN:]:
        post_to_discord(build_embed(q), download_image(q))
        posted.add(quake_id(q))
        print(f"Posted: M{q['magnitude']} {q['location']}")
        time.sleep(1.5)

    save_seen(feed_ids | posted)
    print(f"Done. {len(posted)} alert(s) sent.")


if __name__ == "__main__":
    main()
