import {
  useCallback,
  useEffect,
  useRef,
  useState
} from 'react';
import { Invitation, Web } from 'sip.js';
import API from '../../services/api';

export const VOICE_GATEWAY_STATUS_META = {
  CREATED: {
    label: 'Preparing gateway call',
    tone: 'is-pending',
    description:
      'The call session was created. The browser is sending the SIP invitation to the Voice Gateway; the gateway has not confirmed the call yet.'
  },
  RINGING: {
    label: 'Ringing',
    tone: 'is-dialing',
    description:
      'The Voice Gateway confirmed the call is ringing. Duration starts only after the gateway confirms the call was answered.'
  },
  CONNECTED: {
    label: 'Connected',
    tone: 'is-connected',
    description:
      'The Voice Gateway confirmed the call is connected. Duration is measured from the gateway-confirmed answer time.'
  },
  ENDED: {
    label: 'Call ended',
    tone: 'is-ended',
    description: 'The Voice Gateway confirmed the call ended.'
  },
  FAILED: {
    label: 'Call failed',
    tone: 'is-error',
    description: 'The Voice Gateway confirmed the call failed.'
  },
  CANCELLED: {
    label: 'Call cancelled',
    tone: 'is-ended',
    description:
      'The call was cancelled before the gateway confirmed it. No call log was created.'
  }
};

export const GATEWAY_FAILURE_GUIDANCE = {
  VOICE_GATEWAY_NOT_ASSIGNED:
    'Ask an administrator to assign a Voice Gateway SIM channel and SIP account to your employee profile.',
  VOICE_GATEWAY_NOT_FOUND:
    'The assigned Voice Gateway was removed. Ask an administrator to recreate it and assign a channel.',
  VOICE_GATEWAY_DISABLED:
    'The gateway was disabled by an administrator. Ask them to enable it and wait for a fresh authenticated heartbeat.',
  VOICE_GATEWAY_CHANNEL_DISABLED:
    'The assigned SIM channel is disabled. Ask an administrator to enable it.',
  VOICE_GATEWAY_NOT_PAIRED:
    'The gateway has not completed pairing. Ask an administrator to pair it and wait for its first authenticated heartbeat.',
  VOICE_GATEWAY_OFFLINE:
    'The gateway is offline. Check gateway power, network and the gateway bridge; it must send authenticated heartbeats.',
  VOICE_GATEWAY_CHANNEL_OFFLINE:
    'The assigned SIM channel is offline. Check the SIM, GSM module and gateway bridge channel status.',
  VOICE_GATEWAY_SIP_NOT_CONFIGURED:
    'SIP/WebRTC settings are incomplete for your assignment. Ask an administrator to configure the SIP domain, WSS URL and SIP credentials.',
  VOICE_GATEWAY_BUSY:
    'A Voice Gateway call is already active for your account. Finish it before starting another call.',
  SOFTPHONE_OFFLINE:
    'Connect the browser softphone and wait until the server confirms it is online.',
  INVALID_PHONE:
    'Enter a valid customer phone number with 7 to 15 digits (optional +, spaces, hyphens or brackets).',
  BROWSER_INVITE_FAILED:
    'The browser could not deliver the SIP invitation before the gateway confirmed the call. No call was logged. Check the connection and try again.',
  VOICE_GATEWAY_CALL_CONFIRMED:
    'The gateway already confirmed this call, so the pending-call cancel is no longer available. End the call from the SIP softphone controls; the final status comes from the gateway.',
  CALL_FAILED:
    'The gateway could not complete the call. Check the customer number, SIM availability and gateway signal, then try again.',
  CALL_ENDED:
    'The Voice Gateway confirmed the call ended. Review the synced CRM call log.',
  CANCELLED_BY_USER:
    'The call was cancelled before the gateway confirmed it. No call was logged.'
};

const ONLINE_PRESENCE_STATES = new Set([
  'ONLINE',
  'REGISTERED',
  'CONNECTED',
  'READY'
]);
const OFFLINE_PRESENCE_STATES = new Set([
  'OFFLINE',
  'DISCONNECTED',
  'UNREGISTERED',
  'SIP_ERROR',
  'ERROR',
  'FAILED',
  'UNREGISTERING'
]);
const GATEWAY_TERMINAL_STATUSES = new Set(['ENDED', 'FAILED', 'CANCELLED']);
const GATEWAY_STATUS_RANK = {
  CREATED: 1,
  RINGING: 2,
  CONNECTED: 3,
  ENDED: 4,
  FAILED: 4,
  CANCELLED: 4
};
const DTMF_TONE_RE = /^[0-9A-D#*,]$/;
const AUTH_HEADER = 'X-WaCRM-Session-Id';
const PRESENCE_ONLINE_HEARTBEAT_FLOOR_MS = 5000;
const PRESENCE_RETRY_MS = 5000;
const PRESENCE_OFFLINE_FALLBACK_SECONDS = 90;
const CONNECT_REGISTER_TIMEOUT_MS = 15000;
const UNREGISTERED_TEARDOWN_MS = 25000;
const SERVER_DISCONNECT_TEARDOWN_MS = 22000;
const BIND_POLL_FAST_DELAYS = [0, 1200, 2500, 4000, 6000];
const BIND_POLL_INTERVAL_MS = 6000;
const BIND_POLL_MAX_ATTEMPTS = 30;
const BIND_POLL_LOOKBACK_MS = 30000;
const AUTO_DISMISS_MS = 15000;
const LIVE_POLL_MS = 2500;
const CONTEXT_RECOVERY_THROTTLE_MS = 1500;
const WS_HEARTBEAT_REFRESH_THROTTLE_MS = 3000;
const EVIDENCE_THROTTLE_MS = 1500;
const HOLD_CONFIRM_TIMEOUT_MS = 8000;
const NOTIFICATION_TAG_PREFIX = 'wacrm-voice-gateway-';
const ASSIGNMENT_WS_DERIVED_KEYS = new Set([
  'gateway',
  'channel',
  'softphone_online',
  'softphone_status',
  'softphone_state',
  'softphone_last_seen_at',
  'softphone_last_connected_at',
  'softphone_last_disconnected_at',
  'softphone_last_error',
  'softphone_audio_supported'
]);

const omitAssignmentWsDerivedKeys = (raw) => {
  const out = {};
  if (!raw || typeof raw !== 'object') return out;
  for (const key of Object.keys(raw)) {
    if (ASSIGNMENT_WS_DERIVED_KEYS.has(key)) continue;
    out[key] = raw[key];
  }
  return out;
};

const API_BASE = String(import.meta.env.VITE_API_BASE_URL || '/api').replace(
  /\/+$/,
  ''
);

const useRefState = (initialValue) => {
  const ref = useRef(initialValue);
  const [value, setValue] = useState(initialValue);
  const set = useCallback((next) => {
    const resolved =
      typeof next === 'function' ? next(ref.current) : next;
    if (resolved === ref.current) return;
    ref.current = resolved;
    setValue(resolved);
  }, []);
  return [value, set, ref];
};

const isOnlinePresenceState = (state) =>
  ONLINE_PRESENCE_STATES.has(String(state || '').toUpperCase());
const isOfflinePresenceState = (state) =>
  OFFLINE_PRESENCE_STATES.has(String(state || '').toUpperCase());

const parseServerDate = (value) => {
  if (!value) return null;
  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? null : value;
  }
  const text = String(value).trim();
  if (!text) return null;
  const hasZone = /([zZ]|[+-]\d{2}:?\d{2})$/.test(text);
  const normalized = hasZone ? text : `${text}+05:30`;
  const parsed = new Date(normalized);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
};

const parseServerTs = (value) => {
  const parsed = parseServerDate(value);
  return parsed ? parsed.getTime() : 0;
};

const normalizeId = (value) => {
  if (value === null || value === undefined || value === '') return null;
  const num = Number(value);
  return Number.isInteger(num) && num > 0 ? num : null;
};

const phoneDigits = (value) => String(value || '').replace(/\D/g, '');

const isValidPhoneNumber = (value) => {
  const digits = phoneDigits(value);
  return digits.length >= 7 && digits.length <= 15;
};

const makeIdempotencyKey = () => {
  let randomPart = '';
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      randomPart = crypto.randomUUID();
    }
  } catch {
    randomPart = '';
  }
  if (!randomPart) {
    randomPart = `${Date.now()}_${Math.random().toString(36).slice(2, 14)}`;
  }
  return `vgw_${String(randomPart).replace(/[^a-zA-Z0-9_-]/g, '')}`.slice(0, 120);
};

const normalizeGatewaySession = (raw) => {
  if (!raw || !raw.session_id) return null;
  const status = String(raw.status || 'CREATED').toUpperCase();
  const isTerminal =
    raw.is_terminal !== undefined && raw.is_terminal !== null
      ? Boolean(raw.is_terminal)
      : GATEWAY_TERMINAL_STATUSES.has(status);
  const browser =
    raw.browser && typeof raw.browser === 'object' ? raw.browser : {};
  return {
    ...raw,
    status,
    is_terminal: isTerminal,
    direction: String(raw.direction || '').toUpperCase(),
    status_history: Array.isArray(raw.status_history)
      ? raw.status_history
      : [],
    browser: {
      ...browser,
      events: Array.isArray(browser.events) ? browser.events : [],
      audio_evidence:
        browser.audio_evidence && typeof browser.audio_evidence === 'object'
          ? browser.audio_evidence
          : {}
    }
  };
};

const sessionIsTerminal = (session) =>
  Boolean(session) &&
  (Boolean(session.is_terminal) ||
    GATEWAY_TERMINAL_STATUSES.has(String(session.status || '').toUpperCase()));

const sessionTimestamp = (session) =>
  Math.max(
    parseServerTs(session?.last_event_at),
    parseServerTs(session?.updated_at),
    parseServerTs(session?.gateway_last_event_at),
    parseServerTs(session?.ended_at),
    parseServerTs(session?.started_at),
    parseServerTs(session?.created_at)
  );

const sessionsEqual = (a, b) => {
  if (a === b) return true;
  if (!a || !b) return false;
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
};

const pickLongerList = (prevList, incomingList, preferIncoming) => {
  const prev = Array.isArray(prevList) ? prevList : [];
  const incoming = Array.isArray(incomingList) ? incomingList : [];
  if (incoming.length > prev.length) return incoming;
  if (prev.length > incoming.length) return prev;
  return preferIncoming ? incoming : prev;
};

const mergeGatewaySession = (prevRaw, incomingRaw) => {
  const prev = normalizeGatewaySession(prevRaw);
  const incoming = normalizeGatewaySession(incomingRaw);
  if (!prev) return incoming;
  if (!incoming) return prev;
  if (prev.session_id !== incoming.session_id) return prev;

  const prevTerminal = sessionIsTerminal(prev);
  const incomingTerminal = sessionIsTerminal(incoming);

  // Terminal state can never regress to a live state.
  if (prevTerminal && !incomingTerminal) return prev;

  const prevTs = sessionTimestamp(prev);
  const incomingTs = sessionTimestamp(incoming);

  if (
    !incomingTerminal &&
    incomingTs &&
    prevTs &&
    incomingTs < prevTs
  ) {
    return prev;
  }

  // Preserve authoritative terminal state and monotonic confirmation fields.
  const merged = { ...prev, ...incoming };
  merged.status = incomingTerminal || !prevTerminal
    ? incoming.status
    : prev.status;
  if (
    !incomingTerminal &&
    !prevTerminal &&
    prevTs &&
    incomingTs &&
    incomingTs === prevTs
  ) {
    const prevRank = GATEWAY_STATUS_RANK[prev.status] || 0;
    const incomingRank = GATEWAY_STATUS_RANK[incoming.status] || 0;
    if (incomingRank < prevRank) {
      merged.status = prev.status;
      merged.status_label = prev.status_label || merged.status_label;
    }
  }
  merged.is_terminal = sessionIsTerminal(merged);
  merged.status_history = pickLongerList(
    prev.status_history,
    incoming.status_history,
    incomingTs >= prevTs
  );
  merged.gateway_confirmed = Boolean(
    prev.gateway_confirmed || incoming.gateway_confirmed
  );
  merged.gateway_confirmed_at =
    prev.gateway_confirmed_at || incoming.gateway_confirmed_at || null;
  merged.gateway_call_id = incoming.gateway_call_id || prev.gateway_call_id || null;
  merged.gateway_last_event_at =
    parseServerTs(incoming.gateway_last_event_at) >=
    parseServerTs(prev.gateway_last_event_at)
      ? incoming.gateway_last_event_at || prev.gateway_last_event_at || null
      : prev.gateway_last_event_at || null;
  merged.answered_at = prev.answered_at || incoming.answered_at || null;
  merged.ringing_at = prev.ringing_at || incoming.ringing_at || null;
  merged.started_at = prev.started_at || incoming.started_at || null;
  merged.ended_at = incoming.ended_at || prev.ended_at || null;
  merged.duration_seconds = Math.max(
    Number(prev.duration_seconds) || 0,
    Number(incoming.duration_seconds) || 0
  );
  merged.call_log_id = incoming.call_log_id || prev.call_log_id || null;
  merged.log_finalized_at =
    incoming.log_finalized_at || prev.log_finalized_at || null;
  merged.failure_code =
    merged.is_terminal
      ? incoming.failure_code || prev.failure_code || null
      : incoming.failure_code || prev.failure_code || null;
  merged.failure_message =
    merged.is_terminal
      ? incoming.failure_message || prev.failure_message || null
      : incoming.failure_message || prev.failure_message || null;

  const preferIncoming = incomingTs >= prevTs;
  const events = pickLongerList(
    prev.browser?.events,
    incoming.browser?.events,
    preferIncoming
  );
  const evidence = preferIncoming
    ? incoming.browser?.audio_evidence || prev.browser?.audio_evidence || {}
    : prev.browser?.audio_evidence || incoming.browser?.audio_evidence || {};
  merged.browser = {
    ...prev.browser,
    ...incoming.browser,
    events,
    audio_evidence: evidence
  };
  // Keep the most recently updated browser observation fields available.
  if (
    parseServerTs(prev.browser?.last_event_at) >
    parseServerTs(incoming.browser?.last_event_at)
  ) {
    merged.browser = {
      ...incoming.browser,
      ...prev.browser,
      events,
      audio_evidence: evidence
    };
  }
  merged.server_time = incoming.server_time || prev.server_time || null;
  merged.updated_at =
    parseServerTs(incoming.updated_at) >= parseServerTs(prev.updated_at)
      ? incoming.updated_at || prev.updated_at || null
      : prev.updated_at || null;
  merged.last_event_at =
    parseServerTs(incoming.last_event_at) >= parseServerTs(prev.last_event_at)
      ? incoming.last_event_at || prev.last_event_at || null
      : prev.last_event_at || null;

  return sessionsEqual(merged, prev) ? prev : merged;
};

const extractGatewayError = (err, fallback = 'Request failed.') => {
  if (!err) {
    return {
      status: 0,
      code: null,
      message: fallback,
      network: false,
      confirmed: false
    };
  }
  if (!err.response) {
    return {
      status: 0,
      code: null,
      message:
        'No network connection to the CRM server. Check your internet connection and try again.',
      network: true,
      confirmed: false
    };
  }
  const status = Number(err.response.status) || 0;
  const data = err.response.data;
  const detail = data?.detail;
  let code = null;
  let message = '';
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    code = detail.code ? String(detail.code) : null;
    if (typeof detail.message === 'string') message = detail.message;
  } else if (typeof detail === 'string') {
    message = detail;
  } else if (Array.isArray(detail)) {
    message = detail
      .map((item) =>
        typeof item === 'string' ? item : item?.msg || item?.message || ''
      )
      .filter(Boolean)
      .join(' ');
  }
  if (!message && typeof data?.message === 'string') message = data.message;
  if (!message) message = err.message || fallback;
  return {
    status,
    code,
    message,
    network: false,
    confirmed: status === 409 && code === 'VOICE_GATEWAY_CALL_CONFIRMED'
  };
};

const canonicalizeWsUrl = (raw) => {
  const text = String(raw || '').trim();
  if (!text) return null;
  let parsed;
  try {
    parsed = new URL(text);
  } catch {
    return null;
  }
  let protocol = parsed.protocol.toLowerCase();
  if (protocol === 'https:') protocol = 'wss:';
  else if (protocol === 'http:') protocol = 'ws:';
  if (protocol !== 'ws:' && protocol !== 'wss:') return null;
  const securePage =
    typeof window !== 'undefined' && window.location?.protocol === 'https:';
  if (securePage && protocol !== 'wss:') return null;
  parsed.protocol = protocol;
  return parsed.toString();
};

const structuralFailure = (code, message) => ({
  ok: false,
  code,
  message
});

const sipAssignmentConfigured = (assignment) => {
  if (!assignment) return false;
  if (assignment.sip_credentials_configured !== undefined) {
    return Boolean(
      assignment.sip_credentials_configured &&
        assignment.sip_username &&
        assignment.sip_domain &&
        assignment.sip_ws_url &&
        assignment.has_sip_password !== false
    );
  }
  return Boolean(
    assignment.sip_username &&
      assignment.sip_domain &&
      assignment.sip_ws_url &&
      assignment.has_sip_password !== false
  );
};

const evaluateConnectConfig = (ctx) => {
  if (!ctx) {
    return structuralFailure(
      'VOICE_GATEWAY_NOT_ASSIGNED',
      'Checking your Voice Gateway assignment…'
    );
  }
  const assignment = ctx.assignment || null;
  const gateway = ctx.gateway || assignment?.gateway || null;
  const channel = ctx.channel || assignment?.channel || null;
  if (!ctx.assigned || !assignment || assignment.is_active === false) {
    return structuralFailure(
      'VOICE_GATEWAY_NOT_ASSIGNED',
      'No Voice Gateway SIM channel is assigned to your account. Ask an administrator to assign one.'
    );
  }
  if (!gateway) {
    return structuralFailure(
      'VOICE_GATEWAY_NOT_FOUND',
      'The assigned Voice Gateway no longer exists.'
    );
  }
  if (gateway.admin_enabled === false) {
    return structuralFailure(
      'VOICE_GATEWAY_DISABLED',
      'The assigned Voice Gateway is disabled by an administrator.'
    );
  }
  if (!channel || channel.is_active === false) {
    return structuralFailure(
      'VOICE_GATEWAY_CHANNEL_DISABLED',
      'The assigned Voice Gateway SIM channel is disabled.'
    );
  }
  if (!sipAssignmentConfigured(assignment)) {
    return structuralFailure(
      'VOICE_GATEWAY_SIP_NOT_CONFIGURED',
      'SIP/WebRTC settings are not fully configured for this assignment.'
    );
  }
  return { ok: true, code: null, message: null };
};

const evaluateStructuralConfig = (ctx) => {
  if (!ctx) {
    return structuralFailure(
      'VOICE_GATEWAY_NOT_ASSIGNED',
      'Checking your Voice Gateway assignment…'
    );
  }
  const assignment = ctx.assignment || null;
  const gateway = ctx.gateway || assignment?.gateway || null;
  const channel = ctx.channel || assignment?.channel || null;
  if (!ctx.assigned || !assignment || assignment.is_active === false) {
    return structuralFailure(
      'VOICE_GATEWAY_NOT_ASSIGNED',
      'No Voice Gateway SIM channel is assigned to your account. Ask an administrator to assign one.'
    );
  }
  if (!gateway) {
    return structuralFailure(
      'VOICE_GATEWAY_NOT_FOUND',
      'The assigned Voice Gateway no longer exists.'
    );
  }
  if (gateway.admin_enabled === false) {
    return structuralFailure(
      'VOICE_GATEWAY_DISABLED',
      'The assigned Voice Gateway is disabled by an administrator.'
    );
  }
  if (!channel || channel.is_active === false) {
    return structuralFailure(
      'VOICE_GATEWAY_CHANNEL_DISABLED',
      'The assigned Voice Gateway SIM channel is disabled.'
    );
  }
  if (
    gateway.paired === false ||
    String(gateway.stored_status || gateway.status || '').toUpperCase() ===
      'PENDING_PAIRING'
  ) {
    return structuralFailure(
      'VOICE_GATEWAY_NOT_PAIRED',
      'The Voice Gateway has not completed pairing yet.'
    );
  }
  if (
    !(gateway.online && String(gateway.status || '').toUpperCase() === 'ONLINE')
  ) {
    return structuralFailure(
      'VOICE_GATEWAY_OFFLINE',
      'The Voice Gateway is offline. Check its power and network connection.'
    );
  }
  if (
    !(channel.online && String(channel.status || '').toUpperCase() === 'ONLINE')
  ) {
    const reason =
      channel.last_status_reason || String(channel.status || '').toLowerCase();
    return structuralFailure(
      'VOICE_GATEWAY_CHANNEL_OFFLINE',
      `The assigned gateway SIM channel is not available (${reason || 'offline'}).`
    );
  }
  if (!sipAssignmentConfigured(assignment)) {
    return structuralFailure(
      'VOICE_GATEWAY_SIP_NOT_CONFIGURED',
      'SIP/WebRTC settings are incomplete for this assignment. Ask an administrator to configure the SIP domain and WSS URL.'
    );
  }
  return { ok: true, code: null, message: null };
};

const recomputeGatewayContextFlags = (ctx) => {
  if (!ctx) return ctx;
  const next = { ...ctx };
  const structural = evaluateStructuralConfig(next);
  next.gateway_ready = structural.ok;
  if (typeof next.softphone_online !== 'boolean') {
    next.softphone_online = Boolean(next.assignment?.softphone_online);
  }
  if (
    next.assignment &&
    next.assignment.softphone_online !== next.softphone_online
  ) {
    next.assignment = {
      ...next.assignment,
      softphone_online: next.softphone_online
    };
  }
  const active =
    next.active_session && !sessionIsTerminal(next.active_session)
      ? next.active_session
      : null;
  let failureCode = null;
  let failureMessage = null;
  if (!structural.ok) {
    failureCode = structural.code;
    failureMessage = structural.message;
  } else if (!next.softphone_online) {
    failureCode = 'SOFTPHONE_OFFLINE';
    failureMessage = 'Connect the browser softphone before placing a call.';
  } else if (active) {
    failureCode = 'VOICE_GATEWAY_BUSY';
    failureMessage =
      'Another gateway call is already active. End it before placing a new call.';
  }
  next.failure_code = failureCode;
  next.failure_message = failureMessage;
  next.eligible = Boolean(
    next.gateway_ready && next.softphone_online && !active
  );
  next.can_place_call = next.eligible;
  return next;
};

const isAccessConfigOk = (ctx) => {
  if (!ctx) return false;
  const connectCheck = evaluateConnectConfig(ctx);
  if (!connectCheck.ok) return false;
  const gateway = ctx.gateway || ctx.assignment?.gateway || null;
  if (
    gateway &&
    (gateway.paired === false ||
      String(gateway.stored_status || '').toUpperCase() === 'PENDING_PAIRING')
  ) {
    return false;
  }
  return true;
};

const detectBrowserAudioSupport = () => {
  try {
    if (typeof window === 'undefined' || typeof navigator === 'undefined') {
      return false;
    }
    if (typeof window.RTCPeerConnection !== 'function') return false;
    const mediaDevices = navigator.mediaDevices;
    return Boolean(
      mediaDevices &&
        typeof mediaDevices.getUserMedia === 'function' &&
        typeof mediaDevices.enumerateDevices === 'function'
    );
  } catch {
    return false;
  }
};

const buildAudioConstraints = (micDeviceId) => {
  const audio = {
    echoCancellation: true,
    noiseSuppression: true,
    autoGainControl: true
  };
  const id = String(micDeviceId || '').trim();
  if (id) audio.deviceId = { exact: id };
  return { audio, video: false };
};

const describeMediaError = (err) => {
  const name = String(err?.name || '');
  if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
    return 'Microphone permission was blocked. Allow microphone access for this site in the browser settings and try again.';
  }
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
    return 'No microphone was found. Connect a microphone or headset and try again.';
  }
  if (name === 'NotReadableError' || name === 'TrackStartError') {
    return 'The microphone is busy or could not be opened by the browser. Close other apps using it and try again.';
  }
  if (name === 'OverconstrainedError') {
    return 'The selected microphone is no longer available. Refresh devices and choose another microphone.';
  }
  if (name === 'SecurityError') {
    return 'Microphone access is blocked because the page is not a secure context (HTTPS).';
  }
  return err?.message
    ? `Could not access the microphone: ${err.message}`
    : 'Could not access the microphone for WebRTC audio.';
};

const describeSipError = (err, fallback) => {
  const raw = err?.message || err?.toString?.() || '';
  const name = String(err?.name || '');
  if (/Session already exists/i.test(raw)) {
    return 'Another SIP call is already active in this browser tab.';
  }
  if (/Maximum number of sessions/i.test(raw)) {
    return 'The SIP session limit was reached. End the current call and try again.';
  }
  if (/Session does not exist/i.test(raw)) {
    return 'The SIP call leg is no longer available.';
  }
  if (/Invalid session state/i.test(raw)) {
    return 'The SIP call is in a state that does not allow this action right now.';
  }
  if (/timed? ?out/i.test(raw) || name === 'TimeoutError') {
    return 'The SIP operation timed out before the server responded.';
  }
  if (/Failed to create a valid URI|Invalid URI/i.test(raw)) {
    return 'The SIP destination configured for this call is invalid.';
  }
  if (raw) return raw;
  return fallback || 'The SIP operation failed.';
};

const compactDetails = (details) => {
  if (!details || typeof details !== 'object') return {};
  try {
    const text = JSON.stringify(details);
    if (text.length <= 3900) return details;
  } catch {
    return {};
  }
  return { truncated: true };
};

const getNotificationPermissionValue = () => {
  try {
    if (typeof window === 'undefined' || !('Notification' in window)) {
      return 'unsupported';
    }
    return Notification.permission || 'default';
  } catch {
    return 'unsupported';
  }
};

const readSipCallId = (leg) => {
  try {
    const id = leg?.request?.callId;
    return typeof id === 'string' && id.trim() ? id.trim().slice(0, 200) : null;
  } catch {
    return null;
  }
};

const extractRemoteIdentity = (leg) => {
  try {
    const remote = leg?.remoteIdentity;
    const uri = remote?.uri;
    return {
      number:
        uri?.user ||
        uri?.toString?.() ||
        '',
      name: remote?.displayName || ''
    };
  } catch {
    return { number: '', name: '' };
  }
};

const buildVoicePayload = (phoneValue, contactValue, notesValue) => {
  const contact = contactValue || {};
  const payload = {};
  const leadId = normalizeId(
    contact.lead_id ?? contact.leadId ?? contact.id
  );
  const pocId = normalizeId(
    contact.customer_poc_id ?? contact.poc_id ?? contact.pocId
  );
  if (leadId) payload.lead_id = leadId;
  if (pocId) payload.customer_poc_id = pocId;
  const phone = String(phoneValue || contact.phone || contact.customer_phone || '').trim();
  if (phone) payload.customer_phone = phone.slice(0, 40);
  if (!leadId && !pocId) {
    const name = contact.name || contact.customer_name || contact.lead_name;
    if (name) payload.customer_name = String(name).trim().slice(0, 180);
  }
  const notes = String(notesValue || '').trim();
  if (notes) payload.notes = notes.slice(0, 2000);
  return payload;
};

const payloadFingerprint = (payload) => {
  try {
    return JSON.stringify(payload);
  } catch {
    return '';
  }
};

const describeGatewaySim = (session) => {
  const sim = session?.sim || {};
  const channel = session?.channel || {};
  const parts = [];
  const label = channel.label || sim.label || sim.carrier || channel.sim_carrier;
  if (label) parts.push(label);
  const number = sim.phone_number || channel.sim_phone_number;
  if (number) parts.push(number);
  if (sim.slot !== null && sim.slot !== undefined && sim.slot !== '') {
    parts.push(`SIM slot ${sim.slot}`);
  } else if (
    channel.sim_slot !== null &&
    channel.sim_slot !== undefined &&
    channel.sim_slot !== ''
  ) {
    parts.push(`SIM slot ${channel.sim_slot}`);
  }
  return parts.join(' · ') || 'Office SIM via Voice Gateway';
};

export function useVoiceGatewaySoftphone() {
  // ---------------------------------------------------------------------
  // Reactive state (refs are the synchronous source of truth)
  // ---------------------------------------------------------------------
  const [context, setContext, contextRef] = useRefState(null);
  const [contextLoading, setContextLoading, contextLoadingRef] =
    useRefState(false);
  const [contextError, setContextError, contextErrorRef] = useRefState(null);
  const [connectState, setConnectState, connectStateRef] =
    useRefState('disconnected');
  const [connectError, setConnectError, connectErrorRef] = useRefState(null);
  const [registered, setRegistered, registeredRef] = useRefState(false);
  const [presenceOk, setPresenceOk, presenceOkRef] = useRefState(false);
  const [presenceError, setPresenceError, presenceErrorRef] =
    useRefState(null);
  const [sipWarning, setSipWarning, sipWarningRef] = useRefState(null);
  const [audioSupported, setAudioSupported, audioSupportedRef] =
    useRefState(true);
  const [session, setSession, sessionRef] = useRefState(null);
  const [pendingIncoming, setPendingIncoming, pendingIncomingRef] =
    useRefState(null);
  const [startingCall, setStartingCall, startingCallRef] = useRefState(false);
  const [cancelling, setCancelling, cancellingRef] = useRefState(false);
  const [ending, setEnding, endingRef] = useRefState(false);
  const [answering, setAnswering, answeringRef] = useRefState(false);
  const [rejecting, setRejecting, rejectingRef] = useRefState(false);
  const [holding, setHolding, holdingRef] = useRefState(false);
  const [dtmfSending, setDtmfSending, dtmfSendingRef] = useRefState(false);
  const [sipEstablished, setSipEstablished, sipEstablishedRef] =
    useRefState(false);
  const [endRequested, setEndRequested, endRequestedRef] = useRefState(false);
  const [muted, setMuted, mutedRef] = useRefState(false);
  const [held, setHeld, heldRef] = useRefState(false);
  const [actionError, setActionError, actionErrorRef] = useRefState(null);
  const [actionMessage, setActionMessage, actionMessageRef] =
    useRefState('');
  const [audioBlocked, setAudioBlocked, audioBlockedRef] = useRefState(false);
  const [audioEvidence, setAudioEvidence, audioEvidenceRef] = useRefState(null);
  const [audioStatus, setAudioStatus, audioStatusRef] = useRefState('IDLE');
  const [peerConnectionState, setPeerConnectionState, peerConnectionStateRef] =
    useRefState('');
  const [iceConnectionState, setIceConnectionState, iceConnectionStateRef] =
    useRefState('');
  const [devices, setDevices, devicesRef] = useRefState({
    microphones: [],
    speakers: []
  });
  const [devicesLoaded, setDevicesLoaded, devicesLoadedRef] = useRefState(false);
  const [devicesError, setDevicesError, devicesErrorRef] = useRefState(null);
  const [micDeviceId, setMicDeviceId, micDeviceIdRef] = useRefState('');
  const [speakerDeviceId, setSpeakerDeviceId, speakerDeviceIdRef] =
    useRefState('');
  const [
    notificationPermission,
    setNotificationPermission,
    notificationPermissionRef
  ] = useRefState(getNotificationPermissionValue());
  const [nowTick, setNowTick] = useState(() => Date.now());

  // ---------------------------------------------------------------------
  // Mutable refs
  // ---------------------------------------------------------------------
  const mountedRef = useRef(false);
  const sipRef = useRef({
    attemptId: 0,
    user: null,
    registered: false,
    connecting: false,
    url: '',
    watchdogId: null,
    registerWaiter: null
  });
  const mediaRef = useRef({
    constraints: buildAudioConstraints(''),
    audioEl: null
  });
  const currentLegRef = useRef(null);
  const pendingInviteRef = useRef(null);
  const outboundPendingRef = useRef(null);
  const outboundAttemptRef = useRef(null);
  const legMetaRef = useRef(new WeakMap());
  const timersRef = useRef(new Set());
  const failedEvidenceReportedRef = useRef(new Set());
  const dispatchedLogsRef = useRef(new Set());
  const notifiedIncomingRef = useRef(new Set());
  const notificationsRef = useRef(new Map());
  const dismissedSessionsRef = useRef(new Set());
  const contextMetaRef = useRef({
    fetchSeq: 0,
    appliedSeq: 0,
    lastFetchAt: 0,
    startedAt: 0,
    throttleTimer: null,
    recoverAt: 0
  });
  const bindPollRef = useRef(null);
  const holdWaiterRef = useRef(null);
  const lastEvidenceRef = useRef({
    at: 0,
    status: '',
    peer: '',
    ice: ''
  });
  const autoDismissTimersRef = useRef(new Map());
  const revocationWarningRef = useRef(null);
  const presenceRef = useRef({
    seq: 0,
    appliedSeq: 0,
    activeFlushSeq: 0,
    pending: null,
    inFlight: false,
    heartbeatId: null,
    retryId: null,
    offlineTimerId: null,
    onlineReported: false,
    lastSuccessAt: 0,
    lastState: '',
    lastError: null,
    heartbeatIntervalMs: 20000,
    offlineSeconds: PRESENCE_OFFLINE_FALLBACK_SECONDS,
    stopped: true
  });
  const fnRef = useRef({});

  // ---------------------------------------------------------------------
  // Internal infrastructure helpers
  // ---------------------------------------------------------------------
  function cancelTimerInternal(id) {
    if (id === null || id === undefined) return;
    try {
      window.clearTimeout(id);
    } catch {
      // Ignore timer cancellation failures.
    }
    timersRef.current.delete(id);
  }

  function scheduleTimerInternal(ms, fn) {
    const id = window.setTimeout(() => {
      timersRef.current.delete(id);
      if (!mountedRef.current) return;
      try {
        fn();
      } catch {
        // Timer callbacks must never break the widget.
      }
    }, ms);
    timersRef.current.add(id);
    return id;
  }

  function setContextInternal(nextCtx) {
    if (!mountedRef.current) return;
    setContext(nextCtx);
  }

  function hasLiveActivityInternal() {
    const live = getLiveSessionInternal();
    if (live) return true;
    if (pendingIncomingRef.current) return true;
    if (sipEstablishedRef.current) return true;
    const ctx = contextRef.current;
    return Boolean(ctx?.active_session && !sessionIsTerminal(ctx.active_session));
  }

  function getLiveSessionInternal() {
    const current = sessionRef.current;
    return current && !sessionIsTerminal(current) ? current : null;
  }

  // ---------------------------------------------------------------------
  // Presence worker (browser softphone heartbeat while tab is open)
  // ---------------------------------------------------------------------
  function clearPresenceTimersInternal(p) {
    const rec = p || presenceRef.current;
    if (rec.heartbeatId) {
      cancelTimerInternal(rec.heartbeatId);
      rec.heartbeatId = null;
    }
    if (rec.retryId) {
      cancelTimerInternal(rec.retryId);
      rec.retryId = null;
    }
    if (rec.offlineTimerId) {
      cancelTimerInternal(rec.offlineTimerId);
      rec.offlineTimerId = null;
    }
  }

  function invalidatePresenceStateInternal() {
    const p = presenceRef.current;
    p.seq += 1;
    p.appliedSeq = p.seq;
    p.activeFlushSeq = 0;
    p.inFlight = false;
    p.pending = null;
    p.onlineReported = false;
    clearPresenceTimersInternal(p);
  }

  function canReportPresenceInternal() {
    const ctx = contextRef.current;
    if (!ctx) return false;
    const assignment = ctx.assignment || null;
    const gateway = ctx.gateway || assignment?.gateway || null;
    return Boolean(
      ctx.assigned &&
        assignment &&
        assignment.is_active !== false &&
        gateway &&
        gateway.admin_enabled !== false
    );
  }

  function stopPresenceInternal() {
    invalidatePresenceStateInternal();
    presenceRef.current.stopped = true;
  }

  function stopPresenceWithOfflineInternal(
    state = 'DISCONNECTED',
    error = 'Softphone disconnected.',
    preferBeacon = false
  ) {
    const canReport = canReportPresenceInternal();
    invalidatePresenceStateInternal();
    presenceRef.current.stopped = true;
    if (mountedRef.current) setPresenceOk(false);
    if (!canReport) return;
    const body = {
      state,
      audio_supported: Boolean(audioSupportedRef.current)
    };
    if (error) body.error = String(error).trim().slice(0, 255);
    if (
      preferBeacon &&
      typeof navigator !== 'undefined' &&
      typeof navigator.sendBeacon === 'function'
    ) {
      try {
        const blob = new Blob([JSON.stringify(body)], {
          type: 'application/json'
        });
        const sent = navigator.sendBeacon(
          `${API_BASE}/voice-gateway/me/presence`,
          blob
        );
        if (sent) return;
      } catch {
        // Fall through to a best-effort fetch request.
      }
    }
    try {
      API.post('/voice-gateway/me/presence', body).catch(() => {});
    } catch {
      // Presence reporting is best-effort on unload/disconnect.
    }
  }

  function scheduleHeartbeatInternal() {
    const p = presenceRef.current;
    if (!mountedRef.current || p.stopped || !p.onlineReported) return;
    if (p.heartbeatId) {
      cancelTimerInternal(p.heartbeatId);
      p.heartbeatId = null;
    }
    p.heartbeatId = scheduleTimerInternal(p.heartbeatIntervalMs, () => {
      p.heartbeatId = null;
      if (!mountedRef.current || p.stopped || !p.onlineReported) return;
      if (p.inFlight || p.pending) {
        scheduleHeartbeatInternal();
        return;
      }
      if (!registeredRef.current) return;
      queuePresenceInternal(
        sipEstablishedRef.current ? 'CONNECTED' : 'REGISTERED'
      );
    });
  }

  function schedulePresenceRetryInternal() {
    const p = presenceRef.current;
    if (p.stopped || p.retryId) return;
    p.retryId = scheduleTimerInternal(PRESENCE_RETRY_MS, () => {
      p.retryId = null;
      if (!mountedRef.current || p.stopped) return;
      if (!registeredRef.current && !p.onlineReported) return;
      if (
        p.lastSuccessAt &&
        Date.now() > p.lastSuccessAt + p.offlineSeconds * 1000
      ) {
        p.onlineReported = false;
        setPresenceOk(false);
      }
      queuePresenceInternal(
        sipEstablishedRef.current ? 'CONNECTED' : 'REGISTERED'
      );
    });
  }

  function queuePresenceInternal(state, options = {}) {
    if (!mountedRef.current) return;
    if (!isOnlinePresenceState(state) && !isOfflinePresenceState(state)) return;
    if (!canReportPresenceInternal()) return;
    const p = presenceRef.current;
    const online = isOnlinePresenceState(state);
    if (online) {
      p.stopped = false;
      if (p.retryId) {
        cancelTimerInternal(p.retryId);
        p.retryId = null;
      }
    } else {
      p.onlineReported = false;
      clearPresenceTimersInternal(p);
    }
    const seq = ++p.seq;
    p.pending = {
      seq,
      state,
      audio_supported: Boolean(audioSupportedRef.current),
      error: options.error
        ? String(options.error).trim().slice(0, 255)
        : undefined
    };
    flushPresenceInternal();
  }

  function applyPresenceSuccessInternal(data) {
    if (!data || typeof data !== 'object') return;
    const prev = contextRef.current;
    let priorFailure = null;
    let structuralChanged = false;
    if (prev) {
      priorFailure = prev.failure_code || null;
      let ctx = { ...prev };
      let changed = false;
      const asg = data.assignment;
      const matchesAssignment =
        asg &&
        typeof asg === 'object' &&
        (!ctx.assignment ||
          !ctx.assignment.id ||
          Number(ctx.assignment.id) === Number(asg.id));
      if (matchesAssignment) {
        const beforeSnapshot = JSON.stringify({
          gw: [
            prev.gateway?.gateway_id,
            prev.gateway?.status,
            prev.gateway?.online,
            prev.gateway?.admin_enabled,
            prev.gateway?.paired
          ],
          ch: [
            prev.channel?.channel_id,
            prev.channel?.status,
            prev.channel?.online,
            prev.channel?.is_active
          ],
          asg: [
            prev.assignment?.id,
            prev.assignment?.is_active,
            prev.assignment?.sip_credentials_configured
          ]
        });
        ctx.assignment = { ...(ctx.assignment || {}), ...asg };
        if (data.softphone_online !== undefined) {
          ctx.softphone_online = Boolean(data.softphone_online);
        } else {
          ctx.softphone_online = Boolean(ctx.assignment.softphone_online);
        }
        if (asg.gateway && typeof asg.gateway === 'object') {
          if (
            !ctx.gateway ||
            ctx.gateway.gateway_id === asg.gateway.gateway_id ||
            !ctx.gateway.gateway_id
          ) {
            ctx.gateway = { ...(ctx.gateway || {}), ...asg.gateway };
          }
        }
        if (asg.channel && typeof asg.channel === 'object') {
          if (
            !ctx.channel ||
            ctx.channel.channel_id === asg.channel.channel_id ||
            !ctx.channel.channel_id
          ) {
            ctx.channel = { ...(ctx.channel || {}), ...asg.channel };
            if (ctx.office_sim?.configured) {
              const ch = ctx.channel;
              ctx.office_sim = {
                ...ctx.office_sim,
                status:
                  ch.online &&
                  String(ch.status || '').toUpperCase() === 'ONLINE'
                    ? 'ONLINE'
                    : 'OFFLINE',
                phone_number:
                  ch.sim_phone_number ?? ctx.office_sim.phone_number,
                sim_slot: ch.sim_slot ?? ctx.office_sim.sim_slot,
                carrier: ch.sim_carrier ?? ctx.office_sim.carrier,
                label: ch.label ?? ctx.office_sim.label
              };
            }
          }
        }
        const afterSnapshot = JSON.stringify({
          gw: [
            ctx.gateway?.gateway_id,
            ctx.gateway?.status,
            ctx.gateway?.online,
            ctx.gateway?.admin_enabled,
            ctx.gateway?.paired
          ],
          ch: [
            ctx.channel?.channel_id,
            ctx.channel?.status,
            ctx.channel?.online,
            ctx.channel?.is_active
          ],
          asg: [
            ctx.assignment?.id,
            ctx.assignment?.is_active,
            ctx.assignment?.sip_credentials_configured
          ]
        });
        structuralChanged = beforeSnapshot !== afterSnapshot;
        changed = true;
      } else if (data.softphone_online !== undefined) {
        ctx.softphone_online = Boolean(data.softphone_online);
        changed = true;
      }
      if (changed) {
        ctx = recomputeGatewayContextFlags(ctx);
        setContextInternal(ctx);
      }
    }
    if (data.active_session) {
      applySessionInternal(data.active_session, {
        forceAdopt: true,
        fromPresence: true
      });
    }
    if (priorFailure === 'SOFTPHONE_OFFLINE' || structuralChanged) {
      refreshContextInternal({ silent: true });
    }
  }

  async function flushPresenceInternal() {
    const p = presenceRef.current;
    if (
      !mountedRef.current ||
      p.inFlight ||
      p.stopped ||
      !p.pending
    ) {
      return;
    }
    if (!canReportPresenceInternal()) {
      p.pending = null;
      return;
    }
    const req = p.pending;
    p.pending = null;
    p.inFlight = true;
    p.activeFlushSeq = req.seq;
    const body = {
      state: req.state,
      audio_supported: req.audio_supported
    };
    if (req.error) body.error = req.error;
    let res;
    try {
      res = await API.post('/voice-gateway/me/presence', body);
    } catch (err) {
      if (!mountedRef.current) return;
      if (presenceRef.current.activeFlushSeq !== req.seq) return;
      p.activeFlushSeq = 0;
      p.inFlight = false;
      const info = extractGatewayError(
        err,
        'Could not update softphone presence.'
      );
      p.lastError = info.message;
      if (info.status === 403 || info.status === 404) {
        setPresenceOk(false);
        setPresenceError(info.message);
        refreshContextInternal({ silent: true });
        handleAccessRevokedInternal(info.message);
        return;
      }
      if (isOnlinePresenceState(req.state)) {
        const expired =
          !p.lastSuccessAt ||
          Date.now() > p.lastSuccessAt + p.offlineSeconds * 1000;
        if (expired) {
          p.onlineReported = false;
          setPresenceOk(false);
        }
        setPresenceError(
          expired
            ? `${info.message} The server may now consider the browser softphone offline.`
            : info.message
        );
        schedulePresenceRetryInternal();
      } else {
        p.onlineReported = false;
        setPresenceOk(false);
      }
      if (p.pending && !p.stopped) flushPresenceInternal();
      return;
    }
    if (!mountedRef.current) return;
    if (presenceRef.current.activeFlushSeq !== req.seq) return;
    p.activeFlushSeq = 0;
    p.inFlight = false;
    if (req.seq < p.appliedSeq) {
      if (p.pending && !p.stopped) flushPresenceInternal();
      return;
    }
    p.appliedSeq = req.seq;
    p.lastSuccessAt = Date.now();
    p.lastState = req.state;
    p.lastError = null;
    const data = res?.data || {};
    if (
      typeof data.heartbeat_interval_seconds === 'number' &&
      data.heartbeat_interval_seconds > 0
    ) {
      p.heartbeatIntervalMs = Math.max(
        PRESENCE_ONLINE_HEARTBEAT_FLOOR_MS,
        (data.heartbeat_interval_seconds + 5) * 1000
      );
    }
    if (typeof data.offline_seconds === 'number' && data.offline_seconds > 0) {
      p.offlineSeconds = data.offline_seconds;
    }
    if (isOnlinePresenceState(req.state)) {
      p.onlineReported = true;
      setPresenceOk(true);
      setPresenceError(null);
    } else {
      p.onlineReported = false;
      setPresenceOk(false);
      if (req.error) setPresenceError(req.error);
    }
    applyPresenceSuccessInternal(data);
    if (p.pending && !p.stopped) {
      flushPresenceInternal();
    } else if (isOnlinePresenceState(req.state) && p.onlineReported) {
      scheduleHeartbeatInternal();
    }
  }

  // ---------------------------------------------------------------------
  // Context loading / applying
  // ---------------------------------------------------------------------
  async function refreshContextInternal(options = {}) {
    if (!mountedRef.current) return contextRef.current;
    const { silent = false, throttleMs = 0, force = false } = options || {};
    const meta = contextMetaRef.current;
    const now = Date.now();
    if (throttleMs > 0 && !force) {
      const elapsed = now - meta.lastFetchAt;
      if (elapsed < throttleMs) {
        if (!meta.throttleTimer) {
          const wait = Math.max(50, throttleMs - elapsed);
          meta.throttleTimer = scheduleTimerInternal(wait, () => {
            meta.throttleTimer = null;
            fnRef.current.refreshContextInternal({ silent: true });
          });
        }
        return contextRef.current;
      }
    }
    if (meta.throttleTimer) {
      cancelTimerInternal(meta.throttleTimer);
      meta.throttleTimer = null;
    }
    const seq = ++meta.fetchSeq;
    const startedAt = Date.now();
    meta.lastFetchAt = startedAt;
    meta.startedAt = startedAt;
    if (!silent) {
      setContextLoading(true);
      setContextError(null);
    }
    try {
      const res = await API.get('/voice-gateway/me/context', {
        skipCache: true
      });
      if (!mountedRef.current) return null;
      if (seq < meta.appliedSeq) return contextRef.current;
      meta.appliedSeq = seq;
      setContextLoading(false);
      setContextError(null);
      return applyContextDataInternal(res.data, {
        stalePresence: presenceRef.current.lastSuccessAt > startedAt
      });
    } catch (err) {
      if (!mountedRef.current) return null;
      if (seq < meta.appliedSeq) return contextRef.current;
      setContextLoading(false);
      const info = extractGatewayError(
        err,
        'Could not check Voice Gateway availability.'
      );
      if (!contextRef.current || !silent) setContextError(info.message);
      return null;
    }
  }

  function applyContextDataInternal(raw, options = {}) {
    if (!raw || typeof raw !== 'object') return contextRef.current;
    const prev = contextRef.current;
    const wasAccessOk = prev ? isAccessConfigOk(prev) : false;
    const serverFailureCode = raw.failure_code || null;
    const serverFailureMessage = raw.failure_message || null;
    let ctx = { ...raw };
    ctx.active_session = normalizeGatewaySession(raw.active_session);
    ctx = recomputeGatewayContextFlags(ctx);
    if (
      serverFailureCode &&
      ctx.failure_code === serverFailureCode &&
      serverFailureMessage
    ) {
      ctx.failure_message = serverFailureMessage;
    }
    if (options.stalePresence && prev) {
      const currentOnline = Boolean(prev.softphone_online);
      ctx.softphone_online = currentOnline;
      if (
        ctx.assignment &&
        prev.assignment &&
        Number(ctx.assignment.id) === Number(prev.assignment.id)
      ) {
        ctx.assignment = {
          ...ctx.assignment,
          softphone_online: currentOnline,
          softphone_status:
            prev.assignment.softphone_status ??
            ctx.assignment.softphone_status,
          softphone_state:
            prev.assignment.softphone_state ?? ctx.assignment.softphone_state,
          softphone_last_seen_at:
            prev.assignment.softphone_last_seen_at ??
            ctx.assignment.softphone_last_seen_at,
          softphone_last_error:
            prev.assignment.softphone_last_error ??
            ctx.assignment.softphone_last_error
        };
      }
      ctx = recomputeGatewayContextFlags(ctx);
      if (
        serverFailureCode &&
        ctx.failure_code === serverFailureCode &&
        serverFailureMessage
      ) {
        ctx.failure_message = serverFailureMessage;
      }
    }
    const nowAccessOk = isAccessConfigOk(ctx);
    const nowRevoked =
      ctx.assigned === false ||
      (ctx.assignment && ctx.assignment.is_active === false);
    const nowDisabled = Boolean(
      ctx.gateway && ctx.gateway.admin_enabled === false
    );
    const nowChannelDisabled = Boolean(
      ctx.channel && ctx.channel.is_active === false
    );
    const presence = presenceRef.current;
    if (
      typeof ctx.heartbeat_interval_seconds === 'number' &&
      ctx.heartbeat_interval_seconds > 0
    ) {
      presence.heartbeatIntervalMs = Math.max(
        PRESENCE_ONLINE_HEARTBEAT_FLOOR_MS,
        (ctx.heartbeat_interval_seconds + 5) * 1000
      );
    }
    if (
      typeof ctx.softphone_offline_seconds === 'number' &&
      ctx.softphone_offline_seconds > 0
    ) {
      presence.offlineSeconds = ctx.softphone_offline_seconds;
    }
    const priorRevocationWarning = revocationWarningRef.current;
    if (priorRevocationWarning && nowAccessOk) {
      revocationWarningRef.current = null;
      if (sipWarningRef.current === priorRevocationWarning) {
        setSipWarning(null);
      }
    }
    setContextInternal(ctx);
    const accessLost =
      wasAccessOk &&
      !nowAccessOk &&
      (nowRevoked || nowDisabled || nowChannelDisabled);
    if (accessLost) {
      let message =
        'Your Voice Gateway access was revoked. Ask an administrator to restore your assignment.';
      if (nowRevoked) {
        message =
          'Your Voice Gateway assignment was revoked or disabled. Active calls, if any, will finish on the gateway while the browser waits for the final status.';
      } else if (nowDisabled) {
        message =
          'The assigned Voice Gateway was disabled by an administrator. Active calls, if any, will wait for the gateway final status.';
      } else if (nowChannelDisabled) {
        message =
          'The assigned Voice Gateway SIM channel was disabled by an administrator. Active calls, if any, will wait for the gateway final status.';
      }
      handleAccessRevokedInternal(message);
    } else if (
      nowAccessOk &&
      registeredRef.current &&
      presence.stopped
    ) {
      presence.stopped = false;
      queuePresenceInternal(
        sipEstablishedRef.current ? 'CONNECTED' : 'REGISTERED'
      );
    }
    if (ctx.active_session) {
      applySessionInternal(ctx.active_session, {
        forceAdopt: true,
        fromContext: true
      });
    }
    return ctx;
  }

  function syncContextActiveSessionInternal(nextSession) {
    const ctx = contextRef.current;
    if (!ctx) return;
    const prevActive =
      ctx.active_session && !sessionIsTerminal(ctx.active_session)
        ? ctx.active_session
        : null;
    const active =
      nextSession && !sessionIsTerminal(nextSession) ? nextSession : null;
    let newActive = ctx.active_session || null;
    let changed = false;
    if (active) {
      if (
        !prevActive ||
        prevActive.session_id !== active.session_id ||
        !sessionsEqual(prevActive, active)
      ) {
        newActive = active;
        changed = true;
      }
    } else if (
      prevActive &&
      nextSession &&
      prevActive.session_id === nextSession.session_id &&
      sessionIsTerminal(nextSession)
    ) {
      newActive = null;
      changed = true;
    }
    if (!changed) return;
    let nextCtx = { ...ctx, active_session: newActive };
    nextCtx = recomputeGatewayContextFlags(nextCtx);
    setContextInternal(nextCtx);
  }

  function handleAccessRevokedInternal(message) {
    if (!message) return;
    revocationWarningRef.current = message;
    setSipWarning(message);
    setPresenceOk(false);
    stopPresenceInternal();
    const live =
      getLiveSessionInternal() ||
      pendingIncomingRef.current ||
      (contextRef.current?.active_session &&
      !sessionIsTerminal(contextRef.current.active_session)
        ? contextRef.current.active_session
        : null);
    if (!live) {
      const sip = sipRef.current;
      if (
        sip.user ||
        sip.registered ||
        sip.connecting ||
        sipRef.current.attemptId
      ) {
        teardownSipInternal({
          nextState: 'disconnected',
          keepWarning: true,
          skipPresence: true
        });
      }
    }
  }

  // ---------------------------------------------------------------------
  // SIP connect / disconnect / reconnect
  // ---------------------------------------------------------------------
  function clearSipWatchdogInternal(sip) {
    if (sip.watchdogId) {
      cancelTimerInternal(sip.watchdogId);
      sip.watchdogId = null;
    }
  }

  function failConnectInternal(attemptId, message) {
    const sip = sipRef.current;
    if (attemptId !== sip.attemptId) return;
    const user = sip.user;
    if (sip.registerWaiter?.timer) {
      cancelTimerInternal(sip.registerWaiter.timer);
    }
    clearSipWatchdogInternal(sip);
    sip.attemptId = attemptId + 1;
    sip.user = null;
    sip.registered = false;
    sip.connecting = false;
    sip.url = '';
    sip.watchdogId = null;
    sip.registerWaiter = null;
    if (user) {
      try {
        const p = user.disconnect();
        if (p && typeof p.catch === 'function') p.catch(() => {});
      } catch {
        // Ignore transport teardown errors after a failed connect.
      }
    }
    stopPresenceInternal();
    if (!mountedRef.current) return;
    setRegistered(false);
    setConnectState('error');
    setConnectError(message || 'Could not connect to the SIP server.');
    setSipEstablished(false);
    setPresenceOk(false);
    setHeld(false);
    setMuted(false);
  }

  async function connectInternal() {
    if (!mountedRef.current) return;
    const sip = sipRef.current;
    if (
      sip.connecting ||
      sip.registered ||
      sip.user ||
      connectStateRef.current === 'connected'
    ) {
      return;
    }
    setConnectError(null);
    setActionError(null);
    const support = detectBrowserAudioSupport();
    setAudioSupported(support);
    if (!support) {
      setConnectState('error');
      setConnectError(
        'This browser does not support WebRTC microphone audio. Use a current Chrome, Edge, Firefox or Safari over HTTPS.'
      );
      return;
    }
    setConnectState('connecting');
    setSipWarning(null);
    if (revocationWarningRef.current && !isAccessConfigOk(contextRef.current)) {
      setSipWarning(revocationWarningRef.current);
    }
    const constraints = buildAudioConstraints(micDeviceIdRef.current);
    mediaRef.current.constraints = constraints;
    let probeStream = null;
    try {
      probeStream = await navigator.mediaDevices.getUserMedia(constraints);
    } catch (err) {
      if (!mountedRef.current) return;
      setConnectState('error');
      setConnectError(describeMediaError(err));
      return;
    } finally {
      try {
        probeStream?.getTracks?.().forEach((track) => {
          try {
            track.stop();
          } catch {
            // Ignore track stop failures.
          }
        });
      } catch {
        // Ignore probe cleanup failures.
      }
    }
    if (!mountedRef.current) return;

    try {
      const res = await API.get('/voice-gateway/me/context', {
        skipCache: true
      });
      if (!mountedRef.current) return;
      applyContextDataInternal(res.data);
    } catch (err) {
      if (!mountedRef.current) return;
      const info = extractGatewayError(
        err,
        'Could not check Voice Gateway availability.'
      );
      failConnectInternal(sipRef.current.attemptId, info.message);
      return;
    }
    if (!mountedRef.current) return;
    const configCheck = evaluateConnectConfig(contextRef.current);
    if (!configCheck.ok) {
      failConnectInternal(sipRef.current.attemptId, configCheck.message);
      return;
    }

    let creds = null;
    try {
      const res = await API.get('/voice-gateway/me/sip-credentials', {
        skipCache: true
      });
      creds = res?.data || {};
    } catch (err) {
      if (!mountedRef.current) return;
      const info = extractGatewayError(
        err,
        'Could not load softphone credentials.'
      );
      if (info.status === 403 || info.status === 404) {
        refreshContextInternal({ silent: true });
        handleAccessRevokedInternal(info.message);
      }
      failConnectInternal(sipRef.current.attemptId, info.message);
      return;
    }
    if (!mountedRef.current) return;
    const wsUrl = canonicalizeWsUrl(creds.sip_ws_url);
    if (
      !creds.sip_username ||
      !creds.sip_password ||
      !creds.sip_domain ||
      !wsUrl
    ) {
      failConnectInternal(
        sipRef.current.attemptId,
        'The SIP/WebRTC settings returned by the server are incomplete or insecure. Ask an administrator to configure a WSS SIP endpoint, SIP domain and credentials.'
      );
      return;
    }
    if (connectStateRef.current !== 'connecting') return;
    refreshDevicesInternal();

    const attemptId = sipRef.current.attemptId + 1;
    const audioEl = mediaRef.current.audioEl;
    const callConstraints = buildAudioConstraints(micDeviceIdRef.current);
    mediaRef.current.constraints = callConstraints;
    let user = null;
    try {
      user = new Web.SimpleUser(wsUrl, {
        aor: `sip:${creds.sip_username}@${creds.sip_domain}`,
        delegate: {
          onCallCreated: () =>
            fnRef.current.handleCallCreatedInternal(attemptId),
          onCallReceived: () =>
            fnRef.current.handleCallReceivedInternal(attemptId),
          onCallAnswered: () =>
            fnRef.current.handleCallAnsweredInternal(attemptId),
          onCallHangup: () =>
            fnRef.current.handleCallHangupInternal(attemptId),
          onCallHold: (heldValue) =>
            fnRef.current.handleCallHoldInternal(attemptId, heldValue),
          onRegistered: () =>
            fnRef.current.handleRegisteredInternal(attemptId),
          onUnregistered: () =>
            fnRef.current.handleUnregisteredInternal(attemptId),
          onServerConnect: () =>
            fnRef.current.handleServerConnectInternal(attemptId),
          onServerDisconnect: () =>
            fnRef.current.handleServerDisconnectInternal(attemptId)
        },
        media: {
          constraints: callConstraints,
          remote: { audio: audioEl }
        },
        reconnectionAttempts: 3,
        reconnectionDelay: 4,
        userAgentOptions: {
          authorizationUsername: creds.sip_username,
          authorizationPassword: creds.sip_password,
          displayName: creds.gateway_name || 'Voice Gateway',
          contactName: creds.sip_username,
          logLevel: 'warn'
        }
      });
    } catch (err) {
      failConnectInternal(
        sipRef.current.attemptId,
        describeSipError(err, 'Could not initialise the SIP softphone.')
      );
      return;
    }
    creds = null;
    const sipNow = sipRef.current;
    sipNow.attemptId = attemptId;
    sipNow.user = user;
    sipNow.registered = false;
    sipNow.connecting = true;
    sipNow.url = wsUrl;
    sipNow.watchdogId = null;
    sipNow.registerWaiter = {
      timer: scheduleTimerInternal(CONNECT_REGISTER_TIMEOUT_MS, () => {
        const cur = sipRef.current;
        if (
          cur.attemptId !== attemptId ||
          cur.registered ||
          !cur.connecting
        ) {
          return;
        }
        failConnectInternal(
          attemptId,
          'Timed out waiting for the SIP server to confirm registration. Check the WSS endpoint, SIP credentials and network.'
        );
      })
    };
    try {
      await user.connect();
      if (!mountedRef.current || sipRef.current.attemptId !== attemptId) {
        try {
          const p = user.disconnect();
          if (p && typeof p.catch === 'function') p.catch(() => {});
        } catch {
          // Ignore teardown after stale connect.
        }
        return;
      }
      await user.register();
    } catch (err) {
      if (sipRef.current.attemptId === attemptId) {
        failConnectInternal(
          attemptId,
          describeSipError(err, 'Could not connect to the SIP server.')
        );
      }
    }
  }

  function teardownSipInternal(options = {}) {
    const {
      nextState = 'disconnected',
      keepWarning = false,
      offlineState = null,
      offlineError = null,
      preferBeacon = false,
      skipPresence = false
    } = options || {};
    const sip = sipRef.current;
    const user = sip.user;
    if (sip.registerWaiter?.timer) {
      cancelTimerInternal(sip.registerWaiter.timer);
    }
    clearSipWatchdogInternal(sip);
    sip.attemptId += 1;
    sip.user = null;
    sip.registered = false;
    sip.connecting = false;
    sip.url = '';
    sip.watchdogId = null;
    sip.registerWaiter = null;
    stopBindPollInternal();
    settleHoldWaiterInternal();
    pendingInviteRef.current = null;
    currentLegRef.current = null;
    outboundPendingRef.current = null;
    if (!skipPresence) {
      if (offlineState) {
        stopPresenceWithOfflineInternal(
          offlineState,
          offlineError || 'Softphone disconnected.',
          preferBeacon
        );
      } else {
        stopPresenceInternal();
        if (mountedRef.current) setPresenceOk(false);
      }
    }
    if (mountedRef.current) {
      setPendingIncoming(null);
      setRegistered(false);
      setSipEstablished(false);
      setMuted(false);
      setHeld(false);
      setEndRequested(false);
      setHolding(false);
      setAnswering(false);
      setRejecting(false);
      setEnding(false);
      setStartingCall(false);
      setAudioBlocked(false);
      resetAudioEvidenceInternal();
      if (!keepWarning) {
        if (revocationWarningRef.current) {
          setSipWarning(revocationWarningRef.current);
        } else {
          setSipWarning(null);
        }
      }
      setConnectState(nextState);
    }
    if (user) {
      try {
        const p = user.disconnect();
        if (p && typeof p.catch === 'function') p.catch(() => {});
      } catch {
        // Ignore disconnect errors during teardown.
      }
    }
  }

  function disconnectInternal() {
    if (!mountedRef.current) return;
    const live =
      getLiveSessionInternal() ||
      pendingIncomingRef.current ||
      sipEstablishedRef.current ||
      (contextRef.current?.active_session &&
      !sessionIsTerminal(contextRef.current.active_session)
        ? contextRef.current.active_session
        : null);
    if (live) {
      setActionError(
        'Cannot disconnect the browser softphone while a call is active. End the call first.'
      );
      return;
    }
    setActionError(null);
    if (
      connectStateRef.current === 'disconnected' &&
      !sipRef.current.user
    ) {
      return;
    }
    const keepWarning = Boolean(revocationWarningRef.current);
    teardownSipInternal({
      nextState: 'disconnected',
      keepWarning,
      offlineState: 'DISCONNECTED',
      offlineError: 'Softphone disconnected by employee.'
    });
    setPresenceError(null);
    setActionMessage(
      'Browser softphone disconnected. The server was notified that it is offline.'
    );
  }

  function reconnectInternal() {
    if (!mountedRef.current) return;
    const live =
      getLiveSessionInternal() ||
      pendingIncomingRef.current ||
      sipEstablishedRef.current;
    if (live) {
      setActionError(
        'Cannot reconnect while a call is active. End the call first.'
      );
      return;
    }
    teardownSipInternal({ nextState: 'disconnected', skipPresence: true });
    if (!revocationWarningRef.current) setSipWarning(null);
    setConnectError(null);
    setActionError(null);
    setActionMessage('');
    connectInternal();
  }

  // ---------------------------------------------------------------------
  // SIP delegate handlers
  // ---------------------------------------------------------------------
  function handleServerConnectInternal(attemptId) {
    if (!mountedRef.current || attemptId !== sipRef.current.attemptId) return;
    setConnectError(null);
    refreshContextInternal({ silent: true, throttleMs: 1000 });
  }

  function handleRegisteredInternal(attemptId) {
    const sip = sipRef.current;
    if (!mountedRef.current || attemptId !== sip.attemptId) return;
    if (sip.registerWaiter?.timer) {
      cancelTimerInternal(sip.registerWaiter.timer);
      sip.registerWaiter = null;
    }
    clearSipWatchdogInternal(sip);
    sip.registered = true;
    sip.connecting = false;
    setRegistered(true);
    setConnectState('connected');
    setConnectError(null);
    if (revocationWarningRef.current && isAccessConfigOk(contextRef.current)) {
      revocationWarningRef.current = null;
    }
    setSipWarning(
      revocationWarningRef.current || null
    );
    setActionError(null);
    refreshDevicesInternal();
    refreshContextInternal({ silent: true });
    const p = presenceRef.current;
    p.stopped = false;
    queuePresenceInternal(
      sipEstablishedRef.current ? 'CONNECTED' : 'REGISTERED'
    );
  }

  function handleUnregisteredInternal(attemptId) {
    const sip = sipRef.current;
    if (!mountedRef.current || attemptId !== sip.attemptId) return;
    if (sip.connecting && !sip.registered) {
      failConnectInternal(
        attemptId,
        'The SIP server rejected or dropped registration. Check the SIP credentials, WSS URL and account status.'
      );
      return;
    }
    if (!sip.registered) return;
    sip.registered = false;
    setRegistered(false);
    setPresenceOk(false);
    setConnectState('reconnecting');
    setSipWarning(
      'SIP registration was lost. The browser softphone is trying to reconnect…'
    );
    queuePresenceInternal('UNREGISTERED', {
      error: 'SIP registration lost.'
    });
    clearSipWatchdogInternal(sip);
    sip.watchdogId = scheduleTimerInternal(UNREGISTERED_TEARDOWN_MS, () => {
      const cur = sipRef.current;
      if (cur.attemptId !== attemptId || cur.registered) return;
      const live =
        getLiveSessionInternal() ||
        pendingIncomingRef.current ||
        sipEstablishedRef.current;
      if (!live) {
        teardownSipInternal({ nextState: 'error', keepWarning: true });
        if (mountedRef.current) {
          setConnectError(
            'SIP registration could not be restored. Check the SIP WSS endpoint and network, then reconnect.'
          );
          setPresenceError(
            'Softphone is offline because SIP registration was lost.'
          );
        }
      } else {
        setSipWarning(
          'SIP registration was lost during an active call. Softphone controls may be unavailable until the gateway ends the call.'
        );
      }
    });
  }

  function handleServerDisconnectInternal(attemptId) {
    const sip = sipRef.current;
    if (!mountedRef.current || attemptId !== sip.attemptId) return;
    if (sip.connecting && !sip.registered) {
      failConnectInternal(
        attemptId,
        'Could not connect to the SIP WebSocket server. Check the WSS URL and network.'
      );
      return;
    }
    if (!sip.registered) return;
    sip.registered = false;
    setRegistered(false);
    setPresenceOk(false);
    setConnectState('reconnecting');
    setSipWarning(
      'Connection to the SIP server was lost. The browser softphone is trying to reconnect…'
    );
    queuePresenceInternal('DISCONNECTED', {
      error: 'SIP server connection lost.'
    });
    clearSipWatchdogInternal(sip);
    sip.watchdogId = scheduleTimerInternal(SERVER_DISCONNECT_TEARDOWN_MS, () => {
      const cur = sipRef.current;
      if (cur.attemptId !== attemptId || cur.registered) return;
      const live =
        getLiveSessionInternal() ||
        pendingIncomingRef.current ||
        sipEstablishedRef.current;
      if (!live) {
        teardownSipInternal({ nextState: 'error', keepWarning: true });
        if (mountedRef.current) {
          setConnectError(
            'The SIP server connection could not be restored. Check the WSS endpoint and network, then reconnect.'
          );
          setPresenceError(
            'Softphone is offline because the SIP server connection was lost.'
          );
        }
      } else {
        setSipWarning(
          'SIP connection was lost during an active call. Waiting for the gateway to end the call.'
        );
      }
    });
  }

  function handleCallHoldInternal(attemptId, heldValue) {
    if (attemptId !== sipRef.current.attemptId) return;
    const waiter = holdWaiterRef.current;
    if (!waiter) {
      if (sipEstablishedRef.current) setHeld(Boolean(heldValue));
      return;
    }
    holdWaiterRef.current = null;
    if (waiter.timer) cancelTimerInternal(waiter.timer);
    waiter.resolve({ held: Boolean(heldValue) });
  }

  // ---------------------------------------------------------------------
  // Extra refs for live polling / evidence reporting
  // ---------------------------------------------------------------------
  const lastLivePollRef = useRef(0);
  const livePollInFlightRef = useRef(false);
  const lastReportedEvidenceRef = useRef({ at: 0, sig: '' });

  // ---------------------------------------------------------------------
  // Audio device enumeration / selection
  // ---------------------------------------------------------------------
  function isSpeakerSelectionSupportedInternal() {
    try {
      if (typeof window === 'undefined') return false;
      const proto =
        window.HTMLMediaElement && window.HTMLMediaElement.prototype;
      return Boolean(proto && typeof proto.setSinkId === 'function');
    } catch {
      return false;
    }
  }

  function refreshDevicesInternal() {
    if (!mountedRef.current) return Promise.resolve();
    const md =
      typeof navigator !== 'undefined' ? navigator.mediaDevices : null;
    if (!md || typeof md.enumerateDevices !== 'function') {
      setDevicesLoaded(true);
      setDevicesError(
        'This browser does not expose microphone or speaker devices. Use a current Chrome, Edge, Firefox or Safari over HTTPS.'
      );
      return Promise.resolve();
    }
    let request;
    try {
      request = md.enumerateDevices();
    } catch (err) {
      setDevicesLoaded(true);
      setDevicesError(
        `Could not list audio devices: ${
          err?.message || 'browser refused the request'
        }`
      );
      return Promise.resolve();
    }
    return Promise.resolve(request)
      .then((list) => {
        if (!mountedRef.current) return;
        const microphones = [];
        const speakers = [];
        const seen = new Set();
        (Array.isArray(list) ? list : []).forEach((device) => {
          if (!device || !device.kind) return;
          const kind = String(device.kind);
          if (kind !== 'audioinput' && kind !== 'audiooutput') return;
          const deviceId = String(device.deviceId || '');
          const groupId = String(device.groupId || '');
          const dedupeKey = `${kind}:${deviceId}:${groupId}`;
          if (seen.has(dedupeKey)) return;
          seen.add(dedupeKey);
          const target = kind === 'audioinput' ? microphones : speakers;
          const fallbackLabel =
            kind === 'audioinput'
              ? `Microphone ${target.length + 1}`
              : `Speaker ${target.length + 1}`;
          target.push({
            deviceId,
            groupId,
            label: String(device.label || '').trim() || fallbackLabel
          });
        });
        const currentMic = String(micDeviceIdRef.current || '');
        const nextMic =
          currentMic && microphones.some((d) => d.deviceId === currentMic)
            ? currentMic
            : '';
        if (nextMic !== currentMic) setMicDeviceId(nextMic);
        mediaRef.current.constraints = buildAudioConstraints(nextMic);

        const currentSpeaker = String(speakerDeviceIdRef.current || '');
        const nextSpeaker =
          currentSpeaker && speakers.some((d) => d.deviceId === currentSpeaker)
            ? currentSpeaker
            : '';
        if (nextSpeaker !== currentSpeaker) {
          setSpeakerDeviceId(nextSpeaker);
          const audioEl = mediaRef.current.audioEl;
          if (
            audioEl &&
            typeof audioEl.setSinkId === 'function' &&
            currentSpeaker
          ) {
            try {
              const p = audioEl.setSinkId('');
              if (p && typeof p.catch === 'function') p.catch(() => {});
            } catch {
              // Resetting to the default speaker is best-effort.
            }
          }
        }
        setDevices({ microphones, speakers });
        setDevicesLoaded(true);
        setDevicesError(null);
      })
      .catch((err) => {
        if (!mountedRef.current) return;
        setDevicesLoaded(true);
        setDevicesError(
          `Could not list audio devices: ${
            err?.message || err?.name || 'unknown browser error'
          }`
        );
      });
  }

  function selectMicDeviceIdInternal(value) {
    if (!mountedRef.current) return false;
    const nextId = String(value || '');
    const list = devicesRef.current.microphones || [];
    if (nextId && list.length && !list.some((d) => d.deviceId === nextId)) {
      setDevicesError(
        'The selected microphone is no longer available. Refresh devices and choose another.'
      );
      return false;
    }
    setMicDeviceId(nextId);
    mediaRef.current.constraints = buildAudioConstraints(nextId);
    setDevicesError(null);
    const live = getLiveSessionInternal();
    setActionMessage(
      live
        ? 'Microphone selection saved for the next call. The current call keeps the microphone it started with.'
        : nextId
          ? 'Microphone selected for the next WebRTC connection.'
          : 'Default microphone selected for the next WebRTC connection.'
    );
    return true;
  }

  async function selectSpeakerDeviceIdInternal(value) {
    if (!mountedRef.current) return false;
    const nextId = String(value || '');
    const audioEl = mediaRef.current.audioEl;
    if (
      !isSpeakerSelectionSupportedInternal() ||
      !audioEl ||
      typeof audioEl.setSinkId !== 'function'
    ) {
      setDevicesError(
        'Speaker selection is not supported by this browser. Use desktop Chrome or Edge, or choose the output device in your operating system sound settings.'
      );
      return false;
    }
    const list = devicesRef.current.speakers || [];
    if (nextId && list.length && !list.some((d) => d.deviceId === nextId)) {
      setDevicesError(
        'The selected speaker is no longer available. Refresh devices and choose another.'
      );
      return false;
    }
    try {
      await audioEl.setSinkId(nextId);
      if (!mountedRef.current) return false;
      setSpeakerDeviceId(nextId);
      setDevicesError(null);
      setActionMessage(
        nextId
          ? 'Speaker changed for browser call audio.'
          : 'Default speaker selected for browser call audio.'
      );
      return true;
    } catch (err) {
      if (!mountedRef.current) return false;
      setDevicesError(
        `Could not switch the speaker (${
          err?.message || err?.name || 'browser rejected the device'
        }). Use your operating system sound output settings instead.`
      );
      return false;
    }
  }

  // ---------------------------------------------------------------------
  // Desktop notifications (incoming calls; only when permission granted)
  // ---------------------------------------------------------------------
  function closeNotificationInternal(sessionId) {
    if (!sessionId) return;
    const tag = `${NOTIFICATION_TAG_PREFIX}${sessionId}`;
    const notification =
      notificationsRef.current.get(tag) ||
      notificationsRef.current.get(sessionId);
    if (notification) {
      try {
        notification.onclick = null;
        notification.onclose = null;
        notification.close();
      } catch {
        // Ignore notification close failures.
      }
      notificationsRef.current.delete(tag);
      notificationsRef.current.delete(sessionId);
    }
  }

  function closeAllNotificationsInternal() {
    notificationsRef.current.forEach((notification) => {
      try {
        notification.onclick = null;
        notification.onclose = null;
        notification.close();
      } catch {
        // Ignore notification close failures.
      }
    });
    notificationsRef.current.clear();
  }

  function ensureIncomingNotificationInternal(session) {
    if (
      !session ||
      session.direction !== 'INBOUND' ||
      session.status !== 'RINGING' ||
      sessionIsTerminal(session)
    ) {
      return;
    }
    if (getNotificationPermissionValue() !== 'granted') return;
    if (notifiedIncomingRef.current.has(session.session_id)) return;
    const tag = `${NOTIFICATION_TAG_PREFIX}${session.session_id}`;
    if (notificationsRef.current.has(tag)) return;
    try {
      const titleName =
        session.customer_name || session.customer_phone || 'Unknown caller';
      const phone = session.customer_phone
        ? `${session.customer_phone}`
        : 'Customer phone unavailable';
      const sim = describeGatewaySim(session);
      const gatewayName =
        session.gateway?.name ||
        session.gateway?.gateway_id ||
        'Voice Gateway';
      const body = `${phone} · ${sim} · ${gatewayName} — open the CRM dialer to answer or decline.`;
      const notification = new Notification(
        `Incoming gateway call from ${titleName}`,
        {
          body: body.slice(0, 240),
          tag,
          requireInteraction: true,
          data: { session_id: session.session_id }
        }
      );
      notifiedIncomingRef.current.add(session.session_id);
      notification.onclick = () => {
        try {
          window.focus();
        } catch {
          // Focusing the tab is best-effort.
        }
        try {
          notification.close();
        } catch {
          // Ignore close failures.
        }
      };
      notification.onclose = () => {
        notificationsRef.current.delete(tag);
      };
      notificationsRef.current.set(tag, notification);
    } catch {
      // Notification construction can fail on insecure origins; the dialer
      // still shows the incoming call while the tab is open.
    }
  }

  async function requestNotificationsInternal() {
    if (typeof window === 'undefined' || !('Notification' in window)) {
      setNotificationPermission('unsupported');
      setActionError(
        'This browser does not support desktop notifications. Incoming gateway calls still appear in the dialer while this tab is open.'
      );
      return 'unsupported';
    }
    const current = getNotificationPermissionValue();
    if (current === 'granted') {
      setNotificationPermission('granted');
      setActionError(null);
      setActionMessage(
        'Browser notifications are enabled for incoming gateway calls.'
      );
      const live = getLiveSessionInternal();
      if (live) ensureIncomingNotificationInternal(live);
      return 'granted';
    }
    if (current === 'denied') {
      setNotificationPermission('denied');
      setActionError(
        'Notifications are blocked in this browser for the CRM. Allow notifications in the site settings to enable incoming call alerts.'
      );
      return 'denied';
    }
    try {
      const result = await Notification.requestPermission();
      if (!mountedRef.current) return result;
      setNotificationPermission(result);
      if (result === 'granted') {
        setActionError(null);
        setActionMessage(
          'Browser notifications are enabled for incoming gateway calls.'
        );
        const live = getLiveSessionInternal();
        if (live) ensureIncomingNotificationInternal(live);
      } else if (result === 'denied') {
        setActionError(
          'Notifications were denied. Allow notifications in the site settings to enable incoming call alerts.'
        );
      } else {
        setActionMessage(
          'Notification permission was not granted. You can enable it later from this setup panel.'
        );
      }
      return result;
    } catch (err) {
      if (mountedRef.current) {
        setActionError(
          `Could not request notification permission: ${
            err?.message || 'browser refused the request'
          }`
        );
      }
      return getNotificationPermissionValue();
    }
  }

  // ---------------------------------------------------------------------
  // Non-authoritative browser evidence reporting
  // ---------------------------------------------------------------------
  function applySessionResponseInternal(sessionId, raw, options = {}) {
    const normalized = normalizeGatewaySession(raw);
    if (!normalized) return sessionRef.current;
    const current = sessionRef.current;
    if (
      !options.force &&
      current &&
      current.session_id !== normalized.session_id
    ) {
      return current;
    }
    return applySessionInternal(normalized, {
      ...options,
      forceAdopt:
        Boolean(options.forceAdopt) ||
        !current ||
        current.session_id === normalized.session_id
    });
  }

  async function reportBrowserEventInternal(sessionId, event, fields = {}) {
    if (!sessionId || !mountedRef.current) return false;
    const extraDetails =
      fields.details && typeof fields.details === 'object'
        ? fields.details
        : {};
    const browserSipCallId = fields.browser_sip_call_id
      ? String(fields.browser_sip_call_id).slice(0, 200)
      : null;
    const details = compactDetails(
      browserSipCallId
        ? { ...extraDetails, browser_sip_call_id: browserSipCallId }
        : extraDetails
    );
    const payload = { event, details };
    if (fields.peer_connection_state) {
      payload.peer_connection_state = String(
        fields.peer_connection_state
      ).slice(0, 40);
    }
    if (fields.ice_connection_state) {
      payload.ice_connection_state = String(fields.ice_connection_state).slice(
        0,
        40
      );
    }
    if (fields.audio_status) {
      payload.audio_status = String(fields.audio_status)
        .toUpperCase()
        .slice(0, 30);
    }
    if (typeof fields.muted === 'boolean') payload.muted = fields.muted;
    if (fields.error) payload.error = String(fields.error).slice(0, 500);
    try {
      const res = await API.post(
        `/voice-gateway/me/sessions/${encodeURIComponent(
          sessionId
        )}/browser-events`,
        payload
      );
      if (!mountedRef.current) return true;
      if (res?.data?.session) {
        applySessionResponseInternal(sessionId, res.data.session, {
          fromBrowserEvent: true
        });
      }
      return true;
    } catch (err) {
      if (!mountedRef.current) return false;
      const info = extractGatewayError(
        err,
        'Could not send browser call evidence to the CRM.'
      );
      if (info.status === 403 || info.status === 404) {
        if (info.status === 403) handleAccessRevokedInternal(info.message);
        refreshContextInternal({ silent: true });
      }
      return false;
    }
  }

  function reportFailureOnceInternal(
    sessionId,
    event,
    errorMessage,
    details = {}
  ) {
    if (!sessionId || !mountedRef.current) return;
    const key = `${sessionId}:${event}`;
    if (failedEvidenceReportedRef.current.has(key)) return;
    failedEvidenceReportedRef.current.add(key);
    const leg = currentLegRef.current;
    const browserSipCallId =
      details?.browser_sip_call_id || readSipCallId(leg);
    const cleanDetails = { ...details };
    delete cleanDetails.browser_sip_call_id;
    reportBrowserEventInternal(sessionId, event, {
      error: errorMessage || 'The browser call failed.',
      peer_connection_state: peerConnectionStateRef.current || undefined,
      ice_connection_state: iceConnectionStateRef.current || undefined,
      audio_status:
        audioStatusRef.current && audioStatusRef.current !== 'IDLE'
          ? audioStatusRef.current
          : undefined,
      browser_sip_call_id: browserSipCallId,
      details: cleanDetails
    });
  }

  // ---------------------------------------------------------------------
  // Remote audio element playback + WebRTC evidence monitor
  // ---------------------------------------------------------------------
  function resetAudioEvidenceInternal() {
    const audioEl = mediaRef.current.audioEl;
    if (audioEl) {
      try {
        audioEl.pause();
      } catch {
        // Ignore pause failures.
      }
      try {
        if (audioEl.srcObject) audioEl.srcObject = null;
      } catch {
        // Ignore srcObject reset failures.
      }
    }
    lastEvidenceRef.current = { at: 0, status: '', peer: '', ice: '' };
    lastReportedEvidenceRef.current = { at: 0, sig: '' };
    if (!mountedRef.current) return;
    setAudioBlocked(false);
    setAudioEvidence(null);
    setAudioStatus('IDLE');
    setPeerConnectionState('');
    setIceConnectionState('');
  }

  function attemptAudioPlaybackInternal() {
    const audioEl = mediaRef.current.audioEl;
    if (!audioEl) {
      if (mountedRef.current) setAudioBlocked(true);
      return Promise.resolve(false);
    }
    try {
      const played = audioEl.play();
      if (played && typeof played.then === 'function') {
        return played
          .then(() => {
            if (mountedRef.current) setAudioBlocked(false);
            return true;
          })
          .catch(() => {
            if (mountedRef.current) {
              setAudioBlocked(true);
              setActionError(
                'The browser blocked remote audio playback. Click "Enable audio playback" in the call panel so you can hear the customer.'
              );
            }
            return false;
          });
      }
      return Promise.resolve(true);
    } catch {
      if (mountedRef.current) {
        setAudioBlocked(true);
        setActionError(
          'The browser blocked remote audio playback. Click "Enable audio playback" in the call panel so you can hear the customer.'
        );
      }
      return Promise.resolve(false);
    }
  }

  async function enableAudioPlaybackInternal() {
    const audioEl = mediaRef.current.audioEl;
    if (!audioEl) {
      setActionError(
        'The browser audio element is not available. Refresh the page and try again.'
      );
      return false;
    }
    try {
      await audioEl.play();
      if (!mountedRef.current) return false;
      setAudioBlocked(false);
      setActionError(null);
      setActionMessage('Browser audio playback was enabled for this call.');
      const live = getLiveSessionInternal();
      const sessionId =
        live?.session_id ||
        legMetaRef.current.get(currentLegRef.current)?.sessionId ||
        null;
      if (sessionId) {
        reportBrowserEventInternal(sessionId, 'remote.audio_playing', {
          audio_status: 'PLAYBACK_PLAYING',
          browser_sip_call_id: readSipCallId(currentLegRef.current),
          details: { via: 'user_gesture' }
        });
      }
      return true;
    } catch (err) {
      if (!mountedRef.current) return false;
      setAudioBlocked(true);
      const message =
        'The browser still blocked audio playback. Allow sound/autoplay for this site in the browser settings, then click "Enable audio playback" again.';
      setActionError(message);
      const live = getLiveSessionInternal();
      const sessionId =
        live?.session_id ||
        legMetaRef.current.get(currentLegRef.current)?.sessionId ||
        null;
      if (sessionId) {
        reportBrowserEventInternal(sessionId, 'remote.audio_blocked', {
          audio_status: 'PLAYBACK_BLOCKED',
          browser_sip_call_id: readSipCallId(currentLegRef.current),
          error: String(err?.message || 'Audio playback blocked.').slice(
            0,
            500
          ),
          details: { via: 'user_gesture' }
        });
      }
      return false;
    }
  }

  function inspectMediaEvidenceInternal() {
    const leg = currentLegRef.current;
    if (!leg) return null;
    let sdh = null;
    try {
      sdh = leg.sessionDescriptionHandler || null;
    } catch {
      sdh = null;
    }
    let pc = null;
    try {
      pc = sdh?.peerConnection || null;
    } catch {
      pc = null;
    }
    let remoteStream = null;
    try {
      const sm = sipRef.current.user?.sessionManager;
      if (sm && typeof sm.getRemoteMediaStream === 'function') {
        remoteStream = sm.getRemoteMediaStream(leg) || null;
      }
    } catch {
      remoteStream = null;
    }
    if (!remoteStream && sdh) {
      try {
        remoteStream = sdh.remoteMediaStream || null;
      } catch {
        remoteStream = null;
      }
    }
    let track = null;
    try {
      track = remoteStream?.getAudioTracks?.()[0] || null;
    } catch {
      track = null;
    }
    const pcState = String(pc?.connectionState || '').toLowerCase();
    const iceState = String(pc?.iceConnectionState || '').toLowerCase();
    const audioEl = mediaRef.current.audioEl;
    const paused = audioEl ? Boolean(audioEl.paused) : true;
    const readyState = Number(audioEl?.readyState || 0);
    const audioError = audioEl?.error || null;
    let status = 'SIGNALING';
    if (!pc) {
      status = 'SIGNALING';
    } else if (pcState === 'failed' || iceState === 'failed' || audioError) {
      status = 'FAILED';
    } else if (
      pcState === 'disconnected' ||
      pcState === 'closed' ||
      iceState === 'disconnected' ||
      iceState === 'closed'
    ) {
      status = 'DISCONNECTED';
    } else if (
      !(
        pcState === 'connected' ||
        (!pcState &&
          (iceState === 'connected' || iceState === 'completed'))
      )
    ) {
      status = 'CONNECTING';
    } else if (!track || track.readyState !== 'live') {
      status = 'CONNECTED_NO_AUDIO';
    } else if (paused) {
      status = 'PLAYBACK_BLOCKED';
    } else if (readyState >= 2) {
      status = 'PLAYBACK_PLAYING';
    } else {
      status = 'REMOTE_TRACK';
    }
    return {
      status,
      pcState,
      iceState,
      paused,
      readyState,
      hasLiveTrack: Boolean(track && track.readyState === 'live'),
      audioError: audioError
        ? String(audioError.message || `code=${audioError.code || 'unknown'}`).slice(
            0,
            160
          )
        : null
    };
  }

  function evidenceTickInternal() {
    if (!mountedRef.current || !sipEstablishedRef.current) return;
    const info = inspectMediaEvidenceInternal();
    if (!info) return;
    const {
      status,
      pcState,
      iceState,
      paused,
      readyState,
      hasLiveTrack,
      audioError
    } = info;
    if (status !== audioStatusRef.current) setAudioStatus(status);
    if (pcState !== peerConnectionStateRef.current) {
      setPeerConnectionState(pcState);
    }
    if (iceState !== iceConnectionStateRef.current) {
      setIceConnectionState(iceState);
    }
    if (status === 'PLAYBACK_BLOCKED') {
      if (!audioBlockedRef.current) setAudioBlocked(true);
    } else if (
      status === 'PLAYBACK_PLAYING' ||
      status === 'REMOTE_TRACK'
    ) {
      if (audioBlockedRef.current) setAudioBlocked(false);
    }
    const signature = [
      status,
      pcState,
      iceState,
      hasLiveTrack ? '1' : '0',
      paused ? '1' : '0',
      String(readyState),
      audioError || ''
    ].join('|');
    if (lastEvidenceRef.current.status !== signature) {
      lastEvidenceRef.current = {
        at: Date.now(),
        status: signature,
        peer: pcState,
        ice: iceState
      };
      setAudioEvidence({
        status,
        peer_connection_state: pcState,
        ice_connection_state: iceState,
        remote_audio_track: hasLiveTrack,
        audio_paused: paused,
        audio_ready_state: readyState,
        audio_error: audioError,
        updated_at: Date.now()
      });
    }
    const leg = currentLegRef.current;
    const meta = leg ? legMetaRef.current.get(leg) : null;
    const live = getLiveSessionInternal();
    const sessionId = live?.session_id || meta?.sessionId || null;
    if (!sessionId) return;
    if (status === 'FAILED') {
      const key = `${sessionId}:webrtc.failed`;
      if (!failedEvidenceReportedRef.current.has(key)) {
        setActionError(
          'The browser WebRTC media connection failed. The gateway may still consider the call active until it reports the end. Try ending the call or wait for the gateway status.'
        );
        reportFailureOnceInternal(
          sessionId,
          'webrtc.failed',
          `WebRTC media failed (peer=${pcState || 'unknown'}, ice=${
            iceState || 'unknown'
          }).`,
          {
            status,
            peer_connection_state: pcState || undefined,
            ice_connection_state: iceState || undefined,
            remote_audio_track: hasLiveTrack,
            audio_paused: paused,
            browser_sip_call_id: readSipCallId(leg)
          }
        );
      }
    }
    const now = Date.now();
    const reported = lastReportedEvidenceRef.current;
    const changed = reported.sig !== signature;
    if (
      changed &&
      now - reported.at >= EVIDENCE_THROTTLE_MS
    ) {
      lastReportedEvidenceRef.current = { at: now, sig: signature };
      reportBrowserEventInternal(sessionId, 'webrtc.evidence', {
        peer_connection_state: pcState || undefined,
        ice_connection_state: iceState || undefined,
        audio_status: status,
        muted: mutedRef.current,
        browser_sip_call_id: readSipCallId(leg),
        details: {
          status,
          remote_audio_track: hasLiveTrack,
          audio_paused: paused,
          audio_ready_state: readyState,
          audio_error: audioError
        }
      });
    } else if (now - reported.at >= 5000) {
      lastReportedEvidenceRef.current = { at: now, sig: signature };
      reportBrowserEventInternal(sessionId, 'webrtc.evidence', {
        peer_connection_state: pcState || undefined,
        ice_connection_state: iceState || undefined,
        audio_status: status,
        muted: mutedRef.current,
        browser_sip_call_id: readSipCallId(leg),
        details: {
          status,
          remote_audio_track: hasLiveTrack,
          audio_paused: paused,
          audio_ready_state: readyState,
          audio_error: audioError,
          keepalive: true
        }
      });
    }
  }

  // ---------------------------------------------------------------------
  // Incoming call binding poll (SIP INVITE -> CRM gateway session)
  // ---------------------------------------------------------------------
  function stopBindPollInternal() {
    const state = bindPollRef.current;
    if (!state) return;
    state.active = false;
    if (state.timerId) {
      cancelTimerInternal(state.timerId);
      state.timerId = null;
    }
    if (bindPollRef.current === state) bindPollRef.current = null;
  }

  function scheduleBindAttemptInternal(state, delay) {
    if (
      !mountedRef.current ||
      !state ||
      !state.active ||
      bindPollRef.current !== state
    ) {
      return;
    }
    if (state.timerId) {
      cancelTimerInternal(state.timerId);
      state.timerId = null;
    }
    state.timerId = scheduleTimerInternal(delay, () => {
      state.timerId = null;
      if (
        !mountedRef.current ||
        !state.active ||
        bindPollRef.current !== state
      ) {
        return;
      }
      runBindPollAttemptInternal(state);
    });
  }

  function bindIncomingLegToSessionInternal(incoming, nowMs) {
    if (
      !incoming ||
      incoming.direction !== 'INBOUND' ||
      sessionIsTerminal(incoming)
    ) {
      return;
    }
    const leg = currentLegRef.current;
    if (!leg) return;
    const meta = legMetaRef.current.get(leg);
    if (
      !meta ||
      meta.kind !== 'inbound' ||
      meta.sessionId ||
      meta.endedHandled ||
      meta.declined
    ) {
      return;
    }
    const created = parseServerTs(incoming.created_at);
    if (created && created < meta.receivedAt - BIND_POLL_LOOKBACK_MS) {
      return;
    }
    meta.sessionId = incoming.session_id;
    stopBindPollInternal();
    setPendingIncoming(null);
    // Mark proof of the SIP Call-ID on the local meta; browser evidence will
    // carry it inside details (never as a top-level authoritative header).
    if (!meta.callId) meta.callId = readSipCallId(leg);
    if (nowMs && mountedRef.current) setNowTick(nowMs);
  }

  function formatBindTimeoutInternal() {
    stopBindPollInternal();
    setPendingIncoming(null);
    const leg = currentLegRef.current;
    if (leg) {
      const meta = legMetaRef.current.get(leg);
      if (meta && !meta.endedHandled) {
        meta.suppressHangupReport = true;
        meta.declined = true;
        meta.localEnded = true;
      }
      const user = sipRef.current.user;
      try {
        if (meta?.answeredAt) {
          if (user && user.session === leg) {
            const p = user.hangup();
            if (p && typeof p.catch === 'function') p.catch(() => {});
          }
        } else if (leg instanceof Invitation && typeof leg.reject === 'function') {
          const p = leg.reject();
          if (p && typeof p.catch === 'function') p.catch(() => {});
        }
      } catch {
        // Best-effort rejection of an unmatched incoming SIP call.
      }
      if (currentLegRef.current === leg) currentLegRef.current = null;
    }
    setActionError(
      'The incoming SIP call could not be matched to a CRM gateway call session. It was declined in the browser so it could not be answered without CRM context.'
    );
    closeNotificationInternal(null);
  }

  async function runBindPollAttemptInternal(state) {
    if (
      !mountedRef.current ||
      !state ||
      !state.active ||
      bindPollRef.current !== state ||
      state.inFlight
    ) {
      return;
    }
    const meta = state.meta;
    if (
      !meta ||
      meta.sessionId ||
      meta.endedHandled ||
      !currentLegRef.current ||
      currentLegRef.current !== state.leg
    ) {
      stopBindPollInternal();
      return;
    }
    state.attempt += 1;
    state.inFlight = true;
    try {
      await refreshContextInternal({ silent: true, force: true });
      if (
        !mountedRef.current ||
        !state.active ||
        bindPollRef.current !== state ||
        meta.sessionId ||
        meta.endedHandled
      ) {
        return;
      }
      const res = await API.get('/voice-gateway/me/sessions', {
        params: { limit: 5 },
        skipCache: true
      });
      if (
        !mountedRef.current ||
        !state.active ||
        bindPollRef.current !== state ||
        meta.sessionId ||
        meta.endedHandled
      ) {
        return;
      }
      const list = Array.isArray(res?.data?.sessions)
        ? res.data.sessions
        : [];
      const candidates = list
        .map(normalizeGatewaySession)
        .filter(
          (item) =>
            item &&
            item.direction === 'INBOUND' &&
            !sessionIsTerminal(item) &&
            parseServerTs(item.created_at) >=
              state.receivedAt - BIND_POLL_LOOKBACK_MS
        )
        .sort((a, b) => {
          const aTs =
            parseServerTs(a.created_at) || sessionTimestamp(a);
          const bTs =
            parseServerTs(b.created_at) || sessionTimestamp(b);
          return bTs - aTs;
        });
      if (candidates.length > 0) {
        applySessionInternal(candidates[0], {
          forceAdopt: true,
          fromBindPoll: true
        });
        if (meta.sessionId) {
          if (meta.answeredAt && !meta.answeredReported) {
            reportAnsweredOnceInternal(meta.sessionId, meta);
          }
          return;
        }
      }
    } catch {
      // Transient network errors are retried until the poll budget expires.
    } finally {
      state.inFlight = false;
    }
    if (
      !mountedRef.current ||
      !state.active ||
      bindPollRef.current !== state ||
      meta.sessionId ||
      meta.endedHandled
    ) {
      return;
    }
    if (state.attempt >= BIND_POLL_MAX_ATTEMPTS) {
      formatBindTimeoutInternal();
      return;
    }
    const nextDelay =
      state.attempt < BIND_POLL_FAST_DELAYS.length
        ? BIND_POLL_FAST_DELAYS[state.attempt]
        : BIND_POLL_INTERVAL_MS;
    scheduleBindAttemptInternal(state, nextDelay);
  }

  function startBindPollInternal(leg, meta) {
    if (!mountedRef.current || !leg || !meta) return;
    stopBindPollInternal();
    const state = {
      leg,
      meta,
      attempt: 0,
      timerId: null,
      active: true,
      inFlight: false,
      receivedAt: meta.receivedAt || Date.now()
    };
    bindPollRef.current = state;
    scheduleBindAttemptInternal(state, 0);
  }

  function triggerBindPollNowInternal() {
    const state = bindPollRef.current;
    if (
      !state ||
      !state.active ||
      state.inFlight ||
      !mountedRef.current ||
      state.meta?.sessionId ||
      state.meta?.endedHandled
    ) {
      return;
    }
    if (state.timerId) {
      cancelTimerInternal(state.timerId);
      state.timerId = null;
    }
    scheduleBindAttemptInternal(state, 0);
  }

  function settleHoldWaiterInternal(
    error = new Error('The hold request was cancelled.')
  ) {
    const waiter = holdWaiterRef.current;
    if (!waiter) return;
    holdWaiterRef.current = null;
    if (waiter.timer) cancelTimerInternal(waiter.timer);
    try {
      waiter.reject(error);
    } catch {
      // Promise rejection is already handled by the hold request caller.
    }
  }

  function reportAnsweredOnceInternal(sessionId, meta) {
    if (!sessionId || !meta || meta.answeredReported) return;
    meta.answeredReported = true;
    if (!mountedRef.current) return;
    const callId = meta.callId || readSipCallId(currentLegRef.current);
    reportBrowserEventInternal(sessionId, 'call.answered', {
      browser_sip_call_id: callId,
      details: {
        answered_after_bind: Boolean(meta.answeredAt),
        direction: meta.kind === 'inbound' ? 'INBOUND' : 'OUTBOUND'
      }
    });
    if (sipRef.current.registered) {
      const p = presenceRef.current;
      p.stopped = false;
      queuePresenceInternal('CONNECTED');
    }
  }

  function dispatchCrmCallCompletedInternal(gatewaySession) {
    if (!gatewaySession || !gatewaySession.call_log_id) return;
    if (typeof window === 'undefined') return;
    const key = `${gatewaySession.call_log_id}:${gatewaySession.session_id}`;
    if (dispatchedLogsRef.current.has(key)) return;
    dispatchedLogsRef.current.add(key);
    const detail = {
      call_log_id: gatewaySession.call_log_id,
      session_id: gatewaySession.session_id,
      source: 'VOICE_GATEWAY',
      calling_method: gatewaySession.calling_method || 'VOICE_GATEWAY',
      calling_method_label:
        gatewaySession.calling_method_label || 'Call via Voice Gateway',
      direction: gatewaySession.direction || null,
      status: gatewaySession.status || null,
      outcome: gatewaySession.outcome || null,
      customer_name: gatewaySession.customer_name || null,
      customer_phone: gatewaySession.customer_phone || null,
      lead_id: gatewaySession.lead_id || null,
      customer_poc_id: gatewaySession.customer_poc_id || null,
      lead_name: gatewaySession.lead_name || null,
      employee_name: gatewaySession.employee_name || null,
      notes: gatewaySession.notes || null,
      duration_seconds: Number(gatewaySession.duration_seconds) || 0,
      started_at: gatewaySession.started_at || null,
      ringing_at: gatewaySession.ringing_at || null,
      answered_at: gatewaySession.answered_at || null,
      ended_at: gatewaySession.ended_at || null,
      created_at: gatewaySession.created_at || null,
      failure_code: gatewaySession.failure_code || null,
      failure_message: gatewaySession.failure_message || null,
      gateway: gatewaySession.gateway || null,
      channel: gatewaySession.channel || null,
      sim: gatewaySession.sim || null
    };
    try {
      window.dispatchEvent(
        new CustomEvent('crm-call-completed', { detail })
      );
    } catch {
      // CustomEvent is supported in all target browsers; ignore failures.
    }
  }

  // ---------------------------------------------------------------------
  // SIP leg lifecycle (delegates + SimpleUser callbacks)
  // ---------------------------------------------------------------------
  function handleCallCreatedInternal(attemptId) {
    const sip = sipRef.current;
    if (!mountedRef.current || attemptId !== sip.attemptId) return;
    const leg = sip.user?.session;
    if (!leg) return;
    if (legMetaRef.current.has(leg)) return; // Deduplicate repeated delegate firing.
    const nowMs = Date.now();
    const callId = readSipCallId(leg);
    if (leg instanceof Invitation) {
      const live = getLiveSessionInternal();
      const liveInboundRinging =
        live && live.direction === 'INBOUND' && live.status === 'RINGING'
          ? live
          : null;
      const existingLeg = currentLegRef.current;
      const existingLegActive = Boolean(
        existingLeg &&
          existingLeg !== leg &&
          !legMetaRef.current.get(existingLeg)?.endedHandled
      );
      const conflict = Boolean(
        existingLegActive ||
          outboundPendingRef.current ||
          pendingIncomingRef.current ||
          (live && !liveInboundRinging)
      );
      const meta = {
        kind: 'inbound',
        attemptId,
        sessionId: null,
        callId,
        receivedAt: nowMs,
        answeredAt: 0,
        answeredReported: false,
        endedHandled: false,
        declined: false,
        intentionalAnswer: false,
        intentionalReject: false,
        intentionalCancel: false,
        intentionalEnd: false,
        suppressHangupReport: false
      };
      legMetaRef.current.set(leg, meta);
      if (conflict) {
        meta.declined = true;
        meta.suppressHangupReport = true;
        meta.endedHandled = true;
        try {
          const p = leg.reject();
          if (p && typeof p.catch === 'function') p.catch(() => {});
        } catch {
          // Ignore rejection failures for a conflicting incoming leg.
        }
        if (mountedRef.current) {
          setActionError(
            'Another gateway call is already active. The new incoming call was declined in the browser.'
          );
        }
        return;
      }
      currentLegRef.current = leg;
      pendingInviteRef.current = { leg, meta };
      if (liveInboundRinging) {
        // The CRM already identified this inbound call (WS/context/poll) before
        // the INVITE reached the browser. Attach the leg without a bind poll.
        meta.sessionId = liveInboundRinging.session_id;
        closeNotificationInternal(liveInboundRinging.session_id);
        ensureIncomingNotificationInternal(liveInboundRinging);
        setActionMessage(
          'Incoming Voice Gateway call is ringing in the browser softphone.'
        );
        setNowTick(nowMs);
        return;
      }
      const identity = extractRemoteIdentity(leg);
      setPendingIncoming({
        callId,
        fromNumber: identity.number,
        fromName: identity.name,
        receivedAt: nowMs
      });
      startBindPollInternal(leg, meta);
      return;
    }
    // Outgoing Inviter leg (created synchronously inside user.call()).
    const outbound = outboundPendingRef.current;
    const meta = {
      kind: 'outbound',
      attemptId,
      sessionId: outbound?.sessionId || null,
      callId,
      receivedAt: nowMs,
      answeredAt: 0,
      answeredReported: false,
      endedHandled: false,
      declined: false,
      intentionalAnswer: false,
      intentionalReject: false,
      intentionalCancel: false,
      intentionalEnd: false,
      suppressHangupReport: false
    };
    legMetaRef.current.set(leg, meta);
    if (outbound) outbound.leg = leg;
    if (!currentLegRef.current) currentLegRef.current = leg;
    pendingInviteRef.current = { leg, meta };
  }

  function handleCallReceivedInternal(attemptId) {
    const sip = sipRef.current;
    if (!mountedRef.current || attemptId !== sip.attemptId) return;
    const leg = sip.user?.session;
    if (!leg || !(leg instanceof Invitation)) return;
    const meta = legMetaRef.current.get(leg);
    if (!meta || meta.kind !== 'inbound' || meta.sessionId || meta.endedHandled) {
      return;
    }
    // handleCallCreatedInternal initializes the pending incoming call and
    // bind poll; this is a defensive fallback if onCallReceived fires alone.
    if (!pendingIncomingRef.current) {
      const identity = extractRemoteIdentity(leg);
      setPendingIncoming({
        callId: meta.callId || readSipCallId(leg),
        fromNumber: identity.number,
        fromName: identity.name,
        receivedAt: meta.receivedAt || Date.now()
      });
    }
    if (!bindPollRef.current) startBindPollInternal(leg, meta);
  }

  function handleCallAnsweredInternal(attemptId) {
    const sip = sipRef.current;
    if (!mountedRef.current || attemptId !== sip.attemptId) return;
    const leg = currentLegRef.current || sip.user?.session;
    if (!leg) return;
    const meta = legMetaRef.current.get(leg);
    if (!meta || meta.endedHandled || meta.declined) return;
    if (meta.answeredAt) return;
    meta.answeredAt = Date.now();
    if (!meta.callId) meta.callId = readSipCallId(leg);
    setSipEstablished(true);
    setHeld(false);
    setAnswering(false);
    setRejecting(false);
    setEnding(false);
    setActionError(null);
    if (!meta.sessionId) {
      const live = getLiveSessionInternal();
      if (live && live.direction === 'INBOUND') {
        bindIncomingLegToSessionInternal(live);
      }
    }
    if (meta.sessionId) {
      reportAnsweredOnceInternal(meta.sessionId, meta);
      closeNotificationInternal(meta.sessionId);
    }
    const currentLive = getLiveSessionInternal();
    if (currentLive) {
      setActionMessage(
        'Call answered on the SIP leg. The Voice Gateway will confirm the connected status.'
      );
    }
    attemptAudioPlaybackInternal();
  }

  function handleCallHangupInternal(attemptId) {
    const sip = sipRef.current;
    if (!mountedRef.current || attemptId !== sip.attemptId) return;
    const leg = currentLegRef.current;
    const meta = leg ? legMetaRef.current.get(leg) : null;
    if (meta?.endedHandled) {
      if (leg && currentLegRef.current === leg) currentLegRef.current = null;
      if (pendingInviteRef.current?.leg === leg) pendingInviteRef.current = null;
      return;
    }
    if (meta) meta.endedHandled = true;
    if (leg && currentLegRef.current === leg) currentLegRef.current = null;
    if (pendingInviteRef.current?.leg === leg) pendingInviteRef.current = null;
    pendingInviteRef.current = null;
    settleHoldWaiterInternal(new Error('The call ended before the hold request completed.'));
    const wasEstablished =
      sipEstablishedRef.current || Boolean(meta?.answeredAt);
    const currentSession = sessionRef.current;
    const liveSession =
      currentSession && !sessionIsTerminal(currentSession)
        ? currentSession
        : null;
    const targetSessionId = meta?.sessionId || liveSession?.session_id || null;
    setSipEstablished(false);
    setMuted(false);
    setHeld(false);
    setAnswering(false);
    setRejecting(false);
    setEnding(false);
    if (meta?.kind === 'inbound' && !meta.sessionId) {
      stopBindPollInternal();
      setPendingIncoming(null);
    }
    if (meta?.sessionId || targetSessionId) {
      closeNotificationInternal(meta?.sessionId || targetSessionId);
    }
    resetAudioEvidenceInternal();

    if (meta?.suppressHangupReport) {
      // Cleanup driven by an authoritative terminal session, decline, or poll timeout.
      return;
    }
    if (meta?.intentionalReject) {
      setActionMessage(
        'Incoming call declined on the SIP softphone. Waiting for the Voice Gateway to record the final status.'
      );
      if (targetSessionId) {
        scheduleTimerInternal(700, () => {
          if (mountedRef.current) refreshContextInternal({ silent: true, force: true });
        });
      }
      return;
    }
    if (meta?.intentionalCancel) {
      setActionMessage(
        'The SIP call leg ended. Waiting for the CRM to record the cancelled gateway call.'
      );
      if (targetSessionId) refreshContextInternal({ silent: true, force: true });
      return;
    }
    if (meta?.intentionalEnd) {
      setEndRequested(true);
      if (liveSession) {
        setActionMessage(
          'The SIP call leg ended. Waiting for the Voice Gateway to confirm the final call status.'
        );
      }
      if (targetSessionId) refreshContextInternal({ silent: true, force: true });
      return;
    }
    if (meta?.kind === 'inbound' && !wasEstablished) {
      setActionError('The incoming SIP call was cancelled before it was answered.');
      if (targetSessionId) {
        reportBrowserEventInternal(targetSessionId, 'sip.canceled', {
          browser_sip_call_id: meta.callId,
          details: { reason: 'remote_cancel_before_answer' }
        });
        scheduleTimerInternal(600, () => {
          if (mountedRef.current) refreshContextInternal({ silent: true });
        });
      }
      return;
    }
    if (meta?.kind === 'outbound' && !wasEstablished) {
      setActionError(
        'The SIP call ended before it was answered. Waiting for the gateway status if the call had already started ringing.'
      );
      if (targetSessionId) {
        reportFailureOnceInternal(
          targetSessionId,
          'sip.invite_failed',
          'The outgoing SIP call ended before it was answered.',
          { reason: 'pre_answer_hangup', browser_sip_call_id: meta.callId }
        );
        scheduleTimerInternal(600, () => {
          if (mountedRef.current) refreshContextInternal({ silent: true });
        });
      }
      return;
    }
    // Established leg ended unexpectedly.
    setActionError(null);
    if (targetSessionId) {
      reportBrowserEventInternal(targetSessionId, 'sip.hangup', {
        browser_sip_call_id: meta?.callId,
        details: {
          reason: 'sip_leg_ended',
          was_established: wasEstablished
        }
      });
      if (liveSession) {
        setActionMessage(
          'The browser SIP leg ended. Waiting for the Voice Gateway to confirm the final call status.'
        );
      }
      scheduleTimerInternal(600, () => {
        if (mountedRef.current) refreshContextInternal({ silent: true });
      });
    } else if (wasEstablished && meta?.kind === 'inbound') {
      setActionError(
        'The incoming call ended before it could be matched to a CRM gateway call session.'
      );
    } else if (liveSession) {
      setActionMessage(
        'The browser SIP leg ended. Waiting for the Voice Gateway to confirm the final call status.'
      );
    }
  }

  // ---------------------------------------------------------------------
  // Session state reconciliation (authoritative backend payloads only)
  // ---------------------------------------------------------------------
  function clearAutoDismissTimerInternal(id) {
    const map = autoDismissTimersRef.current;
    const timer = map.get(id);
    if (timer) {
      cancelTimerInternal(timer);
      map.delete(id);
    }
  }

  function applySessionInternal(raw, options = {}) {
    const normalized = normalizeGatewaySession(raw);
    if (!normalized) return sessionRef.current;
    const id = normalized.session_id;
    const terminal = sessionIsTerminal(normalized);
    const dismissed = dismissedSessionsRef.current;
    if (dismissed.has(id)) {
      // A dismissed terminal session can never be resurrected by a late WS
      // event or an older poll response for the same session.
      return sessionRef.current;
    }
    const current = sessionRef.current;
    let next;
    if (current && current.session_id === id) {
      next = mergeGatewaySession(current, normalized);
    } else if (!current) {
      if (terminal && !options.forceAdopt) return current;
      next = normalized;
    } else if (!sessionIsTerminal(current)) {
      // Competing live sessions are only adopted when a context refresh or
      // explicit force requires it; otherwise ignore to prevent double-call UI.
      if (!options.forceAdopt) return current;
      next = normalized;
    } else if (!terminal || options.forceAdopt) {
      next = normalized;
    } else {
      return current;
    }
    if (!next) return sessionRef.current;
    const switched = !current || current.session_id !== id;
    if (switched && current) {
      clearAutoDismissTimerInternal(current.session_id);
      closeNotificationInternal(current.session_id);
    }
    if (switched) {
      setActionError(null);
      setActionMessage('');
      setEndRequested(false);
      setEnding(false);
      setCancelling(false);
      setAnswering(false);
      setRejecting(false);
      setHolding(false);
      setDtmfSending(false);
      if (options.forceAdopt && current && !sessionIsTerminal(current)) {
        // Forced replacement of a live session: drop stale per-leg state.
        settleHoldWaiterInternal(
          new Error('The gateway call session was replaced.')
        );
        setSipEstablished(false);
        setMuted(false);
        setHeld(false);
        resetAudioEvidenceInternal();
      }
    }
    const changed = !sessionsEqual(current, next);
    if (changed) setSession(next);

    if (!terminal) {
      clearAutoDismissTimerInternal(id);
      // Bind a ringing browser inbound leg to the authoritative inbound
      // session as soon as the CRM identifies it.
      if (next.direction === 'INBOUND') {
        bindIncomingLegToSessionInternal(next);
      }
      // Defensive: a late live payload for an already-finished leg keeps the
      // call screen visible, but flags stay controlled by the backend status.
      const leg = currentLegRef.current;
      const legMeta = leg ? legMetaRef.current.get(leg) : null;
      if (
        legMeta &&
        legMeta.sessionId === id &&
        legMeta.answeredAt &&
        !legMeta.answeredReported
      ) {
        reportAnsweredOnceInternal(id, legMeta);
      }
      if (next.direction === 'INBOUND' && next.status === 'RINGING') {
        ensureIncomingNotificationInternal(next);
      } else {
        closeNotificationInternal(id);
      }
      syncContextActiveSessionInternal(next);
      if (switched && !options.fromContext && !options.fromPoll) {
        refreshContextInternal({ silent: true, throttleMs: 1000 });
      }
      return sessionRef.current;
    }

    // Terminal (gateway- or browser-confirmed final state, never regressed).
    closeNotificationInternal(id);
    clearAutoDismissTimerInternal(id);
    syncContextActiveSessionInternal(next);
    settleHoldWaiterInternal(new Error('The call ended.'));
    let clearedPending = false;
    if (pendingIncomingRef.current) {
      setPendingIncoming(null);
      clearedPending = true;
    }
    if (bindPollRef.current) {
      const pollMeta = bindPollRef.current.meta;
      if (
        !pollMeta ||
        pollMeta.sessionId === id ||
        (!pollMeta.sessionId && next.direction === 'INBOUND')
      ) {
        stopBindPollInternal();
      }
    }
    const leg = currentLegRef.current;
    const legMeta = leg ? legMetaRef.current.get(leg) : null;
    if (leg && legMeta) {
      const matchesLeg = Boolean(
        legMeta.sessionId === id ||
          (!legMeta.sessionId &&
            legMeta.kind === 'inbound' &&
            next.direction === 'INBOUND')
      );
      if (matchesLeg && !legMeta.endedHandled) {
        legMeta.sessionId = id;
        legMeta.suppressHangupReport = true;
        legMeta.endedHandled = true;
        try {
          const sip = sipRef.current;
          if (sip.user && sip.user.session === leg) {
            const p = sip.user.hangup();
            if (p && typeof p.catch === 'function') p.catch(() => {});
          } else if (leg instanceof Invitation && typeof leg.reject === 'function') {
            const p = leg.reject();
            if (p && typeof p.catch === 'function') p.catch(() => {});
          }
        } catch {
          // Best-effort SIP leg cleanup after the authoritative terminal state.
        }
        if (currentLegRef.current === leg) {
          scheduleTimerInternal(4000, () => {
            if (!mountedRef.current) return;
            const metaNow = legMetaRef.current.get(leg);
            if (currentLegRef.current === leg && metaNow?.endedHandled) {
              currentLegRef.current = null;
              if (pendingInviteRef.current?.leg === leg) {
                pendingInviteRef.current = null;
              }
            }
          });
        }
      }
    }
    const outbound = outboundPendingRef.current;
    if (outbound && (!outbound.sessionId || outbound.sessionId === id)) {
      outboundPendingRef.current = null;
    }
    setSipEstablished(false);
    setMuted(false);
    setHeld(false);
    setAnswering(false);
    setRejecting(false);
    setEnding(false);
    setHolding(false);
    setDtmfSending(false);
    setStartingCall(false);
    setCancelling(false);
    setEndRequested(false);
    resetAudioEvidenceInternal();
    setActionError(null);
    setActionMessage('');
    if (clearedPending) closeNotificationInternal(null);
    dispatchCrmCallCompletedInternal(next);
    if (
      registeredRef.current &&
      isAccessConfigOk(contextRef.current) &&
      !revocationWarningRef.current
    ) {
      const p = presenceRef.current;
      p.stopped = false;
      queuePresenceInternal('REGISTERED');
    }
    if (!options.fromContext) {
      refreshContextInternal({
        silent: true,
        throttleMs: options.fromPoll ? 0 : 1000
      });
    }
    scheduleAutoDismissInternal(id);
    if (
      revocationWarningRef.current &&
      !isAccessConfigOk(contextRef.current) &&
      !getLiveSessionInternal() &&
      !pendingIncomingRef.current &&
      !sipEstablishedRef.current
    ) {
      handleAccessRevokedInternal(revocationWarningRef.current);
    }
    return sessionRef.current;
  }

  function scheduleAutoDismissInternal(id) {
    if (!mountedRef.current || !id) return;
    clearAutoDismissTimerInternal(id);
    const timer = scheduleTimerInternal(AUTO_DISMISS_MS, () => {
      autoDismissTimersRef.current.delete(id);
      if (!mountedRef.current) return;
      const cur = sessionRef.current;
      if (cur && cur.session_id === id && sessionIsTerminal(cur)) {
        dismissSessionInternal(id);
      }
    });
    autoDismissTimersRef.current.set(id, timer);
  }

  function dismissSessionInternal(id) {
    const targetId =
      id || (sessionRef.current ? sessionRef.current.session_id : null);
    if (!targetId) return false;
    const current = sessionRef.current;
    const matches = Boolean(current && current.session_id === targetId);
    if (matches && current && !sessionIsTerminal(current)) return false;
    if (!matches && current) {
      // Never hide a live/current call when dismissing some other id.
      return false;
    }
    const dismissed = dismissedSessionsRef.current;
    dismissed.add(targetId);
    if (dismissed.size > 200) {
      const first = dismissed.values().next().value;
      if (first !== undefined) dismissed.delete(first);
    }
    clearAutoDismissTimerInternal(targetId);
    closeNotificationInternal(targetId);
    if (!mountedRef.current) return true;
    if (matches) {
      setSession(null);
      syncContextActiveSessionInternal(current);
      setActionError(null);
      setActionMessage('');
      setEnding(false);
      setCancelling(false);
      setAnswering(false);
      setRejecting(false);
      setHolding(false);
      setDtmfSending(false);
      setStartingCall(false);
      setEndRequested(false);
      setSipEstablished(false);
      setMuted(false);
      setHeld(false);
      resetAudioEvidenceInternal();
    }
    return true;
  }

  // ---------------------------------------------------------------------
  // Outbound call start / cancel / end
  // ---------------------------------------------------------------------
  async function cancelUnconfirmedInternal(sessionId, reason, failureText) {
    if (!sessionId) return false;
    let cancelled = false;
    try {
      const res = await API.post(
        `/voice-gateway/me/sessions/${encodeURIComponent(sessionId)}/cancel`,
        { reason }
      );
      cancelled = true;
      if (!mountedRef.current) return true;
      if (res?.data?.session) {
        applySessionResponseInternal(sessionId, res.data.session, {
          forceAdopt: true,
          fromCancel: true
        });
      }
    } catch (err) {
      if (!mountedRef.current) return false;
      const info = extractGatewayError(
        err,
        'Could not cancel the unconfirmed gateway call.'
      );
      if (info.confirmed) {
        setEndRequested(true);
        setActionError(
          GATEWAY_FAILURE_GUIDANCE.VOICE_GATEWAY_CALL_CONFIRMED
        );
      } else if (info.status === 403 || info.status === 404) {
        handleAccessRevokedInternal(info.message);
      } else {
        setActionError(
          `${failureText || 'The browser could not start the call.'} ${
            info.message
          }`
        );
      }
      refreshContextInternal({ silent: true, force: true });
      return false;
    }
    if (mountedRef.current) {
      setActionError(
        cancelled
          ? failureText ||
              'The unconfirmed gateway call was cancelled before any call was logged.'
          : failureText || 'The unconfirmed gateway call is still pending.'
      );
      refreshContextInternal({ silent: true, throttleMs: 500 });
    }
    return cancelled;
  }

  async function startOutboundCallInternal(args = {}) {
    if (!mountedRef.current) return false;
    if (startingCallRef.current) return false;
    const phoneValue = String(
      args.phone || args.contact?.phone || args.contact?.customer_phone || ''
    ).trim();
    if (!isValidPhoneNumber(phoneValue)) {
      setActionError(GATEWAY_FAILURE_GUIDANCE.INVALID_PHONE);
      return false;
    }
    const sip = sipRef.current;
    const sipAttempt = sip.attemptId;
    if (
      !sip.registered ||
      connectStateRef.current !== 'connected' ||
      !sip.user
    ) {
      setActionError(
        'Connect the browser softphone before starting a Voice Gateway call.'
      );
      return false;
    }
    if (
      !presenceOkRef.current ||
      !presenceRef.current.onlineReported ||
      presenceRef.current.stopped
    ) {
      setActionError(
        'Wait until the server confirms your browser softphone is online before starting the call.'
      );
      return false;
    }
    if (
      getLiveSessionInternal() ||
      pendingIncomingRef.current ||
      sipEstablishedRef.current ||
      sip.user.session ||
      outboundPendingRef.current ||
      (contextRef.current?.active_session &&
        !sessionIsTerminal(contextRef.current.active_session))
    ) {
      setActionError(
        'Another gateway call is already active. Finish it before starting a new call.'
      );
      return false;
    }
    const structural = evaluateStructuralConfig(contextRef.current);
    if (!structural.ok) {
      setActionError(
        contextRef.current?.failure_message || structural.message
      );
      refreshContextInternal({ silent: true, force: true });
      return false;
    }
    const payload = buildVoicePayload(phoneValue, args.contact, args.notes);
    if (!payload.customer_phone) payload.customer_phone = phoneValue.slice(0, 40);
    const fingerprint = payloadFingerprint(payload);
    let attempt = outboundAttemptRef.current;
    if (!attempt || attempt.fingerprint !== fingerprint) {
      attempt = { key: makeIdempotencyKey(), fingerprint };
      outboundAttemptRef.current = attempt;
    }
    const idempotencyKey = attempt.key;
    setStartingCall(true);
    setActionError(null);
    setActionMessage('Creating the Voice Gateway call session…');
    let res;
    try {
      res = await API.post(
        '/voice-gateway/me/sessions',
        { ...payload, idempotency_key: idempotencyKey },
        { headers: { 'X-Idempotency-Key': idempotencyKey } }
      );
    } catch (err) {
      if (!mountedRef.current) return false;
      const info = extractGatewayError(
        err,
        'Could not create the Voice Gateway call session.'
      );
      const retryable = info.network || info.status >= 500;
      if (!retryable) outboundAttemptRef.current = null;
      setStartingCall(false);
      if (info.status === 403 || info.status === 404) {
        handleAccessRevokedInternal(info.message);
      }
      setActionError(
        retryable
          ? `${info.message} The same call attempt key is kept; retrying will not create a duplicate gateway call.`
          : info.message
      );
      refreshContextInternal({ silent: true });
      return false;
    }
    if (!mountedRef.current) return false;
    const created = normalizeGatewaySession(res?.data?.session);
    if (!created) {
      outboundAttemptRef.current = null;
      setStartingCall(false);
      setActionError('The CRM returned an invalid gateway call session.');
      return false;
    }
    outboundAttemptRef.current = null;
    applySessionInternal(created, { forceAdopt: true, fromCreate: true });
    if (sessionIsTerminal(created)) {
      setStartingCall(false);
      setActionError(
        created.failure_message ||
          GATEWAY_FAILURE_GUIDANCE[created.failure_code] ||
          'The gateway call ended before the call could be started.'
      );
      return false;
    }
    if (String(created.status || '').toUpperCase() !== 'CREATED') {
      setStartingCall(false);
      setActionMessage(
        'This gateway call already exists in progress. It will not be dialed again; waiting for the gateway status.'
      );
      return false;
    }
    const stillConnected = Boolean(
      mountedRef.current &&
        sipRef.current.attemptId === sipAttempt &&
        sipRef.current.registered &&
        sipRef.current.user &&
        connectStateRef.current === 'connected' &&
        sipRef.current.user === sip.user
    );
    if (!stillConnected) {
      setStartingCall(false);
      await cancelUnconfirmedInternal(
        created.session_id,
        'browser_disconnected_before_invite',
        'The browser softphone disconnected before the SIP invitation was sent, so the unconfirmed gateway call was cancelled and no call was logged.'
      );
      return false;
    }
    const dialTarget = String(
      created.sip_dial_target ||
        contextRef.current?.channel?.sip_dial_target ||
        ''
    ).trim();
    if (!dialTarget) {
      setStartingCall(false);
      await cancelUnconfirmedInternal(
        created.session_id,
        'missing_sip_dial_target',
        'The SIP dial target is not configured for this assignment, so the unconfirmed gateway call was cancelled.'
      );
      return false;
    }
    const pending = {
      sessionId: created.session_id,
      startedAt: Date.now(),
      leg: null,
      callId: null
    };
    outboundPendingRef.current = pending;
    try {
      await sip.user.call(dialTarget, {
        extraHeaders: [`${AUTH_HEADER}: ${created.session_id}`]
      });
    } catch (err) {
      if (!mountedRef.current) return false;
      const leg =
        pending.leg ||
        pendingInviteRef.current?.leg ||
        (currentLegRef.current &&
        legMetaRef.current.get(currentLegRef.current)?.sessionId ===
          created.session_id
          ? currentLegRef.current
          : null);
      const meta = leg ? legMetaRef.current.get(leg) : null;
      if (outboundPendingRef.current === pending) {
        outboundPendingRef.current = null;
      }
      setStartingCall(false);
      const message = describeSipError(
        err,
        'The SIP invitation could not be sent.'
      );
      setActionError(
        `The SIP invitation failed: ${message} No call was connected from the browser.`
      );
      reportFailureOnceInternal(
        created.session_id,
        'sip.invite_failed',
        message,
        { browser_sip_call_id: readSipCallId(leg) }
      );
      if (meta && !meta.endedHandled) {
        meta.suppressHangupReport = true;
        meta.endedHandled = true;
        try {
          const activeUser = sipRef.current.user;
          if (activeUser?.session === leg) {
            const p = activeUser.hangup();
            if (p && typeof p.catch === 'function') p.catch(() => {});
          }
        } catch {
          // Best-effort cleanup of a failed Inviter leg.
        }
      }
      refreshContextInternal({ silent: true, throttleMs: 500 });
      return false;
    }
    if (!mountedRef.current) return false;
    if (outboundPendingRef.current === pending) {
      outboundPendingRef.current = null;
    }
    setStartingCall(false);
    if (!sessionRef.current || sessionIsTerminal(sessionRef.current)) {
      return false;
    }
    setActionMessage(
      'SIP invitation sent. Waiting for the Voice Gateway to confirm the call is ringing.'
    );
    reportBrowserEventInternal(created.session_id, 'call.invite_sent', {
      browser_sip_call_id: readSipCallId(pending.leg || currentLegRef.current),
      details: { session_attached: Boolean(pending.leg) }
    });
    return true;
  }

  async function cancelCallInternal() {
    if (!mountedRef.current) return false;
    if (cancellingRef.current) return false;
    const cur = sessionRef.current;
    if (!cur) {
      setActionError('There is no gateway call to cancel.');
      return false;
    }
    const id = cur.session_id;
    if (sessionIsTerminal(cur)) {
      setActionError('This gateway call is already finished.');
      return false;
    }
    const confirmed =
      Boolean(cur.gateway_confirmed) ||
      Boolean(cur.gateway_confirmed_at) ||
      String(cur.status || '').toUpperCase() !== 'CREATED';
    if (cur.can_cancel === false || confirmed) {
      setActionError(
        GATEWAY_FAILURE_GUIDANCE.VOICE_GATEWAY_CALL_CONFIRMED
      );
      refreshContextInternal({ silent: true, force: true });
      pollLiveSessionInternal(id);
      return false;
    }
    const leg = currentLegRef.current;
    const meta = leg ? legMetaRef.current.get(leg) : null;
    if (meta) meta.intentionalCancel = true;
    setCancelling(true);
    setActionError(null);
    reportBrowserEventInternal(id, 'hangup_requested', {
      browser_sip_call_id: meta?.callId || readSipCallId(leg),
      details: { action: 'cancel', status: cur.status }
    });
    try {
      const res = await API.post(
        `/voice-gateway/me/sessions/${encodeURIComponent(id)}/cancel`,
        { reason: 'employee_cancelled_before_gateway_confirmation' }
      );
      if (!mountedRef.current) return true;
      outboundAttemptRef.current = null;
      if (res?.data?.session) {
        applySessionResponseInternal(id, res.data.session, {
          forceAdopt: true,
          fromCancel: true
        });
      } else {
        refreshContextInternal({ silent: true, force: true });
      }
      if (!sessionIsTerminal(sessionRef.current || {})) {
        setActionMessage(
          'Cancellation was accepted. Waiting for the cancelled session status.'
        );
      }
      return true;
    } catch (err) {
      if (!mountedRef.current) return false;
      if (meta) meta.intentionalCancel = false;
      const info = extractGatewayError(
        err,
        'Could not cancel the gateway call.'
      );
      if (info.confirmed) {
        // Gateway confirmed before the cancel reached the backend. Do not
        // pretend it was cancelled; end the real SIP leg and wait for the
        // authoritative terminal webhook.
        const sip = sipRef.current;
        const legNow = currentLegRef.current;
        const metaNow = legNow ? legMetaRef.current.get(legNow) : null;
        const attached = Boolean(
          legNow &&
            metaNow &&
            metaNow.sessionId === id &&
            !metaNow.endedHandled &&
            sip.user &&
            sip.user.session === legNow
        );
        if (attached) {
          metaNow.intentionalEnd = true;
          metaNow.intentionalCancel = false;
          setEnding(true);
          setEndRequested(true);
          try {
            await sip.user.hangup();
            if (mountedRef.current) {
              setActionMessage(
                'The gateway had already confirmed the call, so the browser SIP leg was ended. Waiting for the Voice Gateway to report the final status.'
              );
            }
          } catch {
            if (mountedRef.current) setEnding(false);
          }
        } else {
          setEndRequested(true);
        }
        setActionError(
          info.message ||
            GATEWAY_FAILURE_GUIDANCE.VOICE_GATEWAY_CALL_CONFIRMED
        );
        refreshContextInternal({ silent: true, force: true });
        pollLiveSessionInternal(id);
        return false;
      }
      if (info.status === 403 || info.status === 404) {
        handleAccessRevokedInternal(info.message);
      }
      setActionError(info.message);
      refreshContextInternal({ silent: true, force: true });
      return false;
    } finally {
      if (mountedRef.current) setCancelling(false);
    }
  }

  async function endCallInternal() {
    if (!mountedRef.current) return false;
    if (endingRef.current) return false;
    const cur = sessionRef.current;
    if (!cur) {
      setActionError('There is no gateway call to end.');
      return false;
    }
    const id = cur.session_id;
    if (sessionIsTerminal(cur)) {
      setActionError('This gateway call is already finished.');
      return false;
    }
    const status = String(cur.status || '').toUpperCase();
    if (status !== 'RINGING' && status !== 'CONNECTED') {
      setActionError(
        'The call can only be ended after the Voice Gateway confirms it is ringing or connected. Use Cancel while the call is still unconfirmed.'
      );
      return false;
    }
    if (cur.can_end_call === false) {
      setActionError(
        'The Voice Gateway does not allow ending this call from the browser.'
      );
      refreshContextInternal({ silent: true, force: true });
      return false;
    }
    if (endRequestedRef.current) {
      setActionMessage(
        'Ending the call and waiting for the Voice Gateway to confirm the final status.'
      );
      return false;
    }
    const sip = sipRef.current;
    const leg = currentLegRef.current;
    const meta = leg ? legMetaRef.current.get(leg) : null;
    const attached = Boolean(
      leg &&
        meta &&
        meta.sessionId === id &&
        !meta.endedHandled &&
        sip.user &&
        sip.user.session === leg
    );
    if (!attached) {
      setActionError(
        'The browser SIP call leg is not attached to this call, so it cannot be ended from here. Waiting for the Voice Gateway to report the final status.'
      );
      refreshContextInternal({ silent: true, force: true });
      pollLiveSessionInternal(id);
      return false;
    }
    setEnding(true);
    setActionError(null);
    meta.intentionalEnd = true;
    meta.intentionalCancel = false;
    setEndRequested(true);
    reportBrowserEventInternal(id, 'hangup_requested', {
      browser_sip_call_id: meta.callId || readSipCallId(leg),
      details: { action: 'end', status }
    });
    try {
      await sip.user.hangup();
      if (!mountedRef.current) return true;
      setActionMessage(
        'SIP hang-up sent. Waiting for the Voice Gateway to confirm the final call status.'
      );
      return true;
    } catch (err) {
      if (!mountedRef.current) return false;
      meta.intentionalEnd = false;
      setEndRequested(false);
      setActionError(
        `Could not end the SIP call leg: ${describeSipError(
          err,
          'the browser rejected the request'
        )}`
      );
      refreshContextInternal({ silent: true, force: true });
      pollLiveSessionInternal(id);
      return false;
    } finally {
      if (mountedRef.current) setEnding(false);
    }
  }

  // ---------------------------------------------------------------------
  // In-call controls (answer / reject / mute / hold / DTMF)
  // ---------------------------------------------------------------------
  async function answerIncomingInternal() {
    if (!mountedRef.current) return false;
    if (answeringRef.current || rejectingRef.current) return false;
    const sip = sipRef.current;
    const leg = currentLegRef.current;
    const meta = leg ? legMetaRef.current.get(leg) : null;
    const live = getLiveSessionInternal();
    const pending = pendingIncomingRef.current;
    if (!leg || !(leg instanceof Invitation) || !meta || meta.kind !== 'inbound') {
      setActionError('There is no incoming SIP call waiting to be answered.');
      return false;
    }
    if (meta.endedHandled || meta.declined || meta.answeredAt) {
      setActionError(
        'This incoming call is no longer ringing and cannot be answered.'
      );
      return false;
    }
    if (live) {
      if (live.direction !== 'INBOUND' || live.status !== 'RINGING') {
        setActionError(
          'This gateway call is no longer waiting to be answered.'
        );
        return false;
      }
      if (live.can_answer_call === false) {
        setActionError(
          'The Voice Gateway does not allow answering this call from the browser.'
        );
        refreshContextInternal({ silent: true });
        return false;
      }
      if (meta.sessionId && meta.sessionId !== live.session_id) {
        setActionError(
          'The ringing SIP invitation does not match the active CRM call session.'
        );
        return false;
      }
    } else if (!pending) {
      setActionError(
        'Waiting for the CRM to identify this incoming call before it can be answered.'
      );
      return false;
    }
    if (sip.user?.session !== leg) {
      setActionError(
        'The SIP invitation is no longer attached to the browser softphone.'
      );
      return false;
    }
    if (!sip.registered || connectStateRef.current !== 'connected') {
      setActionError(
        'Reconnect the browser softphone before answering. The gateway may still be ringing the browser.'
      );
      return false;
    }
    if (live && !meta.sessionId) {
      meta.sessionId = live.session_id;
      stopBindPollInternal();
      setPendingIncoming(null);
    }
    meta.intentionalAnswer = true;
    meta.intentionalReject = false;
    setAnswering(true);
    setActionError(null);
    try {
      await sip.user.answer();
      if (!mountedRef.current) return true;
      return true;
    } catch (err) {
      if (!mountedRef.current) return false;
      meta.intentionalAnswer = false;
      setAnswering(false);
      setActionError(
        `Could not answer the incoming call: ${describeSipError(
          err,
          'the browser rejected the answer request'
        )}`
      );
      return false;
    }
  }

  async function rejectIncomingInternal() {
    if (!mountedRef.current) return false;
    if (rejectingRef.current) return false;
    const sip = sipRef.current;
    const leg = currentLegRef.current;
    const meta = leg ? legMetaRef.current.get(leg) : null;
    const live = getLiveSessionInternal();
    const pending = pendingIncomingRef.current;
    if (!leg || !(leg instanceof Invitation) || !meta || meta.kind !== 'inbound') {
      setActionError('There is no incoming SIP call waiting to be declined.');
      return false;
    }
    if (meta.endedHandled || meta.declined || meta.answeredAt) {
      setActionError(
        'This incoming call is no longer ringing and cannot be declined.'
      );
      return false;
    }
    if (live) {
      if (live.direction !== 'INBOUND' || live.status !== 'RINGING') {
        setActionError(
          'This gateway call is no longer waiting to be answered.'
        );
        return false;
      }
      if (live.can_reject_call === false) {
        setActionError(
          'The Voice Gateway does not allow declining this call from the browser.'
        );
        refreshContextInternal({ silent: true });
        return false;
      }
      if (meta.sessionId && meta.sessionId !== live.session_id) {
        setActionError(
          'The ringing SIP invitation does not match the active CRM call session.'
        );
        return false;
      }
    }
    if (sip.user?.session !== leg) {
      setActionError(
        'The SIP invitation is no longer attached to the browser softphone.'
      );
      return false;
    }
    if (live && !meta.sessionId) meta.sessionId = live.session_id;
    meta.intentionalReject = true;
    meta.declined = true;
    setRejecting(true);
    setActionError(null);
    stopBindPollInternal();
    if (pending) setPendingIncoming(null);
    const sessionId = meta.sessionId || live?.session_id || null;
    closeNotificationInternal(sessionId);
    if (sessionId) {
      reportBrowserEventInternal(sessionId, 'call.rejected', {
        browser_sip_call_id: meta.callId || readSipCallId(leg),
        details: { decided_in_browser: true }
      });
    }
    try {
      await sip.user.decline();
      if (!mountedRef.current) return true;
      setActionMessage(
        'Incoming call declined. Waiting for the Voice Gateway to record the final status.'
      );
      if (sessionId) {
        scheduleTimerInternal(800, () => {
          if (!mountedRef.current) return;
          refreshContextInternal({ silent: true, force: true });
          pollLiveSessionInternal(sessionId);
        });
      }
      return true;
    } catch (err) {
      if (!mountedRef.current) return false;
      meta.intentionalReject = false;
      meta.declined = false;
      setRejecting(false);
      setActionError(
        `Could not decline the incoming call: ${describeSipError(
          err,
          'the browser rejected the request'
        )}`
      );
      return false;
    }
  }

  function toggleMuteInternal() {
    if (!mountedRef.current) return false;
    const cur = getLiveSessionInternal();
    const sip = sipRef.current;
    const leg = currentLegRef.current;
    const meta = leg ? legMetaRef.current.get(leg) : null;
    const usable = Boolean(
      sipEstablishedRef.current &&
        cur &&
        leg &&
        meta &&
        meta.sessionId === cur.session_id &&
        !meta.endedHandled &&
        sip.user &&
        sip.user.session === leg
    );
    if (!usable) {
      setActionError(
        'Mute is available only while the SIP call is established.'
      );
      return false;
    }
    try {
      const nextMuted = !mutedRef.current;
      if (nextMuted) sip.user.mute();
      else sip.user.unmute();
      const actual =
        typeof sip.user.isMuted === 'function'
          ? Boolean(sip.user.isMuted())
          : nextMuted;
      setMuted(actual);
      setActionError(null);
      setActionMessage(
        actual ? 'Microphone muted.' : 'Microphone unmuted.'
      );
      reportBrowserEventInternal(
        cur.session_id,
        actual ? 'call.muted' : 'call.unmuted',
        {
          muted: actual,
          browser_sip_call_id: meta.callId || readSipCallId(leg),
          details: { audio_muted: actual }
        }
      );
      return true;
    } catch (err) {
      setActionError(
        `Could not change mute: ${describeSipError(
          err,
          'the browser rejected the request'
        )}`
      );
      return false;
    }
  }

  async function toggleHoldInternal() {
    if (!mountedRef.current) return false;
    if (holdingRef.current) return false;
    const cur = getLiveSessionInternal();
    const sip = sipRef.current;
    const leg = currentLegRef.current;
    const meta = leg ? legMetaRef.current.get(leg) : null;
    const usable = Boolean(
      sipEstablishedRef.current &&
        cur &&
        sip.registered &&
        leg &&
        meta &&
        meta.sessionId === cur.session_id &&
        !meta.endedHandled &&
        !endRequestedRef.current &&
        sip.user &&
        sip.user.session === leg
    );
    if (!usable) {
      setActionError(
        'Hold is available only while the SIP call is established.'
      );
      return false;
    }
    const nextHeld = !heldRef.current;
    setHolding(true);
    setActionError(null);
    let waiter = null;
    const waitPromise = new Promise((resolve, reject) => {
      let settled = false;
      const timer = scheduleTimerInternal(HOLD_CONFIRM_TIMEOUT_MS, () => {
        const active = holdWaiterRef.current;
        if (active && active.timer === timer) holdWaiterRef.current = null;
        if (!settled) {
          settled = true;
          reject(
            new Error(
              'The SIP server did not confirm the hold change in time.'
            )
          );
        }
      });
      waiter = {
        timer,
        resolve: (value) => {
          if (settled) return;
          settled = true;
          resolve(value);
        },
        reject: (error) => {
          if (settled) return;
          settled = true;
          reject(error);
        }
      };
      holdWaiterRef.current = waiter;
    });
    waitPromise.catch(() => {});
    try {
      const request = nextHeld ? sip.user.hold() : sip.user.unhold();
      if (request && typeof request.then === 'function') await request;
      const result = await waitPromise;
      if (!mountedRef.current) return false;
      const actual = Boolean(result?.held);
      setHeld(actual);
      if (actual !== nextHeld) {
        setActionError(
          `The SIP server rejected the ${
            nextHeld ? 'hold' : 'resume'
          } request.`
        );
        return false;
      }
      setActionMessage(
        actual
          ? 'Call held. Audio is paused until you resume the call.'
          : 'Call resumed.'
      );
      reportBrowserEventInternal(
        cur.session_id,
        actual ? 'call.held' : 'call.resumed',
        {
          browser_sip_call_id: meta.callId || readSipCallId(leg),
          details: { held: actual }
        }
      );
      return true;
    } catch (err) {
      if (!mountedRef.current) return false;
      if (holdWaiterRef.current === waiter) {
        if (waiter?.timer) cancelTimerInternal(waiter.timer);
        holdWaiterRef.current = null;
      }
      setActionError(
        `Could not change hold: ${describeSipError(
          err,
          'the SIP server rejected the request'
        )}`
      );
      return false;
    } finally {
      if (mountedRef.current) setHolding(false);
    }
  }

  async function sendDtmfInternal(tone) {
    if (!mountedRef.current) return false;
    if (dtmfSendingRef.current) return false;
    const value = String(tone || '').trim().toUpperCase();
    if (!DTMF_TONE_RE.test(value)) {
      setActionError(
        'Only the digits 0-9 and the symbols * # A-D can be sent as DTMF tones.'
      );
      return false;
    }
    const cur = getLiveSessionInternal();
    const sip = sipRef.current;
    const leg = currentLegRef.current;
    const meta = leg ? legMetaRef.current.get(leg) : null;
    const usable = Boolean(
      sipEstablishedRef.current &&
        cur &&
        sip.registered &&
        leg &&
        meta &&
        meta.sessionId === cur.session_id &&
        !meta.endedHandled &&
        !endRequestedRef.current &&
        sip.user &&
        sip.user.session === leg
    );
    if (!usable) {
      setActionError(
        'DTMF tones can only be sent while the SIP call is established and connected.'
      );
      return false;
    }
    setDtmfSending(true);
    setActionError(null);
    try {
      await sip.user.sendDTMF(value);
      if (!mountedRef.current) return true;
      setActionMessage(
        `DTMF tone ${value === '*' ? 'star' : value === '#' ? 'pound' : value} sent.`
      );
      reportBrowserEventInternal(cur.session_id, 'call.dtmf_sent', {
        browser_sip_call_id: meta.callId || readSipCallId(leg),
        details: { tone_count: 1 }
      });
      return true;
    } catch (err) {
      if (!mountedRef.current) return false;
      setActionError(
        `Could not send the DTMF tone: ${describeSipError(
          err,
          'the browser rejected the request'
        )}`
      );
      return false;
    } finally {
      if (mountedRef.current) setDtmfSending(false);
    }
  }

  // ---------------------------------------------------------------------
  // Realtime WS updates
  // ---------------------------------------------------------------------
  function applyVoiceCallStatusInternal(raw) {
    if (!mountedRef.current || !raw || typeof raw !== 'object') return;
    const incoming =
      raw.session && typeof raw.session === 'object' ? raw.session : raw;
    if (!incoming || !incoming.session_id) return;
    applySessionInternal(incoming, { fromWs: true });
  }

  function applyVoiceGatewayStatusInternal(message) {
    if (!mountedRef.current || !message || typeof message !== 'object') return;
    const ctx = contextRef.current;
    if (!ctx) {
      recoverFromServerInternal({ force: true });
      return;
    }
    const event = String(message.event || '').trim().toLowerCase();
    const inGateway =
      message.gateway && typeof message.gateway === 'object'
        ? message.gateway
        : null;
    const inChannel =
      message.channel && typeof message.channel === 'object'
        ? message.channel
        : null;
    const inAssignment =
      message.assignment && typeof message.assignment === 'object'
        ? message.assignment
        : null;
    if (!inGateway && !inChannel && !inAssignment) {
      recoverFromServerInternal({ force: true });
      return;
    }
    const prevGatewayId =
      ctx.gateway?.gateway_id || ctx.assignment?.gateway_id || null;
    const prevChannelId =
      ctx.channel?.channel_id || ctx.assignment?.channel_id || null;
    const prevAssignmentId = ctx.assignment?.id ?? null;
    let next = { ...ctx };
    let changed = false;
    let needsRefresh = false;
    const eventNeedsRefresh = new Set([
      'assignment_updated',
      'assignment_revoked',
      'channel_updated',
      'gateway_disabled',
      'gateway_enabled',
      'gateway_paired'
    ]);
    if (eventNeedsRefresh.has(event)) needsRefresh = true;

    if (inGateway && inGateway.gateway_id) {
      if (prevGatewayId && inGateway.gateway_id === prevGatewayId) {
        next.gateway = { ...(ctx.gateway || {}), ...inGateway };
        changed = true;
      } else if (!prevGatewayId) {
        needsRefresh = true;
      } else if (inGateway.gateway_id !== prevGatewayId) {
        needsRefresh = true;
      }
    }
    if (inChannel && inChannel.channel_id) {
      const chGatewayId =
        inChannel.gateway_id || inGateway?.gateway_id || null;
      const expectedGatewayId =
        next.gateway?.gateway_id || prevGatewayId || null;
      const gatewayCompatible = Boolean(
        !chGatewayId ||
          !expectedGatewayId ||
          chGatewayId === expectedGatewayId
      );
      if (
        prevChannelId &&
        inChannel.channel_id === prevChannelId &&
        gatewayCompatible
      ) {
        next.channel = { ...(ctx.channel || {}), ...inChannel };
        changed = true;
      } else {
        needsRefresh = true;
      }
    }
    let assignmentMatched = false;
    if (
      inAssignment &&
      inAssignment.id !== undefined &&
      inAssignment.id !== null
    ) {
      if (
        prevAssignmentId &&
        Number(inAssignment.id) === Number(prevAssignmentId)
      ) {
        assignmentMatched = true;
        const restAssignment = omitAssignmentWsDerivedKeys(inAssignment);
        const isPartial =
          restAssignment.sip_username === undefined &&
          restAssignment.is_active === false;
        if (isPartial) needsRefresh = true;
        const prevAssignment = ctx.assignment || {};
        const nextAssignment = { ...prevAssignment, ...restAssignment };
        if (!sessionsEqual(prevAssignment, nextAssignment)) {
          next.assignment = nextAssignment;
          changed = true;
        }
        if (next.assignment) {
          next.assigned = Boolean(next.assignment.is_active !== false);
        }
      } else {
        needsRefresh = true;
      }
    }
    if (
      event === 'softphone_online' ||
      event === 'softphone_offline'
    ) {
      if (assignmentMatched) {
        const online = event === 'softphone_online';
        next.softphone_online = online;
        next.assignment = {
          ...(next.assignment || {}),
          softphone_online: online,
          softphone_status: online ? 'ONLINE' : 'OFFLINE',
          softphone_state:
            inAssignment.softphone_state ??
            next.assignment?.softphone_state ??
            null,
          softphone_last_seen_at:
            inAssignment.softphone_last_seen_at ??
            next.assignment?.softphone_last_seen_at ??
            null,
          softphone_last_error:
            inAssignment.softphone_last_error ?? null,
          softphone_audio_supported:
            inAssignment.softphone_audio_supported ??
            next.assignment?.softphone_audio_supported ??
            null
        };
        changed = true;
      } else {
        needsRefresh = true;
      }
    }

    if (!changed) {
      if (needsRefresh) {
        refreshContextInternal({ silent: true, force: true });
      } else if (event === 'heartbeat') {
        refreshContextInternal({
          silent: true,
          throttleMs: WS_HEARTBEAT_REFRESH_THROTTLE_MS
        });
      }
      return;
    }

    next = recomputeGatewayContextFlags(next);
    if (
      next.channel &&
      (next.office_sim?.configured || ctx.office_sim?.configured)
    ) {
      const ch = next.channel;
      const online =
        Boolean(ch.online) &&
        String(ch.status || '').toUpperCase() === 'ONLINE';
      next.office_sim = {
        configured: true,
        status: online ? 'ONLINE' : 'OFFLINE',
        phone_number:
          ch.sim_phone_number ?? next.office_sim?.phone_number ?? null,
        sim_slot: ch.sim_slot ?? next.office_sim?.sim_slot ?? null,
        carrier: ch.sim_carrier ?? next.office_sim?.carrier ?? null,
        label: ch.label ?? next.office_sim?.label ?? null,
        channel_id: ch.channel_id ?? next.office_sim?.channel_id ?? null,
        gateway_id:
          ch.gateway_id ??
          next.gateway?.gateway_id ??
          next.office_sim?.gateway_id ??
          null
      };
    }
    const wasAccessOk = isAccessConfigOk(ctx);
    const nowAccessOk = isAccessConfigOk(next);
    const priorWarning = revocationWarningRef.current;
    setContextInternal(next);
    if (nowAccessOk) {
      if (priorWarning) {
        revocationWarningRef.current = null;
        if (sipWarningRef.current === priorWarning) setSipWarning(null);
      }
      if (
        registeredRef.current &&
        connectStateRef.current === 'connected' &&
        presenceRef.current.stopped
      ) {
        const p = presenceRef.current;
        p.stopped = false;
        queuePresenceInternal(
          sipEstablishedRef.current ? 'CONNECTED' : 'REGISTERED'
        );
      }
    } else if (
      wasAccessOk ||
      !priorWarning
    ) {
      const nowRevoked =
        next.assigned === false ||
        Boolean(next.assignment && next.assignment.is_active === false);
      const nowDisabled = Boolean(
        next.gateway && next.gateway.admin_enabled === false
      );
      const nowChannelDisabled = Boolean(
        next.channel && next.channel.is_active === false
      );
      if (nowRevoked || nowDisabled || nowChannelDisabled) {
        let message =
          'Your Voice Gateway access was revoked. Ask an administrator to restore your assignment.';
        if (nowRevoked) {
          message =
            'Your Voice Gateway assignment was revoked or disabled. Active calls, if any, will finish on the gateway while the browser waits for the final status.';
        } else if (nowDisabled) {
          message =
            'The assigned Voice Gateway was disabled by an administrator. Active calls, if any, will wait for the gateway final status.';
        } else if (nowChannelDisabled) {
          message =
            'The assigned Voice Gateway SIM channel was disabled by an administrator. Active calls, if any, will wait for the gateway final status.';
        }
        handleAccessRevokedInternal(message);
      } else {
        needsRefresh = true;
      }
    }
    if (
      event === 'softphone_offline' &&
      nowAccessOk &&
      registeredRef.current &&
      connectStateRef.current === 'connected' &&
      !presenceRef.current.stopped
    ) {
      // Another tab (or a throttled background heartbeat) may have been
      // marked offline by the server while this registered tab is alive.
      queuePresenceInternal(
        sipEstablishedRef.current ? 'CONNECTED' : 'REGISTERED'
      );
    }
    if (needsRefresh) {
      refreshContextInternal({ silent: true, force: true });
    } else if (event === 'heartbeat') {
      refreshContextInternal({
        silent: true,
        throttleMs: WS_HEARTBEAT_REFRESH_THROTTLE_MS
      });
    }
  }

  // ---------------------------------------------------------------------
  // Recovery / polling / clock tick
  // ---------------------------------------------------------------------
  function recoverFromServerInternal(options = {}) {
    if (!mountedRef.current) return;
    const force = Boolean(options?.force);
    const meta = contextMetaRef.current;
    const now = Date.now();
    if (!force && now - (meta.recoverAt || 0) < CONTEXT_RECOVERY_THROTTLE_MS) {
      return;
    }
    meta.recoverAt = now;
    refreshContextInternal({ silent: true, force: true });
    const live = getLiveSessionInternal();
    if (live) pollLiveSessionInternal(live.session_id);
    if (pendingIncomingRef.current) {
      if (bindPollRef.current) {
        triggerBindPollNowInternal();
      } else {
        const leg = currentLegRef.current;
        const legMeta = leg ? legMetaRef.current.get(leg) : null;
        if (
          leg &&
          legMeta &&
          legMeta.kind === 'inbound' &&
          !legMeta.sessionId &&
          !legMeta.endedHandled
        ) {
          startBindPollInternal(leg, legMeta);
        }
      }
    }
  }

  async function pollLiveSessionInternal(sessionId) {
    if (!mountedRef.current || !sessionId) return;
    if (livePollInFlightRef.current) return;
    const cur = sessionRef.current;
    if (!cur || cur.session_id !== sessionId || sessionIsTerminal(cur)) {
      return;
    }
    livePollInFlightRef.current = true;
    lastLivePollRef.current = Date.now();
    try {
      const res = await API.get(
        `/voice-gateway/me/sessions/${encodeURIComponent(sessionId)}`,
        { skipCache: true }
      );
      if (!mountedRef.current) return;
      const fresh = normalizeGatewaySession(res?.data?.session);
      if (!fresh) return;
      if (sessionRef.current?.session_id === sessionId) {
        applySessionInternal(fresh, { fromPoll: true });
      }
    } catch (err) {
      if (!mountedRef.current) return;
      const info = extractGatewayError(
        err,
        'Could not refresh the gateway call status.'
      );
      if (info.status === 403 || info.status === 404) {
        refreshContextInternal({ silent: true, force: true });
      }
    } finally {
      livePollInFlightRef.current = false;
    }
  }

  function tickInternal() {
    if (!mountedRef.current) return;
    const live = getLiveSessionInternal();
    if (live || sessionRef.current || pendingIncomingRef.current || sipEstablishedRef.current) {
      setNowTick(Date.now());
    }
    if (sipEstablishedRef.current) evidenceTickInternal();
    if (
      live &&
      !livePollInFlightRef.current &&
      Date.now() - lastLivePollRef.current >= LIVE_POLL_MS
    ) {
      pollLiveSessionInternal(live.session_id);
    }
  }

  // ---------------------------------------------------------------------
  // Lifecycle
  // ---------------------------------------------------------------------
  useEffect(() => {
    if (typeof window === 'undefined' || typeof document === 'undefined') {
      return undefined;
    }
    mountedRef.current = true;
    const media = mediaRef.current;
    if (!media.audioEl) {
      const audioEl = document.createElement('audio');
      audioEl.setAttribute('autoplay', '');
      audioEl.setAttribute('playsinline', '');
      audioEl.setAttribute('aria-hidden', 'true');
      audioEl.dataset.wacrmVoiceGateway = 'true';
      audioEl.style.display = 'none';
      document.body.appendChild(audioEl);
      media.audioEl = audioEl;
    }
    const support = detectBrowserAudioSupport();
    audioSupportedRef.current = support;
    setAudioSupported(support);
    if (presenceRef.current.onlineReported) {
      presenceRef.current.onlineReported = false;
    }
    fnRef.current.refreshContextInternal({ silent: false, force: true });

    const mediaDevices =
      typeof navigator !== 'undefined' ? navigator.mediaDevices : null;
    const handleDeviceChange = () => {
      if (!mountedRef.current) return;
      if (
        devicesLoadedRef.current ||
        connectStateRef.current === 'connected' ||
        devicesRef.current.microphones?.length ||
        devicesRef.current.speakers?.length
      ) {
        fnRef.current.refreshDevicesInternal();
      }
    };
    const handleAppResume = (requireReport) => {
      if (!mountedRef.current) return;
      if (devicesLoadedRef.current) fnRef.current.refreshDevicesInternal();
      fnRef.current.recoverFromServerInternal();
      const sip = sipRef.current;
      const presence = presenceRef.current;
      if (
        sip.registered &&
        connectStateRef.current === 'connected' &&
        isAccessConfigOk(contextRef.current) &&
        !revocationWarningRef.current &&
        (requireReport || !presence.onlineReported || presence.stopped)
      ) {
        presence.stopped = false;
        queuePresenceInternal(
          sipEstablishedRef.current ? 'CONNECTED' : 'REGISTERED'
        );
      }
      if (pendingIncomingRef.current) triggerBindPollNowInternal();
      const live = getLiveSessionInternal();
      if (live) pollLiveSessionInternal(live.session_id);
      setNowTick(Date.now());
    };
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') handleAppResume(true);
    };
    const handleFocus = () => {
      handleAppResume(false);
    };
    const handlePageShow = () => {
      handleAppResume(true);
    };
    const handlePageHide = () => {
      if (!mountedRef.current) return;
      const p = presenceRef.current;
      if (p.onlineReported && canReportPresenceInternal()) {
        stopPresenceWithOfflineInternal(
          'DISCONNECTED',
          'Browser page was closed or navigated away.',
          true
        );
      } else {
        invalidatePresenceStateInternal();
        p.stopped = true;
      }
    };
    if (mediaDevices && typeof mediaDevices.addEventListener === 'function') {
      try {
        mediaDevices.addEventListener('devicechange', handleDeviceChange);
      } catch {
        // Device change events are optional.
      }
    }
    document.addEventListener('visibilitychange', handleVisibilityChange);
    window.addEventListener('focus', handleFocus);
    window.addEventListener('pageshow', handlePageShow);
    window.addEventListener('pagehide', handlePageHide);
    const intervalId = window.setInterval(() => {
      fnRef.current.tickInternal();
    }, 1000);

    return () => {
      window.clearInterval(intervalId);
      if (mediaDevices && typeof mediaDevices.removeEventListener === 'function') {
        try {
          mediaDevices.removeEventListener(
            'devicechange',
            handleDeviceChange
          );
        } catch {
          // Ignore listener cleanup failures.
        }
      }
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      window.removeEventListener('focus', handleFocus);
      window.removeEventListener('pageshow', handlePageShow);
      window.removeEventListener('pagehide', handlePageHide);
      const p = presenceRef.current;
      const hadOnline = p.onlineReported && canReportPresenceInternal();
      mountedRef.current = false;
      if (hadOnline) {
        stopPresenceWithOfflineInternal(
          'DISCONNECTED',
          'Browser softphone closed.',
          true
        );
      } else {
        invalidatePresenceStateInternal();
        p.stopped = true;
      }
      teardownSipInternal({
        nextState: 'disconnected',
        skipPresence: true
      });
      closeAllNotificationsInternal();
      timersRef.current.forEach((id) => {
        try {
          window.clearTimeout(id);
        } catch {
          // Ignore timer cleanup failures.
        }
      });
      timersRef.current.clear();
      autoDismissTimersRef.current.clear();
      const audioEl = mediaRef.current.audioEl;
      if (audioEl) {
        try {
          audioEl.pause();
        } catch {
          // Ignore pause failures during unmount.
        }
        try {
          audioEl.srcObject = null;
        } catch {
          // Ignore srcObject reset failures during unmount.
        }
        try {
          if (audioEl.parentNode) audioEl.parentNode.removeChild(audioEl);
        } catch {
          // Ignore DOM removal failures during unmount.
        }
      }
      mediaRef.current.audioEl = null;
      mediaRef.current.constraints = buildAudioConstraints('');
      livePollInFlightRef.current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Stable public action wrappers (all state is read through refs).
  const connect = useCallback(() => fnRef.current.connectInternal(), []);
  const disconnect = useCallback(
    () => fnRef.current.disconnectInternal(),
    []
  );
  const reconnect = useCallback(() => fnRef.current.reconnectInternal(), []);
  const refreshContext = useCallback(
    () => fnRef.current.refreshContextInternal({ silent: false, force: true }),
    []
  );
  const refreshDevices = useCallback(
    () => fnRef.current.refreshDevicesInternal(),
    []
  );
  const applyVoiceCallStatus = useCallback(
    (raw) => fnRef.current.applyVoiceCallStatusInternal(raw),
    []
  );
  const applyVoiceGatewayStatus = useCallback(
    (message) => fnRef.current.applyVoiceGatewayStatusInternal(message),
    []
  );
  const recoverFromServer = useCallback(
    (options) => fnRef.current.recoverFromServerInternal(options),
    []
  );
  const startOutboundCall = useCallback(
    (args) => fnRef.current.startOutboundCallInternal(args),
    []
  );
  const cancelCall = useCallback(
    () => fnRef.current.cancelCallInternal(),
    []
  );
  const endCall = useCallback(() => fnRef.current.endCallInternal(), []);
  const answerIncoming = useCallback(
    () => fnRef.current.answerIncomingInternal(),
    []
  );
  const rejectIncoming = useCallback(
    () => fnRef.current.rejectIncomingInternal(),
    []
  );
  const toggleMute = useCallback(
    () => fnRef.current.toggleMuteInternal(),
    []
  );
  const toggleHold = useCallback(
    () => fnRef.current.toggleHoldInternal(),
    []
  );
  const sendDtmf = useCallback(
    (tone) => fnRef.current.sendDtmfInternal(tone),
    []
  );
  const dismissSession = useCallback(
    (id) => fnRef.current.dismissSessionInternal(id),
    []
  );
  const selectMicDeviceId = useCallback(
    (id) => fnRef.current.selectMicDeviceIdInternal(id),
    []
  );
  const selectSpeakerDeviceId = useCallback(
    (id) => fnRef.current.selectSpeakerDeviceIdInternal(id),
    []
  );
  const requestNotifications = useCallback(
    () => fnRef.current.requestNotificationsInternal(),
    []
  );
  const enableAudioPlayback = useCallback(
    () => fnRef.current.enableAudioPlaybackInternal(),
    []
  );
  const pollLiveSession = useCallback(
    (id) => fnRef.current.pollLiveSessionInternal(id),
    []
  );

  fnRef.current = {
    refreshContextInternal,
    applyContextDataInternal,
    applySessionInternal,
    queuePresenceInternal,
    scheduleHeartbeatInternal,
    stopPresenceInternal,
    stopPresenceWithOfflineInternal,
    handleAccessRevokedInternal,
    teardownSipInternal,
    recoverFromServerInternal,
    pollLiveSessionInternal,
    triggerBindPollNowInternal,
    startBindPollInternal,
    tickInternal,
    refreshDevicesInternal,
    handleCallCreatedInternal,
    handleCallReceivedInternal,
    handleCallAnsweredInternal,
    handleCallHangupInternal,
    handleCallHoldInternal,
    handleRegisteredInternal,
    handleUnregisteredInternal,
    handleServerConnectInternal,
    handleServerDisconnectInternal,
    connectInternal,
    disconnectInternal,
    reconnectInternal,
    startOutboundCallInternal,
    cancelCallInternal,
    endCallInternal,
    answerIncomingInternal,
    rejectIncomingInternal,
    toggleMuteInternal,
    toggleHoldInternal,
    sendDtmfInternal,
    dismissSessionInternal,
    selectMicDeviceIdInternal,
    selectSpeakerDeviceIdInternal,
    requestNotificationsInternal,
    enableAudioPlaybackInternal,
    applyVoiceCallStatusInternal,
    applyVoiceGatewayStatusInternal
  };

  // ---------------------------------------------------------------------
  // Derived view state / gating
  // ---------------------------------------------------------------------
  const activeSession =
    session && !sessionIsTerminal(session) ? session : null;
  const terminalSession =
    session && sessionIsTerminal(session) ? session : null;
  const liveSession = getLiveSessionInternal();
  const currentLeg = currentLegRef.current;
  const currentLegMeta = currentLeg
    ? legMetaRef.current.get(currentLeg)
    : null;
  const activeLegAttached = Boolean(
    activeSession &&
      currentLeg &&
      currentLegMeta &&
      currentLegMeta.sessionId === activeSession.session_id &&
      !currentLegMeta.endedHandled &&
      sipRef.current.user &&
      sipRef.current.user.session === currentLeg
  );
  const incomingLeg = Boolean(
    currentLeg &&
      currentLegMeta &&
      currentLegMeta.kind === 'inbound' &&
      !currentLegMeta.endedHandled &&
      !currentLegMeta.declined &&
      sipRef.current.user?.session === currentLeg
  );
  const busy = Boolean(
    liveSession ||
      pendingIncoming ||
      sipEstablished ||
      (context?.active_session &&
        !sessionIsTerminal(context.active_session))
  );
  const structuralCheck = evaluateStructuralConfig(context);
  const connectCheck = evaluateConnectConfig(context);
  const gatewayReady = Boolean(context?.gateway_ready);
  const softphoneOnline = Boolean(context?.softphone_online);
  const eligible = Boolean(context?.eligible);
  const hasCurrentContext = Boolean(context);
  const contextFailureCode = !structuralCheck.ok
    ? structuralCheck.code
    : context?.failure_code || null;
  const contextFailureMessage = !structuralCheck.ok
    ? structuralCheck.message
    : context?.failure_message || null;
  const contextGuidance = contextFailureCode
    ? GATEWAY_FAILURE_GUIDANCE[contextFailureCode] || null
    : null;

  let connectBlockReason = null;
  if (!hasCurrentContext) {
    connectBlockReason = contextLoading
      ? 'Checking your Voice Gateway access and SIP setup…'
      : 'Voice Gateway access has not been checked yet. Refresh the panel.';
  } else if (!connectCheck.ok) {
    connectBlockReason = connectCheck.message;
  } else if (!audioSupported) {
    connectBlockReason =
      'This browser does not support WebRTC audio. Use a current Chrome, Edge, Firefox or Safari over HTTPS.';
  } else if (liveNowBusy({ activeSession, pendingIncoming })) {
    connectBlockReason =
      'A gateway call is active. Finish it before reconnecting the softphone.';
  }
  const canConnect = Boolean(
    hasCurrentContext &&
      connectCheck.ok &&
      audioSupported &&
      !registered &&
      connectState !== 'connecting' &&
      !busy
  );
  const canReconnect = Boolean(
    hasCurrentContext &&
      connectCheck.ok &&
      !registered &&
      connectState !== 'connecting' &&
      !busy
  );

  let startBlockedReason = null;
  if (!hasCurrentContext) {
    startBlockedReason = contextLoading
      ? 'Loading Voice Gateway availability…'
      : 'Voice Gateway availability is unknown. Refresh and try again.';
  } else if (!structuralCheck.ok) {
    startBlockedReason =
      context?.failure_message || structuralCheck.message;
  } else if (busy) {
    startBlockedReason =
      'Another gateway call is already active for your account. Finish it before starting a new call.';
  } else if (!registered || connectState !== 'connected') {
    startBlockedReason =
      'Connect the browser softphone before starting a Voice Gateway call.';
  } else if (!presenceOk || !presenceRef.current.onlineReported) {
    startBlockedReason =
      'Waiting for the server to confirm your browser softphone is online.';
  } else if (startingCall) {
    startBlockedReason = 'Starting the gateway call…';
  } else if (context?.failure_code) {
    startBlockedReason =
      context.failure_message ||
      GATEWAY_FAILURE_GUIDANCE[context.failure_code] ||
      'Voice Gateway calling is not available right now.';
  }
  const canStartCall = Boolean(
    hasCurrentContext &&
      structuralCheck.ok &&
      registered &&
      connectState === 'connected' &&
      presenceOk &&
      presenceRef.current.onlineReported &&
      !busy &&
      !startingCall &&
      !startBlockedReason
  );
  const canDisconnect = Boolean(
    !busy &&
      (registered ||
        connectState === 'connected' ||
        connectState === 'reconnecting' ||
        connectState === 'error' ||
        connectState === 'connecting')
  );

  const canCancel = Boolean(
    activeSession &&
      activeSession.status === 'CREATED' &&
      activeSession.can_cancel !== false &&
      !activeSession.gateway_confirmed &&
      !activeSession.gateway_confirmed_at &&
      !cancelling &&
      !ending &&
      !endRequested
  );
  const canEnd = Boolean(
    activeSession &&
      (activeSession.status === 'RINGING' ||
        activeSession.status === 'CONNECTED') &&
      activeSession.can_end_call !== false &&
      !ending &&
      !endRequested
  );
  const canAnswer = Boolean(
    !answering &&
      !rejecting &&
      !sipEstablished &&
      incomingLeg &&
      ((activeSession &&
        activeSession.direction === 'INBOUND' &&
        activeSession.status === 'RINGING' &&
        activeSession.can_answer_call !== false &&
        activeLegAttached) ||
        (pendingIncoming && !activeSession))
  );
  const canReject = Boolean(
    !rejecting &&
      incomingLeg &&
      ((activeSession &&
        activeSession.direction === 'INBOUND' &&
        activeSession.status === 'RINGING' &&
        activeSession.can_reject_call !== false &&
        (activeLegAttached || !activeSession.session_id)) ||
        (pendingIncoming && !activeSession))
  );
  const canMute = Boolean(
    sipEstablished && activeSession && activeLegAttached && !endRequested
  );
  const canHold = Boolean(
    sipEstablished &&
      activeSession &&
      activeLegAttached &&
      !holding &&
      !endRequested &&
      registered &&
      connectState === 'connected'
  );
  const canDtmf = Boolean(
    sipEstablished &&
      activeSession &&
      activeLegAttached &&
      !dtmfSending &&
      !endRequested &&
      registered &&
      connectState === 'connected' &&
      !held
  );

  const statusMeta = session
    ? VOICE_GATEWAY_STATUS_META[session.status] || null
    : null;
  let sessionGuidance = null;
  const guidanceSession = activeSession || terminalSession;
  if (guidanceSession) {
    if (
      guidanceSession.failure_code &&
      GATEWAY_FAILURE_GUIDANCE[guidanceSession.failure_code]
    ) {
      sessionGuidance =
        GATEWAY_FAILURE_GUIDANCE[guidanceSession.failure_code];
    } else if (guidanceSession.is_terminal) {
      if (guidanceSession.status === 'ENDED') {
        sessionGuidance = GATEWAY_FAILURE_GUIDANCE.CALL_ENDED;
      } else if (guidanceSession.status === 'FAILED') {
        sessionGuidance = GATEWAY_FAILURE_GUIDANCE.CALL_FAILED;
      } else if (guidanceSession.status === 'CANCELLED') {
        sessionGuidance = GATEWAY_FAILURE_GUIDANCE.CANCELLED_BY_USER;
      }
    }
  }

  return {
    // Raw state
    context,
    contextLoading,
    contextError,
    connectState,
    connectError,
    registered,
    presenceOk,
    presenceError,
    sipWarning,
    audioSupported,
    session,
    pendingIncoming,
    startingCall,
    cancelling,
    ending,
    answering,
    rejecting,
    holding,
    dtmfSending,
    sipEstablished,
    endRequested,
    muted,
    held,
    actionError,
    actionMessage,
    audioBlocked,
    audioEvidence,
    audioStatus,
    peerConnectionState,
    iceConnectionState,
    devices,
    devicesLoaded,
    devicesError,
    micDeviceId,
    speakerDeviceId,
    speakerSelectionSupported: isSpeakerSelectionSupportedInternal(),
    notificationPermission,
    nowTick,
    // Derived
    activeSession,
    terminalSession,
    statusMeta,
    gatewayReady,
    softphoneOnline,
    eligible,
    busy,
    liveNow: Boolean(activeSession || pendingIncoming),
    activeLegAttached,
    incomingLeg,
    canConnect,
    canReconnect,
    connectBlockReason,
    canDisconnect,
    canStartCall,
    startBlockedReason,
    canCancel,
    canEnd,
    canAnswer,
    canReject,
    canMute,
    canHold,
    canDtmf,
    contextFailureCode,
    contextFailureMessage,
    contextGuidance,
    sessionGuidance,
    // Actions
    connect,
    disconnect,
    reconnect,
    refreshContext,
    refreshDevices,
    applyVoiceCallStatus,
    applyVoiceGatewayStatus,
    recoverFromServer,
    pollLiveSession,
    startOutboundCall,
    cancelCall,
    endCall,
    answerIncoming,
    rejectIncoming,
    toggleMute,
    toggleHold,
    sendDtmf,
    dismissSession,
    selectMicDeviceId,
    selectSpeakerDeviceId,
    requestNotifications,
    enableAudioPlayback
  };
}

// Helper declared outside the hook so the derived gating stays readable.
function liveNowBusy({ activeSession, pendingIncoming }) {
  return Boolean(activeSession || pendingIncoming);
}
