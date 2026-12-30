import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  AlertCircle,
  ArrowLeft,
  Bell,
  Calendar,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  FileText,
  Headphones,
  Loader2,
  Minus,
  PhoneCall,
  PhoneForwarded,
  PhoneOff,
  RefreshCw,
  Save,
  Smartphone,
  User,
  Users,
  X
} from 'lucide-react';
import API from '../../services/api';
import {
  dialViaDooctiDirect,
  getDooctiReadiness,
  registerCallMethodChooser,
  registerMobileDialOpener,
  subscribeDialRegistry
} from '../../utils/dialHandlerRegistry';
import { useVoiceGatewaySoftphone } from './useVoiceGatewaySoftphone';
import VoiceGatewayPanel from './VoiceGatewayPanel';
import useDraggablePosition from './useDraggablePosition';
import './MobileSimCallWidget.css';

const TERMINAL_STATUSES = new Set([
  'CALL_ENDED',
  'CALL_FAILED',
  'DEVICE_OFFLINE',
  'REQUEST_EXPIRED',
  'CANCELLED'
]);

const STATUS_META = {
  SENDING: {
    label: 'Sending call request',
    tone: 'is-pending',
    description: 'Sending the call request securely to your registered Android device.'
  },
  REQUEST_RECEIVED: {
    label: 'Request received',
    tone: 'is-pending',
    description: 'Your Android phone received the request and is checking permissions and the Office SIM.'
  },
  WAITING_CONFIRMATION: {
    label: 'Waiting for mobile confirmation',
    tone: 'is-pending',
    description: 'Android requires confirmation. Tap the call notification on the phone to start dialling.'
  },
  DIALLING: {
    label: 'Dialling',
    tone: 'is-dialing',
    description: 'Your phone is dialling the customer through the Office SIM. Connection is not confirmed yet.'
  },
  CONNECTED: {
    label: 'Call connected',
    tone: 'is-connected',
    description: 'Android confirmed the call is connected. Duration is measured from the confirmed connect time.'
  },
  CALL_ENDED: {
    label: 'Call ended',
    tone: 'is-ended',
    description: 'The call has ended and the result was confirmed by Android.'
  },
  CALL_FAILED: {
    label: 'Call failed',
    tone: 'is-error',
    description: 'The call could not be completed. See the details below.'
  },
  DEVICE_OFFLINE: {
    label: 'Device offline',
    tone: 'is-error',
    description: 'The registered Android device is offline or could not be reached. No call was placed.'
  },
  REQUEST_EXPIRED: {
    label: 'Request expired',
    tone: 'is-error',
    description: 'The request expired before the phone confirmed dialling. No call was placed.'
  },
  CANCELLED: {
    label: 'Call cancelled',
    tone: 'is-ended',
    description: 'The pending call request was cancelled before dialling.'
  }
};

const DEVICE_TERMINAL_STATUSES = new Set(['CALL_ENDED', 'CALL_FAILED']);

const DEVICE_STATUS_META = {
  RINGING: {
    label: 'Incoming call',
    tone: 'is-pending',
    description: 'Your Android phone is ringing. Answer it on the phone, or use Attend below when available.'
  },
  DIALLING: {
    label: 'Dialling on mobile',
    tone: 'is-dialing',
    description: 'Your Android phone is dialling. Connection is not confirmed yet.'
  },
  OFFHOOK: {
    label: 'Call in progress',
    tone: 'is-dialing',
    description: 'The call is active on your Android phone. Connected state is not confirmed until the call ends and Android Call Log evidence is available.'
  },
  IN_CALL: {
    label: 'In call',
    tone: 'is-dialing',
    description: 'The call is active on your Android phone. Elapsed time is measured from the off-hook time; connected state is confirmed only from Call Log after the call ends.'
  },
  CALL_ENDED: {
    label: 'Call ended',
    tone: 'is-ended',
    description: 'The call ended on your Android phone.'
  },
  CALL_FAILED: {
    label: 'Call failed',
    tone: 'is-error',
    description: 'The call could not be completed on your Android phone. See the details below.'
  }
};

const DEVICE_ORIGIN_LABELS = {
  DEVICE_INCOMING: 'Incoming mobile call',
  DEVICE_OUTGOING: 'Dialled on mobile',
  MOBILE_APP: 'Mobile app call'
};

const DEVICE_DIRECTION_LABELS = {
  INCOMING: 'Incoming',
  OUTGOING: 'Outgoing',
  UNKNOWN: 'Unknown'
};

const SIM_MATCH_META = {
  VERIFIED: {
    label: 'Office SIM verified',
    tone: 'is-ok',
    description: 'The SIM reported by Android matches the verified Office SIM.'
  },
  NOT_OFFICE_SIM: {
    label: 'Not the Office SIM',
    tone: 'is-warn',
    description: 'The SIM reported by Android does not match the configured Office SIM.'
  },
  OFFICE_SIM_NOT_CONFIGURED: {
    label: 'No Office SIM configured',
    tone: 'is-warn',
    description: 'No Office SIM mapping is configured for this employee.'
  },
  OFFICE_SIM_UNVERIFIED: {
    label: 'Office SIM not verified',
    tone: 'is-warn',
    description: 'The employee Office SIM mapping has not been verified.'
  },
  UNKNOWN: {
    label: 'SIM not reported',
    tone: '',
    description: 'Android did not report a SIM identifier for this call.'
  }
};

const isDeviceCallTerminalStatus = (status) =>
  DEVICE_TERMINAL_STATUSES.has(String(status || '').toUpperCase());

const isDeviceCallTerminal = (call) =>
  Boolean(call?.is_terminal) ||
  isDeviceCallTerminalStatus(call?.status);

const hasDeviceAnswerRequested = (call) =>
  Boolean(call?.answer_requested || call?.answer_requested_at);

const deviceCallTimestamp = (call) =>
  Math.max(
    parseServerTs(call?.last_event_at),
    parseServerTs(call?.updated_at),
    parseServerTs(call?.answer_requested_at),
    parseServerTs(call?.created_at)
  );

const mergeDeviceCallFields = (prev, incoming) => {
  const merged = { ...prev, ...incoming };
  // answer_requested is monotonic: a late-arriving older snapshot must never
  // make the web forget that Android was already asked to answer.
  if (hasDeviceAnswerRequested(prev) && !hasDeviceAnswerRequested(incoming)) {
    merged.answer_requested = true;
    merged.answer_requested_at =
      prev.answer_requested_at || incoming.answer_requested_at || null;
  }
  return merged;
};

const normalizeDeviceCall = (incoming) => {
  if (!incoming || !incoming.session_id) return null;
  const status = String(incoming.status || '').toUpperCase();
  return { ...incoming, status };
};

const mergeDeviceCall = (prev, incoming) => {
  if (!incoming || !incoming.session_id) return prev;
  if (!prev) return incoming;
  if (prev.session_id !== incoming.session_id) return prev;
  if (isDeviceCallTerminal(prev) && !isDeviceCallTerminal(incoming)) return prev;
  const prevTs = deviceCallTimestamp(prev);
  const incomingTs = deviceCallTimestamp(incoming);
  if (incomingTs && prevTs && incomingTs < prevTs) return prev;
  const prevHistory = Array.isArray(prev.status_history)
    ? prev.status_history.length
    : 0;
  const incomingHistory = Array.isArray(incoming.status_history)
    ? incoming.status_history.length
    : 0;
  if (incomingHistory < prevHistory && incomingTs <= prevTs) return prev;
  if (
    incomingTs &&
    prevTs &&
    incomingTs === prevTs &&
    incomingHistory <= prevHistory
  ) {
    // Equal server timestamps occur for metadata-only updates (for example
    // answer_requested_at) and for duplicate recovery/poll snapshots. Merge
    // meaningful changes and keep the previous object for identical polls so
    // effects do not re-run on every poll.
    const answerAdvanced =
      hasDeviceAnswerRequested(incoming) &&
      !hasDeviceAnswerRequested(prev);
    const capabilityChanged =
      Boolean(incoming.can_answer_call) !== Boolean(prev.can_answer_call);
    const statusChanged =
      String(incoming.status || '').toUpperCase() !==
      String(prev.status || '').toUpperCase();
    if (!answerAdvanced && !capabilityChanged && !statusChanged) {
      return prev;
    }
    if (statusChanged && !answerAdvanced && !capabilityChanged) {
      // Never regress live status on an equal-timestamp duplicate.
      const rank = {
        RINGING: 1,
        DIALLING: 2,
        OFFHOOK: 3,
        IN_CALL: 4,
        CALL_ENDED: 5,
        CALL_FAILED: 5
      };
      const prevRank = rank[String(prev.status || '').toUpperCase()] || 0;
      const incomingRank = rank[String(incoming.status || '').toUpperCase()] || 0;
      if (incomingRank < prevRank) return prev;
    }
  }
  return mergeDeviceCallFields(prev, incoming);
};

const DEVICE_NOTIFICATION_TAG_PREFIX = 'wacrm-device-call-';
const DEVICE_NOTIFICATION_CLICK_MESSAGE =
  'MOBILE_DEVICE_CALL_NOTIFICATION_CLICK';

const deviceCallNotificationTag = (sessionId) =>
  `${DEVICE_NOTIFICATION_TAG_PREFIX}${sessionId}`;

const getBrowserNotificationPermission = () => {
  try {
    if (typeof window === 'undefined' || !('Notification' in window)) {
      return 'unsupported';
    }
    return Notification.permission || 'default';
  } catch {
    return 'unsupported';
  }
};

const describeDeviceCallSim = (call) => {
  const info = call?.office_sim || {};
  const label = call?.sim_label || info.display_name || info.carrier_name || '';
  const slot = call?.sim_slot ?? info.sim_slot;
  const phoneNumber =
    call?.sim_phone_number || info.phone_number || '';
  const parts = [];
  if (label) parts.push(label);
  if (slot !== null && slot !== undefined && slot !== '') {
    parts.push(`SIM slot ${slot}`);
  }
  if (phoneNumber) parts.push(phoneNumber);
  return parts.join(' · ') || 'SIM not reported';
};

const FAILURE_GUIDANCE = {
  INVALID_PHONE:
    'Enter a valid customer phone number (7 to 15 digits, with optional +, spaces, hyphens or brackets).',
  NO_REGISTERED_DEVICE:
    'Open WA Plus CRM on your Android phone, sign in, accept the remote-calling consent prompt and allow the requested permissions.',
  DEVICE_REVOKED:
    'Your phone was unregistered or revoked (for example after logout). Sign in again on the mobile app and enable Remote Calling.',
  CONSENT_REQUIRED:
    'Open the mobile app, go to Settings → Remote Calling and accept the employee consent prompt.',
  FCM_TOKEN_MISSING:
    'Open the mobile app with internet access and allow notifications so it can register for push messages.',
  PUSH_DISABLED:
    'Enable CRM notifications for the mobile app in Android settings and set battery usage to Unrestricted.',
  DEVICE_OFFLINE:
    'Open the mobile app and check the phone’s internet connection. The device must check in within the last 2 minutes.',
  DEVICE_BUSY:
    'The phone is already on a call or another remote call request is active. Finish or cancel it before trying again.',
  OFFICE_SIM_NOT_CONFIGURED:
    'Select and verify your Office SIM in the mobile app (Office SIM settings) before using Call via Mobile SIM.',
  OFFICE_SIM_UNVERIFIED:
    'Open the mobile app and verify the configured Office SIM again.',
  OFFICE_SIM_UNAVAILABLE:
    'Insert and enable the registered Office SIM in the phone. The call was blocked and was not placed.',
  OFFICE_SIM_MISMATCH:
    'The selected SIM is not the configured Office SIM. Re-verify the Office SIM in the mobile app — the call was blocked.',
  OFFICE_SIM_CHANGED:
    'The Office SIM configuration changed after this request was created. Start a new call request.',
  PERMISSION_DENIED:
    'Allow Phone, Phone state/SIM, Call log and Notifications permissions for the mobile app, then try again.',
  FCM_NOT_CONFIGURED:
    'Firebase Cloud Messaging is not configured on the server. Ask your administrator to add the Firebase service account credentials.',
  FCM_TOKEN_INVALID:
    'The phone’s push token expired. Open the mobile app, sign in again and allow notifications, then retry.',
  FCM_SEND_FAILED:
    'The server could not reach Firebase Cloud Messaging. Check the server’s internet connection and try again.',
  REQUEST_EXPIRED:
    'The request expired before the phone confirmed dialling. No call was placed. Start a new request.',
  CANCELLED_BY_EMPLOYEE:
    'The pending request was cancelled from the web. No call was placed.',
  CANCELLED_ON_DEVICE:
    'The request was declined or cancelled on the phone. No call was placed.',
  DIAL_AUTHORIZATION_FAILED:
    'The phone could not confirm authorization with the server, so it did not dial. Check connectivity and start a new request.',
  DIAL_START_FAILED:
    'Android could not start the call through the Office SIM. Unlock the phone, check call permissions and try again.',
  CALL_FAILED_ON_DEVICE:
    'The call could not be completed on the phone. Check the number, network signal and Office SIM.',
  CALL_LOG_UNAVAILABLE:
    'Android could not confirm a connected call from the call log, so the call was recorded as failed. No connected duration was confirmed.',
  CALL_LOG_CONFLICT:
    'A conflicting device call log entry was found, so the call result could not be confirmed.',
  CALL_IN_PROGRESS:
    'The phone is already tracking another call. Finish it and try again.',
  INVALID_NUMBER:
    'The phone rejected the customer number as invalid. Check the number and try again.',
  BACKGROUND_RESTRICTED:
    'Android blocked background delivery. Set the mobile app’s battery usage to Unrestricted and allow background activity/autostart.',
  SESSION_EXPIRED:
    'The Android phone stopped sending live updates, so this live call session expired. Check the phone and the synced Call Logs for the final result.',
  DEVICE_IDLE:
    'The phone is no longer on a call, but the final call result did not reach the CRM. The live session was closed; check the synced Call Logs for the final result.',
  SUPERSEDED:
    'Another call started on the phone before this live call session finished, so this live session was closed. Check the synced Call Logs for the final result.'
};

const isTerminalStatus = (status) =>
  TERMINAL_STATUSES.has(String(status || '').toUpperCase());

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

const formatServerTime = (value) => {
  const parsed = parseServerDate(value);
  if (!parsed) return '';
  return parsed.toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit'
  });
};

const formatDuration = (seconds) => {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
  }
  return `${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
};

const extractApiError = (err, fallback) => {
  if (!err) return fallback;
  if (!err.response) {
    return 'No network connection to the CRM server. Check your internet connection and try again.';
  }
  const data = err.response.data;
  const detail = data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === 'string') return item;
        return item?.msg || item?.message || '';
      })
      .filter(Boolean);
    if (messages.length > 0) return messages.join(' ');
  }
  if (detail && typeof detail === 'object' && typeof detail.message === 'string') {
    return detail.message;
  }
  if (typeof data?.message === 'string' && data.message.trim()) return data.message;
  return err.message || fallback;
};

const normalizeId = (value) => {
  if (value === null || value === undefined || value === '') return null;
  const num = Number(value);
  return Number.isInteger(num) && num > 0 ? num : null;
};

const buildCustomerParams = (phone, contact) => {
  const c = contact || {};
  const params = {};
  const leadId = normalizeId(c.lead_id ?? c.leadId ?? c.id);
  const pocId = normalizeId(c.customer_poc_id ?? c.poc_id ?? c.pocId);
  const phoneValue = String(phone || c.phone || c.customer_phone || '').trim();
  if (leadId) params.lead_id = leadId;
  if (pocId) params.customer_poc_id = pocId;
  if (phoneValue) params.customer_phone = phoneValue;
  return params;
};

const getContactDisplayName = (contact, fallbackPhone) => {
  const c = contact || {};
  return (
    c.name ||
    c.customer_name ||
    c.lead_name ||
    c.poc_name ||
    fallbackPhone ||
    'Customer'
  );
};

const getCallInitials = (name, phone) => {
  const cleanName = String(name || '').trim();
  const source = cleanName || String(phone || '').trim();
  if (!source) return '?';
  const words = source.split(/\s+/).filter(Boolean);
  if (words.length >= 2) {
    return `${words[0][0] || ''}${words[1][0] || ''}`.toUpperCase();
  }
  const alphanumeric = source.replace(/[^A-Za-z0-9]/g, '');
  if (!alphanumeric) return '#';
  return alphanumeric.slice(0, 2).toUpperCase();
};

const newRequestId = () => {
  let randomPart;
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      randomPart = crypto.randomUUID();
    }
  } catch {
    randomPart = null;
  }
  if (!randomPart) {
    randomPart = `${Date.now()}_${Math.random().toString(36).slice(2, 12)}`;
  }
  const safe = String(randomPart).replace(/[^a-zA-Z0-9_-]/g, '');
  return `web_${safe}`.slice(0, 80);
};

const buildRequestPayload = (requestId, phone, contact, context) => {
  const c = contact || {};
  const params = buildCustomerParams(phone, c);
  const body = { request_id: requestId };
  const customerPhone = String(
    context?.customer_phone || params.customer_phone || ''
  ).trim();
  if (customerPhone) body.customer_phone = customerPhone;
  if (context?.lead_id ?? params.lead_id) {
    body.lead_id = context?.lead_id ?? params.lead_id;
  }
  if (context?.customer_poc_id ?? params.customer_poc_id) {
    body.customer_poc_id = context?.customer_poc_id ?? params.customer_poc_id;
  }
  if (!body.lead_id && !body.customer_poc_id) {
    const name = c.name || c.customer_name || c.lead_name;
    if (name) body.customer_name = String(name).slice(0, 180);
  }
  if (context?.device?.device_id) {
    body.device_id = context.device.device_id;
  }
  return body;
};

const mergeRequest = (prev, incoming) => {
  if (!incoming || !incoming.request_id) return prev;
  if (!prev) return incoming;
  if (prev.request_id !== incoming.request_id) return prev;
  const prevTs = parseServerTs(prev.updated_at || prev.created_at);
  const incomingTs = parseServerTs(incoming.updated_at || incoming.created_at);
  if (incomingTs && prevTs && incomingTs < prevTs) return prev;
  const prevHistory = Array.isArray(prev.status_history)
    ? prev.status_history.length
    : 0;
  const incomingHistory = Array.isArray(incoming.status_history)
    ? incoming.status_history.length
    : 0;
  if (incomingHistory < prevHistory && incomingTs <= prevTs) return prev;
  return { ...prev, ...incoming };
};

const describeSim = (sim, overrides = {}) => {
  const info = sim || {};
  const label =
    overrides.label || info.display_name || info.carrier_name || '';
  const hasOverrideSlot =
    overrides.slot !== undefined && overrides.slot !== null && overrides.slot !== '';
  const slot = hasOverrideSlot ? overrides.slot : info.sim_slot;
  const phoneNumber = overrides.phoneNumber || info.phone_number || '';
  const parts = [];
  if (label) parts.push(label);
  if (slot !== null && slot !== undefined && slot !== '') {
    parts.push(`SIM slot ${slot}`);
  }
  if (phoneNumber) parts.push(phoneNumber);
  return parts.join(' · ') || 'Office SIM';
};

const DetailRow = ({ label, value, sub, badge, badgeTone }) => {
  const valueText = String(value ?? '').trim();
  const subText = String(sub ?? '').trim();
  const showSub = subText !== '' && subText !== valueText;

  return (
    <div className="msc-detail-row">
      <span className="msc-detail-label">{label}</span>
      <span className="msc-detail-value">
        <span className="msc-detail-main">
          {badge ? (
            <span className={`msc-mini-badge ${badgeTone || ''}`}>{badge}</span>
          ) : null}
          <span>{value}</span>
        </span>
        {showSub ? <span className="msc-detail-sub">{sub}</span> : null}
      </span>
    </div>
  );
};

const MobileSimCallWidget = () => {
  const navigate = useNavigate();
  const gateway = useVoiceGatewaySoftphone();

  // Let the user drag the floating Mobile SIM Dialer pill / window anywhere on
  // screen; position is remembered across page reloads.
  const {
    rootRef,
    rootStyle,
    rootClassName,
    handleProps,
    clickGuardProps
  } = useDraggablePosition('mobile_sim_widget_position');
  const applyGatewayVoiceCallStatus = gateway.applyVoiceCallStatus;
  const applyGatewayStatus = gateway.applyVoiceGatewayStatus;
  const recoverGatewayFromServer = gateway.recoverFromServer;
  const gatewayConnectBusy =
    gateway.connectState === 'connecting' ||
    gateway.connectState === 'reconnecting';
  const gatewayActionBusy = Boolean(
    gateway.startingCall ||
      gatewayConnectBusy ||
      gateway.cancelling ||
      gateway.ending ||
      gateway.answering ||
      gateway.rejecting ||
      gateway.holding ||
      gateway.dtmfSending
  );
  const gatewaySessionId = gateway.session?.session_id || null;
  const gatewayActivationKey = gateway.pendingIncoming?.callId
    ? `incoming:${gateway.pendingIncoming.callId}`
    : gatewaySessionId
      ? `session:${gatewaySessionId}`
      : null;
  const gatewayActivationKeyRef = useRef(null);

  // ---------------------------------------------------------------------
  // Call-method chooser (opened by global call icons)
  // ---------------------------------------------------------------------
  const [chooser, setChooser] = useState(null);
  const [chooserStep, setChooserStep] = useState('method');
  const [manualPhone, setManualPhone] = useState('');
  const [context, setContext] = useState(null);
  const [contextLoading, setContextLoading] = useState(false);
  const [contextError, setContextError] = useState(null);
  const [startingCall, setStartingCall] = useState(false);
  const [startError, setStartError] = useState(null);
  const [hasPendingAttempt, setHasPendingAttempt] = useState(false);
  const [dooctiReadiness, setDooctiReadinessState] = useState(() =>
    getDooctiReadiness()
  );
  const dooctiAvailable = dooctiReadiness.ready;
  const contextSeqRef = useRef(0);
  const pendingAttemptRef = useRef(null);
  const startInFlightRef = useRef(false);

  // ---------------------------------------------------------------------
  // Live remote call request popup
  // ---------------------------------------------------------------------
  const [activeRequest, setActiveRequest] = useState(null);
  const activeRequestRef = useRef(null);
  // Device-originated live calls (incoming, native dialer, mobile app) are
  // tracked separately from web call requests. A live web request keeps display
  // priority, while a device call is still recovered/updated in the background.
  const [activeDeviceCall, setActiveDeviceCall] = useState(null);
  const activeDeviceCallRef = useRef(null);
  const deviceStateUpdatedAtRef = useRef(0);
  const dismissedDeviceSessionsRef = useRef(new Set());
  const deviceNotifiedSessionsRef = useRef(new Set());
  const deviceWindowNotificationsRef = useRef(new Map());
  const deviceNotificationClickHandlerRef = useRef(null);
  const pendingNotificationAttendRef = useRef(null);
  const focusedDeviceSessionIdRef = useRef(null);
  const [focusedDeviceSessionId, setFocusedDeviceSessionId] = useState(null);
  const [notificationPermission, setNotificationPermission] = useState(() =>
    getBrowserNotificationPermission()
  );
  const [answeringSessionId, setAnsweringSessionId] = useState(null);
  const answerInFlightSessionRef = useRef(null);
  const [deviceActionError, setDeviceActionError] = useState(null);
  const [deviceActionMessage, setDeviceActionMessage] = useState('');
  const [popupMinimized, setPopupMinimized] = useState(() => {
    try {
      const saved = localStorage.getItem('mobile_sim_dialer_minimized');
      if (saved === null) return true;
      const parsed = JSON.parse(saved);
      return typeof parsed === 'boolean' ? parsed : true;
    } catch {
      return true;
    }
  });
  const [actionError, setActionError] = useState(null);
  const [actionMessage, setActionMessage] = useState('');
  const [cancelling, setCancelling] = useState(false);
  const [ending, setEnding] = useState(false);
  const [endDispatched, setEndDispatched] = useState(false);
  const [notes, setNotes] = useState('');
  const [notesDirty, setNotesDirty] = useState(false);
  const [savingNotes, setSavingNotes] = useState(false);
  const [showFollowup, setShowFollowup] = useState(false);
  const [followupDate, setFollowupDate] = useState('');
  const [followupTime, setFollowupTime] = useState('10:00 AM');
  const [followupType, setFollowupType] = useState('CALL');
  const [followupPriority, setFollowupPriority] = useState('MEDIUM');
  const [followupNotes, setFollowupNotes] = useState('');
  const [schedulingFollowup, setSchedulingFollowup] = useState(false);
  const [interactionError, setInteractionError] = useState(null);
  const [interactionMessage, setInteractionMessage] = useState('');
  const [handoffOpen, setHandoffOpen] = useState(false);
  const [teamTargets, setTeamTargets] = useState([]);
  const [teamTargetsLoading, setTeamTargetsLoading] = useState(false);
  const [teamTargetsError, setTeamTargetsError] = useState(null);
  const [handoffTargetId, setHandoffTargetId] = useState('');
  const [handoffNote, setHandoffNote] = useState('');
  const [handoffSending, setHandoffSending] = useState(false);
  const [handoffError, setHandoffError] = useState(null);
  const [handoffMessage, setHandoffMessage] = useState('');
  const handoffAttemptRef = useRef(null);
  const [nowTick, setNowTick] = useState(() => Date.now());

  const activeRequestId = activeRequest?.request_id || null;
  const activeStatus = activeRequest?.status ? String(activeRequest.status).toUpperCase() : null;
  const activeDeviceCallSessionId = activeDeviceCall?.session_id || null;
  const activeDeviceStatus = activeDeviceCall?.status
    ? String(activeDeviceCall.status).toUpperCase()
    : null;
  const activeDeviceOrigin = activeDeviceCall?.origin
    ? String(activeDeviceCall.origin).toUpperCase()
    : '';
  const activeDeviceTerminal = isDeviceCallTerminal(activeDeviceCall);
  const activeDeviceAnswerRequested = hasDeviceAnswerRequested(activeDeviceCall);
  const activeDeviceIsIncomingRinging = Boolean(
    activeDeviceCall &&
      !activeDeviceTerminal &&
      activeDeviceStatus === 'RINGING' &&
      activeDeviceOrigin === 'DEVICE_INCOMING'
  );
  const activeDeviceCanAnswer = Boolean(
    activeDeviceCall?.can_answer_call && activeDeviceIsIncomingRinging
  );
  const activeDeviceAnswerPending =
    activeDeviceIsIncomingRinging && activeDeviceAnswerRequested;
  const activeDeviceAnswerSending =
    Boolean(answeringSessionId) &&
    answeringSessionId === activeDeviceCallSessionId;

  useEffect(() => {
    focusedDeviceSessionIdRef.current = focusedDeviceSessionId;
  }, [focusedDeviceSessionId]);

  useEffect(() => {
    activeRequestRef.current = activeRequest;
  }, [activeRequest]);

  useEffect(() => {
    activeDeviceCallRef.current = activeDeviceCall;
  }, [activeDeviceCall]);

  useEffect(() => {
    try {
      localStorage.setItem(
        'mobile_sim_dialer_minimized',
        JSON.stringify(popupMinimized)
      );
    } catch {
      // Ignore storage failures (private browsing / restricted webviews).
    }
  }, [popupMinimized]);

  useEffect(() => {
    return subscribeDialRegistry(() => {
      setDooctiReadinessState(getDooctiReadiness());
    });
  }, []);

  const resetChooser = useCallback(() => {
    contextSeqRef.current += 1;
    pendingAttemptRef.current = null;
    setHasPendingAttempt(false);
    setStartingCall(false);
    setStartError(null);
    setManualPhone('');
    setContext(null);
    setContextError(null);
    setContextLoading(false);
    setChooserStep('method');
    setChooser(null);
  }, []);

  // A newly created/attached gateway call (outbound or incoming) takes over
  // the dialer window and unminimizes it. Tracking the activation key avoids
  // reopening the window after a manual or automatic dismissal.
  useEffect(() => {
    const previousKey = gatewayActivationKeyRef.current;
    if (gatewayActivationKey && gatewayActivationKey !== previousKey) {
      if (gateway.liveNow || gatewaySessionId) {
        resetChooser();
        setPopupMinimized(false);
      }
    }
    gatewayActivationKeyRef.current = gatewayActivationKey;
  }, [
    gatewayActivationKey,
    gateway.liveNow,
    gatewaySessionId,
    resetChooser
  ]);

  const handleCancelChooser = useCallback(() => {
    if (
      startInFlightRef.current ||
      gateway.startingCall ||
      gatewayConnectBusy
    ) {
      return;
    }
    resetChooser();
    // With no call in progress, cancelling tucks the dialer back into its pill.
    // If a call display is active, closing the chooser returns to that display.
    if (!activeRequestRef.current && !activeDeviceCallRef.current) {
      setPopupMinimized(true);
    }
  }, [gateway.startingCall, gatewayConnectBusy, resetChooser]);

  const openChooser = useCallback((phone, contact) => {
    if (!phone) return;
    contextSeqRef.current += 1;
    pendingAttemptRef.current = null;
    setHasPendingAttempt(false);
    setStartError(null);
    setManualPhone('');
    setContext(null);
    setContextError(null);
    setContextLoading(false);
    setChooserStep('method');
    setChooser({ phone: String(phone), contact: contact || {} });
    setPopupMinimized(false);
  }, []);

  const openManualDial = useCallback(() => {
    contextSeqRef.current += 1;
    pendingAttemptRef.current = null;
    setHasPendingAttempt(false);
    setStartingCall(false);
    setStartError(null);
    setManualPhone('');
    setContext(null);
    setContextError(null);
    setContextLoading(false);
    setChooserStep('manual');
    setChooser({ phone: '', contact: {}, manual: true });
    setPopupMinimized(false);
  }, []);

  useEffect(() => {
    const unregister = registerCallMethodChooser(openChooser);
    return unregister;
  }, [openChooser]);

  useEffect(() => {
    const unregister = registerMobileDialOpener(openManualDial);
    return unregister;
  }, [openManualDial]);

  useEffect(() => {
    if (!chooser) return undefined;
    const onKeyDown = (event) => {
      if (event.key === 'Escape') handleCancelChooser();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [chooser, handleCancelChooser]);

  const resetInteractionState = useCallback((req) => {
    setNotes(req?.notes || '');
    setNotesDirty(false);
    setSavingNotes(false);
    setActionError(null);
    setActionMessage('');
    setCancelling(false);
    setEnding(false);
    setEndDispatched(Boolean(req?.end_command_dispatched));
    setShowFollowup(false);
    setFollowupDate('');
    setFollowupTime('10:00 AM');
    setFollowupType('CALL');
    setFollowupPriority('MEDIUM');
    setFollowupNotes('');
    setInteractionError(null);
    setInteractionMessage('');
    setSchedulingFollowup(false);
    setHandoffOpen(false);
    setTeamTargets([]);
    setTeamTargetsLoading(false);
    setTeamTargetsError(null);
    setHandoffTargetId('');
    setHandoffNote('');
    setHandoffSending(false);
    setHandoffError(null);
    setHandoffMessage('');
    handoffAttemptRef.current = null;
  }, []);

  const applyRequest = useCallback(
    (incoming, options = {}) => {
      const { openPopup = false } = options;
      if (!incoming || !incoming.request_id) return;
      const current = activeRequestRef.current;
      if (current && current.request_id === incoming.request_id) {
        setActiveRequest((prev) => mergeRequest(prev, incoming));
        if (openPopup) setPopupMinimized(false);
        return;
      }
      if (isTerminalStatus(incoming.status)) {
        if (!openPopup) return;
        activeRequestRef.current = incoming;
        resetInteractionState(incoming);
        setActiveRequest(incoming);
        setPopupMinimized(false);
        return;
      }
      if (!openPopup && current && !isTerminalStatus(current.status)) {
        const currentTs = parseServerTs(current.updated_at || current.created_at);
        const incomingTs = parseServerTs(incoming.updated_at || incoming.created_at);
        if (incomingTs && currentTs && incomingTs < currentTs) return;
      }
      activeRequestRef.current = incoming;
      resetInteractionState(incoming);
      setActiveRequest(incoming);
      setPopupMinimized(false);
    },
    [resetInteractionState]
  );

  const recoverActiveRequest = useCallback(async () => {
    try {
      const res = await API.get('/mobile-calls/requests', {
        params: { active_only: true, limit: 1 },
        skipCache: true
      });
      const rows = Array.isArray(res.data) ? res.data : [];
      const current = rows[0];
      if (!current?.request_id) return;
      const existing = activeRequestRef.current;
      if (existing && existing.request_id === current.request_id) {
        setActiveRequest((prev) => mergeRequest(prev, current));
        return;
      }
      if (existing && !isTerminalStatus(existing.status)) {
        const existingTs = parseServerTs(existing.updated_at || existing.created_at);
        const incomingTs = parseServerTs(current.updated_at || current.created_at);
        if (incomingTs && existingTs && incomingTs < existingTs) return;
      }
      activeRequestRef.current = current;
      resetInteractionState(current);
      setActiveRequest(current);
      setPopupMinimized(false);
    } catch {
      // Recovery is best-effort; WebSocket and periodic polling retry later.
    }
  }, [resetInteractionState]);

  const applyDeviceCall = useCallback((rawIncoming) => {
    const incoming = normalizeDeviceCall(rawIncoming);
    if (!incoming) return;
    const current = activeDeviceCallRef.current;
    const incomingTerminal = isDeviceCallTerminal(incoming);
    if (incomingTerminal && dismissedDeviceSessionsRef.current.has(incoming.session_id)) {
      return;
    }
    if (!current) {
      // A terminal event for an unknown/old session must never surface a popup.
      if (incomingTerminal) return;
      activeDeviceCallRef.current = incoming;
      deviceStateUpdatedAtRef.current = Date.now();
      setActiveDeviceCall(incoming);
      setPopupMinimized(false);
      return;
    }
    if (current.session_id === incoming.session_id) {
      const merged = mergeDeviceCall(current, incoming);
      if (merged === current) return;
      activeDeviceCallRef.current = merged;
      deviceStateUpdatedAtRef.current = Date.now();
      setActiveDeviceCall(merged);
      return;
    }
    // Terminal events for a different/old session must not replace a newer live
    // session (and must not create a popup for an unknown session).
    if (incomingTerminal) return;
    const currentTs = parseServerTs(
      current.started_at || current.created_at || current.last_event_at
    );
    const incomingTs = parseServerTs(
      incoming.started_at || incoming.created_at || incoming.last_event_at
    );
    if (incomingTs && currentTs && incomingTs < currentTs) return;
    activeDeviceCallRef.current = incoming;
    deviceStateUpdatedAtRef.current = Date.now();
    setActiveDeviceCall(incoming);
    setPopupMinimized(false);
  }, []);

  const recoverActiveDeviceCall = useCallback(async () => {
    const startedAt = Date.now();
    try {
      const res = await API.get('/mobile-calls/device-calls/active', {
        skipCache: true
      });
      // A newer WebSocket/poll update arrived while this request was in flight.
      // Do not overwrite or clear the popup from the older snapshot.
      if (deviceStateUpdatedAtRef.current >= startedAt) return;
      const rows = Array.isArray(res.data?.calls) ? res.data.calls : [];
      let newest = null;
      let newestTs = -Infinity;
      for (const row of rows) {
        const normalized = normalizeDeviceCall(row);
        if (!normalized || isDeviceCallTerminal(normalized)) continue;
        const ts = parseServerTs(
          normalized.last_event_at ||
            normalized.updated_at ||
            normalized.started_at ||
            normalized.created_at
        );
        if (!newest || ts > newestTs) {
          newest = normalized;
          newestTs = ts;
        }
      }
      if (newest) {
        applyDeviceCall(newest);
        return;
      }
      const current = activeDeviceCallRef.current;
      if (current && !isDeviceCallTerminal(current)) {
        activeDeviceCallRef.current = null;
        setActiveDeviceCall(null);
      }
    } catch {
      // Recovery is best-effort; WebSocket and the next poll retry later.
    }
  }, [applyDeviceCall]);

  // Real-time status updates over the existing authenticated notifications socket.
  useEffect(() => {
    let stopped = false;
    let reconnectTimer = null;
    let socket = null;
    let retryCount = 0;

    const connect = () => {
      if (stopped) return;
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const scheduleReconnect = () => {
        if (stopped) return;
        retryCount += 1;
        const delay = Math.min(1000 * 2 ** Math.min(retryCount, 5), 30000);
        reconnectTimer = window.setTimeout(connect, delay);
      };
      try {
        socket = new WebSocket(`${protocol}//${window.location.host}/ws/notifications`);
      } catch {
        scheduleReconnect();
        return;
      }
      const currentSocket = socket;
      currentSocket.onopen = () => {
        retryCount = 0;
      };
      currentSocket.onmessage = (event) => {
        let message = null;
        try {
          message = JSON.parse(event.data);
        } catch {
          return;
        }
        if (message?.type === 'mobile_call_status' && message.request) {
          applyRequest(message.request);
        } else if (message?.type === 'mobile_device_call' && message.call) {
          applyDeviceCall(message.call);
        } else if (message?.type === 'voice_call_status' && message.session) {
          applyGatewayVoiceCallStatus(message.session);
        } else if (message?.type === 'voice_gateway_status') {
          applyGatewayStatus(message);
        } else if (message?.type === 'connected') {
          recoverActiveRequest();
          recoverActiveDeviceCall();
          recoverGatewayFromServer();
        }
      };
      currentSocket.onclose = () => {
        if (socket === currentSocket) socket = null;
        scheduleReconnect();
      };
      currentSocket.onerror = () => {
        try {
          currentSocket.close();
        } catch {
          // Socket already closed.
        }
      };
    };

    connect();
    return () => {
      stopped = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      if (socket) {
        try {
          socket.close();
        } catch {
          // Socket already closed.
        }
        socket = null;
      }
    };
  }, [
    applyDeviceCall,
    applyGatewayStatus,
    applyGatewayVoiceCallStatus,
    applyRequest,
    recoverActiveDeviceCall,
    recoverActiveRequest,
    recoverGatewayFromServer
  ]);

  // Recover in-progress calls after refresh/reconnect and catch requests created
  // in another tab if the WebSocket is unavailable.
  useEffect(() => {
    const initialRecovery = window.setTimeout(() => {
      recoverActiveRequest();
    }, 0);
    const interval = window.setInterval(() => {
      const current = activeRequestRef.current;
      if (!document.hidden && (!current || isTerminalStatus(current.status))) {
        recoverActiveRequest();
      }
    }, 10000);
    const onFocusOrVisible = () => {
      const current = activeRequestRef.current;
      if (!document.hidden && (!current || isTerminalStatus(current.status))) {
        recoverActiveRequest();
      }
    };
    window.addEventListener('focus', onFocusOrVisible);
    document.addEventListener('visibilitychange', onFocusOrVisible);
    return () => {
      window.clearTimeout(initialRecovery);
      window.clearInterval(interval);
      window.removeEventListener('focus', onFocusOrVisible);
      document.removeEventListener('visibilitychange', onFocusOrVisible);
    };
  }, [recoverActiveRequest]);

  // Recover live device-originated calls after refresh/reconnect and catch
  // calls whose WebSocket updates were missed.
  useEffect(() => {
    const initialRecovery = window.setTimeout(() => {
      recoverActiveDeviceCall();
    }, 0);
    const interval = window.setInterval(() => {
      const current = activeDeviceCallRef.current;
      if (!document.hidden && (!current || isDeviceCallTerminal(current))) {
        recoverActiveDeviceCall();
      }
    }, 10000);
    const onFocusOrVisible = () => {
      const current = activeDeviceCallRef.current;
      if (!document.hidden && (!current || isDeviceCallTerminal(current))) {
        recoverActiveDeviceCall();
      }
    };
    window.addEventListener('focus', onFocusOrVisible);
    document.addEventListener('visibilitychange', onFocusOrVisible);
    return () => {
      window.clearTimeout(initialRecovery);
      window.clearInterval(interval);
      window.removeEventListener('focus', onFocusOrVisible);
      document.removeEventListener('visibilitychange', onFocusOrVisible);
    };
  }, [recoverActiveDeviceCall]);

  // Polling fallback while a device-originated call is live.
  useEffect(() => {
    if (!activeDeviceCallSessionId || activeDeviceTerminal) return undefined;
    const poll = () => {
      if (document.hidden) return;
      recoverActiveDeviceCall();
    };
    const interval = window.setInterval(poll, 2500);
    const onFocusOrVisible = () => {
      if (!document.hidden) poll();
    };
    window.addEventListener('focus', onFocusOrVisible);
    document.addEventListener('visibilitychange', onFocusOrVisible);
    return () => {
      window.clearInterval(interval);
      window.removeEventListener('focus', onFocusOrVisible);
      document.removeEventListener('visibilitychange', onFocusOrVisible);
    };
  }, [activeDeviceCallSessionId, activeDeviceTerminal, recoverActiveDeviceCall]);

  // Auto-dismiss a completed device-originated call after ~10 seconds.
  useEffect(() => {
    if (!activeDeviceCallSessionId || !activeDeviceTerminal) return undefined;
    const sessionId = activeDeviceCallSessionId;
    const timer = window.setTimeout(() => {
      const current = activeDeviceCallRef.current;
      if (current?.session_id === sessionId && isDeviceCallTerminal(current)) {
        activeDeviceCallRef.current = null;
        setActiveDeviceCall(null);
      }
    }, 10000);
    return () => window.clearTimeout(timer);
  }, [activeDeviceCallSessionId, activeDeviceTerminal]);

  // Polling fallback while a request is active; never invents status changes.
  useEffect(() => {
    if (!activeRequestId || !activeStatus || isTerminalStatus(activeStatus)) {
      return undefined;
    }
    let stopped = false;
    const poll = async () => {
      if (document.hidden) return;
      try {
        const res = await API.get(
          `/mobile-calls/requests/${encodeURIComponent(activeRequestId)}`,
          { skipCache: true }
        );
        if (!stopped && res.data) {
          setActiveRequest((prev) => mergeRequest(prev, res.data));
        }
      } catch {
        // Keep current state; WebSocket/reconnect and the next poll will retry.
      }
    };
    const interval = window.setInterval(poll, 2500);
    const onFocusOrVisible = () => {
      if (!document.hidden) poll();
    };
    window.addEventListener('focus', onFocusOrVisible);
    document.addEventListener('visibilitychange', onFocusOrVisible);
    return () => {
      stopped = true;
      window.clearInterval(interval);
      window.removeEventListener('focus', onFocusOrVisible);
      document.removeEventListener('visibilitychange', onFocusOrVisible);
    };
  }, [activeRequestId, activeStatus]);

  // Live duration only while Android has confirmed the call as CONNECTED, or
  // for a device-originated call while it is OFFHOOK/IN_CALL (from offhook_at).
  const deviceCallTimerActive =
    activeDeviceStatus === 'OFFHOOK' || activeDeviceStatus === 'IN_CALL';
  useEffect(() => {
    if (activeStatus !== 'CONNECTED' && !deviceCallTimerActive) return undefined;
    const kickoff = window.setTimeout(() => setNowTick(Date.now()), 0);
    const timer = window.setInterval(() => setNowTick(Date.now()), 1000);
    return () => {
      window.clearTimeout(kickoff);
      window.clearInterval(timer);
    };
  }, [activeRequestId, activeStatus, activeDeviceCallSessionId, deviceCallTimerActive]);

  const loadContext = useCallback(async (phone, contact) => {
    const seq = ++contextSeqRef.current;
    pendingAttemptRef.current = null;
    setHasPendingAttempt(false);
    setStartError(null);
    setContext(null);
    setContextError(null);
    setContextLoading(true);
    try {
      const params = buildCustomerParams(phone, contact);
      const res = await API.get('/mobile-calls/context', {
        params,
        skipCache: true
      });
      if (contextSeqRef.current !== seq) return;
      setContext(res.data || null);
    } catch (err) {
      if (contextSeqRef.current !== seq) return;
      setContext(null);
      setContextError(
        extractApiError(err, 'Could not check Mobile SIM calling availability.')
      );
    } finally {
      if (contextSeqRef.current === seq) setContextLoading(false);
    }
  }, []);

  const handleManualSubmit = (event) => {
    event?.preventDefault?.();
    const phone = manualPhone.trim();
    if (!phone) {
      setStartError('Enter a customer phone number.');
      return;
    }
    if (phone.replace(/\D/g, '').length < 7) {
      setStartError('Enter a valid phone number with at least 7 digits.');
      return;
    }
    setStartError(null);
    const contact = { phone };
    setChooser({ phone, contact });
    setChooserStep('mobile_sim');
    loadContext(phone, contact);
  };

  const handleChooseDoocti = () => {
    if (!chooser || startInFlightRef.current) return;
    const dialed = dialViaDooctiDirect(chooser.phone, chooser.contact);
    if (!dialed) {
      setStartError(
        dooctiReadiness.reason
          ? `Call via DooCTI is unavailable: ${dooctiReadiness.reason}`
          : 'DooCTI softphone is not available in this session. Try Mobile SIM or refresh the page.'
      );
      return;
    }
    resetChooser();
  };

  const handleSelectMobileSim = () => {
    if (!chooser) return;
    setChooserStep('mobile_sim');
    loadContext(chooser.phone, chooser.contact);
  };

  const handleSelectVoiceGateway = () => {
    if (!chooser) return;
    setStartError(null);
    setChooserStep('voice_gateway');
    gateway.refreshContext();
    gateway.refreshDevices();
  };

  const handleStartGatewayCall = async () => {
    if (!chooser || startInFlightRef.current) return;
    if (gateway.startingCall || gatewayConnectBusy) return;
    startInFlightRef.current = true;
    try {
      const started = await gateway.startOutboundCall({
        phone: chooser.phone,
        contact: chooser.contact,
        notes
      });
      if (started) {
        resetChooser();
        setPopupMinimized(false);
      }
    } catch {
      // The gateway hook reports failures through its action error state.
    } finally {
      startInFlightRef.current = false;
    }
  };

  const handleShowGatewayCall = () => {
    if (!gateway.busy) return;
    resetChooser();
    setPopupMinimized(false);
  };

  const handleBackToMethods = () => {
    if (
      startInFlightRef.current ||
      gateway.startingCall ||
      gatewayConnectBusy
    ) {
      return;
    }
    contextSeqRef.current += 1;
    pendingAttemptRef.current = null;
    setHasPendingAttempt(false);
    setStartError(null);
    setContext(null);
    setContextError(null);
    setContextLoading(false);
    setChooserStep('method');
  };

  const startRemoteCall = async () => {
    if (!chooser || startInFlightRef.current) return;
    if (!context?.eligible) return;
    startInFlightRef.current = true;
    setStartingCall(true);
    setStartError(null);
    try {
      let attempt = pendingAttemptRef.current;
      if (!attempt) {
        const requestId = newRequestId();
        const payload = buildRequestPayload(
          requestId,
          chooser.phone,
          chooser.contact,
          context
        );
        attempt = { requestId, payload };
        pendingAttemptRef.current = attempt;
      }
      const res = await API.post('/mobile-calls/requests', attempt.payload);
      pendingAttemptRef.current = null;
      setHasPendingAttempt(false);
      resetChooser();
      if (res.data?.request_id) {
        applyRequest(res.data, { openPopup: true });
      }
    } catch (err) {
      const status = err?.response?.status;
      if (err?.response && status && status >= 400 && status < 500) {
        pendingAttemptRef.current = null;
        setHasPendingAttempt(false);
      } else {
        setHasPendingAttempt(Boolean(pendingAttemptRef.current));
      }
      if (!err?.response) {
        setStartError(
          'No network connection to the CRM server. Check your internet connection and try again. Retrying safely reuses the same request ID and will not place a duplicate call.'
        );
      } else {
        setStartError(extractApiError(err, 'Could not start the call.'));
      }
    } finally {
      startInFlightRef.current = false;
      setStartingCall(false);
    }
  };

  const refreshRequest = async (requestId) => {
    if (!requestId) return null;
    try {
      const res = await API.get(
        `/mobile-calls/requests/${encodeURIComponent(requestId)}`,
        { skipCache: true }
      );
      if (res.data) {
        setActiveRequest((prev) => mergeRequest(prev, res.data));
      }
      return res.data || null;
    } catch {
      return null;
    }
  };

  const handleCancelRequest = async () => {
    const request = activeRequestRef.current;
    if (!request?.request_id || cancelling) return;
    setCancelling(true);
    setActionError(null);
    setActionMessage('');
    try {
      const res = await API.post(
        `/mobile-calls/requests/${encodeURIComponent(request.request_id)}/cancel`,
        { reason: 'Cancelled from web call popup' }
      );
      if (res.data) {
        setActiveRequest((prev) => mergeRequest(prev, res.data));
      }
      setActionMessage(
        'Call request cancelled before dialling. No call will be placed.'
      );
    } catch (err) {
      setActionError(
        extractApiError(err, 'Could not cancel the call request.')
      );
      await refreshRequest(request.request_id);
    } finally {
      setCancelling(false);
    }
  };

  const handleEndCall = async () => {
    const request = activeRequestRef.current;
    if (!request?.request_id || ending) return;
    if (!request.can_end_call) return;
    setEnding(true);
    setActionError(null);
    setActionMessage('');
    try {
      const res = await API.post(
        `/mobile-calls/requests/${encodeURIComponent(request.request_id)}/end`
      );
      const data = res.data || {};
      if (data.request) {
        setActiveRequest((prev) => mergeRequest(prev, data.request));
      }
      setEndDispatched(Boolean(data.end_command_dispatched));
      setActionMessage(
        data.message ||
          'End-call command sent to the device. Waiting for the phone to confirm the call ended.'
      );
    } catch (err) {
      setActionError(
        extractApiError(
          err,
          'Could not send the end-call command. End the call on the phone.'
        )
      );
      await refreshRequest(request.request_id);
    } finally {
      setEnding(false);
    }
  };

  const loadTeamTargets = useCallback(async () => {
    setTeamTargetsLoading(true);
    setTeamTargetsError(null);
    try {
      const res = await API.get('/mobile-calls/team-targets', {
        skipCache: true
      });
      const data = res.data || {};
      const targets = Array.isArray(data.targets) ? data.targets : [];
      setTeamTargets(targets);
      setHandoffTargetId((prev) =>
        targets.some((target) => String(target.employee_id) === String(prev))
          ? prev
          : ''
      );
    } catch (err) {
      setTeamTargetsError(
        extractApiError(
          err,
          'Could not load eligible teammates for callback handoff.'
        )
      );
    } finally {
      setTeamTargetsLoading(false);
    }
  }, []);

  const toggleHandoffPanel = () => {
    if (handoffOpen) {
      setHandoffOpen(false);
      return;
    }
    setHandoffOpen(true);
    if (teamTargets.length === 0 && !teamTargetsLoading) {
      loadTeamTargets();
    }
  };

  const handleSendHandoff = async () => {
    const request = activeRequestRef.current;
    if (!request?.request_id || handoffSending) return;
    const targetId = normalizeId(handoffTargetId);
    const selectedTarget = teamTargets.find(
      (target) => String(target.employee_id) === String(targetId)
    );
    if (!targetId || !selectedTarget) {
      setHandoffError('Select an eligible teammate for the callback handoff.');
      return;
    }
    setHandoffSending(true);
    setHandoffError(null);
    setHandoffMessage('');
    let attempt = handoffAttemptRef.current;
    if (
      !attempt ||
      attempt.sourceRequestId !== request.request_id ||
      attempt.targetEmployeeId !== targetId
    ) {
      attempt = {
        sourceRequestId: request.request_id,
        targetEmployeeId: targetId,
        newRequestId: newRequestId()
      };
      handoffAttemptRef.current = attempt;
    }
    try {
      const body = {
        target_employee_id: targetId,
        new_request_id: attempt.newRequestId
      };
      const trimmedNote = handoffNote.trim();
      if (trimmedNote) body.notes = trimmedNote;
      const res = await API.post(
        `/mobile-calls/requests/${encodeURIComponent(request.request_id)}/forward`,
        body
      );
      handoffAttemptRef.current = null;
      const data = res.data || {};
      const targetName = data.target_employee_name || selectedTarget.name;
      setHandoffMessage(
        data.message ||
          `Callback handoff requested for ${targetName}. Live call audio is not transferred; ${targetName} places a new call to this customer from their own registered Android phone.`
      );
      setHandoffNote('');
    } catch (err) {
      const status = err?.response?.status;
      if (err?.response && status && status >= 400 && status < 500) {
        handoffAttemptRef.current = null;
        if (status === 404 || status === 409) {
          loadTeamTargets();
        }
      }
      setHandoffError(
        err?.response
          ? extractApiError(err, 'Could not create the callback handoff.')
          : 'No network connection to the CRM server. Check your connection and retry — the same handoff request ID is reused, so no duplicate callback is created.'
      );
    } finally {
      setHandoffSending(false);
    }
  };

  const handleSaveNotes = async () => {
    const request = activeRequestRef.current;
    if (!request?.request_id || savingNotes) return;
    setSavingNotes(true);
    setInteractionError(null);
    setInteractionMessage('');
    try {
      const res = await API.post(
        `/mobile-calls/requests/${encodeURIComponent(request.request_id)}/interaction`,
        { notes }
      );
      if (res.data) {
        setActiveRequest((prev) => mergeRequest(prev, res.data));
        setNotes(res.data.notes || '');
      }
      setNotesDirty(false);
      setInteractionMessage('Call notes saved.');
    } catch (err) {
      setInteractionError(extractApiError(err, 'Could not save call notes.'));
    } finally {
      setSavingNotes(false);
    }
  };

  const handleScheduleFollowup = async () => {
    const request = activeRequestRef.current;
    if (!request?.request_id || schedulingFollowup) return;
    if (!request.lead_id) {
      setInteractionError(
        'A linked lead is required to schedule a follow-up for this call.'
      );
      return;
    }
    if (!followupDate) {
      setInteractionError('Select a follow-up date.');
      return;
    }
    setSchedulingFollowup(true);
    setInteractionError(null);
    setInteractionMessage('');
    try {
      const payload = {
        schedule_followup: true,
        followup_date: followupDate,
        followup_time: followupTime.trim() || '10:00 AM',
        followup_type: followupType,
        priority: followupPriority
      };
      if (notesDirty) payload.notes = notes;
      if (followupNotes.trim()) payload.followup_notes = followupNotes.trim();
      const res = await API.post(
        `/mobile-calls/requests/${encodeURIComponent(request.request_id)}/interaction`,
        payload
      );
      if (res.data) {
        setActiveRequest((prev) => mergeRequest(prev, res.data));
        if (notesDirty) {
          setNotes(res.data.notes || '');
          setNotesDirty(false);
        }
      }
      setInteractionMessage('Follow-up scheduled.');
      setShowFollowup(false);
    } catch (err) {
      setInteractionError(
        extractApiError(err, 'Could not schedule the follow-up.')
      );
    } finally {
      setSchedulingFollowup(false);
    }
  };

  const closePopup = () => {
    activeRequestRef.current = null;
    setActiveRequest(null);
    setPopupMinimized(false);
  };

  const closeDeviceCall = useCallback(() => {
    const current = activeDeviceCallRef.current;
    if (current?.session_id) {
      const dismissed = dismissedDeviceSessionsRef.current;
      dismissed.add(current.session_id);
      while (dismissed.size > 50) {
        const oldest = dismissed.values().next().value;
        if (oldest === undefined) break;
        dismissed.delete(oldest);
      }
    }
    activeDeviceCallRef.current = null;
    setActiveDeviceCall(null);
    setPopupMinimized(false);
  }, []);

  // ---------------------------------------------------------------------
  // Derived display values
  // ---------------------------------------------------------------------
  const activeMeta = activeStatus
    ? STATUS_META[activeStatus] || {
        label: activeRequest?.status_label || activeStatus.replace(/_/g, ' '),
        tone: 'is-pending',
        description: ''
      }
    : null;
  const activeStatusLabel =
    activeRequest?.status_label || activeMeta?.label || activeStatus || '';
  const activeTerminal = isTerminalStatus(activeStatus);

  let displayDurationSeconds = null;
  if (activeRequest) {
    if (activeStatus === 'CONNECTED') {
      const connectedDate = parseServerDate(activeRequest.connected_at);
      if (connectedDate) {
        displayDurationSeconds = Math.max(
          0,
          Math.floor((nowTick - connectedDate.getTime()) / 1000)
        );
      } else {
        displayDurationSeconds = Number(activeRequest.duration_seconds) || 0;
      }
    } else if (activeStatus === 'CALL_ENDED') {
      const finalDuration = Number(activeRequest.duration_seconds) || 0;
      if (finalDuration > 0) displayDurationSeconds = finalDuration;
    }
  }
  const showDuration = displayDurationSeconds !== null;

  const activeFailureCode = activeRequest?.failure_code
    ? String(activeRequest.failure_code).toUpperCase()
    : null;
  const activeFailureGuidance = activeFailureCode
    ? FAILURE_GUIDANCE[activeFailureCode] || null
    : null;
  const showFailurePanel =
    Boolean(activeRequest?.failure_message || activeFailureCode) &&
    !['CALL_ENDED'].includes(activeStatus);

  const historyEntries = Array.isArray(activeRequest?.status_history)
    ? [...activeRequest.status_history].reverse()
    : [];

  const requestSimText = activeRequest
    ? describeSim(activeRequest.office_sim, {
        label: activeRequest.sim_label,
        slot: activeRequest.sim_slot,
        phoneNumber: activeRequest.sim_phone_number
      })
    : '';

  const chooserPhone = chooser?.phone || '';
  const chooserName = chooser
    ? getContactDisplayName(chooser.contact, chooserPhone)
    : '';
  const contextDevice = context?.device || null;
  const contextDeviceName = contextDevice
    ? contextDevice.device_name ||
      [contextDevice.manufacturer, contextDevice.model].filter(Boolean).join(' ') ||
      contextDevice.device_id
    : 'No Android device registered';
  const contextSimText = context
    ? describeSim(context.office_sim || {})
    : '';
  const contextGuidance = context?.failure_code
    ? FAILURE_GUIDANCE[String(context.failure_code).toUpperCase()] || null
    : null;

  const effectiveChooserStep = chooser ? chooserStep : 'manual';
  const dooctiWidgetMounted = Boolean(dooctiReadiness.widgetMounted);
  const activeTitleName = activeRequest
    ? activeRequest.customer_name || activeRequest.customer_phone || 'Customer'
    : '';
  const activeSubtitlePhone =
    activeRequest?.customer_phone &&
    String(activeRequest.customer_phone).trim() !== String(activeTitleName).trim()
      ? activeRequest.customer_phone
      : null;
  const activeInitials = activeRequest
    ? getCallInitials(activeTitleName, activeRequest.customer_phone)
    : '';
  const activeSimLabel = activeRequest
    ? activeRequest.sim_label ||
      activeRequest.office_sim?.display_name ||
      activeRequest.office_sim?.carrier_name ||
      activeRequest.office_sim?.carrier ||
      'Office SIM'
    : '';

  let activeDeviceMeta = null;
  if (activeDeviceStatus) {
    const base = DEVICE_STATUS_META[activeDeviceStatus] || {
      label: activeDeviceStatus.replace(/_/g, ' '),
      tone: 'is-pending',
      description: ''
    };
    activeDeviceMeta = {
      ...base,
      label: activeDeviceCall?.status_label || base.label || activeDeviceStatus
    };
    if (activeDeviceStatus === 'CALL_ENDED' && activeDeviceCall?.duration_confirmed) {
      activeDeviceMeta = {
        ...activeDeviceMeta,
        description:
          'The call ended and the connected duration was confirmed by Android Call Log.'
      };
    }
  }
  const activeDeviceStatusLabel =
    activeDeviceCall?.status_label ||
    activeDeviceMeta?.label ||
    activeDeviceStatus ||
    '';

  let deviceDisplayDurationSeconds = null;
  if (activeDeviceCall) {
    if (activeDeviceStatus === 'OFFHOOK' || activeDeviceStatus === 'IN_CALL') {
      const offhookDate = parseServerDate(activeDeviceCall.offhook_at);
      if (offhookDate) {
        deviceDisplayDurationSeconds = Math.max(
          0,
          Math.floor((nowTick - offhookDate.getTime()) / 1000)
        );
      }
    } else if (activeDeviceTerminal && activeDeviceCall.duration_confirmed) {
      const finalDuration = Number(activeDeviceCall.duration_seconds) || 0;
      if (finalDuration > 0) deviceDisplayDurationSeconds = finalDuration;
    }
  }
  const showDeviceDuration = deviceDisplayDurationSeconds !== null;

  const deviceFailureCode = activeDeviceCall?.failure_code
    ? String(activeDeviceCall.failure_code).toUpperCase()
    : null;
  const deviceFailureGuidance = deviceFailureCode
    ? FAILURE_GUIDANCE[deviceFailureCode] || null
    : null;
  const showDeviceFailurePanel =
    Boolean(activeDeviceCall?.failure_message || deviceFailureCode) &&
    activeDeviceStatus !== 'CALL_ENDED';

  const deviceHistoryEntries = Array.isArray(activeDeviceCall?.status_history)
    ? [...activeDeviceCall.status_history].reverse()
    : [];

  const deviceOrigin = activeDeviceCall?.origin
    ? String(activeDeviceCall.origin).toUpperCase()
    : '';
  const deviceOriginLabel =
    activeDeviceCall?.origin_label ||
    DEVICE_ORIGIN_LABELS[deviceOrigin] ||
    activeDeviceCall?.call_origin ||
    'Mobile call';
  const deviceDirection = activeDeviceCall?.direction
    ? String(activeDeviceCall.direction).toUpperCase()
    : '';
  const deviceDirectionLabel =
    activeDeviceCall?.direction_label ||
    DEVICE_DIRECTION_LABELS[deviceDirection] ||
    (deviceDirection ? deviceDirection.replace(/_/g, ' ') : '');
  const deviceSimText = activeDeviceCall
    ? describeDeviceCallSim(activeDeviceCall)
    : '';
  const deviceSimMatchKey = String(
    activeDeviceCall?.sim_match_status || 'UNKNOWN'
  ).toUpperCase();
  const deviceSimMatchMeta =
    SIM_MATCH_META[deviceSimMatchKey] || SIM_MATCH_META.UNKNOWN;
  const deviceTitleName = activeDeviceCall
    ? activeDeviceCall.customer_name ||
      activeDeviceCall.lead_name ||
      activeDeviceCall.contact_name ||
      activeDeviceCall.customer_phone ||
      activeDeviceCall.phone ||
      'Unknown caller'
    : '';
  const devicePhone =
    activeDeviceCall?.customer_phone || activeDeviceCall?.phone || '';
  const deviceSubtitlePhone =
    devicePhone &&
    String(devicePhone).trim() !== String(deviceTitleName).trim()
      ? devicePhone
      : null;
  const deviceInitials = activeDeviceCall
    ? getCallInitials(deviceTitleName, devicePhone)
    : '';
  const deviceSimLabel = activeDeviceCall
    ? activeDeviceCall.sim_label ||
      activeDeviceCall.office_sim?.display_name ||
      activeDeviceCall.office_sim?.carrier_name ||
      ''
    : '';
  const deviceOutcome = activeDeviceCall?.outcome
    ? String(activeDeviceCall.outcome).toUpperCase()
    : null;
  const deviceOutcomeLabel =
    activeDeviceCall?.outcome_label ||
    (deviceOutcome ? deviceOutcome.replace(/_/g, ' ') : '');

  const gatewaySession = gateway.session || null;
  const gatewayTerminal = Boolean(gateway.terminalSession);
  const gatewayStatusLabel = gatewaySession
    ? gatewaySession.status_label ||
      gateway.statusMeta?.label ||
      String(gatewaySession.status || '').replace(/_/g, ' ')
    : gateway.pendingIncoming
      ? 'Incoming call'
      : '';
  const gatewayHeaderTone = gatewaySession
    ? gateway.statusMeta?.tone || 'is-pending'
    : 'is-dialing';

  let gatewayDisplayDurationSeconds = null;
  if (gatewaySession) {
    const gatewayStatus = String(gatewaySession.status || '').toUpperCase();
    if (!gatewayTerminal && gatewayStatus === 'CONNECTED') {
      const answeredDate = parseServerDate(gatewaySession.answered_at);
      if (answeredDate) {
        gatewayDisplayDurationSeconds = Math.max(
          0,
          Math.floor((gateway.nowTick - answeredDate.getTime()) / 1000)
        );
      }
    } else if (gatewayTerminal) {
      const finalDuration = Number(gatewaySession.duration_seconds);
      if (Number.isFinite(finalDuration) && finalDuration > 0) {
        gatewayDisplayDurationSeconds = Math.floor(finalDuration);
      }
    }
  }
  const showGatewayDuration = gatewayDisplayDurationSeconds !== null;

  const requestLive = Boolean(activeRequest && !activeTerminal);
  let displayMode = 'chooser';
  if (chooser) {
    displayMode = 'chooser';
  } else if (gateway.activeSession || gateway.pendingIncoming) {
    displayMode = 'gateway';
  } else if (requestLive) {
    displayMode = 'request';
  } else if (activeDeviceCall) {
    displayMode = 'device';
  } else if (gateway.session) {
    displayMode = 'gateway';
  } else if (activeRequest) {
    displayMode = 'request';
  }
  const showLiveCallWindow = displayMode !== 'chooser';

  const endRequested = Boolean(
    activeRequest?.request_id &&
      (activeRequest.end_requested ||
        activeRequest.end_command_dispatched ||
        endDispatched)
  );
  const showTeamHandoff =
    !activeTerminal && ['DIALLING', 'CONNECTED'].includes(activeStatus);
  const selectedTeamTarget =
    teamTargets.find(
      (target) => String(target.employee_id) === String(handoffTargetId)
    ) || null;
  const chooserSubtitlePhone =
    chooserPhone && String(chooserPhone).trim() !== String(chooserName).trim()
      ? chooserPhone
      : null;

  let pillDotTone = 'is-ready';
  let pillSubtitle = 'Office SIM · Ready';
  if (displayMode === 'request' && activeRequest) {
    pillDotTone = activeMeta?.tone || 'is-pending';
    pillSubtitle = `${activeStatusLabel}${
      showDuration ? ` · ${formatDuration(displayDurationSeconds)}` : ''
    }`;
  } else if (displayMode === 'device' && activeDeviceCall) {
    pillDotTone = activeDeviceMeta?.tone || 'is-pending';
    pillSubtitle = `${activeDeviceStatusLabel}${
      showDeviceDuration
        ? ` · ${formatDuration(deviceDisplayDurationSeconds)}`
        : ''
    }`;
  } else if (displayMode === 'gateway' && gatewaySession) {
    pillDotTone = gatewayHeaderTone;
    pillSubtitle = `${gatewayStatusLabel}${
      showGatewayDuration
        ? ` · ${formatDuration(gatewayDisplayDurationSeconds)}`
        : ''
    }`;
  } else if (displayMode === 'gateway' && gateway.pendingIncoming) {
    pillDotTone = 'is-dialing';
    pillSubtitle = 'Incoming gateway call';
  } else if (chooser) {
    pillDotTone = 'is-pending';
    pillSubtitle =
      effectiveChooserStep === 'method'
        ? 'Choose calling method'
        : effectiveChooserStep === 'manual'
          ? 'Enter customer number'
          : effectiveChooserStep === 'voice_gateway'
            ? 'Voice Gateway calling'
            : 'Checking Mobile SIM…';
  }

  // DooCTI-capable accounts keep their own floating window in the same corner;
  // only surface Mobile SIM for an explicit chooser, a live call request, a
  // live device-originated call or a Voice Gateway call.
  if (
    dooctiWidgetMounted &&
    !chooser &&
    !activeRequest &&
    !activeDeviceCall &&
    !gateway.liveNow &&
    !gateway.session
  ) {
    return null;
  }

  return (
    <div
      ref={rootRef}
      className={`msc-container${rootClassName ? ` ${rootClassName}` : ''}`}
      style={rootStyle}
      {...clickGuardProps}
    >
      {/* ---------------------------------------------------------------
          Minimized floating pill (docked bottom-right, like CRM Softphone)
      --------------------------------------------------------------- */}
      {popupMinimized ? (
        <button
          type="button"
          className="msc-minimized-pill"
          {...handleProps}
          onClick={() => setPopupMinimized(false)}
          title="Open Mobile SIM Dialer (drag to move)"
          aria-label="Open Mobile SIM Dialer"
          aria-expanded="false"
        >
          <span className="msc-pill-status-wrapper">
            <span className={`msc-pill-dot ${pillDotTone}`} />
          </span>
          <span className="msc-pill-info">
            <span className="msc-pill-title">Mobile SIM Dialer</span>
            <span className="msc-pill-ext">{pillSubtitle}</span>
          </span>
          <span className="msc-pill-expand" aria-hidden="true">
            <ChevronUp size={14} />
          </span>
        </button>
      ) : (
        <section
          className={`msc-window ${
            showLiveCallWindow ? 'has-active-call is-in-call' : ''
          }`}
          role="dialog"
          aria-modal="false"
          aria-labelledby="msc-window-title"
        >
          <header className="msc-window-header" {...handleProps}>
            <div className="msc-window-brand">
              <span className="msc-header-icon">
                <Smartphone size={16} />
              </span>
              <span id="msc-window-title" className="msc-window-title">
                Mobile SIM Dialer
              </span>
              <span
                className={`msc-header-pill ${
                  showLiveCallWindow
                    ? displayMode === 'request'
                      ? activeMeta?.tone || 'is-pending'
                      : displayMode === 'gateway'
                        ? gatewayHeaderTone
                        : activeDeviceMeta?.tone || 'is-pending'
                    : ''
                }`}
              >
                {showLiveCallWindow
                  ? displayMode === 'request'
                    ? activeStatusLabel
                    : displayMode === 'gateway'
                      ? gatewayStatusLabel
                      : activeDeviceStatusLabel
                  : 'Office SIM'}
              </span>
            </div>
            <div className="msc-window-actions">
              {chooser ? (
                <button
                  type="button"
                  className="msc-header-btn"
                  onClick={handleCancelChooser}
                  disabled={startingCall || gatewayActionBusy}
                  aria-label="Close calling method chooser"
                  title="Close"
                >
                  <X size={16} />
                </button>
              ) : null}
              {displayMode === 'request' && activeTerminal ? (
                <button
                  type="button"
                  className="msc-header-btn"
                  onClick={closePopup}
                  aria-label="Close call status"
                  title="Dismiss call status"
                >
                  <X size={16} />
                </button>
              ) : null}
              {displayMode === 'device' && activeDeviceTerminal ? (
                <button
                  type="button"
                  className="msc-header-btn"
                  onClick={closeDeviceCall}
                  aria-label="Close device call status"
                  title="Dismiss device call status"
                >
                  <X size={16} />
                </button>
              ) : null}
              {displayMode === 'gateway' && gateway.terminalSession ? (
                <button
                  type="button"
                  className="msc-header-btn"
                  onClick={() =>
                    gateway.dismissSession(gateway.terminalSession.session_id)
                  }
                  disabled={gatewayActionBusy}
                  aria-label="Close Voice Gateway call status"
                  title="Dismiss call status"
                >
                  <X size={16} />
                </button>
              ) : null}
              <button
                type="button"
                className="msc-header-btn msc-header-minimize"
                onClick={() => setPopupMinimized(true)}
                disabled={
                  Boolean(chooser) && (startingCall || gatewayActionBusy)
                }
                aria-label="Minimize Mobile SIM Dialer"
                title="Minimize"
              >
                <Minus size={16} strokeWidth={2.5} />
              </button>
            </div>
          </header>

          <div className="msc-window-body">
            {/* Chooser or idle manual dial view */}
            {displayMode === 'chooser' ? (
              <>
                <div className="msc-chooser-head">
                  <div className="msc-chooser-head-text">
                    <span className="msc-kicker">
                      {effectiveChooserStep === 'mobile_sim'
                        ? 'Call via Mobile SIM'
                        : effectiveChooserStep === 'voice_gateway'
                          ? 'Call via Voice Gateway'
                          : 'Outbound call'}
                    </span>
                    <h3 id="msc-chooser-title">
                      {effectiveChooserStep === 'method'
                        ? 'Choose calling method'
                        : effectiveChooserStep === 'voice_gateway'
                          ? 'Call via Voice Gateway'
                          : 'Call via Mobile SIM'}
                    </h3>
                    {effectiveChooserStep === 'manual' ? (
                      <p className="msc-customer-line">
                        <span>
                          Enter a customer phone number to check your registered
                          Android device and Office SIM.
                        </span>
                      </p>
                    ) : (
                      <p className="msc-customer-line">
                        <strong>{chooserName}</strong>
                        {chooserSubtitlePhone ? (
                          <span> · {chooserSubtitlePhone}</span>
                        ) : null}
                      </p>
                    )}
                  </div>
                </div>

                {effectiveChooserStep === 'manual' ? (
              <div className="msc-body">
                <form className="msc-manual-form" onSubmit={handleManualSubmit}>
                  <label className="msc-manual-label" htmlFor="msc-manual-phone">
                    Customer phone number
                    <input
                      id="msc-manual-phone"
                      type="tel"
                      inputMode="tel"
                      autoComplete="off"
                      placeholder="e.g. 98765 43210 or +91 98765 43210"
                      value={manualPhone}
                      onChange={(event) => {
                        setManualPhone(event.target.value);
                        if (startError) setStartError(null);
                      }}
                      autoFocus
                    />
                  </label>
                  {startError ? (
                    <div className="msc-alert is-error">
                      <AlertCircle size={16} />
                      <span>{startError}</span>
                    </div>
                  ) : null}
                  <div className="msc-actions">
                    <button
                      type="button"
                      className="msc-btn-secondary"
                      onClick={handleCancelChooser}
                    >
                      Cancel
                    </button>
                    <button type="submit" className="msc-btn-primary">
                      Check availability
                    </button>
                  </div>
                  <p className="msc-hint">
                    The request is sent only after you check availability and
                    press Start call. Calls use your registered Android device
                    and configured Office SIM.
                  </p>
                </form>
              </div>
            ) : effectiveChooserStep === 'method' ? (
              <div className="msc-body">
                {startError ? (
                  <div className="msc-alert is-error">
                    <AlertCircle size={16} />
                    <span>{startError}</span>
                  </div>
                ) : null}
                <div className="msc-method-list">
                  <button
                    type="button"
                    className={`msc-method-card ${!dooctiAvailable ? 'is-disabled' : ''}`}
                    onClick={handleChooseDoocti}
                    disabled={!dooctiAvailable}
                    title={
                      dooctiAvailable
                        ? 'Open DooCTI softphone and dial'
                        : (dooctiReadiness.reason ||
                          'DooCTI calling is not available for this account')
                    }
                  >
                    <span className="msc-method-icon is-doocti">
                      <PhoneCall size={20} />
                    </span>
                    <span className="msc-method-text">
                      <strong>Call via DooCTI</strong>
                      <small>
                        {dooctiAvailable
                          ? 'Use the existing CRM softphone (WebRTC) with your assigned extension and caller ID.'
                          : dooctiReadiness.status === 'checking'
                            ? 'Checking whether DooCTI calling is assigned to this account…'
                            : (dooctiReadiness.reason ||
                              'DooCTI calling is not assigned to this account.')}
                      </small>
                    </span>
                  </button>

                  <button
                    type="button"
                    className="msc-method-card"
                    onClick={handleSelectMobileSim}
                  >
                    <span className="msc-method-icon is-mobile">
                      <Smartphone size={20} />
                    </span>
                    <span className="msc-method-text">
                      <strong>Call via Mobile SIM</strong>
                      <small>
                        Rings your registered Android phone and calls the customer through the configured Office SIM.
                      </small>
                    </span>
                  </button>

                  <button
                    type="button"
                    className="msc-method-card"
                    onClick={handleSelectVoiceGateway}
                  >
                    <span className="msc-method-icon is-gateway">
                      <Headphones size={20} />
                    </span>
                    <span className="msc-method-text">
                      <strong>Call via Voice Gateway</strong>
                      <small>
                        Call from this browser softphone (WebRTC/SIP) through your assigned Voice Gateway and its configured Office SIM.
                      </small>
                    </span>
                  </button>
                </div>
                <p className="msc-hint">
                  DooCTI calling works exactly as before. Mobile SIM requires the WA Plus CRM app signed in on your registered Android phone with the Office SIM verified. Voice Gateway requires an admin-assigned gateway channel with its Office SIM paired and reachable.
                </p>
              </div>
            ) : effectiveChooserStep === 'voice_gateway' ? (
              <VoiceGatewayPanel
                mode="setup"
                gateway={gateway}
                chooser={chooser}
                notes={notes}
                onNotesChange={setNotes}
                onBack={handleBackToMethods}
                onStartCall={handleStartGatewayCall}
                onShowActiveCall={handleShowGatewayCall}
              />
            ) : (
              <div className="msc-body">
                <button
                  type="button"
                  className="msc-back-btn"
                  onClick={handleBackToMethods}
                  disabled={startingCall}
                >
                  <ArrowLeft size={14} /> Change calling method
                </button>

                {contextLoading ? (
                  <div className="msc-loading">
                    <Loader2 size={20} className="msc-spin" />
                    <span>
                      Checking your registered device, Office SIM and call eligibility…
                    </span>
                  </div>
                ) : contextError ? (
                  <>
                    <div className="msc-error-panel">
                      <AlertCircle size={18} />
                      <div>
                        <strong>Could not check Mobile SIM availability</strong>
                        <p>{contextError}</p>
                      </div>
                    </div>
                    <div className="msc-actions">
                      <button
                        type="button"
                        className="msc-btn-secondary"
                        onClick={() =>
                          loadContext(chooser.phone, chooser.contact)
                        }
                      >
                        <RefreshCw size={14} /> Retry check
                      </button>
                      {dooctiAvailable ? (
                        <button
                          type="button"
                          className="msc-btn-secondary"
                          onClick={handleChooseDoocti}
                        >
                          <PhoneCall size={14} /> Call via DooCTI
                        </button>
                      ) : null}
                    </div>
                  </>
                ) : context ? (
                  <>
                    <div className="msc-summary-grid">
                      <DetailRow
                        label="Customer"
                        value={context.customer_name || chooserName}
                        sub={context.customer_phone || chooserPhone}
                      />
                      <DetailRow
                        label="Employee"
                        value={context.employee_name || '—'}
                      />
                      <DetailRow
                        label="Calling method"
                        value={
                          context.calling_method_label || 'Call via Mobile SIM'
                        }
                        sub={context.call_origin || 'Web to Mobile SIM'}
                      />
                      <DetailRow
                        label="Registered device"
                        value={contextDeviceName}
                        badge={
                          contextDevice
                            ? contextDevice.online
                              ? 'Online'
                              : 'Offline'
                            : 'Not registered'
                        }
                        badgeTone={
                          contextDevice?.online ? 'is-ok' : 'is-warn'
                        }
                        sub={
                          contextDevice
                            ? [
                                contextDevice.manufacturer,
                                contextDevice.model,
                                contextDevice.call_state &&
                                !['IDLE', 'UNKNOWN'].includes(
                                  String(contextDevice.call_state).toUpperCase()
                                )
                                  ? `Phone state: ${contextDevice.call_state}`
                                  : null
                              ]
                                .filter(Boolean)
                                .join(' · ') || contextDevice.device_id
                            : 'Sign in on the mobile app to register.'
                        }
                      />
                      <DetailRow
                        label="Office SIM"
                        value={contextSimText}
                        badge={
                          context.office_sim?.status ||
                          (context.office_sim?.configured
                            ? 'Configured'
                            : 'Not configured')
                        }
                        badgeTone={
                          String(context.office_sim?.status || '').toUpperCase() ===
                          'VERIFIED'
                            ? 'is-ok'
                            : 'is-warn'
                        }
                        sub={
                          context.office_sim?.phone_account_id
                            ? 'Fixed Office SIM — never switches to a personal SIM.'
                            : null
                        }
                      />
                    </div>

                    {context.eligible ? (
                      <div className="msc-ready-panel">
                        <CheckCircle2 size={18} />
                        <div>
                          <strong>Ready to call</strong>
                          <p>
                            The request will be sent to your Android phone. Android will dial only through the configured Office SIM. If Android blocks automatic dialling, tap the call notification on the phone to confirm; otherwise the request expires without dialling.
                          </p>
                        </div>
                      </div>
                    ) : (
                      <div className="msc-error-panel">
                        <AlertCircle size={18} />
                        <div>
                          <strong>
                            {context.failure_code
                              ? `Cannot place call (${context.failure_code})`
                              : 'Cannot place call'}
                          </strong>
                          <p>
                            {context.failure_message ||
                              'This device is not ready for Mobile SIM calling.'}
                          </p>
                          {contextGuidance ? (
                            <p className="msc-guidance">{contextGuidance}</p>
                          ) : null}
                        </div>
                      </div>
                    )}

                    {startError ? (
                      <div className="msc-alert is-error">
                        <AlertCircle size={16} />
                        <span>
                          {startError}
                          {hasPendingAttempt ? (
                            <em className="msc-retry-note">
                              Press Retry start request to safely reuse the same request ID.
                            </em>
                          ) : null}
                        </span>
                      </div>
                    ) : null}

                    <div className="msc-actions">
                      <button
                        type="button"
                        className="msc-btn-secondary"
                        onClick={() =>
                          loadContext(chooser.phone, chooser.contact)
                        }
                        disabled={startingCall || contextLoading}
                      >
                        <RefreshCw size={14} /> Refresh status
                      </button>
                      <button
                        type="button"
                        className="msc-btn-primary"
                        onClick={startRemoteCall}
                        disabled={
                          !context.eligible || startingCall || contextLoading
                        }
                      >
                        {startingCall ? (
                          <>
                            <Loader2 size={16} className="msc-spin" />{' '}
                            Sending request…
                          </>
                        ) : hasPendingAttempt ? (
                          <>
                            <RefreshCw size={16} /> Retry start request
                          </>
                        ) : (
                          <>
                            <PhoneCall size={16} /> Start call
                          </>
                        )}
                      </button>
                    </div>

                    {!context.eligible && dooctiAvailable ? (
                      <button
                        type="button"
                        className="msc-btn-link"
                        onClick={handleChooseDoocti}
                      >
                        Call via DooCTI instead
                      </button>
                    ) : null}

                    {!context.eligible ? (
                      <p className="msc-hint">
                        Troubleshooting: open WA Plus CRM on your Android phone → Settings → Remote Calling to check consent, permissions, notifications, battery optimisation and the verified Office SIM.
                      </p>
                    ) : null}
                  </>
                ) : null}
              </div>
            )}
              </>
            ) : null}

            {/* Live remote call display */}
            {displayMode === 'request' && activeRequest ? (
              <>
                <div className="msc-call-hero">
                  <div className="msc-incall-top">
                    <span
                      className="msc-incall-sim-pill"
                      title={`${requestSimText} — Mobile SIM`}
                    >
                      <Smartphone size={13} />
                      <span>{activeSimLabel} • Mobile SIM</span>
                    </span>
                  </div>
                  <div
                    className={`msc-incall-avatar ${
                      activeMeta?.tone || 'is-pending'
                    }`}
                    aria-hidden="true"
                  >
                    {activeInitials}
                  </div>
                  <h3 id="msc-popup-title" className="msc-incall-name">
                    {activeTitleName}
                  </h3>
                  {activeSubtitlePhone ? (
                    <span className="msc-incall-phone">
                      {activeSubtitlePhone}
                    </span>
                  ) : null}
                  <div className="msc-incall-status-pill" role="status">
                    <span
                      className={`msc-incall-status-dot ${
                        activeMeta?.tone || 'is-pending'
                      }`}
                    />
                    <span>{activeStatusLabel}</span>
                    {showDuration ? (
                      <>
                        <span className="msc-incall-divider" />
                        <span className="msc-incall-duration">
                          {formatDuration(displayDurationSeconds)}
                        </span>
                      </>
                    ) : null}
                  </div>
                  {activeMeta?.description ? (
                    <p className="msc-status-desc">{activeMeta.description}</p>
                  ) : null}

                  {showFailurePanel ? (
                    <div
                      className={`msc-failure-panel ${
                        activeStatus === 'CANCELLED' ? 'is-neutral' : ''
                      }`}
                    >
                      <AlertCircle size={16} />
                      <div>
                        {activeFailureCode ? (
                          <span className="msc-failure-code">
                            {activeFailureCode}
                          </span>
                        ) : null}
                        {activeRequest.failure_message ? (
                          <p>{activeRequest.failure_message}</p>
                        ) : null}
                        {activeFailureGuidance ? (
                          <p className="msc-guidance">{activeFailureGuidance}</p>
                        ) : null}
                      </div>
                    </div>
                  ) : null}
                </div>

                <div className="msc-incall-controls">
                  {activeRequest.can_cancel ? (
                    <button
                      type="button"
                      className="msc-btn-danger msc-incall-cancel-btn"
                      onClick={handleCancelRequest}
                      disabled={cancelling}
                    >
                      {cancelling ? (
                        <>
                          <Loader2 size={15} className="msc-spin" />{' '}
                          Cancelling…
                        </>
                      ) : (
                        <>
                          <PhoneOff size={15} /> Cancel request
                        </>
                      )}
                    </button>
                  ) : null}

                  {activeRequest.can_end_call ? (
                    <button
                      type="button"
                      className={`msc-incall-end-btn ${
                        endRequested && !activeTerminal ? 'is-pending' : ''
                      }`}
                      onClick={handleEndCall}
                      disabled={ending || (endRequested && !activeTerminal)}
                    >
                      {ending ? (
                        <>
                          <Loader2 size={16} className="msc-spin" /> Sending
                          end call request…
                        </>
                      ) : endRequested && !activeTerminal ? (
                        <>
                          <Clock size={16} /> End Call requested — waiting for
                          phone
                        </>
                      ) : (
                        <>
                          <PhoneOff size={16} /> End Call
                        </>
                      )}
                    </button>
                  ) : null}

                  {!activeTerminal &&
                  ['DIALLING', 'CONNECTED'].includes(activeStatus) &&
                  !activeRequest.can_end_call ? (
                    <span className="msc-end-note">
                      End Call is not available from the web on this Android
                      device — end the call on the phone.
                    </span>
                  ) : null}

                  {activeTerminal && activeRequest.call_log_id ? (
                    <button
                      type="button"
                      className="msc-btn-secondary"
                      onClick={() => {
                        closePopup();
                        navigate('/communication/calls');
                      }}
                    >
                      View Call Logs
                    </button>
                  ) : null}
                </div>

                {actionError ? (
                  <div className="msc-alert is-error msc-inline-alert">
                    <AlertCircle size={15} />
                    <span>{actionError}</span>
                  </div>
                ) : null}
                {actionMessage ? (
                  <div className="msc-alert is-success msc-inline-alert">
                    <CheckCircle2 size={15} />
                    <span>{actionMessage}</span>
                  </div>
                ) : null}

                {endRequested && !activeTerminal ? (
                  <p className="msc-hint msc-end-hint">
                    End Call was requested from the web. This screen changes to
                    Call ended only after the Android phone confirms the call
                    actually ended. If the call stays active, end it on the
                    phone.
                  </p>
                ) : null}

                {showTeamHandoff ? (
                  <section
                    className="msc-incall-handoff"
                    aria-label="Team callback handoff"
                  >
                    <div className="msc-incall-handoff-head">
                      <span className="msc-incall-handoff-title">
                        <Users size={15} /> Hand off callback to a teammate
                      </span>
                      <button
                        type="button"
                        className="msc-incall-handoff-toggle"
                        onClick={toggleHandoffPanel}
                        aria-expanded={handoffOpen}
                      >
                        {handoffOpen ? 'Hide' : 'Choose teammate'}
                      </button>
                    </div>
                    <p className="msc-incall-handoff-note">
                      Callback handoff only: live cellular call audio cannot be
                      transferred between Android phones. The selected teammate
                      places a new outbound call to{' '}
                      <strong>{activeTitleName}</strong> from their own
                      registered Android phone and Office SIM. Your current call
                      is not transferred.
                    </p>
                    {!handoffOpen && handoffMessage ? (
                      <div className="msc-alert is-success">
                        <CheckCircle2 size={15} />
                        <span>{handoffMessage}</span>
                      </div>
                    ) : null}

                    {handoffOpen ? (
                      <div className="msc-incall-handoff-body">
                        {handoffError ? (
                          <div className="msc-alert is-error">
                            <AlertCircle size={15} />
                            <span>{handoffError}</span>
                          </div>
                        ) : null}
                        {handoffMessage ? (
                          <div className="msc-alert is-success">
                            <CheckCircle2 size={15} />
                            <span>{handoffMessage}</span>
                          </div>
                        ) : null}

                        {teamTargetsLoading ? (
                          <div className="msc-incall-handoff-loading">
                            <Loader2 size={15} className="msc-spin" />
                            <span>
                              Checking eligible teammates and their registered
                              Android devices…
                            </span>
                          </div>
                        ) : teamTargetsError ? (
                          <>
                            <div className="msc-alert is-error">
                              <AlertCircle size={15} />
                              <span>{teamTargetsError}</span>
                            </div>
                            <div className="msc-incall-handoff-actions">
                              <button
                                type="button"
                                className="msc-btn-secondary msc-btn-sm"
                                onClick={loadTeamTargets}
                              >
                                <RefreshCw size={14} /> Retry teammate check
                              </button>
                            </div>
                          </>
                        ) : teamTargets.length === 0 ? (
                          <p className="msc-incall-handoff-empty">
                            No eligible teammate with an online, registered
                            Android device is available right now. Inactive
                            accounts, offline devices and phones already on a
                            call are excluded.
                          </p>
                        ) : (
                          <>
                            <label className="msc-handoff-field">
                              Teammate
                              <select
                                value={handoffTargetId}
                                onChange={(event) => {
                                  setHandoffTargetId(event.target.value);
                                  setHandoffError(null);
                                  setHandoffMessage('');
                                  handoffAttemptRef.current = null;
                                }}
                                disabled={handoffSending}
                              >
                                <option value="">
                                  Select an eligible teammate…
                                </option>
                                {teamTargets.map((target) => (
                                  <option
                                    key={target.employee_id}
                                    value={String(target.employee_id)}
                                  >
                                    {target.name}
                                    {target.role ? ` · ${target.role}` : ''}
                                    {target.department
                                      ? ` · ${target.department}`
                                      : ''}
                                  </option>
                                ))}
                              </select>
                            </label>

                            {selectedTeamTarget ? (
                              <div className="msc-handoff-target-meta">
                                <span className="msc-handoff-chip">
                                  <Smartphone size={12} />{' '}
                                  {selectedTeamTarget.device?.device_label ||
                                    selectedTeamTarget.device?.model ||
                                    selectedTeamTarget.device?.device_id}
                                </span>
                                <span
                                  className={`msc-handoff-chip ${
                                    selectedTeamTarget.device?.online
                                      ? 'is-ok'
                                      : 'is-warn'
                                  }`}
                                >
                                  {selectedTeamTarget.device?.online
                                    ? 'Device online'
                                    : 'Device offline'}
                                </span>
                                {selectedTeamTarget.device
                                  ?.background_polling ? (
                                  <span className="msc-handoff-chip">
                                    Background polling
                                  </span>
                                ) : null}
                                {selectedTeamTarget.device?.can_end_call ? (
                                  <span className="msc-handoff-chip">
                                    Web End Call supported
                                  </span>
                                ) : null}
                              </div>
                            ) : null}

                            <label className="msc-handoff-field">
                              Handoff note (optional)
                              <textarea
                                rows={2}
                                value={handoffNote}
                                onChange={(event) =>
                                  setHandoffNote(event.target.value)
                                }
                                disabled={handoffSending}
                                placeholder="Context for the callback, e.g. customer asked to be called after 5 PM…"
                              />
                            </label>

                            <div className="msc-incall-handoff-actions">
                              <button
                                type="button"
                                className="msc-handoff-submit"
                                onClick={handleSendHandoff}
                                disabled={!handoffTargetId || handoffSending}
                              >
                                {handoffSending ? (
                                  <>
                                    <Loader2 size={15} className="msc-spin" />{' '}
                                    Sending callback handoff…
                                  </>
                                ) : (
                                  <>
                                    <PhoneForwarded size={15} /> Send callback
                                    handoff
                                  </>
                                )}
                              </button>
                            </div>
                          </>
                        )}
                      </div>
                    ) : null}
                  </section>
                ) : null}

                <div className="msc-details">
                  <DetailRow
                    label="Employee"
                    value={activeRequest.employee_name || '—'}
                  />
                  <DetailRow
                    label="Calling method"
                    value={
                      activeRequest.calling_method_label ||
                      'Call via Mobile SIM'
                    }
                    sub={activeRequest.call_origin || 'Web to Mobile SIM'}
                  />
                  <DetailRow
                    label="Registered device"
                    value={
                      activeRequest.device_label ||
                      activeRequest.device_id ||
                      '—'
                    }
                    sub={activeRequest.device_id || null}
                  />
                  <DetailRow label="Office SIM" value={requestSimText} />
                </div>

                {historyEntries.length > 0 ? (
                  <details className="msc-history">
                    <summary>
                      Status history ({historyEntries.length})
                      <ChevronDown size={14} />
                    </summary>
                    <ul>
                      {historyEntries.map((entry, index) => {
                        const entryStatus = String(
                          entry?.status || ''
                        ).toUpperCase();
                        const entryLabel =
                          entry?.label ||
                          STATUS_META[entryStatus]?.label ||
                          entryStatus.replace(/_/g, ' ');
                        return (
                          <li
                            key={`${entryStatus}-${entry?.at || index}-${index}`}
                            className="msc-history-item"
                          >
                            <span className="msc-history-dot" />
                            <span className="msc-history-label">
                              {entryLabel}
                              {entry?.failure_code ? (
                                <code>{entry.failure_code}</code>
                              ) : null}
                            </span>
                            <span className="msc-history-time">
                              {formatServerTime(entry?.at)}
                            </span>
                          </li>
                        );
                      })}
                    </ul>
                  </details>
                ) : null}

          <section className="msc-section">
            <label className="msc-section-title" htmlFor="msc-call-notes">
              <FileText size={14} /> Call notes
            </label>
            <textarea
              id="msc-call-notes"
              className="msc-textarea"
              rows={2}
              value={notes}
              onChange={(event) => {
                setNotes(event.target.value);
                setNotesDirty(true);
              }}
              placeholder="Add call outcome, customer requirement or next step…"
            />
            <div className="msc-section-actions">
              {notesDirty ? (
                <span className="msc-unsaved">Unsaved changes</span>
              ) : (
                <span />
              )}
              <button
                type="button"
                className="msc-btn-secondary msc-btn-sm"
                onClick={handleSaveNotes}
                disabled={savingNotes}
              >
                {savingNotes ? (
                  <>
                    <Loader2 size={14} className="msc-spin" /> Saving…
                  </>
                ) : (
                  <>
                    <Save size={14} /> Save notes
                  </>
                )}
              </button>
            </div>
          </section>

          <section className="msc-section msc-followup-section">
            <div className="msc-followup-head">
              <span className="msc-section-title">
                <Calendar size={14} /> Follow-up
              </span>
              {!activeRequest.followup_scheduled &&
              activeRequest.lead_id ? (
                <button
                  type="button"
                  className="msc-btn-link"
                  onClick={() => setShowFollowup((value) => !value)}
                >
                  {showFollowup ? 'Hide' : 'Schedule follow-up'}
                </button>
              ) : null}
            </div>

            {activeRequest.followup_scheduled ? (
              <div className="msc-success-inline">
                <CheckCircle2 size={14} />
                <span>
                  Follow-up scheduled
                  {activeRequest.followup_id
                    ? ` (#${activeRequest.followup_id})`
                    : ''}
                  .
                </span>
              </div>
            ) : !activeRequest.lead_id ? (
              <p className="msc-hint">
                Follow-up can be scheduled when the call is linked to a lead.
              </p>
            ) : null}

            {showFollowup &&
            !activeRequest.followup_scheduled &&
            activeRequest.lead_id ? (
              <div className="msc-followup-form">
                <div className="msc-form-row">
                  <label>
                    Date
                    <input
                      type="date"
                      value={followupDate}
                      onChange={(event) => setFollowupDate(event.target.value)}
                    />
                  </label>
                  <label>
                    Time
                    <input
                      type="text"
                      value={followupTime}
                      onChange={(event) => setFollowupTime(event.target.value)}
                      placeholder="10:00 AM"
                      maxLength={30}
                    />
                  </label>
                </div>
                <div className="msc-form-row">
                  <label>
                    Type
                    <select
                      value={followupType}
                      onChange={(event) => setFollowupType(event.target.value)}
                    >
                      <option value="CALL">Call</option>
                      <option value="WHATSAPP">WhatsApp</option>
                      <option value="EMAIL">Email</option>
                      <option value="MEETING">Meeting</option>
                    </select>
                  </label>
                  <label>
                    Priority
                    <select
                      value={followupPriority}
                      onChange={(event) =>
                        setFollowupPriority(event.target.value)
                      }
                    >
                      <option value="LOW">Low</option>
                      <option value="MEDIUM">Medium</option>
                      <option value="HIGH">High</option>
                    </select>
                  </label>
                </div>
                <label className="msc-full-field">
                  Follow-up notes
                  <textarea
                    className="msc-textarea"
                    rows={2}
                    value={followupNotes}
                    onChange={(event) => setFollowupNotes(event.target.value)}
                    placeholder="Optional objective for the follow-up…"
                  />
                </label>
                <button
                  type="button"
                  className="msc-btn-primary msc-btn-sm"
                  onClick={handleScheduleFollowup}
                  disabled={schedulingFollowup || !followupDate}
                >
                  {schedulingFollowup ? (
                    <>
                      <Loader2 size={14} className="msc-spin" /> Scheduling…
                    </>
                  ) : (
                    <>
                      <Calendar size={14} /> Schedule follow-up
                    </>
                  )}
                </button>
              </div>
            ) : null}

            {interactionError ? (
              <div className="msc-alert is-error">
                <AlertCircle size={15} />
                <span>{interactionError}</span>
              </div>
            ) : null}
            {interactionMessage ? (
              <div className="msc-alert is-success">
                <CheckCircle2 size={15} />
                <span>{interactionMessage}</span>
              </div>
            ) : null}
          </section>

          <div className="msc-popup-foot">
            <span>
              <User size={13} /> {activeRequest.employee_name || 'Employee'}
            </span>
            <span>Source: {activeRequest.call_origin || 'Web to Mobile SIM'}</span>
          </div>
              </>
            ) : null}

            {/* Live Voice Gateway call display (WebRTC/SIP softphone + gateway SIM) */}
            {displayMode === 'gateway' ? (
              <VoiceGatewayPanel mode="live" gateway={gateway} />
            ) : null}

            {/* Live device-originated call display (incoming / native dialler / mobile app) */}
            {displayMode === 'device' && activeDeviceCall ? (
              <>
                <div className="msc-call-hero">
                  <div className="msc-incall-top">
                    <span
                      className="msc-incall-sim-pill"
                      title={`${deviceOriginLabel}${
                        deviceSimLabel ? ` — ${deviceSimLabel}` : ''
                      }`}
                    >
                      <Smartphone size={13} />
                      <span>
                        {deviceOriginLabel}
                        {deviceSimLabel ? ` • ${deviceSimLabel}` : ''}
                      </span>
                    </span>
                  </div>
                  <div
                    className={`msc-incall-avatar ${
                      activeDeviceMeta?.tone || 'is-pending'
                    }`}
                    aria-hidden="true"
                  >
                    {deviceInitials}
                  </div>
                  <h3 id="msc-popup-title" className="msc-incall-name">
                    {deviceTitleName}
                  </h3>
                  {deviceSubtitlePhone ? (
                    <span className="msc-incall-phone">
                      {deviceSubtitlePhone}
                    </span>
                  ) : null}
                  <div className="msc-incall-status-pill" role="status">
                    <span
                      className={`msc-incall-status-dot ${
                        activeDeviceMeta?.tone || 'is-pending'
                      }`}
                    />
                    <span>{activeDeviceStatusLabel}</span>
                    {showDeviceDuration ? (
                      <>
                        <span className="msc-incall-divider" />
                        <span className="msc-incall-duration">
                          {formatDuration(deviceDisplayDurationSeconds)}
                        </span>
                      </>
                    ) : null}
                  </div>
                  {activeDeviceMeta?.description ? (
                    <p className="msc-status-desc">
                      {activeDeviceMeta.description}
                    </p>
                  ) : null}

                  {showDeviceFailurePanel ? (
                    <div className="msc-failure-panel">
                      <AlertCircle size={16} />
                      <div>
                        {deviceFailureCode ? (
                          <span className="msc-failure-code">
                            {deviceFailureCode}
                          </span>
                        ) : null}
                        {activeDeviceCall.failure_message ? (
                          <p>{activeDeviceCall.failure_message}</p>
                        ) : null}
                        {deviceFailureGuidance ? (
                          <p className="msc-guidance">{deviceFailureGuidance}</p>
                        ) : null}
                      </div>
                    </div>
                  ) : null}
                </div>

                <div className="msc-incall-controls">
                  {activeDeviceTerminal ? (
                    <button
                      type="button"
                      className="msc-btn-secondary"
                      onClick={closeDeviceCall}
                    >
                      <X size={15} /> Dismiss
                    </button>
                  ) : (
                    <span className="msc-end-note">
                      This call started on your Android phone. Control it on the
                      phone — web call controls are not available for
                      device-originated calls.
                    </span>
                  )}
                </div>

                <div className="msc-details">
                  <DetailRow
                    label="Employee"
                    value={activeDeviceCall.employee_name || '—'}
                  />
                  <DetailRow
                    label="Call source"
                    value={deviceOriginLabel}
                    sub={
                      deviceDirectionLabel
                        ? `${deviceDirectionLabel} call`
                        : activeDeviceCall.call_origin || null
                    }
                  />
                  <DetailRow
                    label="Calling method"
                    value={
                      activeDeviceCall.calling_method_label ||
                      'Call via Mobile SIM'
                    }
                    sub={activeDeviceCall.call_origin || 'Mobile call'}
                  />
                  <DetailRow
                    label="Registered device"
                    value={
                      activeDeviceCall.device_label ||
                      activeDeviceCall.device_id ||
                      '—'
                    }
                    sub={activeDeviceCall.device_id || null}
                  />
                  <DetailRow label="Office SIM" value={deviceSimText} />
                  <DetailRow
                    label="SIM verification"
                    value={deviceSimMatchMeta.label}
                    badge={deviceSimMatchKey}
                    badgeTone={deviceSimMatchMeta.tone}
                    sub={deviceSimMatchMeta.description}
                  />
                  {activeDeviceTerminal ? (
                    <DetailRow
                      label="Outcome"
                      value={deviceOutcomeLabel || '—'}
                      sub={deviceOutcome || null}
                    />
                  ) : null}
                  {activeDeviceTerminal &&
                  activeDeviceCall.duration_confirmed ? (
                    <DetailRow
                      label="Duration"
                      value={formatDuration(
                        activeDeviceCall.duration_seconds
                      )}
                      sub="Confirmed by Android Call Log"
                    />
                  ) : null}
                  {activeDeviceTerminal &&
                  !activeDeviceCall.duration_confirmed ? (
                    <DetailRow
                      label="Duration"
                      value="Not confirmed"
                      sub="No exact connected duration from Android Call Log."
                    />
                  ) : null}
                </div>

                {deviceHistoryEntries.length > 0 ? (
                  <details className="msc-history">
                    <summary>
                      Status history ({deviceHistoryEntries.length})
                      <ChevronDown size={14} />
                    </summary>
                    <ul>
                      {deviceHistoryEntries.map((entry, index) => {
                        const entryStatus = String(
                          entry?.status || ''
                        ).toUpperCase();
                        const entryLabel =
                          entry?.label ||
                          DEVICE_STATUS_META[entryStatus]?.label ||
                          entryStatus.replace(/_/g, ' ');
                        return (
                          <li
                            key={`${entryStatus}-${entry?.at || index}-${index}`}
                            className="msc-history-item"
                          >
                            <span className="msc-history-dot" />
                            <span className="msc-history-label">
                              {entryLabel}
                              {entry?.failure_code ? (
                                <code>{entry.failure_code}</code>
                              ) : null}
                            </span>
                            <span className="msc-history-time">
                              {formatServerTime(entry?.at)}
                            </span>
                          </li>
                        );
                      })}
                    </ul>
                  </details>
                ) : null}

                <div className="msc-popup-foot">
                  <span>
                    <User size={13} />{' '}
                    {activeDeviceCall.employee_name || 'Employee'}
                  </span>
                  <span>
                    Source:{' '}
                    {activeDeviceCall.call_origin || deviceOriginLabel}
                  </span>
                </div>
              </>
            ) : null}
          </div>
        </section>
      )}
    </div>
  );
};

export default MobileSimCallWidget;
