export const GATEWAY_STATUS_META = {
  ONLINE: { label: 'Online', tone: 'green' },
  OFFLINE: { label: 'Offline', tone: 'amber' },
  PENDING_PAIRING: { label: 'Pending pairing', tone: 'amber' },
  DISABLED: { label: 'Disabled', tone: 'red' },
};

export const CHANNEL_STATUS_META = {
  ONLINE: { label: 'Online', tone: 'green' },
  OFFLINE: { label: 'Offline', tone: 'amber' },
  DISABLED: { label: 'Disabled', tone: 'red' },
};

export const SOFTPHONE_STATUS_META = {
  ONLINE: { label: 'Online', tone: 'green' },
  OFFLINE: { label: 'Offline', tone: 'amber' },
};

export const REASON_LABELS = {
  AWAITING_PAIRING:
    'Waiting for the gateway device to pair with a one-time code.',
  AWAITING_HEARTBEAT:
    'Waiting for the gateway device to send an authenticated heartbeat.',
  PAIRED_AWAITING_HEARTBEAT:
    'Paired; waiting for the first authenticated gateway heartbeat.',
  ENABLED_AWAITING_HEARTBEAT:
    'Enabled; waiting for an authenticated gateway heartbeat.',
  NOT_REPORTED_IN_HEARTBEAT:
    'This SIM channel was not reported in the latest gateway heartbeat.',
  CHANNEL_NOT_REGISTERED:
    'The gateway reported that this SIM is not registered on the cellular network.',
  SIM_PHONE_MISMATCH:
    'The SIM phone number reported by the gateway does not match this channel.',
  SIM_ICCID_MISMATCH:
    'The SIM ICCID reported by the gateway does not match this channel.',
  SIM_SLOT_MISMATCH:
    'The SIM slot reported by the gateway does not match this channel.',
  DISABLED_BY_ADMIN: 'Disabled by an administrator.',
  GATEWAY_DISABLED: 'The gateway is disabled by an administrator.',
  GATEWAY_OFFLINE:
    'The gateway is offline; waiting for a fresh authenticated heartbeat.',
  CONFIGURATION_CHANGED:
    'SIM configuration changed; waiting for a fresh matching heartbeat.',
  HEARTBEAT_TIMEOUT:
    'No authenticated heartbeat arrived before the offline timeout.',
};

export const gatewayStatusMeta = (status) =>
  GATEWAY_STATUS_META[String(status || '').toUpperCase()] || {
    label: String(status || 'Unknown').replace(/_/g, ' '),
    tone: 'slate',
  };

export const channelStatusMeta = (status) =>
  CHANNEL_STATUS_META[String(status || '').toUpperCase()] || {
    label: String(status || 'Unknown').replace(/_/g, ' '),
    tone: 'slate',
  };

export const softphoneStatusMeta = (assignment) => {
  const online = Boolean(assignment?.softphone_online);
  const key = online ? 'ONLINE' : 'OFFLINE';
  return SOFTPHONE_STATUS_META[key];
};

export const formatStatusReason = (reason) => {
  const raw = String(reason || '').trim();
  if (!raw) return '';
  const key = raw.toUpperCase();
  if (REASON_LABELS[key]) return REASON_LABELS[key];
  return `${raw.replace(/_/g, ' ')}.`;
};

const parseServerDate = (value) => {
  if (!value) return null;
  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? null : value;
  }
  const text = String(value).trim();
  if (!text) return null;
  // The API stores IST as naive datetimes; add the IST offset before parsing.
  const hasZone = /([zZ]|[+-]\d{2}:?\d{2})$/.test(text);
  const parsed = new Date(hasZone ? text : `${text}+05:30`);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
};

export const formatDateTime = (value, fallback = '') => {
  const parsed = parseServerDate(value);
  if (!parsed) return fallback;
  return parsed.toLocaleString('en-IN', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
};

export const formatTime = (value, fallback = '') => {
  const parsed = parseServerDate(value);
  if (!parsed) return fallback;
  return parsed.toLocaleTimeString('en-IN', {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
};

export const formatFileVersion = (gateway) => {
  const parts = [];
  if (gateway?.firmware_version) parts.push(`FW ${gateway.firmware_version}`);
  if (gateway?.software_version) parts.push(`SW ${gateway.software_version}`);
  return parts.join(' · ');
};

export const getApiErrorMessage = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail.trim();
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (typeof item === 'string') return item;
        if (!item || typeof item !== 'object') return '';
        const loc = Array.isArray(item.loc)
          ? item.loc.filter((part) => part !== 'body').join('.')
          : '';
        const msg = item.msg || item.message || '';
        return [loc, msg].filter(Boolean).join(': ');
      })
      .filter(Boolean);
    if (parts.length) return parts.join(' · ');
  }
  if (detail && typeof detail === 'object') {
    if (typeof detail.message === 'string' && detail.message.trim()) {
      return detail.message.trim();
    }
    if (typeof detail.msg === 'string' && detail.msg.trim()) {
      return detail.msg.trim();
    }
  }
  const responseMessage = error?.response?.data?.message;
  if (typeof responseMessage === 'string' && responseMessage.trim()) {
    return responseMessage.trim();
  }
  if (typeof error?.message === 'string' && error.message.trim()) {
    return error.message.trim();
  }
  return fallback;
};

export const copyTextToClipboard = async (text) => {
  const value = String(text ?? '');
  if (!value) return false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch {
    // Fall through to the legacy copy path; some admin browsers deny clipboard.
  }
  try {
    const textarea = document.createElement('textarea');
    textarea.value = value;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    document.body.appendChild(textarea);
    textarea.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(textarea);
    return ok;
  } catch {
    return false;
  }
};

const PASSWORD_ALPHABET =
  'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789';

export const generateSipPassword = (length = 24) => {
  const target = Math.max(8, Math.min(128, Number(length) || 24));
  const cryptoApi = globalThis.crypto;
  if (!cryptoApi?.getRandomValues) {
    throw new Error('Secure random generation is not available in this browser.');
  }
  const limit = 256 - (256 % PASSWORD_ALPHABET.length);
  let result = '';
  while (result.length < target) {
    const bytes = new Uint8Array(target * 2);
    cryptoApi.getRandomValues(bytes);
    for (const byte of bytes) {
      if (byte < limit) {
        result += PASSWORD_ALPHABET[byte % PASSWORD_ALPHABET.length];
        if (result.length >= target) break;
      }
    }
  }
  return result;
};

export const normalizePhoneDisplay = (value) => String(value || '').trim();

export const employeeDisplayName = (employee) => {
  if (!employee) return 'Employee';
  const name = String(employee.name || employee.username || '').trim();
  return name || `Employee #${employee.id}`;
};
