import { formatDateDDMMYYYY, formatLeadReceived, formatTime12Hour } from '../../utils/dateUtils';

export const MONTH_OPTIONS = [
  { value: 1, label: 'January' },
  { value: 2, label: 'February' },
  { value: 3, label: 'March' },
  { value: 4, label: 'April' },
  { value: 5, label: 'May' },
  { value: 6, label: 'June' },
  { value: 7, label: 'July' },
  { value: 8, label: 'August' },
  { value: 9, label: 'September' },
  { value: 10, label: 'October' },
  { value: 11, label: 'November' },
  { value: 12, label: 'December' }
];

export const QUARTER_OPTIONS = [
  { value: 1, label: 'Q1 (Jan - Mar)' },
  { value: 2, label: 'Q2 (Apr - Jun)' },
  { value: 3, label: 'Q3 (Jul - Sep)' },
  { value: 4, label: 'Q4 (Oct - Dec)' }
];

export const PERIOD_TYPE_OPTIONS = [
  { value: 'monthly', label: 'Monthly' },
  { value: 'quarterly', label: 'Quarterly' },
  { value: 'yearly', label: 'Yearly' }
];

export const LEAD_STATUS_OPTIONS = [
  'NEW LEAD',
  'CONTACTED',
  'INTERESTED',
  'TRIAL',
  'PROPOSAL SENT',
  'NEGOTIATION',
  'WON',
  'LOST',
  'NOT INTERESTED'
];

export const ACTIVITY_TYPE_OPTIONS = [
  { value: '', label: 'All activities' },
  { value: 'LEAD_CREATED', label: 'Lead created' },
  { value: 'LEAD_ASSIGNED', label: 'Lead assigned' },
  { value: 'LEAD_REASSIGNED', label: 'Lead reassigned' },
  { value: 'CALL', label: 'Calls' },
  { value: 'NOTE', label: 'Notes' },
  { value: 'STATUS_CHANGED', label: 'Status changes' },
  { value: 'FOLLOWUP_CREATED', label: 'Follow-up created' },
  { value: 'FOLLOWUP_COMPLETED', label: 'Follow-up completed' },
  { value: 'FOLLOWUP_UPDATED', label: 'Follow-up updated' },
  { value: 'FOLLOWUP_CANCELLED', label: 'Follow-up cancelled' },
  { value: 'QUOTATION', label: 'Quotations / proposals' },
  { value: 'TRIAL', label: 'Trial scheduling' },
  { value: 'WON', label: 'Won' },
  { value: 'CONVERSION', label: 'Conversion' },
  { value: 'LOST', label: 'Lost' },
  { value: 'LEAD_UPDATED', label: 'Lead updated' }
];

const IST_PARTS_FORMATTER = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Kolkata',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit'
});

export const getIstNowParts = () => {
  const parts = IST_PARTS_FORMATTER.formatToParts(new Date());
  const map = {};
  parts.forEach((part) => {
    map[part.type] = part.value;
  });
  const year = Number(map.year) || new Date().getFullYear();
  const month = Number(map.month) || new Date().getMonth() + 1;
  return {
    year,
    month,
    quarter: Math.floor((month - 1) / 3) + 1
  };
};

export const createDefaultPeriod = (periodType = 'monthly') => {
  const now = getIstNowParts();
  return {
    period_type: periodType,
    period_year: now.year,
    period_month: periodType === 'quarterly' ? now.quarter : now.month,
    start_date: '',
    end_date: ''
  };
};

export const buildPeriodParams = (period = {}) => {
  const periodType = period.period_type || 'monthly';
  const params = {
    period_type: periodType,
    period_year: Number(period.period_year) || getIstNowParts().year
  };
  if (periodType === 'monthly') {
    params.period_month = Number(period.period_month) || getIstNowParts().month;
  } else if (periodType === 'quarterly') {
    params.period_month = Number(period.period_month) || getIstNowParts().quarter;
  }
  if (period.start_date) params.start_date = period.start_date;
  if (period.end_date) params.end_date = period.end_date;
  return params;
};

export const formatNumber = (value) => {
  const number = Number(value);
  return Number.isFinite(number) ? number.toLocaleString('en-IN') : '0';
};

export const formatCurrency = (value, digits = 0) => {
  const number = Number(value);
  if (!Number.isFinite(number)) return '\u20B90';
  return `\u20B9${number.toLocaleString('en-IN', {
    maximumFractionDigits: digits,
    minimumFractionDigits: digits
  })}`;
};

export const formatPercent = (value, digits = 1) => {
  const number = Number(value);
  return `${Number.isFinite(number) ? number.toFixed(digits) : '0.0'}%`;
};

export const formatDuration = (seconds) => {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  if (total < 60) return `${total}s`;
  const minutes = Math.floor(total / 60);
  const remainder = total % 60;
  if (minutes < 60) return `${minutes}m ${String(remainder).padStart(2, '0')}s`;
  const hours = Math.floor(minutes / 60);
  const mins = minutes % 60;
  return `${hours}h ${String(mins).padStart(2, '0')}m`;
};

export const formatDateTime = (value) => {
  if (!value) return '-';
  const text = String(value).trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return formatDateDDMMYYYY(text);
  try {
    const parsed = formatLeadReceived(text);
    if (parsed?.full) return parsed.full;
  } catch (err) {
    // fall through to raw value
  }
  return text;
};

export const formatDateLabel = (value) => {
  if (!value) return '-';
  return formatDateDDMMYYYY(String(value).slice(0, 10));
};

export const formatFollowupTime = (value) => {
  if (!value) return '-';
  try {
    return formatTime12Hour(value);
  } catch (err) {
    return value;
  }
};

export const apiErrorMessage = (err, fallback = 'Unable to load data. Please try again.') => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0];
    if (typeof first === 'string') return first;
    if (first?.msg) return first.msg;
  }
  if (err?.message && err.message !== 'Network Error') return err.message;
  return fallback;
};

export const ROLE_LABELS = {
  ADMIN: 'Administrator',
  SALES_MANAGER: 'Sales Manager',
  MANAGER: 'Sales Manager',
  SALES_LEAD: 'Sales Lead',
  SALES_EXECUTIVE: 'Sales Executive',
  SALES: 'Sales Executive',
  EMPLOYEE: 'Sales Executive'
};

export const roleLabel = (role) => {
  const key = String(role || '').toUpperCase();
  return ROLE_LABELS[key] || role || '-';
};

export const initialsFor = (name) => {
  const parts = String(name || '?').trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return '?';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
};
