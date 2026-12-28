# khalfiaty-submit

Submission service for the "خلفياتي" wallpaper app.

- `POST /api/submit` — the app sends one image plus a device id. The image is validated,
  rotated, resized to 2160px max and re-encoded (which strips EXIF), then stored as *pending*
  in a private repo. Nothing is public at this point.
- `GET /review/<secret>` — Heba's private page. Grid of pending images with موافق / رفض.
- Approving copies the image into the public `khalfiaty` repo and adds it to
  `community/manifest.json`, which GitHub Pages serves; the app reads that manifest.
- Rejecting deletes the pending image.

Env vars: `GH_TOKEN`, `REVIEW_TOKEN`, optional `GH_OWNER`, `INBOX_REPO`, `PUBLIC_REPO`.
