// Shared click-to-call entry point for every CRM call control.
//
// `window.crmDial` and `window.dooctiDial` are installed by
// dialHandlerRegistry when the global dialers mount. Some call controls used
// raw `tel:` anchors or only called the globals when present, which silently
// bypassed the Mobile SIM / DooCTI call-method chooser (or did nothing on
// desktop browsers that have no `tel:` handler). Route every call control
// through this helper so the chooser opens first, and keep the device `tel:`
// handoff as an explicit last-resort fallback.

export const normalizeCallPhone = (phone) => String(phone ?? '').trim();

export const hasCallHandler = () =>
  typeof window !== 'undefined' &&
  (typeof window.crmDial === 'function' || typeof window.dooctiDial === 'function');

/**
 * Start a CRM call through the shared dialer registry (which opens the
 * call-method chooser when the Mobile SIM widget is mounted).
 * Returns false when no global dialer is available or the number is empty so
 * the caller can show its own fallback (IVR modal, etc.).
 */
export const startCrmCall = (phone, contact = {}) => {
  const number = normalizeCallPhone(phone);
  if (!number || typeof window === 'undefined') return false;
  if (typeof window.crmDial === 'function') {
    window.crmDial(number, contact || {});
    return true;
  }
  if (typeof window.dooctiDial === 'function') {
    window.dooctiDial(number, contact || {});
    return true;
  }
  return false;
};

/**
 * Last-resort device/browser dialer handoff. Prefer startCrmCall; only call
 * this when no CRM dialer is mounted.
 */
export const dialViaTelUri = (phone) => {
  const number = normalizeCallPhone(phone);
  if (!number || typeof window === 'undefined') return false;
  window.location.href = `tel:${number}`;
  return true;
};

/**
 * Convenience for phone-number links: keeps normal clicks inside the CRM
 * (chooser/popup) and lets modified clicks (new tab, copy link) keep the
 * native `tel:` anchor behaviour.
 */
export const handlePhoneLinkClick = (event, phone, contact = {}) => {
  if (!event) return;
  if (
    event.defaultPrevented ||
    event.button !== 0 ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey
  ) {
    return;
  }
  const number = normalizeCallPhone(phone);
  if (!number) return;
  event.preventDefault();
  if (!startCrmCall(number, contact)) {
    dialViaTelUri(number);
  }
};
