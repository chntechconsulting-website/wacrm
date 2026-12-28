/**
 * Shared call-recording presentation and polling helpers.
 *
 * The API exposes both the historic `recording_status` values and additive
 * normalized metadata (`recording_state`, `recording_available`). These
 * helpers keep every UI decision consistent and guarantee that a Play button
 * is only shown when an actual playable URL is present.
 */

export const RECORDING_STATES = Object.freeze({
  PENDING: 'Pending',
  PROCESSING: 'Processing',
  READY: 'Ready',
  FAILED: 'Failed',
  UNAVAILABLE: 'Unavailable',
});

export const RECORDING_POLL_WINDOW_MS = 10 * 60 * 1000;
export const FAST_POLL_MIN_MS = 20 * 1000;
export const FAST_POLL_MAX_MS = 3 * 60 * 1000;

const TERMINAL_CALL_STATUSES = new Set([
  'COMPLETED',
  'MISSED',
  'BUSY',
  'FAILED',
  'NO_ANSWER',
  'NO ANSWER',
  'NOANSWER',
  'NOT_ANSWERED',
  'NOT ANSWERED',
  'CANCELED',
  'CANCELLED',
  'HANGUP',
  'ABANDON',
  'ABANDONED',
  'REJECTED',
]);

const normalizeApiState = (value) => {
  const clean = String(value || '').trim().toLowerCase();
  if (clean === 'pending') return RECORDING_STATES.PENDING;
  if (clean === 'processing') return RECORDING_STATES.PROCESSING;
  if (clean === 'ready') return RECORDING_STATES.READY;
  if (clean === 'failed') return RECORDING_STATES.FAILED;
  if (clean === 'unavailable') return RECORDING_STATES.UNAVAILABLE;
  return null;
};

export const hasPlayableRecording = (log) =>
  Boolean(String(log?.recording_url || '').trim());

export const normalizeRecordingState = (log) => {
  if (!log || typeof log !== 'object') return RECORDING_STATES.UNAVAILABLE;
  const hasUrl = hasPlayableRecording(log);
  const rawStatus = String(log.recording_status || '').trim().toUpperCase();
  const apiState = normalizeApiState(log.recording_state);

  if (apiState === RECORDING_STATES.FAILED) return RECORDING_STATES.FAILED;
  if (apiState === RECORDING_STATES.UNAVAILABLE) return RECORDING_STATES.UNAVAILABLE;
  if (apiState === RECORDING_STATES.PENDING) return RECORDING_STATES.PENDING;
  if (apiState === RECORDING_STATES.PROCESSING) return RECORDING_STATES.PROCESSING;
  if (apiState === RECORDING_STATES.READY) {
    return hasUrl ? RECORDING_STATES.READY : RECORDING_STATES.UNAVAILABLE;
  }

  if (rawStatus === 'UPLOAD_FAILED' || rawStatus === 'VERIFICATION_FAILED') {
    return RECORDING_STATES.FAILED;
  }
  if (rawStatus === 'RECORDING_UNAVAILABLE' || rawStatus === 'UNAVAILABLE') {
    return RECORDING_STATES.UNAVAILABLE;
  }
  if (rawStatus.includes('PROCESSING')) return RECORDING_STATES.PROCESSING;
  if (rawStatus === 'PENDING_SYNC' || rawStatus === 'PENDING') {
    return RECORDING_STATES.PENDING;
  }
  if (
    rawStatus === 'AVAILABLE' ||
    rawStatus === 'RECORDING_AVAILABLE' ||
    rawStatus === 'SYNCED' ||
    log.recording_available === true
  ) {
    return hasUrl ? RECORDING_STATES.READY : RECORDING_STATES.UNAVAILABLE;
  }
  // Legacy rows without status metadata can still be played when they carry a
  // resolved URL; a URL by itself is never sufficient if an explicit failed or
  // pending status was returned above.
  if (hasUrl) return RECORDING_STATES.READY;
  return RECORDING_STATES.UNAVAILABLE;
};

export const isActiveCallLog = (log) => {
  const status = String(log?.call_status || '').trim().toUpperCase();
  if (!status) return false;
  return !TERMINAL_CALL_STATUSES.has(status);
};

const readNow = (nowOption) => {
  if (typeof nowOption === 'function') {
    const value = Number(nowOption());
    return Number.isFinite(value) ? value : Date.now();
  }
  if (typeof nowOption === 'number' && Number.isFinite(nowOption)) {
    return nowOption;
  }
  return Date.now();
};

const isRecentLog = (log, nowMs, windowMs) => {
  const rawTime = log?.ended_at || log?.started_at || log?.created_at;
  if (!rawTime) return true;
  const parsed = Date.parse(rawTime);
  if (!Number.isFinite(parsed)) return true;
  return nowMs - parsed <= windowMs;
};

export const shouldPollCallLogs = (logs, options = {}) => {
  if (!Array.isArray(logs) || logs.length === 0) return false;
  const nowMs = readNow(options.now);
  const windowMs =
    Number.isFinite(Number(options.windowMs)) && Number(options.windowMs) > 0
      ? Number(options.windowMs)
      : RECORDING_POLL_WINDOW_MS;
  return logs.some((log) => {
    if (isActiveCallLog(log)) return true;
    const state = normalizeRecordingState(log);
    if (
      state !== RECORDING_STATES.PENDING &&
      state !== RECORDING_STATES.PROCESSING
    ) {
      return false;
    }
    return isRecentLog(log, nowMs, windowMs);
  });
};

export const shouldContinueFastPolling = ({
  logs,
  elapsedMs,
  now,
  minMs = FAST_POLL_MIN_MS,
  maxMs = FAST_POLL_MAX_MS,
  windowMs = RECORDING_POLL_WINDOW_MS,
} = {}) => {
  const elapsed = Number(elapsedMs) || 0;
  const safeMin = Number.isFinite(Number(minMs)) && Number(minMs) >= 0 ? Number(minMs) : FAST_POLL_MIN_MS;
  const safeMax = Number.isFinite(Number(maxMs)) && Number(maxMs) >= 0 ? Number(maxMs) : FAST_POLL_MAX_MS;
  if (elapsed >= safeMax) return false;
  if (elapsed < safeMin) return true;
  return shouldPollCallLogs(logs, { now, windowMs });
};
