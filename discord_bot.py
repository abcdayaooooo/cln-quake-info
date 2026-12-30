import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "")
MIN_MAGNITUDE = float(os.environ.get("MIN_MAGNITUDE", "2.0"))
MAX_POSTS = 40
API_URL = "https://data.garbinwx.org/api/earthquakes.json"
SEEN_FILE = "seen_quakes.json"
HEADERS = {"User-Agent": "earthquake-discord-webhook/1.0"}
PH_TIME = timezone(timedelta(hours=8))
ROMAN = {r: i for i, r in enumerate("I II III IV V VI VII VIII IX X".split(), 1)}
COMPASS = "north northeast east southeast south southwest west northwest".split()


def quake_id(q):
    return f"{q['timestamp_iso']}|{q['latitude']}|{q['longitude']}"


def fetch(url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        return r if r.ok else None
    except requests.RequestException as e:
        print(f"Could not fetch {url}: {e}")


def place_text(location):
    """'027 km S 45° W of Looc (Occidental Mindoro)' -> 'southwest of Looc, Occidental Mindoro'"""
    m = re.search(r"([NS])\s*(\d+)\D+?([EW])\s+of\s+(.+?)\s*\((.+)\)", location)
    if not m:
        return location
    ns, angle, ew, town, province = m.groups()
    bearing = int(angle) if ew == "E" else -int(angle)
    if ns == "S":
        bearing = 180 - bearing
    return f"{COMPASS[round(bearing / 45) % 8]} of {town}, {province}"


def intensity_text(page):
    """Highest reported or instrumental intensity, as an Arabic numeral."""
    text = re.sub(r"(?i)</(p|tr|td|div)>|<br[^>]*>", " ", page)
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", text)).split())
    text = text.partition("Reported Intensities")[2].partition("Expecting")[0]
    found = re.findall(
        r"Intensity\s+([IVX]+)\s*[-–:]\s*(.*?)(?=Intensity\s+[IVX]+|Instrumental|$)", text
    )
    if not found:
        return ""
    top = max(ROMAN.get(r, 0) for r, _ in found)
    places = []
    for roman, listing in found:
        if ROMAN.get(roman) == top:
            for place in listing.split(";"):
                name = place.split(",")[-1].strip(" .")
                name = name.title() if name.isupper() else name
                if name and name not in places:
                    places.append(name)
    return f", with a maximum intensity of {top} observed in {' and '.join(places)}"


def message(q, page):
    t = datetime.fromisoformat(q["timestamp_iso"]).astimezone(PH_TIME)
    clock = f"{t.hour % 12 or 12}:{t.minute:02d} {'a.m.' if t.hour < 12 else 'p.m.'}"
    depth = q["depth_km"]
    return (
        f"At around {clock} on {t.day} {t:%B %Y}, a tectonic earthquake occurred "
        f"with its epicenter {place_text(q['location'])}. It had a depth of about "
        f"{depth} kilometer{'' if depth == 1 else 's'} and a magnitude of "
        f"{q['magnitude']}{intensity_text(page)}."
    )


def post(q):
    url = q["bulletin_url"].replace("\\", "/")
    bulletin = fetch(url)
    if bulletin:
        bulletin.encoding = "windows-1252"
    image = fetch(re.sub(r"\.html$", ".jpg", url))
    mag = q["magnitude"]
    embed = {
        "title": "CLN Earthquake Information",
        "description": message(q, bulletin.text if bulletin else ""),
        "url": url,
        "color": 0x57F287 if mag < 4 else 0xFEE75C if mag < 5 else 0xE67E22 if mag < 6 else 0xED4245,
        "footer": {"text": "Source: PHIVOLCS via GarbinWx API"},
    }
    files = None
    if image and image.headers.get("Content-Type", "").startswith("image") and len(image.content) < 8_000_000:
        embed["image"] = {"url": "attachment://map.jpg"}
        files = {"files[0]": ("map.jpg", image.content, "image/jpeg")}
    send(embed, files)


def send(embed, files=None):
    data = {"payload_json": json.dumps({"username": "Quake Alerts", "embeds": [embed]})}
    for _ in range(3):
        r = requests.post(WEBHOOK_URL, data=data, files=files, timeout=30)
        if r.status_code != 429:
            r.raise_for_status()
            return
        time.sleep(r.json().get("retry_after", 2) + 0.5)
    raise RuntimeError("Discord kept rate-limiting us.")


def save_seen(ids):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(ids), f)


def check():
    r = requests.get(API_URL, headers=HEADERS, timeout=30)
    r.raise_for_status()
    quakes = r.json()["earthquakes"]

    if not os.path.exists(SEEN_FILE):
        send({"title": "✅ Earthquake alerts are on", "description": f"Posting magnitude {MIN_MAGNITUDE} and above."})
        save_seen({quake_id(q) for q in quakes})
        return

    with open(SEEN_FILE, encoding="utf-8") as f:
        seen = set(json.load(f))
    new = [q for q in quakes if quake_id(q) not in seen and q["magnitude"] >= MIN_MAGNITUDE]

    # Oldest first; anything over the limit goes out on the next check.
    for q in sorted(new, key=lambda q: q["timestamp_iso"])[:MAX_POSTS]:
        post(q)
        seen.add(quake_id(q))
        save_seen(seen)
        print(f"Posted: M{q['magnitude']} {q['location']}")
        time.sleep(1.5)


if __name__ == "__main__":
    if not WEBHOOK_URL:
        sys.exit("Missing DISCORD_WEBHOOK_URL.")
    check()
