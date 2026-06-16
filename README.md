# Gold API

A small web service that fetches the live salekgold price feed, applies the
salekgold panel's own buy/sell formula, and re-exposes it as clean JSON.

## Endpoints

| Route      | Description                                   | Auth |
|------------|-----------------------------------------------|------|
| `GET /`        | Price JSON (the main output)              | API key* |
| `GET /raw`     | Raw salekgold response (debugging)        | API key* |
| `GET /config`  | Per-item config + computed values         | API key* |
| `GET /health`  | Liveness check                            | public |

\* Only enforced when `API_KEY` is set in the environment.

## Configuration

All config is via environment variables — see [.env.example](.env.example).

| Variable           | Required | Purpose |
|--------------------|----------|---------|
| `SALEKGOLD_SESSID` | yes      | PHPSESSID cookie from a logged-in salekgold session |
| `API_KEY`          | no       | If set, callers must send `X-API-Key` header or `?token=` |
| `CACHE_TTL`        | no       | Seconds to cache upstream feed (default 4) |

When the cookie expires the protected routes return `502`; refresh
`SALEKGOLD_SESSID` with a new PHPSESSID from your browser.

## Run with Docker (recommended)

```bash
cp .env.example .env        # then edit .env and set SALEKGOLD_SESSID
docker compose up -d --build
```

The service listens on `127.0.0.1:5000` (localhost only). Test it:

```bash
curl http://127.0.0.1:5000/health
curl http://127.0.0.1:5000/            # add -H "X-API-Key: ..." if API_KEY is set
```

To view logs / stop:

```bash
docker compose logs -f
docker compose down
```

## Production deployment

1. Run the container (above) — it binds to localhost only.
2. Put **nginx** (or Caddy) in front for TLS — see [nginx.conf.example](nginx.conf.example).
3. Get a free certificate: `sudo certbot --nginx -d yourdomain.com`.
4. Open only ports 22/80/443 on the firewall:
   ```bash
   sudo ufw allow 22,80,443/tcp && sudo ufw enable
   ```

Request flow:

```
Internet -> nginx (443, HTTPS) -> gunicorn (127.0.0.1:5000) -> app.py -> salekgold
```

## Local development (no Docker)

```bash
pip install -r requirements.txt
# Linux/macOS
export SALEKGOLD_SESSID="your_cookie"
python app.py
# Windows PowerShell
$env:SALEKGOLD_SESSID="your_cookie"; python app.py
```
