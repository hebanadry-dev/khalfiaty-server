#!/usr/bin/env python3
"""Publishes the wallpaper catalogue and the images to the public GitHub Pages repo.

Free images go to predictable addresses (wallpapers/<folder>/<name>).
Paid images go to random addresses (paid/<32 hex>.webp) and a small public
thumbnail (paid/thumbs/<id>.webp) so the grid can show what is for sale without
handing out the file. The mapping id -> real address lives in the private inbox
repo, never in the public one.

Run from /workspace/server:  python3 publish_net.py
"""

import json
import os
import secrets
import subprocess
import sys
import time

from PIL import Image

ASSETS = "/workspace/app/assets/wallpapers"
REPO = "/workspace/khalfiaty"
MAP_FILE = "/workspace/keys/paid-map.json"
INBOX_MAP = "/workspace/keys/inbox-paid-map.json"
THUMB_WIDTH = 320
THUMB_QUALITY = 72


def log(*a):
    print(*a, flush=True)


def load_map():
    if os.path.isfile(MAP_FILE):
        with open(MAP_FILE) as fh:
            return json.load(fh)
    return {}


def save_map(m):
    os.makedirs(os.path.dirname(MAP_FILE), exist_ok=True)
    with open(MAP_FILE, "w") as fh:
        json.dump(m, fh, indent=1, sort_keys=True)


def copy(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(src):
        return False
    with open(src, "rb") as a, open(dst, "wb") as b:
        b.write(a.read())
    return True


def make_thumb(src, dst, image_id):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    im = Image.open(src).convert("RGB")
    w, h = im.size
    nw = THUMB_WIDTH
    nh = max(1, round(h * nw / w))
    im = im.resize((nw, nh), Image.LANCZOS)
    im.save(dst, "WEBP", quality=THUMB_QUALITY, method=6)
    return dst


def main():
    with open(os.path.join(ASSETS, "manifest.json")) as fh:
        manifest = json.load(fh)

    paid_map = load_map()
    changed = 0
    catalog = {
        "version": int(time.time()),
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "categories": [],
    }

    for cat in manifest["categories"]:
        cid = cat["id"]
        paid = bool(cat.get("paid"))
        price = int(cat.get("price") or 0)
        out = {
            "id": cid,
            "name": cat.get("name", cid),
            "name_ar": cat.get("name_ar", cat.get("name", cid)),
            "paid": paid,
            "price": price,
            "images": [],
        }
        for entry in cat["images"]:
            name = entry if isinstance(entry, str) else entry.get("file")
            rel = name[len("wallpapers/"):] if name.startswith("wallpapers/") else name
            src = os.path.join(ASSETS, rel)
            base = os.path.splitext(os.path.basename(rel))[0]
            image_id = "%s-%s" % (cid, base)

            if paid:
                rec = paid_map.get(image_id)
                if not rec or not os.path.isfile(os.path.join(REPO, rec["path"])):
                    rec = {"path": "paid/%s.webp" % secrets.token_hex(16),
                           "thumb": "paid/thumbs/%s.webp" % image_id}
                    paid_map[image_id] = rec
                    save_map(paid_map)
                if copy(src, os.path.join(REPO, rec["path"])):
                    changed += 1
                make_thumb(src, os.path.join(REPO, rec["thumb"]), image_id)
                out["images"].append({
                    "id": image_id,
                    "price": price,
                    "thumb": rec["thumb"],
                    "wraps": rec.get("wraps", []),
                })
            else:
                dst_rel = "wallpapers/" + rel
                if copy(src, os.path.join(REPO, dst_rel)):
                    changed += 1
                out["images"].append({"file": dst_rel, "price": 0})
        catalog["categories"].append(out)

    # keep any wraps that were added on the server since the last publish
    old_path = os.path.join(REPO, "catalog.json")
    if os.path.isfile(old_path):
        with open(old_path) as fh:
            try:
                old = json.load(fh)
            except Exception:
                old = {"categories": []}
        wraps = {}
        for c in old.get("categories", []):
            for im in c.get("images", []):
                if im.get("id") and im.get("wraps"):
                    wraps[im["id"]] = im["wraps"]
        for c in catalog["categories"]:
            for im in c["images"]:
                if im.get("id") and not im.get("wraps") and im["id"] in wraps:
                    im["wraps"] = wraps[im["id"]]

    with open(old_path, "w") as fh:
        json.dump(catalog, fh, indent=1, sort_keys=False)
        fh.write("\n")

    # the private map the service uses to mint codes
    with open(INBOX_MAP, "w") as fh:
        json.dump(paid_map, fh, indent=1, sort_keys=True)

    free = sum(1 for c in catalog["categories"] if not c["paid"] for _ in c["images"])
    paidn = sum(1 for c in catalog["categories"] if c["paid"] for _ in c["images"])
    log("catalog written: %d free, %d paid, %d files copied" % (free, paidn, changed))
    for c in catalog["categories"]:
        log("  %-9s %-10s %d images %s" % (c["id"], c["name_ar"], len(c["images"]),
                                           "PAID" if c["paid"] else "free"))


if __name__ == "__main__":
    sys.exit(main())
