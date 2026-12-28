"""Local check of the paid-code flow: no GitHub, no network."""
import json, os, shutil, sys, tempfile

root = tempfile.mkdtemp(prefix="khs-")
os.environ["LOCAL_STORE"] = root
os.environ["REVIEW_TOKEN"] = "test-token"

for repo, path, src in [
    ("khalfiaty-inbox", "paid_map.json", "/workspace/keys/paid-map.json"),
    ("khalfiaty", "catalog.json", "/workspace/khalfiaty/catalog.json"),
]:
    dst = os.path.join(root, repo, path)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy(src, dst)

import app as server
import wrap

client = server.app.test_client()
tok = "test-token"

page = client.get("/review/%s/codes" % tok)
assert page.status_code == 200, page.status_code
body = page.get_data(as_text=True)
assert "4k-01" in body and "paid-cute-01" in body, "images not listed"
print("codes page lists the paid images: ok")

res = client.post("/review/%s/codes/4k-01/new" % tok)
assert res.status_code == 200, res.status_code
html = res.get_data(as_text=True)
import re
m = re.search(r'class="code">([2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4})<', html)
assert m, "no code in the answer"
code = m.group(1)
print("code minted:", code)

cat = json.load(open(os.path.join(root, "khalfiaty", "catalog.json")))
entry = [im for c in cat["categories"] for im in c["images"] if im.get("id") == "4k-01"][0]
assert len(entry["wraps"]) == 1, entry
path = wrap.unwrap(code, entry["wraps"][0], "4k-01")
print("catalogue carries the wrap, opens to:", path)
paid = json.load(open("/workspace/keys/paid-map.json"))
assert path == paid["4k-01"]["path"], (path, paid["4k-01"]["path"])
assert wrap.unwrap("AAAA-BBBB-CCCC", entry["wraps"][0], "4k-01") is None
print("wrong code opens nothing: ok")

codes = json.load(open(os.path.join(root, "khalfiaty-inbox", "codes.json")))
assert codes["4k-01"][0]["pretty"] == code
print("code kept in the private store: ok")

res = client.post("/review/%s/codes/4k-01/revoke/0" % tok)
assert res.status_code == 303
cat = json.load(open(os.path.join(root, "khalfiaty", "catalog.json")))
entry = [im for c in cat["categories"] for im in c["images"] if im.get("id") == "4k-01"][0]
assert entry["wraps"] == [], entry
print("revoke removes the wrap: ok")

res = client.post("/review/%s/codes/4k-01/new" % tok)
assert res.status_code == 200
print("second code after revoke: ok")

bad = client.get("/review/wrong/codes")
assert bad.status_code == 404
print("wrong token is 404: ok")
print("ALL CODE TESTS PASS")
