// Central coordinator for the global click-to-dial hooks.
//
// `window.dooctiDial` and `window.crmDial` are used by call icons across the
// CRM (leads, follow-ups, POCs, call logs, support queue). When the Mobile SIM
// call widget is mounted it registers a chooser opener here so every call icon
// offers both "Call via DooCTI" and "Call via Mobile SIM".
//
// Important compatibility rules:
// - `window.dooctiDial` only exists while a DooCTI handler is registered, so
//   existing `if (window.dooctiDial)` checks remain truthful.
// - Explicit DooCTI buttons use `dialViaDooctiDirect()` and bypass the chooser.
// - `window.crmDial()` without a phone number keeps opening the CRM dialer.
// - When the chooser is unavailable and DooCTI cannot visibly handle the call
//   (no active extension/DID and no mounted DooCTI window), phone calls fall
//   back to the CRM dialer instead of being silently swallowed by DooCTI.

let dooctiHandler = null;
let crmFallbackHandler = null;
let chooserOpener = null;
let mobileDialOpener = null;
// DooCTI is only callable when the signed-in user has an active WebRTC
// extension mapped to an outbound DID. `checking` covers the window before
// DooctiInAppDialer finishes reading `/doocti/config`.
let dooctiStatus = 'checking'; // 'checking' | 'ready' | 'unavailable'
let dooctiReason = null;
let dooctiWidgetMounted = false;
const listeners = new Set();
let lastSnapshot = {
  hasDoocti: false,
  dooctiStatus: 'checking',
  dooctiReason: null,
  dooctiWidgetMounted: false,
  hasFallback: false,
  hasChooser: false,
  hasMobileDial: false
};

const hasWindow = () => typeof window !== 'undefined';

const snapshot = () => ({
  hasDoocti: Boolean(dooctiHandler),
  dooctiStatus,
  dooctiReason,
  dooctiWidgetMounted,
  hasFallback: Boolean(crmFallbackHandler),
  hasChooser: Boolean(chooserOpener),
  hasMobileDial: Boolean(mobileDialOpener),
});

const notifyIfChanged = () => {
  const next = snapshot();
  if (
    next.hasDoocti === lastSnapshot.hasDoocti &&
    next.dooctiStatus === lastSnapshot.dooctiStatus &&
    next.dooctiReason === lastSnapshot.dooctiReason &&
    next.dooctiWidgetMounted === lastSnapshot.dooctiWidgetMounted &&
    next.hasFallback === lastSnapshot.hasFallback &&
    next.hasChooser === lastSnapshot.hasChooser &&
    next.hasMobileDial === lastSnapshot.hasMobileDial
  ) {
    return;
  }
  lastSnapshot = next;
  listeners.forEach((listener) => {
    try {
      listener(next);
    } catch (error) {
      // A subscriber error must never break dialing.
      console.warn('Dial registry listener failed:', error);
    }
  });
};

// Route a phone call to DooCTI when it can actually handle or visibly report
// the call; otherwise use the CRM dialer fallback. Returns true when a handler
// was invoked.
const invokeDooctiOrFallback = (phone, contact) => {
  if (isDooctiCallable() || (dooctiWidgetMounted && dooctiHandler)) {
    dooctiHandler(String(phone), contact || {});
    return true;
  }
  if (crmFallbackHandler) {
    crmFallbackHandler(phone, contact);
    return true;
  }
  if (dooctiHandler) {
    dooctiHandler(String(phone), contact || {});
    return true;
  }
  return false;
};

const openChooserOrFallback = (phone, contact) => {
  if (phone) {
    if (chooserOpener) {
      chooserOpener(String(phone), contact || {});
      return;
    }
    if (invokeDooctiOrFallback(phone, contact)) {
      return;
    }
  }
  if (crmFallbackHandler) {
    crmFallbackHandler(phone, contact);
  }
};

const dooctiDialWrapper = (phone, contact) => {
  if (phone) {
    if (chooserOpener) {
      chooserOpener(String(phone), contact || {});
      return;
    }
    invokeDooctiOrFallback(phone, contact);
    return;
  }
  if (crmFallbackHandler) {
    crmFallbackHandler(phone, contact);
  }
};

const crmDialWrapper = (phone, contact) => {
  openChooserOrFallback(phone, contact);
};

const syncGlobals = () => {
  if (hasWindow()) {
    if (dooctiHandler) {
      window.dooctiDial = dooctiDialWrapper;
    } else if (window.dooctiDial === dooctiDialWrapper) {
      delete window.dooctiDial;
    }

    if (dooctiHandler || crmFallbackHandler || chooserOpener) {
      window.crmDial = crmDialWrapper;
    } else if (window.crmDial === crmDialWrapper) {
      delete window.crmDial;
    }
  }
  notifyIfChanged();
};

/**
 * Register the DooCTI direct-dial handler (from DooctiInAppDialer).
 * Returns an unregister function.
 */
export const registerDooctiDialHandler = (handler) => {
  if (typeof handler !== 'function') return () => {};
  dooctiHandler = handler;
  dooctiStatus = 'checking';
  dooctiReason = null;
  syncGlobals();
  return () => {
    if (dooctiHandler === handler) {
      dooctiHandler = null;
      dooctiStatus = 'unavailable';
      dooctiReason = null;
      syncGlobals();
    }
  };
};

/**
 * Update whether the current user can actually place DooCTI WebRTC calls
 * (active extension mapping + assigned outbound DID). Called by
 * DooctiInAppDialer after `/doocti/config` resolves.
 */
export const setDooctiReadiness = (ready, reason = null) => {
  dooctiStatus = ready ? 'ready' : 'unavailable';
  dooctiReason = ready ? null : (reason ? String(reason) : null);
  syncGlobals();
};

export const isDooctiCallable = () =>
  typeof dooctiHandler === 'function' && dooctiStatus === 'ready';

/**
 * Record whether the DooCTI floating window is actually mounted on screen.
 * MobileSimCallWidget reads this to hide its own idle pill when DooCTI owns
 * the bottom-right corner (while still appearing for an explicit chooser or
 * active Mobile SIM call request).
 */
export const setDooctiWidgetMounted = (mounted) => {
  const next = Boolean(mounted);
  if (dooctiWidgetMounted === next) return;
  dooctiWidgetMounted = next;
  syncGlobals();
};

export const getDooctiReadiness = () => ({
  status: dooctiStatus,
  ready: isDooctiCallable(),
  reason: dooctiReason,
  widgetMounted: dooctiWidgetMounted
});

/**
 * Register the CRM dialer fallback (from DialerContext). Handles no-phone
 * `window.crmDial()` calls that open the dialer panel.
 */
export const registerCrmDialFallback = (handler) => {
  if (typeof handler !== 'function') return () => {};
  crmFallbackHandler = handler;
  syncGlobals();
  return () => {
    if (crmFallbackHandler === handler) {
      crmFallbackHandler = null;
      syncGlobals();
    }
  };
};

/**
 * Register the call-method chooser opener (from MobileSimCallWidget).
 */
export const registerCallMethodChooser = (opener) => {
  if (typeof opener !== 'function') return () => {};
  chooserOpener = opener;
  syncGlobals();
  return () => {
    if (chooserOpener === opener) {
      chooserOpener = null;
      syncGlobals();
    }
  };
};

/**
 * Register the manual Mobile SIM dialer opener (from MobileSimCallWidget).
 */
export const registerMobileDialOpener = (opener) => {
  if (typeof opener !== 'function') return () => {};
  mobileDialOpener = opener;
  syncGlobals();
  return () => {
    if (mobileDialOpener === opener) {
      mobileDialOpener = null;
      syncGlobals();
    }
  };
};

export const openMobileDial = () => {
  if (typeof mobileDialOpener !== 'function') return false;
  mobileDialOpener();
  return true;
};

/**
 * Dial directly through DooCTI without showing the call-method chooser.
 * Returns true when the DooCTI handler was invoked.
 */
export const dialViaDooctiDirect = (phone, contact) => {
  if (typeof dooctiHandler !== 'function') return false;
  if (!isDooctiCallable()) return false;
  if (!phone) return false;
  dooctiHandler(String(phone), contact || {});
  return true;
};

export const hasDooctiHandler = () => typeof dooctiHandler === 'function';

export const subscribeDialRegistry = (listener) => {
  if (typeof listener !== 'function') return () => {};
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
};
