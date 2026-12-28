# Invoice Portal on TrueNAS SCALE (phase 2)

Two portals (QNA Publication, Hulkenstein), admin/user login, Postgres on the NAS.
The database stays LAN-only. Only the portal is exposed, through Cloudflare Tunnel.

## 1. Custom app YAML

TrueNAS UI → Apps → Discover → ⋮ → Install via YAML. Name: `invoice-portal`.

```yaml
services:
  invoice-portal:
    image: ghcr.io/aponanil1-web/qna-invoice:latest
    container_name: invoice-portal
    restart: unless-stopped
    environment:
      PORT: "8088"
      DATABASE_URL: "postgresql://qna_invoice:REPLACE_WITH_DB_PASSWORD@192.168.100.246:5432/qna_invoice"
      ADMIN_USER: "admin"
      ADMIN_PASSWORD: "REPLACE_WITH_ADMIN_PASSWORD"
      SESSION_SECRET: "REPLACE_WITH_LONG_RANDOM_STRING"
    ports:
      - "8088:8088"
```

Notes:
- First run creates its own tables (`portals`, `app_users`, `portal_invoices`,
  `portal_invoice_items`). It does NOT touch the hand-made `invoices` /
  `invoice_items` tables; if they exist, their rows are imported once into the
  QNA portal (memo 4829/4830/4831). Hulkenstein starts empty, first memo 1.
- `ADMIN_USER`/`ADMIN_PASSWORD` only bootstrap the first admin when no users
  exist. Change the password later from the Users tab.
- Open `http://192.168.100.246:8088` on the LAN to test before the tunnel.
- Close the router port-forward for 5432. Postgres must not be on the internet.

## 2. Cloudflare Tunnel (portal from anywhere)

Install the `cloudflared` app on TrueNAS (catalog) or as a second custom app:

```yaml
services:
  cloudflared:
    image: cloudflare/cloudflared:latest
    restart: unless-stopped
    command: tunnel --no-autoupdate run --token REPLACE_WITH_TUNNEL_TOKEN
```

Two options:
- **Quick tunnel (test only):** `cloudflared tunnel --url http://192.168.100.246:8088`
  gives a random `*.trycloudflare.com` URL. It changes on every restart — not
  for daily use, no account needed.
- **Named tunnel (stable URL, recommended):** needs Apon's free Cloudflare
  account and a domain on Cloudflare. Zero Trust → Networks → Tunnels → create
  tunnel → copy token into the YAML above → add public hostname, e.g.
  `invoice.<domain>` → service `http://192.168.100.246:8088`.
  Then the portal is reachable from anywhere at that URL, login required,
  database still closed.

## 3. Render (current live phase)

Until the TrueNAS move, the same code runs on Render with the private
GitHub-JSON store (`GITHUB_TOKEN` + `DATA_REPO` env, no `DATABASE_URL`).
Do not point Render at the NAS Postgres over the public port-forward.
