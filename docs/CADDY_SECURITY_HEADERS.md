# Caddy security headers

The FastAPI app and the tracked nginx configs send the browser hardening
headers. The live production reverse proxy is Caddy and its Caddyfile is not
stored in this repository, so apply the same headers there as well. Without
this, static assets and any response that does not pass through FastAPI are
served without them.

Add this block inside the CRM site block, at the same level as
`reverse_proxy` / `handle`:

```caddyfile
header {
	Strict-Transport-Security "max-age=31536000; includeSubDomains"
	X-Content-Type-Options "nosniff"
	X-Frame-Options "DENY"
	Referrer-Policy "strict-origin-when-cross-origin"
	Permissions-Policy "camera=(), microphone=(self), geolocation=(self), payment=()"
	Cross-Origin-Opener-Policy "same-origin"
	Content-Security-Policy "default-src 'self'; img-src 'self' data: blob: https:; media-src 'self' https: blob:; connect-src 'self' https: wss:; script-src 'self' 'unsafe-inline' https://connect.facebook.net; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' data: https://fonts.gstatic.com; frame-src 'self' https://www.facebook.com https://web.facebook.com https://connect.facebook.net; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
	defer
}
```

`defer` makes Caddy set these values after the upstream response is written,
so it replaces rather than duplicates the headers FastAPI already sends.

Then validate and reload:

```sh
caddy validate --config /etc/caddy/Caddyfile
caddy reload --config /etc/caddy/Caddyfile
```

Verify from a machine outside the server:

```sh
curl -sI https://<crm-host>/ | grep -iE 'content-security-policy|x-frame-options|strict-transport-security|permissions-policy'
```

If the Caddyfile has a `handle_errors` block, add the same header block there
too so error pages are covered.

## Canonical host

If `www` is not a separate site, redirect it to the apex instead of letting it
fall through to a 404:

```caddyfile
www.wapluscrm.in {
	redir https://wapluscrm.in{uri} permanent
}
```

Apply the same header block to that site if it serves anything directly.

The values mirror `nginx/security_headers.conf`; keep the two in sync when the
Content-Security-Policy changes.
