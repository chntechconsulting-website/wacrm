# Budgetary Purchase Quotation — 4G VoLTE SIP Gateway & PBX

**Quotation ref:** WACRM/VGW/2026-12/01  
**Date:** 28 December 2026  
**Prepared for:** CHN Technologies — Wa CRM (www.wapluscrm.in)  
**Purpose:** Browser (WebRTC) calling from the office Airtel SIM through Wa CRM Voice Gateway  
**Currency:** INR  

> **Important:** This is an indicative budgetary quotation for internal approval, not a vendor tax invoice. Final prices, taxes, warranty and delivery must be confirmed through written quotations from authorised Indian resellers/ISPs. Nothing has been ordered or paid for.

---

## Recommended solution (Option A) — 2-port 4G VoLTE gateway + software PBX on VPS

Sized for **1 office SIM** (2 SIM ports allow a spare/failover SIM later). The PBX is open-source FreePBX/Asterisk installed on a public Linux VPS with a `wss://` TLS endpoint for the CRM browser softphone and the CRM gateway adapter.

| # | Item | Qty | Indicative unit price (INR) | GST | Total incl. GST (INR) |
|---|------|-----|------------------------------|-----|------------------------|
| 1 | **Yeastar TG200 LTE-E** (or India-band 4G VoLTE equivalent) — 2-port 4G LTE/VoLTE GSM-to-SIP gateway, antennas and power adapter included | 1 | ₹65,000 – ₹85,000 (estimated landed) | Included in estimate — confirm | ₹65,000 – ₹85,000 |
| 2 | **FreePBX / Asterisk PBX software** — open-source licence | 1 | ₹0 | ₹0 | ₹0 |
| 3 | **PBX VPS** — 2 vCPU, 4 GB RAM, Linux (Ubuntu), public IPv4, root access, GST invoice (e.g. HostStack Office PBX or equivalent) | 1 | ₹749 / month | 18% (₹135 / month) | ₹884 / month (₹10,606 / year) |
| 4 | **DNS subdomain + TLS certificate** — e.g. `pbx.wapluscrm.in` on existing domain + Let's Encrypt TLS | 1 | ₹0 (existing domain assumed) | ₹0 | ₹0 |
| 5 | **CRM gateway/PBX adapter & configuration** — pair/heartbeat/webhook adapter, PBX extensions, dialplan, TLS/WSS, credential replacement | Service | Scope and charges to be confirmed separately | — | — |

### Option A estimated total

| Cost | Amount |
|------|--------|
| One-time (gateway + first-year VPS) | **₹75,606 – ₹95,606** |
| Recurring from Year 2 (VPS only) | **₹10,606 / year** (₹884 / month) |
| PBX software licence | **₹0** |

Notes:
- Gateway must be the **India/Asia 4G LTE/VoLTE band variant** supporting Airtel bands (typically LTE B3/B40/B41 or equivalent). **Do not accept the `-A` (Americas) variant.** Confirm VoLTE registration with the Airtel SIM before purchase.
- The Yeastar price above is an estimate pending a written quote from a Yeastar India distributor. International reference price for TG200LTE-A is US$549–$595 (approx. ₹49,000–₹54,000 before shipping/duty/GST).
- VPS cost can be ₹0 if an existing Linux server with a public IP is used.

---

## Alternative gateway quotes (India stock, subject to vendor quotation)

| Option | Model | Capacity | Indicative price (INR, excl. GST) | With 18% GST (INR) | Notes |
|--------|-------|----------|-----------------------------------|--------------------|-------|
| B1 | **Dinstar UC2000-VE-4G** (4-port 4G VoLTE SIP gateway) | 4 SIM channels | ₹1,46,000 (IndiaMART / TradeIndia seller listing) | ₹1,72,280 | Available from India sellers; over-sized for 1 SIM but enterprise-grade |
| B2 | **GoIP8-4G** (8-port 4G VoLTE SIP gateway, India regional version) | 8 SIM channels | ₹85,000 (IndiaMART seller listing) | ₹1,00,300 | Budget option; 8 ports overkill for one SIM. Must order the India/Europe regional variant (`-E`/`-C` as applicable), update firmware, and disable IMEI-change/SIM-box features |
| B3 | Yeastar TG200 LTE-E | 2 SIM channels | Estimated ₹65,000 – ₹85,000 landed | Included in estimate | Preferred; formal India quote required |

**Total with Option B1** (Dinstar + VPS Year 1): **₹1,82,886** incl. GST.  
**Total with Option B2** (GoIP8-4G + VPS Year 1): **₹1,10,906** incl. GST.

---

## Optional on-premise IP PBX appliance (instead of VPS + FreePBX)

| # | Item | Qty | Indicative price incl. GST (INR) |
|---|------|-----|----------------------------------|
| 1 | Yeastar P550 IP PBX appliance — 50 users / 25 concurrent calls, SIP/TLS/SRTP | 1 | ₹1,16,064 (Amazon.in listing — confirm with authorised dealer) |
| 2 | Yeastar TG200 LTE-E 4G VoLTE gateway (or equivalent) | 1 | ₹65,000 – ₹85,000 (estimate) |
| | **Estimated total** | | **₹1,81,064 – ₹2,01,064** one-time |

Notes:
- No monthly VPS cost with the appliance option.
- Confirm that the P550 supports **third-party WebRTC/SIP-over-WebSocket (WSS)** needed by the CRM softphone and the CRM pairing/heartbeat/webhook adapter. FreePBX/Asterisk on VPS (Option A) is recommended for this integration.
- Optional annual maintenance/support and any extra modules are not included.

---

## Scope of supply vs. exclusions

**Included in hardware/software quotes**
- 1 × 4G VoLTE GSM-to-SIP gateway with antennas and power adapter
- PBX software licence (FreePBX/Asterisk) or PBX appliance as selected
- VPS hosting (Option A only), monthly/yearly billing
- GST invoice from the respective vendor

**Not included / at actuals**
- Shipping, octroi/courier, installation labour and travel
- SIM card/voice plan and call charges (existing Airtel SIM is assumed)
- CRM gateway adapter development/deployment (quoted separately if required)
- Extended warranty/AMC beyond vendor standard
- Any regulatory/telecom licensing or carrier approval costs
- Optional desk phones (not required — calling is via browser softphone)

---

## Required technical specifications

- 4G LTE FDD/TDD with **VoLTE** for Airtel India; confirm supported LTE bands (B3/B40/B41 etc.)
- SIP over UDP/TCP/TLS, SRTP; G.711 A-law/µ-law, G.729; DTMF RFC2833/SIP INFO/in-band; echo cancellation; caller ID
- Web management UI and API/HTTP/AMI or log access (needed for the CRM adapter)
- 1–2 SIM slots minimum for one office SIM (2 ports preferred for redundancy)
- Current firmware, vendor warranty and India support contact

## Procurement action list

1. Send RFQ to:
   - Yeastar India distributor via `yeastar.com/find-a-distributor`
   - Dinstar India resellers: `dinstarindia.in`, `dinstarindia.com`, `gsmgateway.in`
   - IndiaMART / TradeIndia sellers for GoIP8-4G and Dinstar UC2000-VE-4G
2. Ask each vendor for a written quotation with model number, LTE band/VoLTE confirmation for Airtel, warranty, GST, shipping and lead time.
3. Confirm the **India 4G VoLTE variant** and compliance with Indian telecom rules for GSM gateway/SIM-box use before purchase.
4. Approve Option A / B1 / B2 / optional P550.
5. Share the chosen quote and, after delivery, server SSH + gateway management access so the PBX, adapter and pairing can be completed.

## Sources checked (28 Dec 2026)

- Dinstar UC2000-VE-4G 4-port — IndiaMART listing ₹1,46,000 excl. tax; TradeIndia (Dynamic IT Devices) ₹1,46,000 + 18% GST = ₹1,72,280
- GoIP8-4G 8-port VoLTE gateway — IndiaMART listing ₹85,000
- Yeastar TG200 LTE-A — VoIP Supply MSRP US$549; The Telecom Spot US$595.20
- Yeastar P550 — Amazon.in ₹1,16,064; VoIP Supply US$999 (MSRP US$1,299)
- HostStack VoIP VPS India — Office PBX ₹749/month (2 vCores, 4GB RAM, root access, GST invoice)
- Yeastar distributor locator — yeastar.com/find-a-distributor

---

**Prepared by:** Wa CRM implementation support  
**Status:** Indicative quotation — pending vendor quotations and management approval
