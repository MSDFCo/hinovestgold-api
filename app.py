"""
Gold price web service.

Fetches the live salekgold price feed (prices_json.php), applies the same
buy/sell formula the salekgold panel uses in its front-end JavaScript, and
re-exposes the result as a clean JSON document.

Configuration is read from environment variables (see .env.example):
    SALEKGOLD_SESSID   (required) the PHPSESSID cookie for salekgold
    API_KEY            (optional) if set, callers must send this key
    CACHE_TTL          (optional) seconds to cache the upstream feed (default 4)

Endpoints:
    GET /          -> the price JSON (protected by API_KEY if set)
    GET /raw       -> raw salekgold response, for debugging (protected)
    GET /config    -> per-item config + computed values (protected)
    GET /health    -> liveness check (always public, no upstream call)

When the PHPSESSID expires you'll get a 502 from the protected routes. Log into
salekgold in your browser, copy the fresh PHPSESSID from the request headers
(DevTools -> Network), and update the SALEKGOLD_SESSID environment variable.
"""

import json
import os
import threading
import time
from datetime import datetime
from functools import wraps

import jdatetime
import requests
from flask import Flask, jsonify, request

app = Flask(__name__)

# --------------------------------------------------------------------------- #
# Configuration (from environment — never hardcode secrets)
# --------------------------------------------------------------------------- #
SOURCE_URL = "https://www.salekgold.com/panel/prices_json.php"

# Required. No default: the service refuses to fetch without it.
PHPSESSID = os.environ.get("SALEKGOLD_SESSID", "").strip()

# Optional. If set, every protected request must present this key, sent either
# as the "X-API-Key" header or the "?token=" query parameter.
API_KEY = os.environ.get("API_KEY", "").strip()

# How long (seconds) to reuse a fetched feed before hitting salekgold again.
# Protects your session from rate-limiting; the panel itself refreshes every 4s.
CACHE_TTL = float(os.environ.get("CACHE_TTL", "4"))

SOURCE_HEADERS = {
    "Accept": "text/html, */*; q=0.01",
    "Accept-Language": "en-US,en;q=0.9,fa;q=0.8",
    "Referer": "https://www.salekgold.com/panel/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
    ),
    "X-Requested-With": "XMLHttpRequest",
}

# Mesghal conversion factor used by the salekgold panel.
MESGHAL_FACTOR = 4.3318

# --------------------------------------------------------------------------- #
# Per-item baselines, taken verbatim from panel.html.
# Formula (identical for every item, only the constants change):
#     ekhtelaf      = price          - ekh_ref
#     ekh_comm      = sell_commission - comm_base   (/ 4.3318 if mesghal == 1)
#     buy           = buy_base  + ekhtelaf
#     sell          = sell_base + ekhtelaf + ekh_comm
# --------------------------------------------------------------------------- #
ITEM_CONFIG = {
    159: dict(title="آبشده نقد فردا",            ekh_ref=16591255,   buy_base=16591255.367284, sell_base=16556627.729812, comm_base=-100000),
    156: dict(title="آبشده نقد پسفردا",          ekh_ref=16665127,   buy_base=16665127.660557, sell_base=16618957.477261, comm_base=-150000),
    152: dict(title="آبشده با پوز و حساب ثابت",  ekh_ref=16591255,   buy_base=16614340.458932, sell_base=16591255.367284, comm_base=0),
    138: dict(title="سکه تمام ۸۶",              ekh_ref=167000000,  buy_base=167000000,       sell_base=166150000,       comm_base=-500000),
    135: dict(title="سکه نیم ۸۶",               ekh_ref=87850000,   buy_base=87850000,        sell_base=86450000,        comm_base=-900000),
    136: dict(title="سکه ربع ۸۶",               ekh_ref=48200000,   buy_base=48200000,        sell_base=46800000,        comm_base=-900000),
    148: dict(title="سکه تمام بانکی سال‌پایین",  ekh_ref=163800000,  buy_base=163800000,       sell_base=161800000,       comm_base=-1400000),
}

# Which items (and in what order) appear in the / output.
OUTPUT_ITEMS = [159, 138, 135, 136]


def json_response(payload, status=200):
    """JSON response with unicode preserved (Persian stays readable)."""
    return app.response_class(
        response=json.dumps(payload, ensure_ascii=False),
        status=status,
        mimetype="application/json; charset=utf-8",
    )


# --------------------------------------------------------------------------- #
# API-key protection
# --------------------------------------------------------------------------- #
def require_api_key(view):
    """Reject the request unless the configured API key is presented.

    A no-op when API_KEY is unset (open service)."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if API_KEY:
            supplied = request.headers.get("X-API-Key") or request.args.get("token", "")
            if supplied != API_KEY:
                return json_response({"success": False, "error": "Unauthorized"}, 401)
        return view(*args, **kwargs)
    return wrapper


# --------------------------------------------------------------------------- #
# Pricing
# --------------------------------------------------------------------------- #
def compute_item(item_id, feed):
    """Return (buy, sell, mesghal_buy, mesghal_sell) for one item id."""
    cfg = ITEM_CONFIG[item_id]
    rec = feed[str(item_id)]

    price = float(rec["price"])
    mesghal = float(rec["mesghal"])
    commission = float(rec["sell_commission"])

    ekhtelaf = price - cfg["ekh_ref"]
    ekh_comm = commission - cfg["comm_base"]
    if mesghal == 1:
        ekh_comm = ekh_comm / MESGHAL_FACTOR

    buy = round(cfg["buy_base"] + ekhtelaf)
    sell = round(cfg["sell_base"] + ekhtelaf + ekh_comm)

    mesghal_buy = round(buy * MESGHAL_FACTOR / 1000) * 1000
    mesghal_sell = round(sell * MESGHAL_FACTOR / 1000) * 1000

    return buy, sell, mesghal_buy, mesghal_sell


# --------------------------------------------------------------------------- #
# Upstream fetch with a small in-memory cache
# --------------------------------------------------------------------------- #
_cache = {"feed": None, "ts": 0.0}
_cache_lock = threading.Lock()


def fetch_feed():
    """Return the salekgold JSON, served from cache within CACHE_TTL seconds.

    Raises on network / auth / parse errors. Requires SALEKGOLD_SESSID."""
    if not PHPSESSID:
        raise RuntimeError("SALEKGOLD_SESSID is not set.")

    now = time.monotonic()
    with _cache_lock:
        if _cache["feed"] is not None and (now - _cache["ts"]) < CACHE_TTL:
            return _cache["feed"]

    resp = requests.get(
        SOURCE_URL,
        headers=SOURCE_HEADERS,
        cookies={"PHPSESSID": PHPSESSID},
        timeout=20,
    )
    resp.raise_for_status()
    # If the cookie expired, the server returns HTML (login page) -> .json() fails.
    feed = resp.json()

    with _cache_lock:
        _cache["feed"] = feed
        _cache["ts"] = time.monotonic()
    return feed


def build_output(feed):
    """Map the salekgold items into the target JSON shape."""
    data = []
    for item_id in OUTPUT_ITEMS:
        cfg = ITEM_CONFIG[item_id]
        buy, sell, _mb, _ms = compute_item(item_id, feed)
        data.append({
            "item": cfg["title"],
            "خرید": buy,    # buy price
            "فروش": sell,   # sell price
            "unit": "toman",
        })

    now = datetime.now()
    return {
        "success": True,
        "count": len(data),
        # last_update is the Jalali (Persian) date+time, e.g. 1405/03/25 16:52:08
        "last_update": jdatetime.datetime.now().strftime("%Y/%m/%d %H:%M:%S"),
        "timestamp": int(now.timestamp()),
        "data": data,
    }


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@app.route("/")
@require_api_key
def prices():
    try:
        feed = fetch_feed()
    except requests.exceptions.JSONDecodeError:
        return json_response({"success": False, "error": "Source did not return JSON - PHPSESSID likely expired."}, 502)
    except (requests.exceptions.RequestException, RuntimeError) as exc:
        return json_response({"success": False, "error": str(exc)}, 502)

    return json_response(build_output(feed))


@app.route("/raw")
@require_api_key
def raw():
    """Pass-through of the original salekgold response, for debugging."""
    try:
        return json_response(fetch_feed())
    except (requests.exceptions.RequestException, RuntimeError) as exc:
        return json_response({"success": False, "error": str(exc)}, 502)


@app.route("/config")
@require_api_key
def config():
    """Return the per-item baseline config plus live buy/sell values."""
    try:
        feed = fetch_feed()
    except (requests.exceptions.RequestException, RuntimeError) as exc:
        return json_response({"success": False, "error": str(exc)}, 502)

    result = {}
    for item_id, cfg in ITEM_CONFIG.items():
        buy, sell, mesghal_buy, mesghal_sell = compute_item(item_id, feed)
        result[item_id] = {
            **cfg,
            "buy": buy,
            "sell": sell,
            "mesghal_buy": mesghal_buy,
            "mesghal_sell": mesghal_sell,
        }

    return json_response(result)


@app.route("/health")
def health():
    """Liveness check — public, no upstream call, no secrets revealed."""
    return jsonify(status="ok")


if __name__ == "__main__":
    # Development only. In production this file is served by gunicorn/waitress
    # (see Dockerfile) and this block is not executed.
    app.run(host="127.0.0.1", port=5000, debug=False)
