# Meta Conversions API (CAPI) — CRM Events Integration

This document describes the tenant-scoped Meta Conversions API integration in WA CRM.
It sends CRM lead lifecycle events to Meta so Ads Manager can optimize for qualified
leads and conversions (for example, for the Ads Manager recommendation
“Connect your CRM with Meta's Conversions API”).

The implementation sends events **directly** from this backend to Meta's Graph API
using each tenant's own Dataset/Pixel ID and CAPI access token. It does not complete
a Meta-hosted third-party partner onboarding flow.

> **Live verification status:** the code, migration, UI and automated tests are
> implemented, but live end-to-end delivery has **not** been verified against a real
> Meta account from this repository. Production verification requires the tenant's
> Meta Events Manager Dataset/Pixel ID, a CAPI access token and Meta Business admin
> access. Use Events Manager → Test Events before enabling production delivery.

---

## 1. What was added

| Area | Location |
| --- | --- |
| Outbox model and Lead hooks | `backend/models/meta_capi_event.py` |
| Tenant config encryption/validation | `backend/integrations/meta/capi_config.py` |
| Payload building, hashing, stage mapping | `backend/integrations/meta/capi_payload.py` |
| Outbox sender, retry, flush, test, backfill, scheduler | `backend/integrations/meta/capi_service.py` |
| Admin API routes | `backend/integrations/meta/capi_router.py`, `capi_schemas.py` |
| Native Lead Ads re-inquiry hook | `backend/integrations/meta/service.py` |
| Click-to-WhatsApp attribution hook | `backend/integrations/whatsapp_ads/service.py` |
| Router + background sender startup | `backend/main.py` |
| Additive migration | `backend/migrations/apply_meta_capi_migration.py` |
| Admin card in Meta Integration settings | `frontend/src/pages/Settings/MetaCapiCard.jsx` |
| Card styling and page wiring | `MetaIntegrationPage.css`, `MetaIntegrationPage.jsx` |
| Tests | `backend/tests/test_meta_conversions_api.py` |

### High-level flow

1. A Meta Instant Form lead (`source = META`, numeric `meta_lead_id`) or a
   Click-to-WhatsApp ad lead (`source = WHATSAPP_ADS` + attribution row) is ingested.
2. WA CRM hashes customer fields and appends a ready-to-send payload to the
   `meta_capi_events` outbox **inside the same database transaction**. No network request
   is made while a lead transaction is open.
3. A background sender runs every 30 seconds per tenant and/or an Admin clicks
   **Flush pending**. Each event is posted individually to Meta.
4. Lead status changes (`QUALIFIED`, `TRIAL`, `WON`/`CONVERTED`, etc.) enqueue further
   stage events. Unique `event_id` values deduplicate hooks, re-inquiries and backfills.
5. The Admin card shows configuration, delivery statistics, the event log and actions
   for test, flush, backfill and retry.

---

## 2. Meta setup

You need Meta Business/Ad account admin access and access to the dataset in Events Manager.

### 2.1 Choose the Dataset / Pixel

1. Open [Meta Events Manager](https://eventsmanager.facebook.com/).
2. Select **Data sources** and choose the Pixel/Dataset connected to the ad account
   that runs your Meta Lead Ads and/or Click-to-WhatsApp campaigns.
   - For Lead Ads, use the dataset associated with the Facebook Page/lead forms.
   - For CTWA, use the dataset connected to the WhatsApp Business Account/ad account.
   - This integration uses **one Dataset/Pixel ID per tenant** for both channels.
3. Copy the numeric **Dataset ID** (also called Pixel ID). Do not use the dataset name.

### 2.2 Generate a Conversions API access token

1. In Events Manager, open the dataset → **Settings** → **Conversions API**.
2. Use **Generate access token** (or create/assign a system user token with access to
   this dataset/business asset, depending on your Meta setup).
3. Copy the token once and store it securely. WA CRM encrypts it at rest and never
   returns the raw token through its API.

### 2.3 Configure and test in WA CRM

1. Go to **Settings → Meta Integration** and open the **Conversions API (CRM Events)** card.
2. Fill in:
   - **Enable CRM Events**: on (after testing)
   - **Dataset / Pixel ID**
   - **CAPI Access Token**
   - **Test Event Code** (from Events Manager → **Test Events**)
   - **CRM Source Name** (default `WA CRM`)
   - **Graph API Version** (default `v26.0`)
   - **Event Name Mapping** (defaults are below)
3. Save the settings.
4. Click **Send test**. The test endpoint requires a stored Test Event Code, chooses the
   latest eligible recent Meta lead (or the optional Lead ID you enter) and sends one
   event directly to Meta. It does not add an outbox row.
5. Open Events Manager → **Test Events** and confirm the event arrives with the expected
   event name, `event_id` and `fbtrace_id` (the UI shows the returned trace ID).
6. Clear the **Test Event Code** field and save again for production delivery. While a
   Test Event Code is set, the card shows a **Test mode** badge and every queued event
   includes that code.

### 2.4 Ads Manager optimization

- The API sends events into the configured dataset. In Ads Manager, select the CRM
  conversion event (for example `Lead` or `QualifiedLead`) as the campaign optimization
  goal where Meta offers it.
- Meta may take time to process events and make them selectable for optimization. Use
  Events Manager diagnostics and Test Events as the source of truth.
- The Ads Manager “Get started” recommendation may remain visible until Meta detects
  events associated with the ad account/dataset. Completing a separate Meta partner
  onboarding flow is not required for this direct API integration — and may create a
  second CRM connection. Avoid running two integrations that send the same conversions
  to the same dataset.
- Event names are configurable per tenant. Keep the names aligned with the events you
  select in Ads Manager. Standard Meta event names (such as `Lead` and `Purchase`) are
  recommended; the default mapping below uses the names this repo sends.

---

## 3. Configuration reference

CAPI settings live in the tenant's existing `integration_configs` row where
`integration_type = META`, under `capi_*` keys. Existing Meta Lead Ads keys (`page_id`,
`app_secret`, `verify_token`, etc.) are preserved.

| Setting | Default | Notes |
| --- | --- | --- |
| `enabled` / `capi_enabled` | `false` | Must be true to queue and send events. |
| `dataset_id` / `capi_dataset_id` | empty | Numeric Dataset/Pixel ID (5–30 digits); required before enabling. |
| `access_token` / `capi_access_token` | empty | Write-only in the API. Encrypted at rest with the existing Meta integration encryption helper (derived from the app `SECRET_KEY`). API returns only `has_access_token` and `masked_access_token`. |
| `test_event_code` / `capi_test_event_code` | empty | Optional. Required for **Send test**. Sent with every event only while set. Allowed characters: letters, digits, `_`, `-` (max 64). Clear for production. |
| `lead_event_source` / `capi_lead_event_source` | `WA CRM` | Sent as `custom_data.lead_event_source` on native Lead Ads events (max 100 chars). |
| `api_version` / `capi_api_version` | `v26.0` | Format `v<major>.<minor>`. The default comes from the `META_API_VERSION` env/settings value when valid, otherwise `v26.0`. |
| `event_names` / `capi_event_names` | defaults below | Per-tenant overrides for native and CTWA stage maps. Only non-default overrides are stored. |

**Tenant isolation:** every API route resolves the caller's tenant with `tenant_of`,
enforces `tenant_scope(..., enforce=True)` and passes the tenant explicitly to the
service layer. Non-legacy tenants never read another tenant's config or legacy
environment credentials.

**Environment variables:** `META_API_VERSION` sets the default Graph API version only.
CAPI credentials are intentionally tenant-owned; there is no global CAPI token fallback.

---

## 4. Event mapping

Default event names (all editable in the admin card):

| CRM stage | Triggered by lead status | Native Meta Lead Ads event | Click-to-WhatsApp event |
| --- | --- | --- | --- |
| `LEAD_CREATED` | New Meta lead / CTWA attribution / backfill | `Lead` | `LeadSubmitted` |
| `QUALIFIED` | `QUALIFIED` | `QualifiedLead` | `QualifiedLead` |
| `TRIAL` | `TRIAL` | `SalesOpportunity` | `QualifiedLead` |
| `WON` | `WON`, `CONVERTED`, `CONVERTED_TO_SUPPORT` | `Converted` | `Purchase` |

- `WON`, `CONVERTED` and `CONVERTED_TO_SUPPORT` collapse into the single canonical stage
  `WON` and share the same `event_id`, so handing a won deal to Support does not send a
  duplicate conversion.
- Status changes that are not mapped to a configured stage do not enqueue a CAPI event.
- Stage keys are normalized for case/whitespace only. Invalid punctuation is rejected.

### Event IDs and deduplication

`event_id` is unique in `meta_capi_events`, making hooks, backfills and re-inquiries
idempotent. IDs longer than 191 characters are deterministically hashed with SHA-256.

| Event | `event_id` format |
| --- | --- |
| Native Lead Ads initial | `capi:{tenant}:leadgen:{leadgen_id}:LEAD_CREATED` |
| Native Lead Ads status stage | `capi:{tenant}:lead:{lead_id}:{STAGE}` |
| Click-to-WhatsApp initial/status | `capi:{tenant}:ctwa:{attribution_id}:{STAGE}` |
| Direct test event | `capi:{tenant}:test:{uuid4}` |

If a native lead has an invalid `meta_lead_id`, no native CAPI event is queued (the
initial ID helper can fall back to lead ID internally, but strict 15–17 digit numeric
validation prevents malformed Lead Ads events from being sent).

---

## 5. Payloads, privacy and hashing

### Native Meta Lead Ads (Instant Forms)

- Endpoint: `POST https://graph.facebook.com/{api_version}/{dataset_id}/events`
- `action_source`: `system_generated`
- `user_data.lead_id`: numeric `leadgen_id` (15–17 digits) as an integer
- `custom_data`: `{"lead_event_source": "<configured source name>", "event_source": "crm"}`
- Optional hashed customer fields: `em`, `ph`, `fn`, `ln`, `ct`, `st`, `country`,
  `external_id` (CRM lead ID, also hashed).

Native ingestion hooks:

- A `Lead` `after_insert` mapper listener queues the initial event for new
  `source = META` leads.
- `MetaLeadService.process_and_save_meta_lead` also calls the enqueue helper explicitly
  with the incoming `leadgen_id`, covering re-inquiries where the lead row already
  existed and the new enquiry has a new leadgen ID.

### Click-to-WhatsApp (CTWA)

- `action_source`: `business_messaging`
- `messaging_channel`: `whatsapp`
- `user_data.whatsapp_business_account_id`: WABA ID from the attribution
- `user_data.ctwa_clid`: click ID from the ad referral (never hashed)
- If `ctwa_clid` is present: sends WABA ID + `ctwa_clid` plus any hashed contact fields.
- If `ctwa_clid` is missing: falls back to `page_id` + WABA ID + at least one hashed
  contact field (`em`, `ph`, `fn`, `ln`, `ct`, `st`, `country`, etc.). `page_id` comes
  from the tenant's `META` config `page_id`, or the tenant's first `MetaPage` row. If
  no page or no usable contact field exists, no payload is queued.

CTWA ingestion hook: `WhatsAppAdLeadService._process_message` calls the enqueue helper
after the attribution row has an ID and before the transaction commits.

### Hashing and privacy

- Email is lowercase/trimmed, phone is digits-normalized (10-digit Indian numbers receive
  `91` by default, other countries use their ISO code), names are lowercased with
  punctuation/extra spaces removed, city/state are alphanumeric-lowercased, and country
  is converted to a 2-letter code.
- All hashed values are lowercase SHA-256 hex digests. Raw email, phone, name, city,
  state and country are never stored in the outbox payload or sent to Meta.
- Click IDs, dataset IDs, WABA IDs and leadgen IDs are identifiers and are **not**
  hashed.
- Delivery diagnostics (`last_error`, `response_json`) are sanitized to redact the
  tenant's access token and common `access_token=` patterns.

---

## 6. Outbox lifecycle, retries and the 7-day window

`meta_capi_events` is an additive tenant-scoped outbox with no foreign keys to leads or
attributions, so historical delivery records never block existing deletion flows.

Statuses:

- `PENDING` — queued, waiting for delivery/retry.
- `SENT` — accepted by Meta (2xx response); `sent_at` and sanitized response recorded.
- `FAILED` — non-retryable 4xx or retries exhausted/max attempts reached.
- `SKIPPED` — event older than Meta's 7-day window; never sent with a falsified timestamp.

Delivery behavior:

- Batch size is **1**: each event is posted in its own request (`{"data": [payload]}`),
  and `test_event_code` is included only when configured.
- Network errors, timeouts, HTTP `429`, and HTTP `5xx` are retried up to **5 attempts**
  with exponential backoff: 60s, 120s, 240s, 480s; the 5th failure marks `FAILED`.
- Other HTTP `4xx` responses are treated as non-retryable and immediately marked
  `FAILED`.
- Events whose `occurred_at` is more than 7 days old are marked `SKIPPED` without
  calling Meta. Retrying an out-of-window event without changing its timestamp will be
  skipped again.
- The background scheduler (`start_capi_sender`, started from `main.py`) runs about
  every 30 seconds, iterates tenants with outbox rows, and processes due pending events.
- Admins can trigger **Flush pending** (up to 100 due events) for immediate delivery.

---

## 7. Admin API endpoints

All routes are under `/api/integrations/meta/capi` (subject to the app's API prefix)
and are tenant-scoped.

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| `GET` | `/status` | ADMIN, MANAGER | Masked config, `configured`/`active`/`test_mode`, missing fields, stats, defaults, 7-day window and scheduler interval. |
| `PUT` | `/config` | ADMIN | Save/merge CAPI config. Omit `access_token` to keep the existing token; set `clear_access_token: true` to remove it. Returns masked status only. |
| `POST` | `/test` | ADMIN | Send one direct test event. Body optional `{ "lead_id": <int> }`. Requires configured dataset/token + stored `test_event_code`. Does not create an outbox row. |
| `GET` | `/events` | ADMIN, MANAGER | List tenant outbox events (`status` filter optional; `limit` 1–200, default 50). Payload JSON is not returned. |
| `POST` | `/events/{event_id}/retry` | ADMIN | Reset a `FAILED` or `SKIPPED` tenant event to `PENDING` with attempts reset. |
| `POST` | `/flush` | ADMIN | Deliver due pending tenant events now (`limit` query 1–100, default 20). |
| `POST` | `/backfill` | ADMIN | Queue missing initial events for recent leads/CTWA attributions. Body optional `{ "days": 1-7, "limit": 1-1000 }` (defaults 7, 200). Requires enabled + configured CAPI. |

Example config update:

```json
{
  "enabled": true,
  "dataset_id": "123456789012345",
  "access_token": "EAAB...",
  "test_event_code": "TEST12345",
  "lead_event_source": "WA CRM",
  "api_version": "v26.0",
  "event_names": {
    "native": { "LEAD_CREATED": "Lead", "QUALIFIED": "QualifiedLead" },
    "ctwa": { "LEAD_CREATED": "LeadSubmitted", "WON": "Purchase" }
  }
}
```

### Backfill behavior

- Only runs when CAPI is enabled and configured.
- Window is limited to **1–7 days**; leads/attributions outside the window are skipped.
- Uses the lead's real `created_at` (or CTWA message timestamp) and stores the real
  `event_time`; it never backdates to `now` or falsifies old timestamps.
- Native backfill scans `source` META/`META_ADS` leads with a valid 15–17 digit
  `meta_lead_id`; CTWA backfill scans `whatsapp_ad_attributions` joined to their tenant's
  lead and requires a valid payload (including fallback rules when `ctwa_clid` is
  missing).
- Existing `event_id` rows are counted as `existing` and not duplicated.
- Response includes `days`, `limit`, `window_start`, `scanned`, `enqueued`, `existing`,
  `skipped`, `truncated`.

---

## 8. Database migration

Run the additive, idempotent migration from the `backend` directory:

```powershell
venv\Scripts\python.exe migrations\apply_meta_capi_migration.py
```

It creates/verifies only `meta_capi_events` (and its indexes). It does not alter
existing CRM tables. CAPI credentials use the existing `integration_configs` table;
no new credential table is created.

---

## 9. Testing and verification

### Automated tests (offline; Graph API is mocked)

From the repository root:

```powershell
backend\venv\Scripts\python.exe -W ignore -m unittest backend.tests.test_meta_conversions_api -v
backend\venv\Scripts\python.exe -W ignore -m unittest backend.tests.test_meta_webhook_tenant_security backend.tests.test_whatsapp_ad_leads -v
```

The CAPI test suite covers hashing/normalization, payload validation, stage mapping and
`WON` collapse, config encryption/masking/merge/validation/tenant isolation, native and
CTWA hooks, re-inquiry dedupe, delivery success/retry/backoff/sanitization/4xx/7-day skip,
roles and tenant isolation, direct test events, retry/flush endpoints and backfill rules.

Frontend production build:

```powershell
cd frontend
npm run build
```

### Live verification checklist (requires Meta credentials/admin access)

- [ ] Migration applied on the target environment.
- [ ] Tenant Dataset/Pixel ID and CAPI token saved in Settings → Meta Integration.
- [ ] Test Event Code saved; **Send test** succeeds and the event appears in Events
      Manager → Test Events with matching event name and `event_id`.
- [ ] A fresh Meta Instant Form lead creates a `PENDING` outbox row and is delivered
      (visible as `SENT` with a trace ID).
- [ ] A fresh CTWA ad lead creates a `PENDING` CTWA outbox row and is delivered.
- [ ] Lead status changes (`QUALIFIED`, `TRIAL`, `WON`) queue configured stage events.
- [ ] Ads Manager/Events Manager shows the CRM events and allows selecting them for
      optimization.
- [ ] Test Event Code cleared; production events flow without test mode.
- [ ] Any existing Zapier/third-party CAPI integration sending the same conversions is
      disabled to avoid double counting.

This repository cannot complete these live steps without the user's Meta Dataset/Pixel
ID, CAPI token and Meta Business admin access.

---

## 10. Troubleshooting

| Symptom | Likely cause / fix |
| --- | --- |
| Config save returns 400 about Dataset/Pixel ID | Use the numeric Dataset/Pixel ID from Events Manager (5–30 digits), not the name. |
| Config save returns 400 about Access Token | Enabling requires a stored token; paste one. Use `clear_access_token` only if disabling/removing. |
| **Send test** disabled or returns “Test Event Code” error | Save a Test Event Code from Events Manager → Test Events first. |
| Test event returns code 190 / OAuth error | Token is invalid/expired or lacks access to the dataset. Generate a fresh token for that dataset; check `fbtrace_id` in Events Manager diagnostics. |
| Events show `FAILED` immediately | Check `last_error` in the log. Non-retryable 4xx errors (bad token, bad payload, invalid dataset) are not retried automatically. Fix the cause, then **Retry**. |
| Events stay `PENDING` | Confirm the integration is enabled and configured, then click **Flush pending**. Check that the background sender started in the backend logs (`Meta Conversions API sender launched`). |
| Event shows `SKIPPED` | The event timestamp is older than 7 days. Backfill/retry cannot make old events eligible without falsifying time, which this integration intentionally refuses to do. |
| CTWA lead has no outbox row | Attribution needs a WABA ID and `ctwa_clid`, or (when `ctwa_clid` is missing) a tenant page ID + at least one hashed contact field. Configure `page_id` or connect a Meta Page for the tenant. |
| Native lead has no outbox row | Lead source must be `META`/`META_ADS` and `meta_lead_id` must be a 15–17 digit numeric leadgen ID; CAPI must be enabled for that tenant. |
| Backfill queues nothing | Requires enabled + configured CAPI and eligible leads/attributions inside the selected 1–7 day window. Check `enabled`/`configured`/`missing` in `/status`. |
| Duplicate conversions | Disable any other tool (Zapier/native CRM integration) sending the same events to the same dataset. Within WA CRM, dedupe uses `event_id`; stage events update the same lead/attribution differently by stage. |
| Ads Manager still shows “connect your CRM” | Verify events are arriving in Events Manager for the correct dataset and associated ad account. Meta may take time to update the recommendation; direct API delivery does not require completing a partner onboarding flow. |
| Token appears in logs/UI | It should not: API returns only boolean/masked values and delivery diagnostics redact tokens. Rotate the token if you suspect exposure and report the location. |
