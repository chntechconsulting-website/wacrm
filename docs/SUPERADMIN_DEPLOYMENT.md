# WA!CRM Super Admin Portal — Deployment Runbook

**Status:** the platform console is live at `https://admin.wapluscrm.in`
(verified 2026-12-07). The Caddy site block in `caddy/admin_vhost.caddy` is
applied in `/etc/caddy/Caddyfile` on the production server. The `nginx/` files
remain templates for an Nginx host and are not used in production.

**Targets**

| Surface | URL | Frontend entry | API surface |
|---|---|---|---|
| Company CRM | `https://wapluscrm.in` | `frontend/index.html` | `/api/*` (unchanged) |
| Platform console | `https://admin.wapluscrm.in` | `frontend/admin.html` | `/api/superadmin/*` only |

---

## 1. Prerequisites

1. Backend code from this Phase 1 change set is present and tested.
2. `frontend` dependencies installed (`npm install`).
3. A verified database backup exists before any future migration. Phase 1 only
   creates **new** platform tables on startup; it does not alter CRM tables.
4. DNS access for `wapluscrm.in`.
5. Nginx with an existing `http {}` block that already defines
   `map $http_upgrade $connection_upgrade` (the CRM vhost relies on it).

---

## 2. Environment configuration

Add the following keys to `backend/.env` on the server. Generate unique values;
never reuse the CRM `SECRET_KEY`.

```ini
ENVIRONMENT="production"

# Required: independent Super Admin signing key.
SUPERADMIN_SECRET_KEY="<64+ random URL-safe characters>"

SUPERADMIN_ACCESS_TOKEN_EXPIRE_MINUTES="480"
SUPERADMIN_2FA_CHALLENGE_EXPIRE_MINUTES="5"
SUPERADMIN_MAX_FAILED_LOGINS="5"
SUPERADMIN_LOCKOUT_MINUTES="15"
SUPERADMIN_RESET_TOKEN_EXPIRE_MINUTES="30"
SUPERADMIN_2FA_ISSUER="WA!CRM Platform"
SUPERADMIN_EXPOSE_RESET_LINK_IN_RESPONSE="false"

SUPERADMIN_BOOTSTRAP_USERNAME="superadmin"
SUPERADMIN_BOOTSTRAP_EMAIL="platform-owner@yourcompany.com"

ADMIN_APP_URL="https://admin.wapluscrm.in"
CRM_APP_URL="https://wapluscrm.in"
PLATFORM_BASE_DOMAIN="wapluscrm.in"

# Password-reset delivery. Without SMTP, use the bootstrap CLI recovery path.
SUPERADMIN_SMTP_HOST="smtp.yourprovider.com"
SUPERADMIN_SMTP_PORT="587"
SUPERADMIN_SMTP_USERNAME=""
SUPERADMIN_SMTP_PASSWORD=""
SUPERADMIN_SMTP_FROM_EMAIL="no-reply@wapluscrm.in"
SUPERADMIN_SMTP_FROM_NAME="WA!CRM Platform"
SUPERADMIN_SMTP_USE_TLS="true"
SUPERADMIN_SMTP_USE_SSL="false"

CORS_ALLOW_ORIGINS="https://wapluscrm.in,https://www.wapluscrm.in,https://admin.wapluscrm.in"
CORS_ALLOW_ORIGIN_REGEX=""
```

Generate a signing key:

```bash
python -c "import secrets; print(secrets.token_urlsafe(64))"
```

**Important:** `CORS_ALLOW_ORIGINS` replaces the old wildcard. Confirm every
browser origin that legitimately calls the API is listed before restarting the
backend, including any extra company domains. Mobile and server-to-server
clients do not depend on CORS and are unaffected.

---

## 3. Build the frontend

```bash
cd frontend
npm run build
```

Expected output includes both entries at the build root:

```
dist/index.html     # company CRM
dist/admin.html     # Super Admin console
dist/assets/...
```

Deploy the whole `dist` directory as one artifact. Both vhosts share the same
root; each chooses a different index/fallback.

Local development:

```bash
npm run dev
# CRM:   http://localhost:5173/
# Admin: http://localhost:5173/superadmin
```

The Vite dev server rewrites `/superadmin*` to `admin.html`, so direct links and
refresh work locally as they will behind Nginx.

---

## 4. Bootstrap the first Super Admin

There is no public registration endpoint and no default password.

```bash
cd backend
venv\Scripts\python.exe scripts\bootstrap_superadmin.py --email platform-owner@yourcompany.com
# Linux:
# venv/bin/python scripts/bootstrap_superadmin.py --email platform-owner@yourcompany.com
```

The command prints a one-time password once and sets
`must_change_password=True`. Store it in a password manager immediately; the
first sign-in redirects to the forced password-change screen, and platform data
APIs remain blocked until the password is changed.

Recovery operations:

```bash
venv\Scripts\python.exe scripts\bootstrap_superadmin.py --reset-password
venv\Scripts\python.exe scripts\bootstrap_superadmin.py --unlock
venv\Scripts\python.exe scripts\bootstrap_superadmin.py --disable-2fa
```

### Register the existing CHN workspace

Phase 1 registry seed is additive and idempotent:

```bash
# Preview (no writes)
venv\Scripts\python.exe migrations\seed_platform_company_chn.py

# Apply (inserts one platform_companies row)
venv\Scripts\python.exe migrations\seed_platform_company_chn.py --apply
```

Rollback: `DELETE FROM platform_companies WHERE tenant_id = 'tnt_chn';`

This does **not** modify any CRM table, user, lead, file or integration.

---

## 5. DNS

Create an `A` record (and `AAAA` if IPv6 is used):

| Name | Type | Value | TTL |
|---|---|---|---|
| `admin` | A | `<server public IP>` | 300 initially |

Verify before requesting a certificate:

```bash
nslookup admin.wapluscrm.in
```

Do not proceed until the record resolves to the intended server. Do not add a
wildcard certificate assumption; issue a certificate explicitly for
`admin.wapluscrm.in`.

---

## 6. TLS certificate

Example with Certbot (adjust paths for the Windows installation in use):

```bash
certbot certonly --webroot -w /var/www/certbot \
  -d admin.wapluscrm.in \
  --email platform-owner@yourcompany.com --agree-tos --no-eff-email
```

The provided `nginx/admin_vhost.conf` contains Windows paths as placeholders.
Replace `ssl_certificate`, `ssl_certificate_key`, log paths and the ACME root
with the real values on the target server (Linux paths on a Linux host).

Renewal is an operator responsibility. Confirm the renewal timer after the
first issuance.

---

## 7. Reverse proxy

Production currently runs **Caddy**, not Nginx (live responses carry
`Server: Caddy`). The `nginx/` files are templates for an Nginx host and have
no effect on the current server. Use `caddy/admin_vhost.caddy` instead.

### 7a. Caddy (current production)

The live server already has the block from `caddy/admin_vhost.caddy` in
`/etc/caddy/Caddyfile`; it was applied and verified on 2026-12-07. The file is
kept in the repository so a rebuild or migration can reproduce it.

1. Append the `admin.wapluscrm.in` block from `caddy/admin_vhost.caddy` to
   `/etc/caddy/Caddyfile`. Adjust `root` to the live `frontend/dist` path.
2. Validate and reload:

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

3. Watch certificate issuance on the first request:

```bash
sudo journalctl -u caddy -f
```

Caddy obtains the Let's Encrypt certificate automatically once the DNS `A`
record points at the server and ports 80/443 are reachable. After the
certificate is issued:

```bash
curl -I https://admin.wapluscrm.in/             # 200
curl -I https://admin.wapluscrm.in/companies    # 200 (SPA fallback)
curl -I https://admin.wapluscrm.in/api/auth/me  # 404
```

Verified on the live server on 2026-12-07:

| Check | Result |
|---|---|
| `https://admin.wapluscrm.in/` | `200` |
| `https://admin.wapluscrm.in/companies` | `200` |
| `https://admin.wapluscrm.in/api/auth/me` | `404` |
| `https://admin.wapluscrm.in/api/superadmin/auth/me` | `401` |
| `https://wapluscrm.in/` | `200` |
| Certificate | `CN=admin.wapluscrm.in`, Let's Encrypt, valid to 2027-03-07 |

If the host already has a site block, remove any stale `tls` directive that
points at a certificate path that does not exist; let Caddy manage the
certificate.

### 7b. Nginx (template only)

1. Copy `nginx/admin_vhost.conf` into the Nginx `conf.d`/`sites-available`
   directory (or include it from the existing `http {}` block).
2. Replace certificate and log paths.
3. Validate the whole configuration:

```bash
nginx -t
```

4. Only after a successful test and explicit approval:

```bash
nginx -s reload
```

What the admin vhost enforces:

- Serves only `admin.html`; `/index.html` returns `404`.
- Proxies only `/api/superadmin/`; every other `/api/` path returns `404`.
- Denies `/uploads/`, `/webhooks/`, `/ws/` and API docs.
- Adds CSP, HSTS, `X-Frame-Options: DENY`, `nosniff`, referrer and permissions
  policies.
- Disables caching for the SPA shell and long-caches hashed assets.

### CRM vhost hardening (optional, recommended)

The admin frontend refuses to boot on any host other than `admin.wapluscrm.in`
and localhost. For defense in depth, the CRM vhost can also hide the admin
entry point:

```nginx
location = /admin.html { return 404; }
location ^~ /superadmin { return 404; }
```

Apply only with the same approval as the rest of the Nginx change.

---

## 8. Restart and verification

```bash
# Restart the FastAPI process using the existing service manager.
# Example only; use the deployment's actual supervisor/unit.
```

Checks (replace host if testing locally):

```bash
curl -I https://admin.wapluscrm.in/
# 200, Content-Security-Policy present, Cache-Control no-store

curl -I https://admin.wapluscrm.in/companies
# 200 (SPA fallback)

curl -s https://admin.wapluscrm.in/api/superadmin/health
# 401 without a bearer token

curl -I https://admin.wapluscrm.in/api/auth/me
# 404 (CRM API not exposed on the admin domain)

curl -I https://wapluscrm.in/
# 200 (company CRM unchanged)
```

Browser checks:

1. `https://admin.wapluscrm.in` shows the Super Admin sign-in page.
2. Sign in with the bootstrap account; forced password change appears.
3. After changing the password, the dashboard shows real company/user/lead
   counts and system health.
4. Refresh `https://admin.wapluscrm.in/companies`; the SPA reloads.
5. `https://wapluscrm.in` still shows the company CRM login and existing users
   can sign in.
6. A company CRM token pasted into the console cannot access
   `/api/superadmin/*`, and a Super Admin token cannot access `/api/auth/me`.
7. Enable 2FA in **Security**, sign out, and confirm the code challenge.
8. Request a password reset; confirm the email arrives and the link works. If
   SMTP is intentionally unset, use `bootstrap_superadmin.py --reset-password`
   instead.

---

## 9. Rollback

| Change | Rollback |
|---|---|
| Nginx admin vhost | Remove the include and `nginx -s reload` |
| DNS record | Remove/restore the previous `admin` record |
| Frontend | Redeploy the previous `dist` artifact |
| Backend | Redeploy the previous application version |
| Phase 1 platform tables | Drop the six new `platform_*`/`superadmin*` tables only after confirming no platform data is needed. Never drop CRM tables. |
| CHN registry seed | `DELETE FROM platform_companies WHERE tenant_id = 'tnt_chn';` |

No CRM table, user, lead, file or integration is modified by Phase 1.

---

## 10. Security notes

- Never enable `SUPERADMIN_EXPOSE_RESET_LINK_IN_RESPONSE` in production.
- Reset tokens are stored hashed and are never logged by the application.
- Super Admin tokens use a separate signing key and `token_type` claim. Both
  token directions are rejected by automated tests.
- Sessions are server-side revocable and expire even if a JWT is still valid.
- The browser stores the token in `sessionStorage` under `sa_token`. Closing
  the tab ends the browser copy; server expiry remains authoritative.
- The application does not currently rate-limit login at Nginx. Add an Nginx
  `limit_req` zone or an application limiter before exposing the portal to the
  public internet, and record it as part of Phase 3/7 hardening.
- Rotating `SUPERADMIN_SECRET_KEY` invalidates all Super Admin tokens and makes
  stored TOTP secrets undecryptable. Plan 2FA re-enrollment when rotating it.
