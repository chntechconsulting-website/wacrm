# Credential rotation after the readiness audit

The code no longer contains built-in provider credentials, but values that were
previously committed are still present in git history. Removing them from the
current tree does **not** revoke them. Treat every secret below as compromised
until it has been rotated at the provider and the old value has been disabled.

Never commit the new values. Configure them in the production environment or,
where the integration supports it, in the CRM Integration Hub.

## What to rotate

| Provider / area | Variables | Where to rotate |
| --- | --- | --- |
| Meta Lead Ads | `META_APP_SECRET`, `META_VERIFY_TOKEN`, `META_ACCESS_TOKEN` | Meta App Dashboard → Settings/Basic and Webhooks |
| WhatsApp Cloud API | `WHATSAPP_API_TOKEN`, `WHATSAPP_VERIFY_TOKEN` | Meta App Dashboard → WhatsApp → API Setup / Configuration |
| WhatsApp ad leads | `WHATSAPP_AD_APP_SECRET`, `WHATSAPP_AD_VERIFY_TOKEN`, `WHATSAPP_AD_ACCESS_TOKEN` | Meta App Dashboard; keep the callback URL unchanged |
| WhatsApp coexistence | `WHATSAPP_COEXISTENCE_APP_SECRET` (or `META_APP_SECRET`), `WHATSAPP_COEXISTENCE_CONFIG_ID` | Meta App Dashboard → Facebook Login for Business |
| Exotel | `EXOTEL_API_KEY`, `EXOTEL_API_TOKEN` (rotate the account SID only if required) | Exotel dashboard → API credentials |
| Tata Smartflo | `SMARTFLO_API_KEY`, `SMARTFLO_API_TOKEN` | Smartflo admin / API settings |
| Website lead capture | `WEBSITE_LEADS_API_KEY` | Website form configuration and CRM env |
| WAQuote | `WAQUOTE_API_KEY`, `WAQUOTE_WEBHOOK_SECRET` | WAQuote admin and Integration Hub |
| QuoteTask | `QUOTETASK_API_KEY`, `QUOTETASK_WEBHOOK_SECRET` | QuoteTask admin and Integration Hub |
| Proforma / ERP inbound | `CRM_EXTERNAL_API_KEY` or `INTEGRATION_API_KEY`, `PROFORMA_WEBHOOK_SECRET`, `CRM_WEBHOOK_SECRET` | ERP/proforma sender and Integration Hub |
| Twilio (if used) | `TWILIO_AUTH_TOKEN` | Twilio Console → Account → Auth Tokens |
| Generic IVR | `IVR_API_SECRET`, `IVR_AUTH_TOKEN` | IVR provider and Integration Hub |
| Application sessions | `SECRET_KEY`, `SUPERADMIN_SECRET_KEY` | Generate new random values; rotating logs every user out |

Generate a value with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

## Order of work

1. Rotate the provider credential first and keep the old one active only long
   enough to update the CRM.
2. Save the new value in the production environment or the Integration Hub.
   Environment values are the fallback; an Integration Hub value takes
   precedence for the integrations that support it.
3. Restart the API process so environment changes are loaded.
4. Disable or delete the old credential at the provider, then confirm that the
   old value is rejected.
5. Repeat for each row above. Do not reuse a value across providers.

`SECRET_KEY` and `SUPERADMIN_SECRET_KEY` are different keys and must not be the
same. Rotating `SECRET_KEY` invalidates CRM browser sessions; do it during a
maintenance window and expect users to log in again. Rotating
`SUPERADMIN_SECRET_KEY` invalidates platform-console sessions.

## Verification after rotation

- Integration Hub → each provider → **Test**. Fix any `NOT_CONNECTED` state
  before moving on.
- Meta webhook verification: `GET /api/webhook/whatsapp` with the new
  `hub.verify_token` returns the challenge; a wrong token returns `403`.
- WhatsApp ad webhook: send a signed test event and confirm it is accepted only
  with the new secret.
- Place one outbound test call and confirm it appears once in Call Logs and that
  the recording, when available, opens through the signed media route.
- Submit one website lead and one ERP/proforma webhook. Confirm each is accepted
  with the new key and rejected with the old key.
- Check the API log for authentication failures after the restart.

## Git history

The old values remain in history. Rewriting history is optional and disruptive:
every clone must re-fetch, and any open pull request must be rebased. Rotation is
the required fix; history rewriting only reduces accidental exposure. If the
repository is public or shared outside the team, rotate first and restrict
access, then decide whether a coordinated history rewrite is worth the
disruption.

## Related deployment step

The live Caddy proxy is not managed by this repository. Apply
`docs/CADDY_SECURITY_HEADERS.md` to the production Caddyfile, validate it, reload
Caddy and confirm the response headers before considering the security work
closed.
