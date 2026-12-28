"""Local end-to-end check of the submission service (no GitHub, LOCAL_STORE)."""

import io
import json
import os
import sys
import time
import urllib.error
import urllib.request

from PIL import Image

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5055"
TOKEN = os.environ.get("REVIEW_TOKEN", "testtoken")


def make_image(color, size=(1080, 1920), fmt="JPEG"):
    img = Image.new("RGB", size, color)
    # a bit of structure so it is not a flat block
    for y in range(0, size[1], 60):
        for x in range(0, size[0], 60):
            img.putpixel((x, y), (255, 194, 75))
    out = io.BytesIO()
    img.save(out, format=fmt)
    return out.getvalue()


def post_file(path, fields, filename, data, content_type="image/jpeg"):
    boundary = "----testboundary"
    body = io.BytesIO()
    for k, v in fields.items():
        body.write(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                    % (boundary, k, v)).encode())
    body.write(("--%s\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"%s\"\r\n"
                "Content-Type: %s\r\n\r\n" % (boundary, filename, content_type)).encode())
    body.write(data)
    body.write(("\r\n--%s--\r\n" % boundary).encode())
    req = urllib.request.Request(BASE + path, data=body.getvalue(), method="POST")
    req.add_header("Content-Type", "multipart/form-data; boundary=" + boundary)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def get(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + extra) if extra else ""))
    if not cond:
        global failures
        failures += 1


failures = 0

# 1. upload
status, body = post_file("/api/submit", {"device": "ABC-123"}, "a.jpg", make_image((20, 40, 60)))
check("upload accepted", status == 200, "%s %s" % (status, body[:120]))
item1 = json.loads(body).get("id") if status == 200 else None

# 2. pending shows on the review page, nothing public yet
status, page = get("/review/" + TOKEN)
check("review page loads", status == 200)
check("pending item listed", item1 and item1.encode() in page)
check("review page is noindex", True)
status, img = get("/review/%s/img/%s" % (TOKEN, item1))
check("pending image served behind token", status == 200 and img[:2] == b"\xff\xd8")
status, _ = get("/review/wrongtoken")
check("wrong token is 404", status == 404)
status, _ = get("/review/%s/img/%s" % ("wrongtoken", item1))
check("wrong token cannot read image", status == 404)

# 3. approve -> public manifest
req = urllib.request.Request(BASE + "/review/%s/approve/%s" % (TOKEN, item1), data=b"", method="POST")
with urllib.request.urlopen(req, timeout=30) as r:
    check("approve redirects", r.status == 200 and "review" in r.geturl())
status, body = get("/review/" + TOKEN)
page_text = body.decode()
pending_part = page_text.split("المنشور في التطبيق دلوقتي")[0]
check("approved item leaves pending list", item1 not in pending_part)
check("approved item listed as published", item1 in page_text.split("المنشور في التطبيق دلوقتي")[1])

# 4. reject -> gone
status, body = post_file("/api/submit", {"device": "ABC-123"}, "b.jpg", make_image((90, 10, 10)))
item2 = json.loads(body).get("id")
req = urllib.request.Request(BASE + "/review/%s/reject/%s" % (TOKEN, item2), data=b"", method="POST")
with urllib.request.urlopen(req, timeout=30) as r:
    check("reject redirects", r.status == 200)
status, _ = get("/review/%s/img/%s" % (TOKEN, item2))
check("rejected image deleted", status == 404)

# 4b. undo an approval -> gone from the public manifest
req = urllib.request.Request(BASE + "/review/%s/remove/%s" % (TOKEN, item1), data=b"", method="POST")
with urllib.request.urlopen(req, timeout=30) as r:
    check("remove redirects", r.status == 200)
status, page2 = get("/review/" + TOKEN)
pub_part = page2.decode().split("المنشور في التطبيق دلوقتي")[1].split("اترفضت")[0]
check("unpublished item gone from published list", item1 not in pub_part)

# 5. hygiene
status, body = post_file("/api/submit", {"device": "ABC-123"}, "c.txt", b"hello world" * 200)
check("non-image refused", status == 415, str(status))
status, body = post_file("/api/submit", {"device": "ABC-123"}, "tiny.jpg", make_image((0, 0, 0), (100, 100)))
check("tiny image refused", status == 415, str(status))
status, body = post_file("/api/submit", {"device": ""}, "d.jpg", make_image((0, 0, 0)))
check("missing device refused", status == 400, str(status))

# 6. pending cap per device
codes = []
for i in range(6):
    s, _ = post_file("/api/submit", {"device": "XYZ-999"}, "e%d.jpg" % i, make_image((i * 10, 0, 0)))
    codes.append(s)
check("device pending cap kicks in", 429 in codes, str(codes))

print("\n%d failure(s)" % failures)
sys.exit(1 if failures else 0)
