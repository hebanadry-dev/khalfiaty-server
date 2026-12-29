"""khalfiaty community submissions.

People send one wallpaper from the app; nothing is published until Heba approves it on the
private review page. Pending images live in a private GitHub repo, approved ones are committed
to the public khalfiaty repo so GitHub Pages serves them to the app.

Runs free on Render. Storage is git, so it survives restarts and redeploys.
"""

import base64
import hashlib
import hmac
import html
import io
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta

from flask import Flask, Response, abort, jsonify, redirect, request
from PIL import Image, ImageOps

app = Flask(__name__)

GH_TOKEN = os.environ.get("GH_TOKEN", "").strip()
GH_OWNER = os.environ.get("GH_OWNER", "hebanadry-dev")
INBOX_REPO = os.environ.get("INBOX_REPO", "khalfiaty-inbox")
PUBLIC_REPO = os.environ.get("PUBLIC_REPO", "khalfiaty")
REVIEW_TOKEN = os.environ.get("REVIEW_TOKEN", "").strip()
LOCAL_STORE = os.environ.get("LOCAL_STORE", "")  # set for local testing, no GitHub calls

MAX_UPLOAD_BYTES = 6 * 1024 * 1024
MAX_SIDE = 2160
MIN_SHORT_SIDE = 500
MIN_LONG_SIDE = 800
MAX_PENDING_PER_DEVICE = 3
MAX_PER_DEVICE_DAY = 10
MAX_PER_IP_DAY = 20
MAX_PENDING_TOTAL = 200
HISTORY_KEEP = 40

try:
    from zoneinfo import ZoneInfo
    CAIRO = ZoneInfo("Africa/Cairo")
except Exception:  # no tzdata on the box
    CAIRO = timezone(timedelta(hours=2))

app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 512 * 1024

LOCK = threading.Lock()


# ---------------------------------------------------------------- storage backends


class GitHub:
    """Thin Contents API client."""

    API = "https://api.github.com"

    def __init__(self, token, owner):
        self.token = token
        self.owner = owner

    def _call(self, method, repo, path, payload=None):
        url = "%s/repos/%s/%s/contents/%s" % (self.API, self.owner, repo, path)
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.token)
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        req.add_header("User-Agent", "khalfiaty-submit")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def get(self, repo, path):
        r = self._call("GET", repo, path)
        if not r or "content" not in r:
            return None, None
        return base64.b64decode(r["content"]), r.get("sha")

    def get_raw(self, repo, path):
        """The file itself, whatever its size: bought videos are bigger than the 1 MB inline limit."""
        url = "%s/repos/%s/%s/contents/%s" % (self.API, self.owner, repo, path)
        req = urllib.request.Request(url, method="GET")
        req.add_header("Authorization", "Bearer " + self.token)
        req.add_header("Accept", "application/vnd.github.raw")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        req.add_header("User-Agent", "khalfiaty-submit")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def put(self, repo, path, content, message):
        _, sha = self.get(repo, path)
        payload = {
            "message": message,
            "content": base64.b64encode(content).decode("ascii"),
            "branch": "main",
        }
        if sha:
            payload["sha"] = sha
        self._call("PUT", repo, path, payload)

    def delete(self, repo, path, message):
        _, sha = self.get(repo, path)
        if not sha:
            return
        self._call("DELETE", repo, path, {"message": message, "sha": sha, "branch": "main"})


class Local:
    """Same interface, plain files, for local testing."""

    def __init__(self, root):
        self.root = root

    def _p(self, repo, path):
        p = os.path.join(self.root, repo, path)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        return p

    def get(self, repo, path):
        p = self._p(repo, path)
        if not os.path.isfile(p):
            return None, None
        with open(p, "rb") as f:
            return f.read(), "local"

    def get_raw(self, repo, path):
        raw, _ = self.get(repo, path)
        return raw

    def put(self, repo, path, content, message):
        p = self._p(repo, path)
        with open(p, "wb") as f:
            f.write(content)

    def delete(self, repo, path, message):
        p = self._p(repo, path)
        if os.path.isfile(p):
            os.remove(p)


STORE = Local(LOCAL_STORE) if LOCAL_STORE else GitHub(GH_TOKEN, GH_OWNER)


def read_index():
    raw, _ = STORE.get(INBOX_REPO, "index.json")
    if not raw:
        return {"items": []}
    try:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or "items" not in data:
            return {"items": []}
        return data
    except Exception:
        return {"items": []}


def write_index(index):
    STORE.put(INBOX_REPO, "index.json", json.dumps(index, indent=1).encode("utf-8"),
              "index: update submissions")


def read_public():
    raw, _ = STORE.get(PUBLIC_REPO, "community/manifest.json")
    if not raw:
        return {"version": 1, "items": []}
    try:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or "items" not in data:
            return {"version": 1, "items": []}
        return data
    except Exception:
        return {"version": 1, "items": []}


def client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or "0.0.0.0"


def ip_hash(ip):
    return hashlib.sha256(("khalfiaty|" + ip).encode("utf-8")).hexdigest()[:12]


def clean_device(value):
    value = (value or "").strip().upper()
    value = "".join(ch for ch in value if ch.isalnum() or ch == "-")
    return value[:16]


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_ts(text):
    try:
        return datetime.fromisoformat(text)
    except Exception:
        return datetime.now(timezone.utc)


# ---------------------------------------------------------------- upload


def normalise_image(raw):
    """Validates and re-encodes. Returns (jpeg_bytes, width, height) or raises ValueError."""
    if len(raw) < 1024:
        raise ValueError("too_small")
    head = raw[:12]
    if not (head.startswith(b"\xff\xd8\xff") or head.startswith(b"\x89PNG\r\n\x1a\n")
            or head[:4] == b"RIFF" and raw[8:12] == b"WEBP"):
        raise ValueError("not_image")
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception:
        raise ValueError("not_image")
    try:
        img = ImageOps.exif_transpose(img)
    except Exception:
        pass
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    else:
        img = img.convert("RGB")
    w, h = img.size
    if min(w, h) < MIN_SHORT_SIDE or max(w, h) < MIN_LONG_SIDE:
        raise ValueError("too_small")
    longest = max(w, h)
    if longest > MAX_SIDE:
        scale = MAX_SIDE / float(longest)
        img = img.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                         Image.LANCZOS)
        w, h = img.size
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=86, optimize=True, progressive=True)
    data = out.getvalue()
    if len(data) > MAX_UPLOAD_BYTES:
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=72, optimize=True)
        data = out.getvalue()
    return data, w, h


@app.route("/api/submit", methods=["POST"])
def submit():
    device = clean_device(request.form.get("device", ""))
    if len(device) < 4:
        return jsonify(ok=False, error="device"), 400
    upload = request.files.get("photo")
    if upload is None:
        return jsonify(ok=False, error="no_file"), 400
    raw = upload.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        return jsonify(ok=False, error="too_big"), 413
    try:
        jpeg, width, height = normalise_image(raw)
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 415

    ip = client_ip()
    iph = ip_hash(ip)
    with LOCK:
      try:
        index = read_index()
        items = index.get("items", [])
        day_ago = datetime.now(timezone.utc) - timedelta(hours=24)
        pending_device = 0
        day_device = 0
        day_ip = 0
        pending_total = 0
        for it in items:
            ts = parse_ts(it.get("ts", ""))
            if it.get("status") == "pending":
                pending_total += 1
                if it.get("device") == device:
                    pending_device += 1
            if ts >= day_ago:
                if it.get("device") == device:
                    day_device += 1
                if it.get("ip") == iph:
                    day_ip += 1
        if pending_device >= MAX_PENDING_PER_DEVICE or day_device >= MAX_PER_DEVICE_DAY \
                or day_ip >= MAX_PER_IP_DAY or pending_total >= MAX_PENDING_TOTAL:
            return jsonify(ok=False, error="limit"), 429

        item_id = secrets.token_hex(8)
        STORE.put(INBOX_REPO, "pending/%s.jpg" % item_id, jpeg,
                  "pending: %s" % item_id)
        items.append({
            "id": item_id,
            "device": device,
            "ip": iph,
            "ts": now_iso(),
            "status": "pending",
            "w": width,
            "h": height,
            "bytes": len(jpeg),
        })
        index["items"] = items[-500:]
        write_index(index)
      except Exception as e:
        app.logger.exception("submit failed: %s", e)
        return jsonify(ok=False, error="store"), 503
    return jsonify(ok=True, id=item_id), 200


# ---------------------------------------------------------------- review page


def review_ok(token):
    return bool(REVIEW_TOKEN) and hmac.compare_digest(token or "", REVIEW_TOKEN)


def noindex(resp):
    resp.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive, nosnippet"
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Content-Security-Policy"] = "frame-ancestors 'none'; form-action 'self'"
    return resp


def fmt_time(iso_text):
    ts = parse_ts(iso_text).astimezone(CAIRO)
    return ts.strftime("%Y-%m-%d %H:%M")


PAGE_CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin:0; background:#0e0e12; color:#f2f2f5;
  font-family:"Noto Kufi Arabic","Segoe UI",Tahoma,sans-serif; }
.wrap { max-width:900px; margin:0 auto; padding:22px 16px 60px; }
h1 { font-size:22px; margin:0 0 4px; }
.sub { color:#9a9aa6; font-size:13px; margin:0 0 22px; }
.grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(160px,1fr)); gap:14px; }
.card { background:#1b1b22; border-radius:16px; overflow:hidden; }
.card img { display:block; width:100%; aspect-ratio:9/16; object-fit:cover; background:#000; }
.meta { padding:8px 10px 10px; font-size:11px; color:#9a9aa6; }
.meta b { color:#f2f2f5; font-weight:600; }
.btns { display:flex; gap:8px; padding:0 10px 12px; }
.btns button { flex:1; border:0; border-radius:10px; padding:9px 0; font-size:13px;
  font-weight:700; font-family:inherit; }
.ok { background:#7ed9a6; color:#08130d; }
.no { background:#2a2a34; color:#f2f2f5; }
.empty { background:#1b1b22; border-radius:16px; padding:26px; text-align:center;
  color:#9a9aa6; font-size:14px; }
h2 { font-size:15px; margin:34px 0 12px; color:#ffc24b; }
.pill { display:inline-block; font-size:11px; padding:2px 8px; border-radius:999px;
  background:#2a2a34; color:#9a9aa6; }
a.link { color:#ffc24b; font-size:11px; word-break:break-all; }
"""


@app.route("/review/<token>", methods=["GET"])
def review(token):
    if not review_ok(token):
        abort(404)
    try:
        return render_review(token)
    except Exception as e:  # storage unreachable, bad token, network
        app.logger.exception("review failed: %s", e)
        body = ("""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>خطأ</title><style>%s</style></head>
<body><div class="wrap"><h1>مش قادر أوصل للصور دلوقتي</h1>
<p class="sub">حصلت مشكلة في الاتصال بالتخزين. جرّبي تحديث الصفحة بعد شوية، ولو فضلت كده قوليلي.</p>
</div></body></html>""" % PAGE_CSS)
        return noindex(Response(body, mimetype="text/html", status=503))


def render_review(token):
    index = read_index()
    items = index.get("items", [])
    pending = [i for i in items if i.get("status") == "pending"]
    pending.sort(key=lambda i: i.get("ts", ""), reverse=True)
    published = read_public().get("items", [])
    published.sort(key=lambda i: i.get("added", ""), reverse=True)
    rejected = [i for i in items if i.get("status") in ("rejected", "removed")]
    rejected.sort(key=lambda i: i.get("ts", ""), reverse=True)
    rejected = rejected[:15]
    base_public = "https://%s.github.io/%s/" % (GH_OWNER, PUBLIC_REPO)

    parts = ["""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow,noarchive">
<title>مراجعة صور خلفياتي</title><style>%s</style></head><body><div class="wrap">
<h1>صور مستنية موافقتك</h1>
<p class="sub">%d صورة مستنية. مفيش حاجة بتظهر للناس غير لما تدوسي «موافق».</p>
<p class="sub"><a class="link" href="/review/%s/codes">أكواد الخلفيات المدفوعة</a></p>
""" % (PAGE_CSS, len(pending), html.escape(token))]

    if pending:
        parts.append('<div class="grid">')
        for it in pending:
            iid = html.escape(it.get("id", ""))
            parts.append("""<div class="card">
<img src="/review/%s/img/%s" alt="">
<div class="meta"><b>%s</b><br>%s<br>%s × %s · %s KB<br><span class="pill">%s</span></div>
<div class="btns">
<form method="post" action="/review/%s/approve/%s" style="flex:1"><button class="ok">موافق</button></form>
<form method="post" action="/review/%s/reject/%s" style="flex:1"><button class="no">رفض</button></form>
</div></div>""" % (
                html.escape(token), iid, iid,
                fmt_time(it.get("ts", "")),
                it.get("w", "?"), it.get("h", "?"), max(1, int(it.get("bytes", 0) / 1024)),
                html.escape(it.get("device", "")),
                html.escape(token), iid, html.escape(token), iid))
        parts.append("</div>")
    else:
        parts.append('<div class="empty">مفيش صور مستنية دلوقتي.</div>')

    parts.append("<h2>المنشور في التطبيق دلوقتي (%d)</h2>" % len(published))
    if published:
        parts.append('<div class="grid">')
        for e in published:
            iid = html.escape(e.get("id", ""))
            src = base_public + "community/" + html.escape(e.get("file", ""))
            parts.append("""<div class="card">
<img src="%s" alt="">
<div class="meta"><b>%s</b><br>%s<br><span class="pill">منشورة</span></div>
<form method="post" action="/review/%s/remove/%s">
<button class="no" style="width:calc(100%% - 20px);margin:0 10px 12px">شيلها من التطبيق</button>
</form></div>""" % (src, iid, fmt_time(e.get("added", "")), html.escape(token), iid))
        parts.append("</div>")
    else:
        parts.append('<div class="empty">مفيش صور من الناس منشورة دلوقتي.</div>')

    if rejected:
        parts.append("<h2>اترفضت أو اتشالت</h2><div class=\"grid\">")
        for it in rejected:
            iid = html.escape(it.get("id", ""))
            tag = "مرفوضة" if it.get("status") == "rejected" else "اتشالت بعد النشر"
            parts.append("""<div class="card"><div class="meta"><b>%s</b><br>%s<br><span class="pill">%s</span><br>الصورة اتشالت خلاص</div></div>""" % (
                iid, fmt_time(it.get("ts", "")), tag))
        parts.append("</div>")

    parts.append("</div></body></html>")
    return noindex(Response("".join(parts), mimetype="text/html"))


@app.route("/review/<token>/img/<item_id>", methods=["GET"])
def review_image(token, item_id):
    if not review_ok(token):
        abort(404)
    if not item_id.isalnum():
        abort(404)
    raw, _ = STORE.get(INBOX_REPO, "pending/%s.jpg" % item_id)
    if not raw:
        abort(404)
    return noindex(Response(raw, mimetype="image/jpeg"))


@app.route("/review/<token>/approve/<item_id>", methods=["POST"])
def approve(token, item_id):
    if not review_ok(token):
        abort(404)
    if not item_id.isalnum():
        abort(404)
    with LOCK:
        raw, _ = STORE.get(INBOX_REPO, "pending/%s.jpg" % item_id)
        if not raw:
            abort(404)
        manifest = read_public()
        entries = [e for e in manifest.get("items", []) if e.get("id") != item_id]
        entries.append({"id": item_id, "file": "%s.jpg" % item_id,
                        "added": now_iso()})
        STORE.put(PUBLIC_REPO, "community/%s.jpg" % item_id, raw,
                  "community: publish %s" % item_id)
        manifest["items"] = entries
        STORE.put(PUBLIC_REPO, "community/manifest.json",
                  json.dumps(manifest, indent=1).encode("utf-8"),
                  "community: manifest + %s" % item_id)
        index = read_index()
        for it in index.get("items", []):
            if it.get("id") == item_id:
                it["status"] = "approved"
                it["decided"] = now_iso()
        write_index(index)
        STORE.delete(INBOX_REPO, "pending/%s.jpg" % item_id, "approved: %s" % item_id)
    return redirect("/review/%s" % token, code=303)


@app.route("/review/<token>/reject/<item_id>", methods=["POST"])
def reject(token, item_id):
    if not review_ok(token):
        abort(404)
    if not item_id.isalnum():
        abort(404)
    with LOCK:
        raw, _ = STORE.get(INBOX_REPO, "pending/%s.jpg" % item_id)
        if raw is None:
            abort(404)
        index = read_index()
        for it in index.get("items", []):
            if it.get("id") == item_id:
                it["status"] = "rejected"
                it["decided"] = now_iso()
        write_index(index)
        STORE.delete(INBOX_REPO, "pending/%s.jpg" % item_id, "rejected: %s" % item_id)
    return redirect("/review/%s" % token, code=303)


@app.route("/review/<token>/remove/<item_id>", methods=["POST"])
def remove_published(token, item_id):
    """Undo an approval: pull the image out of the app again."""
    if not review_ok(token):
        abort(404)
    if not item_id.isalnum():
        abort(404)
    with LOCK:
        manifest = read_public()
        before = len(manifest.get("items", []))
        manifest["items"] = [e for e in manifest.get("items", []) if e.get("id") != item_id]
        if len(manifest["items"]) != before:
            STORE.put(PUBLIC_REPO, "community/manifest.json",
                      json.dumps(manifest, indent=1).encode("utf-8"),
                      "community: manifest - %s" % item_id)
            STORE.delete(PUBLIC_REPO, "community/%s.jpg" % item_id, "community: unpublish %s" % item_id)
        index = read_index()
        for it in index.get("items", []):
            if it.get("id") == item_id:
                it["status"] = "removed"
                it["decided"] = now_iso()
        write_index(index)
    return redirect("/review/%s" % token, code=303)



# ---------------------------------------------------------------- paid image codes

import wrap as codes


def read_paid_map():
    raw, _ = STORE.get(INBOX_REPO, "paid_map.json")
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def read_codes():
    raw, _ = STORE.get(INBOX_REPO, "codes.json")
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_codes(data):
    STORE.put(INBOX_REPO, "codes.json", json.dumps(data, indent=1, sort_keys=True).encode("utf-8"),
              "codes: update")


def read_catalog():
    raw, _ = STORE.get(PUBLIC_REPO, "catalog.json")
    if not raw:
        return {"version": 0, "categories": []}
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {"version": 0, "categories": []}
    except Exception:
        return {"version": 0, "categories": []}


def catalog_entry(cat, image_id):
    for c in cat.get("categories", []):
        for im in c.get("images", []):
            if im.get("id") == image_id:
                return im
    return None


def write_catalog(cat, message):
    cat["version"] = int(time.time())
    STORE.put(PUBLIC_REPO, "catalog.json", json.dumps(cat, indent=1).encode("utf-8"), message)


def render_codes(token, fresh=None):
    paid_map = read_paid_map()
    store = read_codes()
    base = "https://%s.github.io/%s/" % (GH_OWNER, PUBLIC_REPO)
    parts = ["""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow,noarchive">
<title>أكواد الخلفيات المدفوعة</title><style>%s</style>
<style>
.row { background:#1b1b22; border-radius:14px; padding:12px; margin-bottom:12px;
  display:flex; gap:12px; align-items:center; }
.row img { width:64px; height:114px; object-fit:cover; border-radius:8px; background:#000; }
.row .body { flex:1; min-width:0; }
.code { font-family:ui-monospace,monospace; font-size:15px; letter-spacing:1px;
  background:#0e0e12; border:1px solid #33333d; border-radius:8px; padding:6px 10px;
  display:inline-block; margin:4px 0; user-select:all; direction:ltr; }
.fresh { border:2px solid #7ed9a6; }
.small { font-size:11px; color:#9a9aa6; }
button.mini { border:0; border-radius:8px; padding:6px 10px; font-size:12px; font-weight:700;
  font-family:inherit; background:#2a2a34; color:#f2f2f5; }
</style></head><body><div class="wrap">
<h1>أكواد الخلفيات المدفوعة</h1>
<p class="sub">كل خلفية بـ ١٠ جنيه وكودها بيفتحها هي بس. الكود بيتحسب هنا وبيتكتب في الكتالوج،
والتطبيق بيفتحه على الموبايل من غير نت.</p>
<p class="sub"><a class="link" href="/review/%s">رجوع لصفحة المراجعة</a></p>
""" % (PAGE_CSS, html.escape(token))]

    if fresh:
        parts.append("""<div class="row fresh"><div class="body">
<b>كود جديد لـ %s</b><br><span class="code">%s</span><br>
<span class="small">ابعتي الكود ده للمشتري. بيفتح الخلفية دي بس، على أي موبايل.</span>
</div></div>""" % (html.escape(fresh["id"]), html.escape(fresh["code"])))

    for image_id in sorted(paid_map):
        rec = paid_map[image_id]
        thumb = base + html.escape(rec.get("thumb", ""))
        mine = store.get(image_id, [])
        parts.append('<div class="row"><img src="%s" alt=""><div class="body">' % thumb)
        parts.append('<b>%s</b><br><span class="small">%d كود</span><br>' % (html.escape(image_id), len(mine)))
        for idx, entry in enumerate(mine):
            parts.append('<span class="code">%s</span> <span class="small">%s</span>'
                         % (html.escape(entry.get("pretty") or entry.get("code", "")),
                            html.escape(entry.get("at", "")[:10])))
            parts.append(""" <form method="post" action="/review/%s/codes/%s/revoke/%d" style="display:inline">
<button class="mini">امسحيه</button></form><br>""" % (html.escape(token), html.escape(image_id), idx))
        parts.append("""<form method="post" action="/review/%s/codes/%s/new" style="margin-top:6px">
<button class="mini">اعملي كود جديد</button></form>""" % (html.escape(token), html.escape(image_id)))
        parts.append("</div></div>")

    if not paid_map:
        parts.append('<div class="empty">مفيش خلفيات مدفوعة مسجلة.</div>')

    parts.append("</div></body></html>")
    return noindex(Response("".join(parts), mimetype="text/html"))


@app.route("/review/<token>/codes", methods=["GET"])
def codes_page(token):
    if not review_ok(token):
        abort(404)
    try:
        return render_codes(token)
    except Exception as e:
        app.logger.exception("codes failed: %s", e)
        return noindex(Response("خطأ في التخزين", mimetype="text/plain", status=503))


@app.route("/review/<token>/codes/<image_id>/new", methods=["POST"])
def codes_new(token, image_id):
    if not review_ok(token):
        abort(404)
    if not image_id.replace("-", "").isalnum():
        abort(404)
    with LOCK:
        paid_map = read_paid_map()
        rec = paid_map.get(image_id)
        if not rec:
            abort(404)
        cat = read_catalog()
        entry = catalog_entry(cat, image_id)
        if entry is None:
            abort(404)
        code = codes.pretty(codes.new_code())
        name = os.path.basename(rec.get("file") or rec.get("path") or "")
        if not name:
            abort(404)
        record = codes.wrap(code, "/p/" + name, image_id)
        wraps = entry.get("wraps") or []
        wraps.append(record)
        entry["wraps"] = wraps
        write_catalog(cat, "catalog: code for %s" % image_id)
        store = read_codes()
        store.setdefault(image_id, []).append({
            "code": codes.normalise(code), "pretty": code, "at": now_iso(),
        })
        write_codes(store)
    return render_codes(token, fresh={"id": image_id, "code": code})


@app.route("/review/<token>/codes/<image_id>/revoke/<int:index>", methods=["POST"])
def codes_revoke(token, image_id, index):
    if not review_ok(token):
        abort(404)
    with LOCK:
        store = read_codes()
        mine = store.get(image_id, [])
        if 0 <= index < len(mine):
            mine.pop(index)
            store[image_id] = mine
            write_codes(store)
            cat = read_catalog()
            entry = catalog_entry(cat, image_id)
            if entry is not None:
                wraps = entry.get("wraps") or []
                if 0 <= index < len(wraps):
                    wraps.pop(index)
                entry["wraps"] = wraps
                write_catalog(cat, "catalog: revoke a code for %s" % image_id)
    return redirect("/review/%s/codes" % token, code=303)



PAID_NAME = re.compile(r"^[0-9a-f]{32}\.(webp|mp4)$")


@app.route("/p/<name>", methods=["GET"])
def paid_file(name):
    """A bought image, at an address only a code reveals.

    The file lives in the private repo; this streams it. Nothing lists these
    names, and only the catalogue record opened by the buyer's code points here.
    """
    if not PAID_NAME.match(name or ""):
        abort(404)
    raw = STORE.get_raw(INBOX_REPO, "paid/%s" % name)
    if not raw:
        abort(404)
    resp = Response(raw, mimetype="video/mp4" if name.endswith(".mp4") else "image/webp")
    resp.headers["Cache-Control"] = "private, max-age=86400"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive, nosnippet"
    return resp


@app.route("/robots.txt")
def robots():
    return Response("User-agent: *\nDisallow: /\n", mimetype="text/plain")


@app.route("/healthz")
def healthz():
    return jsonify(ok=True, store="local" if LOCAL_STORE else "github")


@app.route("/")
def root():
    return noindex(Response("khalfiaty submissions. Nothing to see here.",
                            mimetype="text/plain"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
