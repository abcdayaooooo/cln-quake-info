"""One-time test: posts a real past earthquake (with its ShakeMap) to the USGS channel."""

import sys

import requests

import usgs_bot as d

EVENT_ID = "attpaoox"  # M7.4 near Attu Station, Alaska


def main():
    if not d.WEBHOOK_URL:
        print("Missing DISCORD_WEBHOOK_URL_USGS secret.")
        sys.exit(1)

    url = f"https://earthquake.usgs.gov/earthquakes/feed/v1.0/detail/{EVENT_ID}.geojson"
    r = requests.get(url, headers=d.HEADERS, timeout=30)
    r.raise_for_status()
    f = r.json()
    f["properties"]["detail"] = url

    label, img_url = d.pick_image(f)
    print("Map found:", label, img_url)
    image = d.download_image(img_url) if img_url else None
    print("Image downloaded:", bool(image))

    d.post_to_discord(d.build_embed(f), image)
    print("Test alert sent.")


main()
