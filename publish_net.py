#!/usr/bin/env python3
"""Builds the public catalogue and the reduced previews of the paid images.

Everything lives in the repo that GitHub Pages serves:
  wallpapers/<folder>/<name>.webp   free images, predictable addresses
  paid/<32 hex>.webp                paid images, addresses only a code reveals
  paid/thumbs/<id>.webp             small preview of a paid image, public on purpose

The id -> real address map stays in the private inbox repo (paid_map.json).
Run from /workspace/server:  python3 publish_net.py
"""

import json
import os
import sys
import time

from PIL import Image

REPO = "/workspace/khalfiaty"
MAP_FILE = "/workspace/keys/paid-map.json"
INBOX_MAP = "/workspace/keys/inbox-paid-map.json"
THUMB_WIDTH = 480
THUMB_QUALITY = 55


def log(*a):
    print(*a, flush=True)


def main():
    with open(os.path.join(REPO, "catalog.json")) as fh:
        catalog = json.load(fh)
    paid_map = json.load(open(MAP_FILE))

    for cat in catalog["categories"]:
        for im in cat["images"]:
            if im.get("id") and im.get("thumb"):
                rec = paid_map.get(im["id"])
                if not rec:
                    log("  !! no address for %s" % im["id"])
                    continue
                src = os.path.join(REPO, rec["path"])
                if not os.path.isfile(src):
                    log("  !! missing file for %s" % im["id"])
                    continue
                full = Image.open(src)
                w, h = full.size
                small = full.convert("RGB").resize((THUMB_WIDTH, max(1, round(h * THUMB_WIDTH / w))),
                                                   Image.LANCZOS)
                dst = os.path.join(REPO, im["thumb"])
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                small.save(dst, "WEBP", quality=THUMB_QUALITY, method=6)
                log("  %-12s preview %dx%d  %d KB   full %dx%d %d KB" % (
                    im["id"], small.size[0], small.size[1], os.path.getsize(dst) // 1024,
                    w, h, os.path.getsize(src) // 1024))

    catalog["version"] = int(time.time())
    with open(os.path.join(REPO, "catalog.json"), "w") as fh:
        json.dump(catalog, fh, indent=1, sort_keys=False)
        fh.write("\n")
    with open(INBOX_MAP, "w") as fh:
        json.dump(paid_map, fh, indent=1, sort_keys=True)
    log("catalogue version %d" % catalog["version"])


if __name__ == "__main__":
    sys.exit(main())
