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


def iso_time(f):
    return datetime.fromtimestamp(f["properties"]["time"] / 1000, tz=timezone.utc).isoformat()


def summary_sentence(f):
    time_text, date_text = when_text(f)
    depth = depth_km(f)
    unit = "kilometer" if depth == 1 else "kilometers"
    return (
        f"An earthquake occurred at around {time_text} this {date_text}, "
        f"with its epicenter at {place_text(f)}. "
        f"The depth of the hypocenter is estimated to be {depth} {unit}, "
        f"and the earthquake's magnitude is estimated at {f['properties']['mag']}."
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
        "timestamp": iso_time(f),
        "footer": {"text": "Source: USGS"},
    }


def build_followup_embed(f, label):
    p = f["properties"]
    return {
        "title": "CLN Earthquake Information",
        "description": f"{label} for the magnitude {p['mag']} earthquake at {place_text(f)}.",
        "url": p.get("url"),
        "color": color_for(p["mag"]),
        "timestamp": iso_time(f),
        "footer": {"text": "Source: USGS"},
    }


def pick_image(f):
    """Returns (label, image_url) for the best map USGS has, or (None, None)."""
    p = f["properties"]
    types = p.get("types") or ""
    if "shakemap" not in types and "dyfi" not in types:
        return None, None
    try:
        r = requests.get(p["detail"], headers=HEADERS, timeout=30)
        r.raise_for_status()
        products = r.json()["properties"]["products"]
    except Exception as e:
        print(f"Could not read details for {f['id']} ({e})")
        return None, None

    for prod in products.get("shakemap", []):
        item = (prod.get("contents") or {}).get("download/intensity.jpg")
        if item and item.get("url"):
            return "ShakeMap", item["url"]

    for prod in products.get("dyfi", []):
        contents = prod.get("contents") or {}
        for suffix in ("_ciim.jpg", "_ciim_geo.jpg"):
            for key, item in contents.items():
                if key.endswith(suffix) and item.get("url"):
                    return "Did You Feel It? map", item["url"]
    return None, None


def download_image(url):
    for attempt in range(1, 3):
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            ctype = r.headers.get("Content-Type", "")
            size = len(r.content)
            if r.status_code == 200 and ctype.startswith("image") and 1000 < size < 8_000_000:
                return r.content
            print(f"Image try {attempt}: status {r.status_code}, type '{ctype}', {size} bytes")
        except Exception as e:
            print(f"Image try {attempt} failed: {e}")
        time.sleep(2)
    return None


def post_to_discord(embed, image=None):
    payload = {"username": "USGS Quake Alerts", "embeds": [embed]}
    for _ in range(3):
        if image:
            embed["image"] = {"url": "attachment://map.jpg"}
            r = requests.post(
                WEBHOOK_URL,
                data={"payload_json": json.dumps(payload)},
                files={"files[0]": ("map.jpg", image, "image/jpeg")},
                timeout=60,
            )
        else:
            r = requests.post(WEBHOOK_URL, json=payload, timeout=15)
        if r.status_code == 429:
            time.sleep(r.json().get("retry_after", 2) + 0.5)
            continue
        r.raise_for_status()
        return
    raise RuntimeError("Discord kept rate-limiting us.")


def load_state():
    """Returns (seen, pending). 'pending' = posted without a map, still waiting for one."""
    with open(SEEN_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):  # older file format
        return set(data), set()
    return set(data.get("seen", [])), set(data.get("pending", []))


def save_state(seen, pending):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump({"seen": sorted(seen), "pending": sorted(pending)}, f)


def main():
    if not WEBHOOK_URL:
        print("Missing DISCORD_WEBHOOK_URL_USGS secret.")
        sys.exit(1)

    quakes = get_earthquakes()
    by_id = {f["id"]: f for f in quakes}
    feed_ids = set(by_id)

    if not os.path.exists(SEEN_FILE):
        save_state(feed_ids, set())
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

    seen, pending = load_state()

    # 1) Earlier alerts that were posted without a map: send it once USGS has one.
    sent_followups = 0
    for qid in sorted(pending):
        f = by_id.get(qid)
        if f is None:  # fell out of the 24-hour feed, stop waiting
            pending.discard(qid)
            continue
        if sent_followups >= MAX_POSTS_PER_RUN:
            break
        label, url = pick_image(f)
        image = download_image(url) if url else None
        if image:
            post_to_discord(build_followup_embed(f, label), image)
            pending.discard(qid)
            sent_followups += 1
            print(f"Follow-up posted: {label} for {qid}")
            time.sleep(1.5)

    # 2) Brand new earthquakes.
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
        label, url = pick_image(f)
        image = download_image(url) if url else None
        post_to_discord(build_embed(f), image)
        posted.add(f["id"])
        if not image:
            pending.add(f["id"])
        print(f"Posted: M{f['properties']['mag']} {f['properties'].get('place')}"
              f"{' (with ' + label + ')' if image else ''}")
        time.sleep(1.5)

    save_state(feed_ids | posted, pending & feed_ids)
    print(f"Done. {len(posted)} alert(s) sent, {sent_followups} follow-up(s).")


if __name__ == "__main__":
    main()
