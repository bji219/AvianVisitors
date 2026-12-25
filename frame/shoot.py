#!/usr/bin/env python3
"""Screenshot the live AvianVisitors collage for the e-ink frame.

Loads the real site (the LAN default http://birdnet.local, or a forwarded
public URL) at a portrait viewport, hides the controls, sets the frame
titles, and rewrites a few of the page's own apt.js tunables at capture time
(cluster bias, count-to-size exponent, a rare-bird floor). The result is the
actual website, framed for the wall, with no changes to AvianVisitors.

Needs a real headless browser, so it runs on any 64-bit capable machine,
including the frame's own Pi (3 A+ / Zero 2 W) but NOT an original ARMv6
Pi Zero W. Writes a 1200x1600 PNG; display.py turns it into panel pixels.

  pip install playwright && playwright install chromium
  python3 shoot.py --url https://bird.onethreenine.net \
      --title "onethreenine birds" --subtitle "heard today" --out frame.png
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import http.server
import json
import os
import re
import socketserver
import sys
import threading
import urllib.parse

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from species_cap import cap_species  # noqa: E402  (beside this file, no deps)

# The second line of a rare visitor's label on the collage.
RARE_NOTE = "rare visitor"


def rotation_turn(now: dt.datetime) -> int:
    """Which turn of the collage's rotation a render at `now` (local) shows.
    Each quarter of the day is its own turn, so the 06:00, 12:00 and 18:00
    redraws (rendered at :45 the hour before) each show different birds, and
    a "Refresh now" keeps the turn its quarter already had."""
    return now.date().toordinal() * 4 + now.hour // 6

# --bird-weather resolves cutouts from the local clone first, then falls back to
# the repo's raw GitHub URLs: a fresh install needs no illustration redeploy,
# upstream additions arrive with a git pull, and cutouts you generate and copy
# into the clone render even before they reach GitHub.
RAW_ILLUSTRATIONS = ("https://raw.githubusercontent.com/Twarner491/AvianVisitors/"
                     "avian-visitors/avian/assets/illustrations/")

# Hide the controls and the other views, freeze animations. Titles + collage
# stay. Injected before first paint.
HIDE_CSS = """
  .top, .slider, .return-to-atlas, .menu-shell, #menu-dd, #detail-modal, #about-modal,
  .admin-screen, #collageTip, .modal-backdrop, #v1, #v2 { display: none !important; }
  .views { transform: none !important; }
  *, *::before, *::after { animation: none !important; transition: none !important; }
  html, body { background: var(--paper, #efece0) !important; }
"""


def _frame_css(headline_px, eyebrow_px, lowercase, pad_top, pad_side, pad_bottom, collage_vh):
    css = (
        f".stage {{ padding: {pad_top}px {pad_side}px {pad_bottom}px !important;"
        f" box-sizing: border-box !important; justify-content: center !important; }}"
        f".views {{ flex: 0 0 auto !important; height: {collage_vh}vh !important; }}"
        f".view#v0 {{ height: 100% !important; flex: 1 1 100% !important; padding: 6px 0 !important; }}"
        f".gcollage {{ max-width: none !important; }}"
        f".static-head {{ padding: 0 8px 14px !important; }}"
        f".static-head .pre {{ font-size: {eyebrow_px}px !important; }}"
        f".static-head h1 {{ font-size: {headline_px}px !important; }}"
        ".gtile-label text { fill: #000 !important; filter: none !important;"
        " font-weight: 400 !important; }"
        ".empty-nest .empty { font-size: 18px !important; font-weight: 650 !important;"
        " letter-spacing: 0.12em !important; color: #242424 !important; }"
    )
    if lowercase:
        css += ".static-head h1 { text-transform: none !important; }"
    return css


def _safe_continue(route):
    try:
        route.continue_()
    except Exception:
        pass


def _frame_url(url, bird_names):
    """Set the frame's label preference without disturbing other URL state."""
    parts = urllib.parse.urlsplit(url)
    query = [(key, value) for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if key != "labels"]
    query.append(("labels", "1" if bird_names else "0"))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def _wait_for_collage(page, species_count, timeout_ms):
    """Wait until the page has drawn the list it was given. The empty state is
    on screen while the list loads and, on a slow Pi, for a moment after it
    arrives, so it only counts when the list really was empty. An unknown count
    (the list could not be rewritten) accepts either, as before."""
    selector = ".gtile" if species_count else ".gtile, .empty"
    page.wait_for_selector(selector, state="attached", timeout=timeout_ms)


def _make_api_handler(floor_frac, window_hours, auth, species=None, max_species=0, rarity=None,
                      seen=None, keep_top=None, rare_max_days=None, turn=0):
    """Re-window action=recent (to preview busy days) and floor the rarest
    counts so the packer draws them a little larger. With `species` set
    (--bird-weather), serve that list for recent and an empty body for the
    other views, which have no backend in that mode. With max_species set,
    keep only that many birds, one of them the rarest visitor (species_cap):
    the `keep_top` most heard, and the rest of the window by `turn`. With
    `rare_max_days` set the rare visitor really is rare for the yard, so its
    label gets a second line saying so. `seen`, if given, gets "species": how
    many birds the page was sent."""
    def handler(route):
        req = route.request
        if "action=recent" not in req.url:
            if species is not None:
                return route.fulfill(status=200, content_type="application/json", body="{}")
            return route.continue_()
        try:
            if species is not None:
                data = {"hours": int(window_hours or 24), "species": species, "as_of": ""}
            else:
                url = re.sub(r"hours=\d+", f"hours={int(window_hours)}", req.url) if window_hours else req.url
                kw = {"url": url}
                if auth:
                    kw["headers"] = {**req.headers, "authorization": auth}
                data = route.fetch(**kw).json()
            sp = data.get("species", [])
            heard = len(sp)
            sp, rare = cap_species(sp, max_species, rarity or {}, keep_top=keep_top,
                                   turn=turn, rare_max_days=rare_max_days)
            data["species"] = sp
            if seen is not None:
                seen["species"] = len(sp)
            if rare is not None:
                name = rare.get("com") or rare.get("sci")
                days = (rarity or {}).get(rare.get("sci"), 0)
                print(f"rare slot: {name} (heard on {days} days)", file=sys.stderr)
                if rare_max_days is not None:
                    rare["label"] = f"{name}\n{RARE_NOTE}"
            elif rare_max_days is not None and max_species:
                print("rare slot: no rare visitor in the window", file=sys.stderr)
            if max_species and heard > len(sp):
                print(f"collage: {len(sp)} of {heard} birds, turn {turn}: "
                      + ", ".join(s.get("com") or s.get("sci") or "?" for s in sp), file=sys.stderr)
            if sp and floor_frac > 0:
                floor = max((s.get("n") or 1) for s in sp) * floor_frac
                for s in sp:
                    if (s.get("n") or 1) < floor:
                        s["n"] = max(1, round(floor))
            route.fulfill(status=200, content_type="application/json", body=json.dumps(data))
        except Exception as e:
            print(f"recent-API rewrite skipped: {e}", file=sys.stderr)
            _safe_continue(route)
    return handler


def _serve_frontend(directory):
    """Serve the static collage frontend on a free localhost port (daemon thread)."""
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    def make(*args, **kwargs):
        return Quiet(*args, directory=directory, **kwargs)

    httpd = socketserver.TCPServer(("127.0.0.1", 0), make)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def _make_cutout_handler(base, local_dir=None):
    """Resolve each cutout.php lookup to the bird's illustration. Serve a local
    file first when `local_dir` has it - that is how cutouts you generate and copy
    into the clone render before they reach GitHub - otherwise 302 to the raw
    GitHub copy. Trusts species_for_zip to pre-filter to drawable slugs, so the
    GitHub fallback only lands on a missing file if the repo is mid-update."""
    def handler(route):
        try:
            params = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
            slug = re.sub(r"[^a-z0-9]+", "-", (params.get("sci") or [""])[0].lower()).strip("-")
            if (params.get("pose") or ["1"])[0] == "2":
                slug += "-2"
            if local_dir:
                local = os.path.join(local_dir, slug + ".png")
                if os.path.isfile(local):
                    return route.fulfill(path=local)
            route.fulfill(status=302, headers={"location": base + slug + ".png"})
        except Exception:
            _safe_continue(route)
    return handler


def _make_js_handler(xbias, ybias, count_exp, pad, label_min_px, auth, misses):
    """Rewrite the collage tunables inside the page's apt.js at capture time."""
    def handler(route):
        try:
            kw = {"headers": {**route.request.headers, "authorization": auth}} if auth else {}
            js = route.fetch(**kw).text()
            for pat, repl in ((r"var xBias = narrow \? 1 : T\.ellipseAspectBias;", f"var xBias = {xbias};"),
                              (r"var yBias = narrow \? 1\.7 : 1;", f"var yBias = {ybias};"),
                              (r"countExp:\s*[\d.]+,", f"countExp: {count_exp},"),
                              (r"var pad = narrow \? Math\.max\(1, COLLAGE_PAD - 1\) : COLLAGE_PAD;", f"var pad = {pad};"),
                              (r"var LABEL_MIN_PX = \d+;", f"var LABEL_MIN_PX = {int(label_min_px)};")):
                js, n = re.subn(pat, repl, js)
                if not n:
                    misses.append(pat)
            route.fulfill(status=200, content_type="application/javascript; charset=utf-8", body=js)
        except Exception as e:
            print(f"apt.js rewrite skipped: {e}", file=sys.stderr)
            _safe_continue(route)
    return handler


def shoot(url, out, *, title=None, subtitle=None, vw=600, vh=800, dsf=2,
          headline_px=42, eyebrow_px=18, lowercase=False,
          mat=0.04, collage_vh=52, cluster_xbias=1.0, cluster_ybias=1.2,
          count_exp=0.4, cluster_pad=1, label_min_px=11, small_floor=0.04, window_hours=None,
          timeout_ms=45000, user=None, password=None, species=None, cutout_base=None,
          cutout_local=None, empty_text="listening for birds…", bird_names=False,
          max_species=0, rarity=None, keep_top=None, rare_max_days=None, turn=None):
    pad_side, pad_top, pad_bottom = int(vw * mat), int(vh * mat * 0.92), int(vh * mat)
    auth = "Basic " + base64.b64encode(f"{user}:{password or ''}".encode()).decode() if user else None

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--force-color-profile=srgb", "--disable-dev-shm-usage"])
        try:
            ctx_kw = {
                "viewport": {"width": vw, "height": vh},
                "device_scale_factor": dsf,
                "color_scheme": "light",
            }
            if user:
                ctx_kw["http_credentials"] = {"username": user, "password": password or ""}
            page = browser.new_context(**ctx_kw).new_page()
            # Covers calls without their own timeout, e.g. page.screenshot,
            # whose 30s default is too short for a loaded Pi 3B.
            page.set_default_timeout(timeout_ms)
            misses = []
            seen = {}
            if turn is None:
                turn = rotation_turn(dt.datetime.now())
            page.route("**/birdnet-api.php**", _make_api_handler(
                small_floor, window_hours, auth, species, max_species, rarity, seen,
                keep_top=keep_top, rare_max_days=rare_max_days, turn=turn))
            page.route("**/apt.js*", _make_js_handler(
                cluster_xbias, cluster_ybias, count_exp, cluster_pad,
                label_min_px, auth, misses))
            if bird_names:
                hand_font = os.path.realpath(os.path.join(
                    os.path.dirname(__file__), "..", "avian", "frontend", "fonts", "Caveat.ttf"))
                if not os.path.isfile(hand_font):
                    raise RuntimeError("collage label font is missing")
                page.route("**/avian/frontend/fonts/Caveat.ttf*",
                           lambda route: route.fulfill(path=hand_font))
            if cutout_base:
                page.route("**/cutout.php*", _make_cutout_handler(cutout_base, cutout_local))

            css = HIDE_CSS + _frame_css(headline_px, eyebrow_px, lowercase, pad_top, pad_side, pad_bottom, collage_vh)
            page.add_init_script(
                "document.addEventListener('DOMContentLoaded',function(){"
                "var s=document.createElement('style');s.textContent=" + json.dumps(css) +
                ";document.head.appendChild(s);});")

            # The page shows its empty state while the bird list is loading, so
            # waiting for "a tile or the empty state" alone captures an empty
            # nest whenever the recent query is slow (a busy station's is ~2 s).
            # Wait for the list itself first; then .empty really means no birds.
            with page.expect_response(lambda r: "action=recent" in r.url,
                                      timeout=timeout_ms) as recent:
                resp = page.goto(_frame_url(url, bird_names), wait_until="domcontentloaded",
                                 timeout=timeout_ms)
                if resp is None or not resp.ok:
                    raise RuntimeError(f"site returned {resp.status if resp else 'no response'}")
            recent.value  # noqa: B018 (raises if it never came)
            if bird_names:
                font_loaded = page.evaluate(
                    "async () => { const f = await document.fonts.load('600 16px Hand');"
                    " await document.fonts.ready;"
                    " return f.length > 0 && document.fonts.check('600 16px Hand'); }")
                if not font_loaded:
                    raise RuntimeError("collage label font did not load")
            # Wait for the collage, or for the empty-state element the page shows
            # when the mic has heard nothing yet, so a birdless frame renders a
            # clean title card fast instead of hanging until the timeout. A page
            # with neither still times out here and stays fatal (keep last frame).
            _wait_for_collage(page, seen.get("species"), timeout_ms)
            if page.query_selector(".gtile") is not None:
                try:
                    page.wait_for_function(
                        "() => { const t=[...document.querySelectorAll('.gtile img')];"
                        " return t.length>0 && t.every(i=>i.complete && i.naturalWidth>0); }",
                        timeout=timeout_ms)
                except PWTimeout:
                    print("some illustrations did not finish loading; capturing anyway", file=sys.stderr)
                if bird_names:
                    missing_labels = page.evaluate(
                        "() => [...document.querySelectorAll('.gtile')]"
                        ".filter(t => !t.querySelector('.gtile-label text'))"
                        ".map(t => t.getAttribute('data-sci') || '?')")
                    if missing_labels:
                        raise RuntimeError(
                            "frame labels missing for: " + ", ".join(missing_labels))
            elif page.query_selector(".nest-img") is not None:
                # Birdless empty state: wait for the nest illustration to load so
                # the frame never captures a blank collage area.
                try:
                    page.wait_for_function(
                        "() => { const n=document.querySelector('.nest-img');"
                        " return n && n.complete && n.naturalWidth>0; }",
                        timeout=timeout_ms)
                except PWTimeout:
                    print("nest illustration did not finish loading; capturing anyway", file=sys.stderr)
            if misses:
                raise RuntimeError(f"apt.js tunables not found ({len(misses)}); refusing to ship a half-tuned frame")

            if title is not None:
                # An empty title drops the eyebrow line altogether: on a small
                # panel it is too small to read.
                page.evaluate("t=>{const e=document.querySelector('.static-head .pre'); if(!e)return;"
                              " if(t){e.textContent=t;}else{e.style.setProperty('display','none','important');}}",
                              title)
            if subtitle is not None:
                page.evaluate("s=>{const e=document.querySelector('.static-head h1'); if(e)e.textContent=s;}", subtitle)
            # Set the empty-state line for a birdless frame (the mic hasn't heard
            # anything yet, or BirdWeather has no recent detections) and
            # darken it so it survives the e-ink dither and the matting step's ink
            # detection (a no-op once there are birds). empty_text=None hides the
            # line entirely: the gen 3 frame shows the bare nest, no words.
            if empty_text is None:
                page.evaluate("() => { const e = document.querySelector('.empty'); if (e) e.style.display = 'none'; }")
            else:
                page.evaluate("(t) => { const e = document.querySelector('.empty'); if (e) e.textContent = t; }", empty_text)
            page.wait_for_timeout(250)
            # clip is CSS px; device_scale_factor scales the PNG to vw*dsf by vh*dsf = 1200x1600
            page.screenshot(path=out, clip={"x": 0, "y": 0, "width": vw, "height": vh})
        finally:
            browser.close()
    return out


def shoot_birdweather(out, species, *, title=None, subtitle=None, timeout_ms=45000, **look):
    """Render `species` ([{sci,com,n}]) as the BirdWeather collage into `out`.

    The mic path screenshots a live site; this builds the same page from a
    species list instead. It serves the bundled frontend on localhost, feeds it
    the species, and routes cutouts to the local clone first then GitHub, so the
    --bird-weather CLI and display.py's inline render share one setup. An empty
    list renders the page's empty-state card, the same as the mic mode. `look`
    overrides any shoot() tunable (the CLI passes its flags through)."""
    if species is None:
        raise RuntimeError("shoot_birdweather needs a species list")
    here = os.path.dirname(os.path.abspath(__file__))
    _httpd, port = _serve_frontend(os.path.join(here, "..", "avian", "frontend"))
    cutout_local = os.path.join(here, "..", "avian", "assets", "illustrations")
    # BirdWeather's flat 7-day counts need a steeper exponent for the same hero
    # hierarchy; the slightly smaller titles match the mic frame's optical weight.
    # A birdless BirdWeather frame says "no recent detections", not "listening".
    for k, v in (("count_exp", 1.0), ("headline_px", 39), ("eyebrow_px", 17),
                 ("empty_text", "no recent detections")):
        look.setdefault(k, v)
    return shoot(f"http://127.0.0.1:{port}/", out,
                 title="Avian Visitors" if title is None else title,
                 subtitle="Heard Today" if subtitle is None else subtitle,
                 species=species, cutout_base=RAW_ILLUSTRATIONS, cutout_local=cutout_local,
                 timeout_ms=timeout_ms, **look)


def main():
    ap = argparse.ArgumentParser(description="Screenshot the AvianVisitors collage for the e-ink frame.")
    ap.add_argument("--url", default="http://birdnet.local")
    ap.add_argument("--out", default="frame.png")
    ap.add_argument("--title")
    ap.add_argument("--subtitle")
    ap.add_argument("--lowercase", action="store_true")
    ap.add_argument("--headline-px", type=int, default=None,
                    help="headline font px; default 42 for the mic, 39 for --bird-weather")
    ap.add_argument("--eyebrow-px", type=int, default=None,
                    help="eyebrow font px; default 18 for the mic, 17 for --bird-weather")
    ap.add_argument("--mat", type=float, default=0.04)
    ap.add_argument("--collage-vh", type=float, default=52)
    ap.add_argument("--cluster-xbias", type=float, default=1.0)
    ap.add_argument("--cluster-ybias", type=float, default=1.2)
    ap.add_argument("--count-exp", type=float, default=None,
                    help="count-to-size exponent; default 0.4 for the mic, 1.0 for --bird-weather")
    ap.add_argument("--cluster-pad", type=int, default=1)
    ap.add_argument("--small-floor", type=float, default=0.04)
    ap.add_argument("--window-hours", type=int)
    ap.add_argument("--bird-weather", action="store_true",
                    help="render from BirdWeather data for --zip or --station-id")
    ap.add_argument("--zip", help="ZIP / postal code; use one BirdWeather locator")
    ap.add_argument("--station-id", help="public numeric BirdWeather station ID")
    ap.add_argument("--bw-days", type=int, default=7, help="--bird-weather lookback window in days")
    ap.add_argument("--bw-country", default="us", help="--bird-weather geocoder country code")
    ap.add_argument("--width", type=int, default=600)
    ap.add_argument("--height", type=int, default=800)
    ap.add_argument("--dsf", type=int, default=2)
    ap.add_argument("--user")
    ap.add_argument("--password")
    ap.add_argument("--bird-names", action="store_true",
                    help="show common names along the birds")
    ap.add_argument("--timeout", type=int, default=45000)
    ap.add_argument("--max-species", type=int, default=0,
                    help="draw at most N birds, one of them the rarest visitor (0 = no cap)")
    ap.add_argument("--rarity", help="JSON {scientific name: days heard} for the rare slot")
    ap.add_argument("--keep-top", type=int,
                    help="with --max-species: always draw this many of the most heard; the "
                         "rest of the window takes turns in the slots left (default: N - 1)")
    ap.add_argument("--rare-max-days", type=int,
                    help="with --max-species: the rare slot only for a bird heard on at most this "
                         "many days of the --rarity lookback, labelled 'rare visitor'")
    ap.add_argument("--turn", type=int,
                    help="which turn of the rotation to draw (default: from the time of day)")
    a = ap.parse_args()
    if (a.zip or a.station_id) and not a.bird_weather:
        print("--zip and --station-id only apply with --bird-weather", file=sys.stderr)
        sys.exit(2)
    if a.bird_weather:
        if bool(a.zip) == bool(a.station_id):
            print("--bird-weather needs exactly one of --zip or --station-id", file=sys.stderr)
            sys.exit(2)
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import birdweather
        if a.station_id:
            species = birdweather.species_for_station(a.station_id, days=a.bw_days)
            source = f"BirdWeather station {birdweather.station_id(a.station_id)}"
        else:
            species = birdweather.species_for_zip(a.zip, country=a.bw_country, days=a.bw_days)
            source = f"ZIP {a.zip}"
        if not species:
            print(f"no drawable birds for {source}; nothing to render", file=sys.stderr)
            sys.exit(3)
        # Pass the CLI's look flags through; shoot_birdweather fills the bird-weather
        # defaults (steeper count exponent, smaller titles) for anything left unset.
        look = {k: v for k, v in (("count_exp", a.count_exp), ("headline_px", a.headline_px),
                                  ("eyebrow_px", a.eyebrow_px)) if v is not None}
        look.update(vw=a.width, vh=a.height, dsf=a.dsf, mat=a.mat, collage_vh=a.collage_vh,
                    cluster_xbias=a.cluster_xbias, cluster_ybias=a.cluster_ybias,
                    cluster_pad=a.cluster_pad, small_floor=a.small_floor, lowercase=a.lowercase,
                    window_hours=a.window_hours, user=a.user, password=a.password,
                    bird_names=a.bird_names)
        try:
            shoot_birdweather(a.out, species, title=a.title, subtitle=a.subtitle,
                              timeout_ms=a.timeout, **look)
        except Exception as e:
            print(f"shoot failed: {e}", file=sys.stderr)
            sys.exit(1)
        print(f"wrote {a.out}")
        return
    # Mic path: screenshot the live AvianVisitors site at --url.
    rarity = {}
    if a.rarity:
        try:
            with open(a.rarity, encoding="utf-8") as fh:
                rarity = json.load(fh)
        except (OSError, ValueError) as e:
            print(f"rarity file unreadable ({e}); rare slot by confidence only", file=sys.stderr)
    count_exp = a.count_exp if a.count_exp is not None else 0.4
    headline_px = a.headline_px if a.headline_px is not None else 42
    eyebrow_px = a.eyebrow_px if a.eyebrow_px is not None else 18
    try:
        shoot(a.url, a.out, title=a.title, subtitle=a.subtitle, vw=a.width, vh=a.height, dsf=a.dsf,
              headline_px=headline_px, eyebrow_px=eyebrow_px, lowercase=a.lowercase,
              mat=a.mat, collage_vh=a.collage_vh, cluster_xbias=a.cluster_xbias,
              cluster_ybias=a.cluster_ybias, count_exp=count_exp, cluster_pad=a.cluster_pad,
              small_floor=a.small_floor,
              window_hours=a.window_hours, timeout_ms=a.timeout, user=a.user, password=a.password,
              bird_names=a.bird_names, max_species=a.max_species, rarity=rarity,
              keep_top=a.keep_top, rare_max_days=a.rare_max_days, turn=a.turn)
    except Exception as e:
        print(f"shoot failed: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
