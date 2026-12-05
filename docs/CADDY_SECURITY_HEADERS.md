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

## Static files, SPA routes and real 404s

The live Caddyfile is outside this repository. The tracked nginx configs only
fall back to `index.html` for routes the React app actually declares; a missing
asset or an unknown URL returns a real 404 instead of the SPA shell with HTTP
200. Reproduce that behaviour in Caddy, or users will keep receiving the app
shell for mistyped URLs.

Adapt this example to the real hostname, document root and upstream. Keep the
`handle` blocks in the order shown: API, assets, SPA shell, known routes, then
the catch-all 404.

```caddyfile
crm.example.com {
	root * /srv/wa-crm/frontend/dist
	encode gzip

	# API, uploads, webhooks and WebSockets must be handled before the static
	# file and SPA handlers below.
	@backend path /api/* /doocti/* /uploads/* /webhooks/* /ws/*
	handle @backend {
		reverse_proxy 127.0.0.1:8000
	}

	# Content-hashed Vite assets are served only when the file exists.
	handle /assets/* {
		header Cache-Control "public, max-age=31536000, immutable"
		try_files {path} =404
		file_server
	}

	# Root and the SPA shell are never cached.
	@shell path / /index.html
	handle @shell {
		header Cache-Control "no-cache, no-store, must-revalidate"
		try_files {path} /index.html
		file_server
	}

	# A file-like path is served only when the file exists, so a missing .js,
	# .css, image or document never returns the SPA shell with HTTP 200.
	@file path_regexp file \.(?:html?|css|js|mjs|map|json|txt|xml|webmanifest|woff2?|ttf|otf|eot|mp3|wav|ogg|m4a|mp4|webm|mov|pdf|zip|gz|tar|xlsx?|csv|docx?|pptx?|php|asp|aspx|jsp|cgi|env|ini|conf|log|sql|bak|old)$
	handle @file {
		try_files {path} =404
		file_server
	}

	# Only routes the React app declares may fall back to index.html. Keep
	# this expression in sync with frontend/src/App.jsx.
	@spa path_regexp spa ^/(login|privacy|privacy-policy|terms|terms-and-conditions|data-deletion|dashboard|business-development|leads|customers|website-enquiries|brochure-downloads|communication|team-insights|employee-monitoring|waquotes|finance|support|reports|analytics|onboarding|channel-partners|settings|integrations/meta|organization|users|notifications|profile|admin)(/|$)
	handle @spa {
		header Cache-Control "no-cache, no-store, must-revalidate"
		try_files {path} /index.html
		file_server
	}

	# Every other path is a real 404. This also stops a missing .js, .css or
	# image file from being answered with index.html and HTTP 200.
	handle {
		try_files {path} =404
		file_server
	}

	# Serve the branded static page while preserving the 404 status code.
	handle_errors {
		@notfound expression {err.status_code} == 404
		rewrite @notfound /404.html
		file_server
	}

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
}
```

`frontend/public/404.html` is copied into the production build by Vite, so the
same page is available at `/404.html` behind Caddy and nginx. The `handle`
order matters: if the catch-all is placed first, every known route becomes a
404; if the SPA handler is placed first, every unknown URL becomes a 200.

The Super Admin host (`admin.wapluscrm.in`) needs the same treatment with
`admin.html` instead of `index.html`, `/assets/*` for its hashed bundles, and
only the routes declared in `frontend/src/superadmin/AdminApp.jsx`. Keep the
company CRM shell (`/index.html`) blocked on that host.

Re-check the result after reloading:

```sh
# Known route: 200 with the app shell
curl -s -o /dev/null -w '%{http_code}\n' https://<crm-host>/dashboard

# Unknown route and missing asset: 404, not 200
curl -s -o /dev/null -w '%{http_code}\n' https://<crm-host>/not-a-real-page
curl -s -o /dev/null -w '%{http_code}\n' https://<crm-host>/assets/missing-file.js
```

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
