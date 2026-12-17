# FishDepth

Ad-free marine / inland-lake depth chartplotter for Andrew Van Ek, hosted on
his home NUC (Python stdlib HTTP service on 127.0.0.1:8098, Tailscale HTTPS
:8446) and opened from the Service Launcher.

- **Contours:** NOAA ENC (local S-57 store, Great Lakes) + Michigan GIS
  inland-lake surveys; historical DNR paper survey sheets (georeferenced
  overlays) for lakes the state never digitized, e.g. Upper/Lower Crooked
  Lake. Coverage gaps are stated, never filled with invented data.
- **Startup:** centers on the device geolocation fix; on denial/timeout it
  shows a West Michigan fallback view with a plain message.
- **Labels:** depth FT badges are budget-capped by zoom (few zoomed out,
  more zoomed in) with collision rejection.
- **Heading:** explicit Enable-compass tap for iOS motion/orientation
  permission (no fake 000° before a real fix); north-up / heading-up toggle
  (heading-up rotates the chart so travel direction is up, arrow fixed).
- **Version:** see `VERSION` (shown in the app header and `/api/health`).

Run: `python3 server.py` (ENC store in `data/enc/`, rebuild with
`ingest_enc.py`; survey sheets in `data/dnr/`).
Tests: `python3 -m unittest discover -p "test_*.py"` and
`node test_labels.cjs && node test_viewport.cjs && node test_ui.cjs`.
