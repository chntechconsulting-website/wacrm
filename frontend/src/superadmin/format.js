// The platform API serialises naive UTC datetimes (datetime.utcnow) without a
// timezone suffix. JavaScript would otherwise parse them as local time, which
// shifts every timestamp by the browser's UTC offset. Match the CRM convention
// (frontend/src/utils/dateUtils.js) and treat those values as UTC.
const parseDate = (value) => {
  if (!value) return null;
  if (value instanceof Date) return value;
  if (typeof value === 'string') {
    const text = value.trim();
    if (!text) return null;
    const hasTime = text.includes('T');
    const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(text);
    return new Date(hasTime && !hasZone ? `${text}Z` : text);
  }
  return new Date(value);
};

const safeDate = (value) => {
  const date = parseDate(value);
  if (!date || Number.isNaN(date.getTime())) return null;
  return date;
};

export const formatDate = (value) => {
  const date = safeDate(value);
  if (!date) return '—';
  return date.toLocaleDateString(undefined, {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  });
};

export const formatDateTime = (value) => {
  const date = safeDate(value);
  if (!date) return '—';
  return date.toLocaleString(undefined, {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
};

export const formatTime = (value) => {
  const date = safeDate(value);
  if (!date) return '—';
  return date.toLocaleTimeString(undefined, {
    hour: '2-digit',
    minute: '2-digit',
  });
};

export const timeAgo = (value) => {
  const date = safeDate(value);
  if (!date) return '—';
  const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
  if (seconds < 60) return 'just now';
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  return formatDate(value);
};

export const humanBytes = (value) => {
  const size = Number(value);
  if (!Number.isFinite(size) || size < 0) return '—';
  if (size < 1024) return `${Math.round(size)} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let result = size / 1024;
  let index = 0;
  while (result >= 1024 && index < units.length - 1) {
    result /= 1024;
    index += 1;
  }
  return `${result.toFixed(result >= 100 ? 0 : 1)} ${units[index]}`;
};

export const formatNumber = (value) => {
  const number = Number(value);
  if (!Number.isFinite(number)) return '0';
  return number.toLocaleString();
};

export const formatCurrency = (value, currency = 'INR') => {
  if (value === null || value === undefined || value === '') return '—';
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  try {
    return new Intl.NumberFormat('en-IN', {
      style: 'currency',
      currency: currency || 'INR',
      maximumFractionDigits: 0,
    }).format(number);
  } catch {
    return `${currency || 'INR'} ${formatNumber(number)}`;
  }
};

export const formatQuota = (value, suffix = '') => {
  if (value === null || value === undefined) return 'Unlimited';
  return `${formatNumber(value)}${suffix}`;
};

export const daysUntil = (value) => {
  const date = safeDate(value);
  if (!date) return null;
  const diff = date.getTime() - Date.now();
  return Math.ceil(diff / (1000 * 60 * 60 * 24));
};

export const formatUptime = (seconds) => {
  const total = Math.max(0, Number(seconds) || 0);
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
};

export const initials = (name, fallback = 'SA') => {
  const text = String(name || '').trim();
  if (!text) return fallback;
  const parts = text.split(/\s+/).filter(Boolean);
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
};

export const statusTone = (status) => {
  switch (String(status || '').toUpperCase()) {
    case 'ACTIVE':
    case 'OK':
    case 'CONNECTED':
    case 'PAID':
    case 'SUCCEEDED':
    case 'VERIFIED':
    case 'PUBLISHED':
    case 'RESOLVED':
    case 'DELIVERED':
    case 'READ':
    case 'LOW':
      return 'success';
    case 'TRIAL':
    case 'WARNING':
    case 'PENDING':
    case 'SENT':
    case 'SCHEDULED':
    case 'WAITING_CUSTOMER':
    case 'MEDIUM':
      return 'warning';
    case 'SUSPENDED':
    case 'EXPIRED':
    case 'OVERDUE':
    case 'FAILED':
    case 'VOID':
    case 'URGENT':
    case 'HIGH':
    case 'ERROR':
    case 'LOCKED':
      return 'danger';
    case 'DEACTIVATED':
    case 'CRITICAL':
    case 'ARCHIVED':
    case 'CLOSED':
    case 'NOT_CONFIGURED':
    case 'DISCONNECTED':
    case 'INACTIVE':
    case 'REVOKED':
      return 'neutral';
    default:
      return 'info';
  }
};

export const humanizeAction = (action) =>
  String(action || '')
    .toLowerCase()
    .split('_')
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
