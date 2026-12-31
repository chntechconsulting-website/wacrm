import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  AlertCircle,
  Ban,
  Building2,
  CalendarClock,
  CheckCircle2,
  ClipboardList,
  Clock,
  Copy,
  ExternalLink,
  FileText,
  Link2,
  List,
  MessageSquare,
  PauseCircle,
  Pencil,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  Settings as SettingsIcon,
  UserPlus,
  Wallet,
  X,
} from 'lucide-react';
import API from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import { INDIAN_STATES } from '../../utils/billingMoney';
import {
  DefinitionList,
  EmptyState,
  JsonBlock,
  KpiCard,
  LoadingState,
  Modal,
  PageHeader,
  Panel,
  StatusBadge,
  TableShell,
  buildQuery,
  formatBps,
  formatDateTime,
  formatMoney,
  titleCase,
  usePartnerOptions,
  valueOrDash,
} from './ChannelPartnerShared';

const RECENT_KEY = 'cp_onboarding_recent_v1';
const ONBOARDING_API = '/wahrms-onboarding';

const PLAN_OPTIONS = [
  { value: 'professional', label: 'Professional' },
  { value: 'business', label: 'Business' },
];

const SERVICE_TYPE_OPTIONS = [
  { value: 'atm', label: 'HR + ATM' },
  { value: 'payroll', label: 'HR + Payroll' },
  { value: 'both', label: 'HR + ATM + Payroll' },
  { value: 'biometric_payroll', label: 'Biometric + Payroll' },
];

const BILLING_CYCLE_OPTIONS = [
  { value: 'six_months', label: 'Six months' },
  { value: 'yearly', label: 'Yearly' },
];

const CAPTURE_METHOD_OPTIONS = [
  { value: 'face_id', label: 'Face ID' },
  { value: 'app_button', label: 'Mobile app button' },
  { value: 'qr', label: 'QR code (mobile app)' },
  { value: 'biometric', label: 'Biometric device' },
  { value: 'manual', label: 'Manual (HR)' },
];

// Add-on IDs from the WA HRMS product catalog. Keep this list in sync with
// Super Admin → Product catalog in WA HRMS.
const ADD_ON_OPTIONS = [
  { value: 'live_tracking', label: 'Live Location Tracking' },
  { value: 'shift_roster', label: 'Shift Roster' },
  { value: 'live_expense_trip', label: 'Live Expense & Trip' },
  { value: 'device_trust', label: 'Device Trust' },
  { value: 'biometric_device_setup', label: 'Biometric Device Setup' },
];

const STAGES = [
  'draft',
  'link_sent',
  'link_expired',
  'trial_active',
  'trial_over',
  'paid',
  'form_sent',
  'form_received',
  'completed',
  'cancelled',
  'refunded',
];

const STAGE_TONES = {
  draft: 'amber',
  link_sent: 'blue',
  link_expired: 'red',
  trial_active: 'green',
  trial_over: 'amber',
  paid: 'green',
  form_sent: 'blue',
  form_received: 'blue',
  completed: 'green',
  cancelled: 'red',
  refunded: 'red',
};

const STAGE_HINTS = {
  draft: 'Created. No payment link has been sent and the trial has not started.',
  link_sent: 'The payment link has been sent to the customer.',
  link_expired: 'The payment link expired without payment.',
  trial_active: 'The free trial is running and the workspace exists.',
  trial_over: 'The trial ended and the client has not paid yet.',
  paid: 'Payment received. The welcome e-mail has not been sent yet.',
  form_sent: 'The welcome e-mail and onboarding form have been sent.',
  form_received: 'The customer returned the filled onboarding form.',
  completed: 'The workspace has been set up from the onboarding form.',
  cancelled: 'The onboarding was cancelled by the WA HRMS team.',
  refunded: 'The payment was refunded.',
};

const PAYMENT_TONES = {
  none: 'slate',
  pending: 'amber',
  paid: 'green',
  failed: 'red',
  refunded: 'red',
  cancelled: 'red',
};

const NOTE_CHANNELS = [
  { value: 'note', label: 'Note' },
  { value: 'call', label: 'Call' },
  { value: 'email', label: 'Email' },
  { value: 'whatsapp', label: 'WhatsApp' },
  { value: 'meeting', label: 'Meeting' },
];

const PRICING_FIELDS = new Set([
  'planId',
  'serviceType',
  'billingCycle',
  'employeeCount',
  'addOns',
  'addOnSeats',
  'locationCount',
  'couponCode',
  'manualDiscountBps',
]);

const emptyForm = (user) => ({
  companyName: '',
  contactName: '',
  contactEmail: '',
  contactPhone: '',
  gstin: '',
  addressLine1: '',
  addressLine2: '',
  city: '',
  state: 'Tamil Nadu',
  stateCode: '33',
  pincode: '',
  planId: 'professional',
  serviceType: 'both',
  billingCycle: 'yearly',
  employeeCount: 20,
  addOns: [],
  addOnSeats: {},
  locationCount: '',
  captureMethods: ['face_id'],
  requestedSubdomain: '',
  salesAgentName: user?.name || user?.employee_name || user?.username || '',
  notes: '',
  trialDays: 7,
  couponCode: '',
  manualDiscountBps: '',
  leadRef: '',
});

const slugify = (value) => String(value || '')
  .toLowerCase()
  .replace(/[^a-z0-9]+/g, '-')
  .replace(/^-+|-+$/g, '')
  .slice(0, 30);

const toInteger = (value) => {
  if (value === '' || value === null || value === undefined) return null;
  const number = Number(value);
  return Number.isFinite(number) ? Math.trunc(number) : null;
};

const cleanError = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((entry) => entry?.msg || entry?.message)
      .filter(Boolean);
    if (messages.length) return messages.join('; ');
  }
  const message = err?.response?.data?.message;
  if (typeof message === 'string' && message.trim()) return message;
  return fallback;
};

const safeHttpUrl = (value) => {
  if (typeof value !== 'string') return '';
  try {
    const url = new URL(value.trim());
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : '';
  } catch {
    return '';
  }
};

const unwrapOnboarding = (value) => {
  if (
    value
    && typeof value === 'object'
    && !value.id
    && value.onboarding
    && typeof value.onboarding === 'object'
  ) {
    return value.onboarding;
  }
  return value;
};

const readRecent = () => {
  try {
    const parsed = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]');
    return Array.isArray(parsed)
      ? parsed.filter((item) => item && typeof item.id === 'string')
      : [];
  } catch {
    return [];
  }
};

const rememberRecent = (payload) => {
  const existing = readRecent();
  if (!payload?.id) return existing;
  const entry = {
    id: payload.id,
    companyName: payload.companyName || '',
    stage: payload.stage || '',
    updatedAt: payload.updatedAt || payload.createdAt || new Date().toISOString(),
  };
  const next = [entry, ...existing.filter((item) => item.id !== entry.id)].slice(0, 8);
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(next));
  } catch {
    // A hardened browser may block storage; tracking by ID still works.
  }
  return next;
};

const optionalText = (value) => {
  const text = String(value || '').trim();
  return text || undefined;
};

const cleanAddOnSeats = (seats) => {
  if (!seats || typeof seats !== 'object') return undefined;
  const cleaned = {};
  Object.entries(seats).forEach(([code, value]) => {
    const seatCount = toInteger(value);
    if (code && seatCount !== null && seatCount > 0) cleaned[code] = seatCount;
  });
  return Object.keys(cleaned).length ? cleaned : undefined;
};

const validateAddOnSeats = (seats) => {
  if (!seats || typeof seats !== 'object') return '';
  for (const [code, value] of Object.entries(seats)) {
    if (value === '' || value === null || value === undefined) continue;
    const seatCount = Number(value);
    if (!Number.isInteger(seatCount) || seatCount < 1) {
      const option = ADD_ON_OPTIONS.find((item) => item.value === code);
      return `Seats for ${option?.label || code} must be a whole number of at least 1.`;
    }
  }
  return '';
};

const validateManualDiscount = (value) => {
  if (value === '' || value === null || value === undefined) return '';
  const bps = Number(value);
  if (!Number.isInteger(bps) || bps < 0 || bps > 5000) {
    return 'Manual discount must be a whole number between 0 and 5000 basis points (0–50%).';
  }
  return '';
};

const buildQuotePayload = (form) => {
  const locationCount = toInteger(form.locationCount);
  const manualDiscountBps = toInteger(form.manualDiscountBps);
  const addOnSeats = cleanAddOnSeats(form.addOnSeats);
  return {
    planId: form.planId,
    billingCycle: form.billingCycle,
    employeeCount: toInteger(form.employeeCount),
    serviceType: form.serviceType,
    addOns: form.addOns.length ? form.addOns : undefined,
    addOnSeats: addOnSeats || undefined,
    locationCount: locationCount && locationCount > 0 ? locationCount : undefined,
    couponCode: optionalText(form.couponCode),
    contactEmail: optionalText(form.contactEmail),
    gstin: optionalText(form.gstin),
    manualDiscountBps: manualDiscountBps === null || form.manualDiscountBps === ''
      ? undefined
      : manualDiscountBps,
  };
};

const buildCreatePayload = (form) => {
  const locationCount = toInteger(form.locationCount);
  const manualDiscountBps = toInteger(form.manualDiscountBps);
  const addOnSeats = cleanAddOnSeats(form.addOnSeats);
  const requiresCapture = form.serviceType === 'atm' || form.serviceType === 'both';
  return {
    companyName: form.companyName.trim(),
    contactName: form.contactName.trim(),
    contactEmail: form.contactEmail.trim(),
    contactPhone: form.contactPhone.trim(),
    stateCode: form.stateCode,
    planId: form.planId,
    serviceType: form.serviceType,
    billingCycle: form.billingCycle,
    employeeCount: toInteger(form.employeeCount),
    requestedSubdomain: form.requestedSubdomain.trim(),
    salesAgentName: form.salesAgentName.trim(),
    notes: form.notes.trim(),
    captureMethods: requiresCapture
      ? form.captureMethods
      : form.serviceType === 'biometric_payroll'
        ? ['biometric']
        : undefined,
    gstin: optionalText(form.gstin),
    addressLine1: optionalText(form.addressLine1),
    addressLine2: optionalText(form.addressLine2),
    city: optionalText(form.city),
    state: optionalText(form.state),
    pincode: optionalText(form.pincode),
    addOns: form.addOns.length ? form.addOns : undefined,
    addOnSeats: addOnSeats || undefined,
    locationCount: locationCount && locationCount > 0 ? locationCount : undefined,
    trialDays: form.trialDays === '' ? undefined : toInteger(form.trialDays),
    couponCode: optionalText(form.couponCode),
    manualDiscountBps: manualDiscountBps === null || form.manualDiscountBps === ''
      ? undefined
      : manualDiscountBps,
    leadRef: optionalText(form.leadRef),
  };
};

const editFormFromOnboarding = (data) => {
  const stateCode = data?.stateCode || '33';
  const stateFromCode = INDIAN_STATES.find((item) => item.code === stateCode);
  return {
    companyName: data?.companyName || '',
    contactName: data?.contactName || '',
    contactEmail: data?.contactEmail || '',
    contactPhone: data?.contactPhone || '',
    stateCode,
    state: data?.state || stateFromCode?.name || 'Tamil Nadu',
    planId: data?.planId || 'professional',
    serviceType: data?.serviceType || 'both',
    billingCycle: data?.billingCycle || 'yearly',
    employeeCount: data?.employeeCount ?? '',
    requestedSubdomain: data?.requestedSubdomain || '',
    salesAgentName: data?.salesAgentName || '',
    notes: data?.notes || '',
    captureMethods: Array.isArray(data?.captureMethods) ? data.captureMethods : [],
    gstin: data?.gstin || '',
    addressLine1: data?.addressLine1 || '',
    addressLine2: data?.addressLine2 || '',
    city: data?.city || '',
    pincode: data?.pincode || '',
    addOns: Array.isArray(data?.addOns) ? data.addOns : [],
    addOnSeats: data?.addOnSeats && typeof data.addOnSeats === 'object' ? data.addOnSeats : {},
    locationCount: data?.locationCount ?? '',
    trialDays: data?.trialDays ?? '',
    couponCode: data?.couponCode || '',
    manualDiscountBps: data?.manualDiscountBps ?? '',
    leadRef: data?.leadRef || '',
  };
};

const canonicalEditForm = (form) => {
  const requiresCapture = form.serviceType === 'atm' || form.serviceType === 'both';
  const locationCount = toInteger(form.locationCount);
  const trialDays = form.trialDays === '' || form.trialDays === null || form.trialDays === undefined
    ? null
    : toInteger(form.trialDays);
  const manualDiscountBps = form.manualDiscountBps === '' || form.manualDiscountBps === null || form.manualDiscountBps === undefined
    ? null
    : toInteger(form.manualDiscountBps);
  return {
    companyName: String(form.companyName || '').trim(),
    contactName: String(form.contactName || '').trim(),
    contactEmail: String(form.contactEmail || '').trim(),
    contactPhone: String(form.contactPhone || '').trim(),
    stateCode: form.stateCode,
    state: String(form.state || '').trim(),
    planId: form.planId,
    serviceType: form.serviceType,
    billingCycle: form.billingCycle,
    employeeCount: toInteger(form.employeeCount),
    requestedSubdomain: String(form.requestedSubdomain || '').trim(),
    salesAgentName: String(form.salesAgentName || '').trim(),
    notes: String(form.notes || '').trim(),
    captureMethods: form.serviceType === 'biometric_payroll'
      ? ['biometric']
      : requiresCapture
        ? form.captureMethods
        : form.captureMethods,
    gstin: String(form.gstin || '').trim(),
    addressLine1: String(form.addressLine1 || '').trim(),
    addressLine2: String(form.addressLine2 || '').trim(),
    city: String(form.city || '').trim(),
    pincode: String(form.pincode || '').trim(),
    addOns: Array.isArray(form.addOns) ? form.addOns : [],
    addOnSeats: cleanAddOnSeats(form.addOnSeats) || {},
    locationCount: locationCount && locationCount > 0 ? locationCount : null,
    trialDays,
    couponCode: String(form.couponCode || '').trim(),
    manualDiscountBps,
    leadRef: String(form.leadRef || '').trim(),
  };
};

const buildEditPatch = (initial, current) => {
  const before = canonicalEditForm(initial);
  const after = canonicalEditForm(current);
  const patch = {};
  Object.keys(after).forEach((key) => {
    if (JSON.stringify(before[key]) === JSON.stringify(after[key])) return;
    const value = after[key];
    if (value === null || value === undefined) return;
    if (key === 'addOnSeats') {
      if (Object.keys(value).length || Object.keys(before[key] || {}).length) {
        patch[key] = value;
      }
      return;
    }
    patch[key] = value;
  });
  return patch;
};

const validateEditForm = (form) => {
  if (!String(form.companyName || '').trim()) return 'Company name is required.';
  if (!String(form.contactName || '').trim()) return 'Contact name is required.';
  if (!String(form.contactEmail || '').trim()) return 'Contact e-mail is required.';
  if (!String(form.contactPhone || '').trim()) return 'Contact phone is required.';
  if (!String(form.requestedSubdomain || '').trim()) return 'Workspace address is required.';
  if (!/^[a-z0-9-]{1,30}$/.test(String(form.requestedSubdomain || '').trim())) {
    return 'Workspace address must use lowercase letters, numbers and hyphens, up to 30 characters.';
  }
  if (!String(form.salesAgentName || '').trim()) return 'Sales agent is required.';
  const employees = toInteger(form.employeeCount);
  if (!employees || employees < 5) return 'Enter at least 5 employees for the Professional or Business plan.';
  const trialDays = form.trialDays === '' ? null : toInteger(form.trialDays);
  if (trialDays !== null && (trialDays < 0 || trialDays > 365)) {
    return 'Trial days must be between 0 and 365.';
  }
  const discountError = validateManualDiscount(form.manualDiscountBps);
  if (discountError) return discountError;
  const seatsError = validateAddOnSeats(form.addOnSeats);
  if (seatsError) return seatsError;
  if (
    (form.serviceType === 'atm' || form.serviceType === 'both')
    && (!Array.isArray(form.captureMethods) || !form.captureMethods.length)
  ) {
    return 'Select at least one attendance capture method for an HR + ATM onboarding.';
  }
  return '';
};

function QuoteBreakdown({ quote }) {
  if (!quote) return null;
  const addOns = Array.isArray(quote.addOnLines) ? quote.addOnLines : [];
  const discount = Number(quote.discountPaise || 0);
  return (
    <div className="cp-quote">
      <div className="cp-quote-row">
        <span>Plan rate</span>
        <strong>{formatMoney(quote.planRatePaise)} <small>per employee / month</small></strong>
      </div>
      <div className="cp-quote-row">
        <span>Employees</span>
        <strong>{Number(quote.employeeCount || 0).toLocaleString('en-IN')}</strong>
      </div>
      <div className="cp-quote-row">
        <span>Duration</span>
        <strong>{quote.months ? `${quote.months} month${quote.months === 1 ? '' : 's'}` : titleCase(quote.billingCycle)}</strong>
      </div>
      <div className="cp-quote-row">
        <span>Subtotal</span>
        <strong>{formatMoney(quote.subtotalPaise)}</strong>
      </div>
      {quote.couponCode ? (
        <div className="cp-quote-row">
          <span>Coupon <span className="cp-code">{quote.couponCode}</span></span>
          <strong className="cp-text-success">− {formatMoney(quote.couponDiscountPaise)}</strong>
        </div>
      ) : null}
      {discount > 0 ? (
        <div className="cp-quote-row">
          <span>Total discount <small>({formatBps(quote.effectiveDiscountBps)})</small></span>
          <strong className="cp-text-success">− {formatMoney(quote.discountPaise)}</strong>
        </div>
      ) : null}
      {addOns.map((line, index) => {
        const label = line.name || line.label || line.code || line.addOnId || `Add-on ${index + 1}`;
        const amount = line.amountPaise ?? line.totalPaise ?? line.pricePaise ?? line.unitPricePaise;
        return (
          <div className="cp-quote-row" key={`${label}-${index}`}>
            <span>{titleCase(label)}</span>
            <strong>{amount === undefined ? '—' : formatMoney(amount)}</strong>
          </div>
        );
      })}
      <div className="cp-quote-row cp-quote-total">
        <span>Taxable amount</span>
        <strong>{formatMoney(quote.taxablePaise)}</strong>
      </div>
      <p className="cp-form-note">Amounts are before GST. GST is calculated from the state code when the onboarding is created.</p>
      {quote.couponError ? (
        <div className="cp-alert cp-alert-error">
          <AlertCircle size={16} />
          <div><strong>Coupon not applied</strong><p>{quote.couponError}</p></div>
        </div>
      ) : null}
      {quote.minimumEmployeeCount ? (
        <p className="cp-muted">Minimum {quote.minimumEmployeeCount} employees for this plan.</p>
      ) : null}
    </div>
  );
}

function AddOnEditor({
  addOns,
  addOnSeats,
  onChangeAddOns,
  onChangeAddOnSeats,
  disabled,
}) {
  const selected = Array.isArray(addOns) ? addOns : [];
  const seats = addOnSeats && typeof addOnSeats === 'object' ? addOnSeats : {};

  const addAddOn = (code) => {
    if (!code || selected.includes(code)) return;
    onChangeAddOns([...selected, code]);
  };

  const removeAddOn = (code) => {
    onChangeAddOns(selected.filter((item) => item !== code));
    const next = { ...seats };
    delete next[code];
    onChangeAddOnSeats(next);
  };

  const setSeatCount = (code, value) => {
    onChangeAddOnSeats({ ...seats, [code]: value });
  };

  return (
    <>
      <select
        value=""
        onChange={(event) => addAddOn(event.target.value)}
        disabled={disabled}
      >
        <option value="">Select an add-on…</option>
        {ADD_ON_OPTIONS
          .filter((option) => !selected.includes(option.value))
          .map((option) => (
            <option key={option.value} value={option.value}>{option.label}</option>
          ))}
      </select>
      {selected.length ? (
        <div className="cp-addon-chips">
          {selected.map((code) => {
            const option = ADD_ON_OPTIONS.find((item) => item.value === code);
            return (
              <span className="cp-addon-chip" key={code}>
                {option?.label || code}
                <input
                  type="number"
                  className="cp-seat-input"
                  min="1"
                  step="1"
                  placeholder="Seats"
                  value={seats[code] ?? ''}
                  onChange={(event) => setSeatCount(code, event.target.value)}
                  disabled={disabled}
                  aria-label={`Seats for ${option?.label || code}`}
                  title="Optional seats for add-ons billed per employee"
                />
                <button
                  type="button"
                  onClick={() => removeAddOn(code)}
                  disabled={disabled}
                  aria-label={`Remove ${option?.label || code}`}
                >
                  <X size={12} />
                </button>
              </span>
            );
          })}
        </div>
      ) : null}
      <small>
        Add-on IDs come from the WA HRMS product catalog. Seat counts are optional for add-ons
        billed per employee; without a count every employee is covered.
      </small>
    </>
  );
}

export default function ChannelPartnerOnboardingPage() {
  const { user } = useAuth();
  const partnerOptions = usePartnerOptions();
  const [searchParams, setSearchParams] = useSearchParams();
  const initialId = searchParams.get('id') || '';
  const initialTab = searchParams.get('tab') || '';
  const bootedRef = useRef(false);

  const isAdmin = (user?.role || '').toUpperCase() === 'ADMIN';
  const permission = user?.permissions?.channel_partners;
  const canEdit = isAdmin || permission?.can_edit === true;

  const [mode, setMode] = useState(
    initialId ? 'track' : initialTab === 'create' ? 'create' : 'list',
  );

  // Create / quote state
  const [form, setForm] = useState(() => emptyForm(user));
  const [subdomainTouched, setSubdomainTouched] = useState(false);
  const [quote, setQuote] = useState(null);
  const [quoteLoading, setQuoteLoading] = useState(false);
  const [quoteError, setQuoteError] = useState('');
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState('');
  const [successMessage, setSuccessMessage] = useState('');

  // List state
  const [listCases, setListCases] = useState([]);
  const [listCounts, setListCounts] = useState({});
  const [listAgents, setListAgents] = useState([]);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState('');
  const [listFilters, setListFilters] = useState({
    stage: '',
    agent: '',
    search: '',
    hold: false,
  });
  const [appliedListFilters, setAppliedListFilters] = useState({
    stage: '',
    agent: '',
    search: '',
    hold: false,
  });

  // Detail / track state
  const [trackId, setTrackId] = useState(initialId);
  const [tracked, setTracked] = useState(null);
  const [trackLoading, setTrackLoading] = useState(Boolean(initialId));
  const [refreshing, setRefreshing] = useState(false);
  const [trackError, setTrackError] = useState('');
  const [recent, setRecent] = useState(() => readRecent());
  const [copiedId, setCopiedId] = useState(false);
  const [partnerId, setPartnerId] = useState('');
  const [linking, setLinking] = useState(false);
  const [linkError, setLinkError] = useState('');
  const [linkMessage, setLinkMessage] = useState('');

  // Action state
  const [actionBusy, setActionBusy] = useState('');
  const [actionError, setActionError] = useState('');
  const [actionNotice, setActionNotice] = useState('');
  const [actionResult, setActionResult] = useState(null);
  const [actionResultTitle, setActionResultTitle] = useState('');
  const [previewDays, setPreviewDays] = useState('');
  const [sendDays, setSendDays] = useState('');
  const [sendNote, setSendNote] = useState('');
  const [sendApprovers, setSendApprovers] = useState('');
  const [resendDays, setResendDays] = useState('');
  const [linkExpiryDays, setLinkExpiryDays] = useState('');
  const [extendDays, setExtendDays] = useState('');
  const [extendReason, setExtendReason] = useState('');
  const [holdReason, setHoldReason] = useState('');
  const [cancelReason, setCancelReason] = useState('');
  const [noteText, setNoteText] = useState('');
  const [noteChannel, setNoteChannel] = useState('note');

  // Edit modal state
  const [editOpen, setEditOpen] = useState(false);
  const [editInitial, setEditInitial] = useState(null);
  const [editForm, setEditForm] = useState(null);
  const [editSaving, setEditSaving] = useState(false);
  const [editError, setEditError] = useState('');

  const loadList = useCallback(async (filters) => {
    setListLoading(true);
    setListError('');
    try {
      const response = await API.get(`${ONBOARDING_API}/onboardings`, {
        params: buildQuery({
          stage: filters?.stage || undefined,
          agent: filters?.agent || undefined,
          search: String(filters?.search || '').trim() || undefined,
          hold: filters?.hold ? 'true' : undefined,
        }),
        skipCache: true,
      });
      const data = response.data;
      if (Array.isArray(data)) {
        setListCases(data);
        setListCounts({});
        setListAgents([]);
      } else {
        setListCases(Array.isArray(data?.cases) ? data.cases : []);
        setListCounts(data?.counts && typeof data.counts === 'object' ? data.counts : {});
        setListAgents(
          Array.isArray(data?.agents)
            ? data.agents.filter((agent) => typeof agent === 'string' && agent.trim())
            : [],
        );
      }
    } catch (err) {
      setListError(cleanError(err, 'The onboardings could not be loaded.'));
      setListCases([]);
      setListCounts({});
      setListAgents([]);
    } finally {
      setListLoading(false);
    }
  }, []);

  useEffect(() => {
    if (mode !== 'list') return;
    loadList(appliedListFilters);
  }, [mode, appliedListFilters, loadList]);

  const loadOnboarding = useCallback(async (id, { updateUrl = true, isRefresh = false } = {}) => {
    const clean = String(id || '').trim();
    if (!clean) {
      setTrackError('Enter the onboarding ID to track.');
      setMode('track');
      return;
    }
    if (isRefresh) setRefreshing(true);
    else {
      setTrackLoading(true);
      setTracked(null);
      setActionNotice('');
      setActionError('');
      setActionResult(null);
      setActionResultTitle('');
      setEditOpen(false);
    }
    setTrackError('');
    setSuccessMessage('');
    setLinkError('');
    setLinkMessage('');
    try {
      const response = await API.get(
        `${ONBOARDING_API}/onboardings/${encodeURIComponent(clean)}`,
        { skipCache: true },
      );
      const data = unwrapOnboarding(response.data) || null;
      setTracked(data);
      setTrackId(clean);
      setMode('track');
      setRecent(rememberRecent(data || {}));
      if (updateUrl) setSearchParams({ id: clean }, { replace: true });
    } catch (err) {
      setTrackError(cleanError(err, 'The onboarding could not be loaded.'));
      if (updateUrl) setSearchParams({ id: clean }, { replace: true });
    } finally {
      setTrackLoading(false);
      setRefreshing(false);
    }
  }, [setSearchParams]);

  useEffect(() => {
    if (bootedRef.current || !initialId) return;
    bootedRef.current = true;
    loadOnboarding(initialId, { updateUrl: false });
  }, [initialId, loadOnboarding]);

  const switchMode = (nextMode) => {
    setMode(nextMode);
    setCreateError('');
    setSuccessMessage('');
    if (nextMode === 'list' || nextMode === 'create') {
      setSearchParams({}, { replace: true });
    } else if (tracked?.id) {
      setSearchParams({ id: tracked.id }, { replace: true });
    } else {
      setSearchParams({}, { replace: true });
    }
  };

  const applyListFilters = (event) => {
    event.preventDefault();
    setAppliedListFilters({ ...listFilters });
  };

  const clearListFilters = () => {
    const empty = { stage: '', agent: '', search: '', hold: false };
    setListFilters(empty);
    setAppliedListFilters(empty);
  };

  const selectStageFilter = (stage) => {
    const next = { ...listFilters, stage };
    setListFilters(next);
    setAppliedListFilters(next);
  };

  const updateField = (name, value) => {
    setForm((prev) => ({ ...prev, [name]: value }));
    if (PRICING_FIELDS.has(name)) {
      setQuote(null);
      setQuoteError('');
    }
    if (createError) setCreateError('');
  };

  const handleCompanyChange = (value) => {
    setForm((prev) => {
      const next = { ...prev, companyName: value };
      if (!subdomainTouched) next.requestedSubdomain = slugify(value);
      return next;
    });
    if (createError) setCreateError('');
  };

  const handleSubdomainChange = (value) => {
    setSubdomainTouched(true);
    updateField('requestedSubdomain', value.toLowerCase().replace(/[^a-z0-9-]/g, ''));
  };

  const handleStateChange = (code) => {
    const state = INDIAN_STATES.find((item) => item.code === code);
    setForm((prev) => ({ ...prev, stateCode: code, state: state?.name || prev.state }));
  };

  const toggleCaptureMethod = (method) => {
    setForm((prev) => {
      const hasMethod = prev.captureMethods.includes(method);
      return {
        ...prev,
        captureMethods: hasMethod
          ? prev.captureMethods.filter((item) => item !== method)
          : [...prev.captureMethods, method],
      };
    });
  };

  const resetForm = () => {
    setForm(emptyForm(user));
    setSubdomainTouched(false);
    setQuote(null);
    setQuoteError('');
    setCreateError('');
  };

  const handleQuote = async () => {
    setQuoteError('');
    const employees = toInteger(form.employeeCount);
    if (!employees || employees < 5) {
      setQuoteError('Enter at least 5 employees for the Professional or Business plan.');
      return;
    }
    const discountError = validateManualDiscount(form.manualDiscountBps);
    if (discountError) {
      setQuoteError(discountError);
      return;
    }
    const seatsError = validateAddOnSeats(form.addOnSeats);
    if (seatsError) {
      setQuoteError(seatsError);
      return;
    }
    setQuoteLoading(true);
    try {
      const response = await API.post(
        `${ONBOARDING_API}/quote`,
        buildQuotePayload(form),
      );
      setQuote(response.data || null);
    } catch (err) {
      setQuote(null);
      setQuoteError(cleanError(err, 'The price could not be calculated.'));
    } finally {
      setQuoteLoading(false);
    }
  };

  const handleCreate = async (event) => {
    event.preventDefault();
    if (!canEdit) return;
    setCreateError('');
    const employees = toInteger(form.employeeCount);
    if (!employees || employees < 5) {
      setCreateError('Enter at least 5 employees for the Professional or Business plan.');
      return;
    }
    if (
      (form.serviceType === 'atm' || form.serviceType === 'both')
      && !form.captureMethods.length
    ) {
      setCreateError('Select at least one attendance capture method for an HR + ATM onboarding.');
      return;
    }
    const trialDays = form.trialDays === '' ? null : toInteger(form.trialDays);
    if (trialDays !== null && (trialDays < 0 || trialDays > 365)) {
      setCreateError('Trial days must be between 0 and 365.');
      return;
    }
    const discountError = validateManualDiscount(form.manualDiscountBps);
    if (discountError) {
      setCreateError(discountError);
      return;
    }
    const seatsError = validateAddOnSeats(form.addOnSeats);
    if (seatsError) {
      setCreateError(seatsError);
      return;
    }

    setCreating(true);
    try {
      const response = await API.post(
        `${ONBOARDING_API}/onboardings`,
        buildCreatePayload(form),
      );
      const data = unwrapOnboarding(response.data) || {};
      setTracked(data);
      setTrackId(data.id || '');
      setRecent(rememberRecent(data));
      setMode('track');
      setSuccessMessage(
        `Onboarding created for ${data.companyName || form.companyName}. `
        + 'The WA HRMS team can now send the payment link or start the free trial.',
      );
      if (data.id) setSearchParams({ id: data.id }, { replace: true });
      resetForm();
      setPartnerId('');
      setLinkError('');
      setLinkMessage('');
    } catch (err) {
      const status = err.response?.status;
      let message = cleanError(err, 'The onboarding could not be created.');
      if (status === 409) {
        message += ' An open onboarding already exists for this contact e-mail. '
          + 'Find it in the Onboardings list instead of creating it again.';
      }
      setCreateError(message);
    } finally {
      setCreating(false);
    }
  };

  const handleTrackSubmit = (event) => {
    event.preventDefault();
    loadOnboarding(trackId);
  };

  const handleRefresh = () => {
    if (tracked?.id) loadOnboarding(tracked.id, { updateUrl: false, isRefresh: true });
  };

  const handleCopyId = async () => {
    if (!tracked?.id) return;
    try {
      await navigator.clipboard.writeText(tracked.id);
      setCopiedId(true);
      window.setTimeout(() => setCopiedId(false), 2000);
    } catch {
      setCopiedId(false);
    }
  };

  const handleLinkPartner = async () => {
    if (!tracked?.id) return;
    if (!partnerId) {
      setLinkError('Select the channel partner to assign this client to.');
      return;
    }
    setLinking(true);
    setLinkError('');
    setLinkMessage('');
    try {
      await API.post(
        `/channel-partners/partners/${encodeURIComponent(partnerId)}/clients`,
        { subscriptionOrderId: tracked.id },
      );
      const partner = partnerOptions.find((option) => option.value === partnerId);
      setLinkMessage(
        `Client linked to ${partner?.label || 'the selected partner'}. `
        + 'Commission attribution starts with the first paid invoice.',
      );
    } catch (err) {
      setLinkError(cleanError(err, 'The client could not be linked to the partner.'));
    } finally {
      setLinking(false);
    }
  };

  const runAction = async (key, path, body, options = {}) => {
    if (!tracked?.id) return false;
    const {
      success = 'Action completed.',
      confirmText = '',
      refresh = true,
      resultTitle = '',
    } = options;
    if (confirmText) {
      const ok = typeof window === 'undefined' || typeof window.confirm !== 'function'
        ? true
        : window.confirm(confirmText);
      if (!ok) return false;
    }
    setActionBusy(key);
    setActionError('');
    setActionNotice('');
    try {
      const response = await API.post(
        `${ONBOARDING_API}/onboardings/${encodeURIComponent(tracked.id)}/${path}`,
        body ?? {},
      );
      setActionResult(response.data ?? null);
      setActionResultTitle(resultTitle || key);
      const status = response.data && typeof response.data === 'object'
        ? response.data.status
        : '';
      setActionNotice(
        status === 'pending_approval'
          ? `${success} Pending approval in WA HRMS.`
          : success,
      );
      if (refresh) {
        await loadOnboarding(tracked.id, { updateUrl: false, isRefresh: true });
      }
      return true;
    } catch (err) {
      setActionError(cleanError(err, 'The onboarding action failed.'));
      return false;
    } finally {
      setActionBusy('');
    }
  };

  const parseOptionalDays = (value, label, { allowZero = false } = {}) => {
    if (value === '' || value === null || value === undefined) return { value: null };
    const days = toInteger(value);
    const min = allowZero ? 0 : 1;
    if (days === null || days < min || days > 90) {
      return { error: `${label} must be a whole number between ${min} and 90.` };
    }
    return { value: days };
  };

  const handlePreviewLink = async () => {
    setActionError('');
    const parsed = parseOptionalDays(previewDays, 'Preview days');
    if (parsed.error) {
      setActionError(parsed.error);
      return;
    }
    await runAction(
      'preview-link',
      'payment-link/preview',
      parsed.value !== null ? { days: parsed.value } : {},
      {
        success: 'Payment link preview loaded.',
        resultTitle: 'Payment link preview',
        refresh: false,
      },
    );
  };

  const handleSendLink = async () => {
    setActionError('');
    const parsed = parseOptionalDays(sendDays, 'Link validity days');
    if (parsed.error) {
      setActionError(parsed.error);
      return;
    }
    const body = {};
    if (parsed.value !== null) body.days = parsed.value;
    if (sendNote.trim()) body.note = sendNote.trim();
    const approvers = sendApprovers
      .split(',')
      .map((value) => value.trim())
      .filter(Boolean);
    if (approvers.length) body.extraApproverIds = approvers;
    const ok = await runAction('send-link', 'send-link', body, {
      success: 'Payment link requested.',
      resultTitle: 'Send link result',
    });
    if (ok) {
      setSendDays('');
      setSendNote('');
      setSendApprovers('');
    }
  };

  const handleResendLink = async () => {
    setActionError('');
    const parsed = parseOptionalDays(resendDays, 'Resend validity days');
    if (parsed.error) {
      setActionError(parsed.error);
      return;
    }
    const ok = await runAction(
      'resend-link',
      'resend-link',
      parsed.value !== null ? { days: parsed.value } : {},
      {
        success: 'Payment link resend requested. The previous link stops working once the new one is active.',
        resultTitle: 'Resend link result',
      },
    );
    if (ok) setResendDays('');
  };

  const handleRevokeLink = async () => {
    await runAction('revoke-link', 'revoke-link', {}, {
      success: 'Payment link revoked.',
      resultTitle: 'Revoke link result',
      confirmText: 'Revoke the payment link for this onboarding? The customer will no longer be able to pay with it.',
    });
  };

  const handleLinkExpiry = async () => {
    setActionError('');
    const parsed = parseOptionalDays(linkExpiryDays, 'Link expiry days', { allowZero: true });
    if (linkExpiryDays === '' || parsed.error) {
      setActionError(parsed.error || 'Enter link expiry days (0 expires the link immediately).');
      return;
    }
    const ok = await runAction('link-expiry', 'link-expiry', { days: parsed.value }, {
      success: `Payment link expiry updated to ${parsed.value} day(s).`,
      resultTitle: 'Link expiry result',
    });
    if (ok) setLinkExpiryDays('');
  };

  const handleStartTrial = async () => {
    await runAction('start-trial', 'start-trial', {}, {
      success: 'Free trial start requested.',
      resultTitle: 'Start trial result',
      confirmText: 'Start the free trial? This creates the WA HRMS workspace immediately.',
    });
  };

  const handleExtendTrial = async () => {
    setActionError('');
    const days = toInteger(extendDays);
    if (!days || days < 1 || days > 365) {
      setActionError('Extend trial days must be a whole number between 1 and 365.');
      return;
    }
    if (!extendReason.trim()) {
      setActionError('A reason is required to extend the trial.');
      return;
    }
    const ok = await runAction('extend-trial', 'extend-trial', {
      days,
      reason: extendReason.trim(),
    }, {
      success: `Trial extension of ${days} day(s) requested.`,
      resultTitle: 'Extend trial result',
    });
    if (ok) {
      setExtendDays('');
      setExtendReason('');
    }
  };

  const handleToggleHold = async () => {
    const nextOnHold = !tracked?.onHold;
    const body = { onHold: nextOnHold };
    if (holdReason.trim()) body.reason = holdReason.trim();
    const ok = await runAction('hold', 'hold', body, {
      success: nextOnHold ? 'Onboarding put on hold.' : 'Onboarding taken off hold.',
      resultTitle: 'Hold result',
      confirmText: nextOnHold ? 'Put this onboarding on hold?' : '',
    });
    if (ok) setHoldReason('');
  };

  const handleCancel = async () => {
    const body = {};
    if (cancelReason.trim()) body.reason = cancelReason.trim();
    const ok = await runAction('cancel', 'cancel', body, {
      success: 'Onboarding cancelled.',
      resultTitle: 'Cancel result',
      confirmText: 'Cancel this onboarding? This cannot be undone from the CRM.',
    });
    if (ok) setCancelReason('');
  };

  const handleAddNote = async () => {
    setActionError('');
    if (!noteText.trim()) {
      setActionError('Enter the note text first.');
      return;
    }
    const ok = await runAction('note', 'notes', {
      note: noteText.trim(),
      channel: noteChannel,
    }, {
      success: 'Timeline note added.',
      resultTitle: 'Add note result',
    });
    if (ok) setNoteText('');
  };

  const handleSendForm = async () => {
    await runAction('send-form', 'send-form', {}, {
      success: 'Onboarding form e-mail requested.',
      resultTitle: 'Send form result',
      confirmText: 'E-mail the onboarding form to the client?',
    });
  };

  const handleProvision = async () => {
    await runAction('provision', 'provision', {}, {
      success: 'Workspace provisioning requested.',
      resultTitle: 'Provision result',
      confirmText: 'Provision the workspace and send the welcome e-mail? Use this after payment.',
    });
  };

  const handleComplete = async () => {
    await runAction('complete', 'complete', {}, {
      success: 'Onboarding completion requested.',
      resultTitle: 'Complete result',
      confirmText: 'Complete this onboarding and set up the workspace from the returned form?',
    });
  };

  const openEditModal = () => {
    if (!tracked) return;
    const initial = editFormFromOnboarding(tracked);
    setEditInitial(initial);
    setEditForm(initial);
    setEditError('');
    setEditOpen(true);
  };

  const updateEditField = (name, value) => {
    setEditForm((prev) => ({ ...prev, [name]: value }));
    if (editError) setEditError('');
  };

  const handleEditStateChange = (code) => {
    const state = INDIAN_STATES.find((item) => item.code === code);
    setEditForm((prev) => ({ ...prev, stateCode: code, state: state?.name || prev.state }));
    if (editError) setEditError('');
  };

  const toggleEditCaptureMethod = (method) => {
    setEditForm((prev) => {
      const current = Array.isArray(prev.captureMethods) ? prev.captureMethods : [];
      return {
        ...prev,
        captureMethods: current.includes(method)
          ? current.filter((item) => item !== method)
          : [...current, method],
      };
    });
    if (editError) setEditError('');
  };

  const handleEditSubmit = async (event) => {
    event.preventDefault();
    if (!tracked?.id) return;
    const validationError = validateEditForm(editForm);
    if (validationError) {
      setEditError(validationError);
      return;
    }
    const patch = buildEditPatch(editInitial, editForm);
    if (!Object.keys(patch).length) {
      setEditError('No changes to save.');
      return;
    }
    setEditSaving(true);
    setEditError('');
    try {
      const response = await API.patch(
        `${ONBOARDING_API}/onboardings/${encodeURIComponent(tracked.id)}`,
        patch,
      );
      const data = unwrapOnboarding(response.data);
      if (data && typeof data === 'object' && data.id) {
        setTracked(data);
        setRecent(rememberRecent(data));
      }
      setEditOpen(false);
      setActionNotice('Onboarding updated.');
      setActionResult(response.data ?? null);
      setActionResultTitle('Update onboarding result');
      await loadOnboarding(tracked.id, { updateUrl: false, isRefresh: true });
    } catch (err) {
      setEditError(cleanError(err, 'The onboarding could not be updated.'));
    } finally {
      setEditSaving(false);
    }
  };

  const requiresCapture = form.serviceType === 'atm' || form.serviceType === 'both';
  const stage = String(tracked?.stage || '').toLowerCase();
  const stageTone = STAGE_TONES[stage] || 'slate';
  const paymentStatus = String(tracked?.paymentStatus || 'none').toLowerCase();
  const paymentTone = PAYMENT_TONES[paymentStatus] || 'slate';
  const workspaceUrl = safeHttpUrl(tracked?.workspaceUrl);
  const paymentLinkUrl = safeHttpUrl(
    typeof tracked?.paymentLink === 'string'
      ? tracked.paymentLink
      : tracked?.paymentLink?.url
        || tracked?.paymentLink?.link
        || tracked?.paymentLink?.paymentUrl,
  );
  const invoice = tracked?.invoice && typeof tracked.invoice === 'object' ? tracked.invoice : {};
  const timeline = Array.isArray(tracked?.timeline) ? tracked.timeline : [];
  const approvals = tracked?.approvals && typeof tracked.approvals === 'object'
    ? tracked.approvals
    : {};
  const approvalEntries = Object.entries(approvals)
    .filter(([, value]) => value !== null && value !== undefined);
  const organization = tracked?.organization;
  const organizationName = organization && typeof organization === 'object'
    ? organization.name || organization.organizationName || organization.id
    : organization || tracked?.organizationId;

  const totalCount = listCounts.all !== undefined
    ? Number(listCounts.all)
    : listCases.length;
  const openCount = listCounts.open !== undefined
    ? Number(listCounts.open)
    : listCases.filter((item) => !['completed', 'cancelled', 'refunded'].includes(String(item.stage || '').toLowerCase())).length;
  const holdCount = listCounts.onHold !== undefined
    ? Number(listCounts.onHold)
    : listCounts.on_hold !== undefined
      ? Number(listCounts.on_hold)
      : listCases.filter((item) => item.onHold).length;
  const stageCountKeys = STAGES.filter((key) => listCounts[key] !== undefined);
  const activeStage = appliedListFilters.stage || '';
  const busy = Boolean(actionBusy);

  return (
    <div className="cp-page">
      <PageHeader
        eyebrow="Onboarding"
        title="Client Onboarding"
        description="Price a client, create their WA HRMS onboarding, list and work the pipeline, and follow the payment link or trial stage. The WA HRMS API key stays on the CRM server."
        actions={isAdmin ? (
          <Link to="/onboarding/settings" className="cp-btn cp-btn-secondary">
            <SettingsIcon size={15} /> Onboarding settings
          </Link>
        ) : null}
      />

      <div className="cp-tabs" role="tablist" aria-label="Client onboarding">
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'list'}
          className={`cp-tab ${mode === 'list' ? 'active' : ''}`}
          onClick={() => switchMode('list')}
        >
          <List size={14} /> Onboardings
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'create'}
          className={`cp-tab ${mode === 'create' ? 'active' : ''}`}
          onClick={() => switchMode('create')}
        >
          <UserPlus size={14} /> New onboarding
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'track'}
          className={`cp-tab ${mode === 'track' ? 'active' : ''}`}
          onClick={() => switchMode('track')}
        >
          <Search size={14} /> Track onboarding
        </button>
      </div>

      {mode === 'list' ? (
        <>
          <div className="cp-kpi-grid">
            <KpiCard
              icon={ClipboardList}
              label="All onboardings"
              value={Number.isFinite(totalCount) ? totalCount.toLocaleString('en-IN') : '—'}
              hint="Most recently updated in WA HRMS"
              tone="blue"
            />
            <KpiCard
              icon={Clock}
              label="Open"
              value={Number.isFinite(openCount) ? openCount.toLocaleString('en-IN') : '—'}
              hint="Not completed, cancelled or refunded"
              tone="amber"
            />
            <KpiCard
              icon={PauseCircle}
              label="On hold"
              value={Number.isFinite(holdCount) ? holdCount.toLocaleString('en-IN') : '—'}
              hint="Paused by the onboarding team"
              tone="rose"
            />
            <KpiCard
              icon={Building2}
              label="Agents"
              value={listAgents.length.toLocaleString('en-IN')}
              hint="Sales agents assigned"
              tone="violet"
            />
          </div>

          <Panel
            title="Onboardings"
            description="Search and filter the 1,000 most recently updated WA HRMS onboardings. Click a row to open the full record and actions."
            actions={(
              <button
                type="button"
                className="cp-btn cp-btn-secondary cp-btn-small"
                onClick={() => loadList(appliedListFilters)}
                disabled={listLoading}
              >
                <RefreshCw size={13} className={listLoading ? 'cp-spin' : undefined} />
                {listLoading ? 'Refreshing…' : 'Refresh'}
              </button>
            )}
          >
            <form className="cp-filters" onSubmit={applyListFilters}>
              <label className="cp-field cp-grow">
                <span>Search</span>
                <input
                  type="search"
                  value={listFilters.search}
                  placeholder="Company, contact or e-mail"
                  onChange={(event) => setListFilters((prev) => ({ ...prev, search: event.target.value }))}
                />
              </label>
              <label className="cp-field">
                <span>Stage</span>
                <select
                  value={listFilters.stage}
                  onChange={(event) => setListFilters((prev) => ({ ...prev, stage: event.target.value }))}
                >
                  <option value="">All stages</option>
                  {STAGES.map((item) => (
                    <option key={item} value={item}>{titleCase(item)}</option>
                  ))}
                </select>
              </label>
              <label className="cp-field">
                <span>Sales agent</span>
                <select
                  value={listFilters.agent}
                  onChange={(event) => setListFilters((prev) => ({ ...prev, agent: event.target.value }))}
                >
                  <option value="">All agents</option>
                  {listAgents.map((agent) => (
                    <option key={agent} value={agent}>{agent}</option>
                  ))}
                </select>
              </label>
              <label className="cp-check cp-filter-check">
                <input
                  type="checkbox"
                  checked={listFilters.hold}
                  onChange={(event) => setListFilters((prev) => ({ ...prev, hold: event.target.checked }))}
                />
                On hold only
              </label>
              <div className="cp-filter-actions">
                <button type="submit" className="cp-btn cp-btn-primary" disabled={listLoading}>
                  <Search size={14} /> Apply filters
                </button>
                <button type="button" className="cp-btn cp-btn-secondary" onClick={clearListFilters} disabled={listLoading}>
                  Clear
                </button>
              </div>
            </form>

            {stageCountKeys.length ? (
              <div className="cp-count-chips">
                <button
                  type="button"
                  className={`cp-count-chip ${!activeStage ? 'active' : ''}`}
                  onClick={() => selectStageFilter('')}
                >
                  All stages <strong>{totalCount.toLocaleString('en-IN')}</strong>
                </button>
                {stageCountKeys.map((key) => (
                  <button
                    type="button"
                    key={key}
                    className={`cp-count-chip ${activeStage === key ? 'active' : ''}`}
                    onClick={() => selectStageFilter(key)}
                  >
                    {titleCase(key)} <strong>{Number(listCounts[key] || 0).toLocaleString('en-IN')}</strong>
                  </button>
                ))}
              </div>
            ) : null}

            {listError ? (
              <div className="cp-alert cp-alert-error">
                <AlertCircle size={18} />
                <div>
                  <strong>Onboardings not loaded</strong>
                  <p>{listError}</p>
                  {isAdmin ? (
                    <p>
                      Check the <Link to="/onboarding/settings" className="cp-link">Onboarding settings</Link> and
                      confirm a valid woa_… API key is saved.
                    </p>
                  ) : null}
                </div>
              </div>
            ) : null}

            {listLoading ? <LoadingState label="Loading onboardings…" /> : null}

            {!listLoading && !listError && !listCases.length ? (
              <EmptyState
                title="No onboardings found"
                message="Try clearing the filters or create a new onboarding."
              />
            ) : null}

            {!listLoading && listCases.length ? (
              <TableShell>
                <table className="cp-table">
                  <thead>
                    <tr>
                      <th>Client</th>
                      <th>Stage</th>
                      <th>Payment</th>
                      <th>Agent</th>
                      <th>Plan</th>
                      <th className="cp-right">Total</th>
                      <th>Updated</th>
                    </tr>
                  </thead>
                  <tbody>
                    {listCases.map((item) => {
                      const itemStage = String(item.stage || '').toLowerCase();
                      const itemPayment = String(item.paymentStatus || 'none').toLowerCase();
                      return (
                        <tr
                          key={item.id}
                          className="cp-row-clickable"
                          onClick={() => loadOnboarding(item.id)}
                        >
                          <td>
                            <strong>{item.companyName || 'Onboarding'}</strong>
                            <small>{item.contactName || '—'} · {item.contactEmail || '—'}</small>
                            <small className="cp-mono">{item.id}</small>
                          </td>
                          <td>
                            <StatusBadge status={item.stage} tone={STAGE_TONES[itemStage] || 'slate'} />
                            {item.onHold ? <div><StatusBadge status="On hold" tone="red" /></div> : null}
                          </td>
                          <td>
                            <StatusBadge status={item.paymentStatus || 'none'} tone={PAYMENT_TONES[itemPayment] || 'slate'} />
                          </td>
                          <td>{valueOrDash(item.salesAgentName)}</td>
                          <td>
                            <strong>{titleCase(item.planId)}</strong>
                            <small>
                              {Number(item.employeeCount || 0).toLocaleString('en-IN')} employees
                              {item.billingCycle ? ` · ${titleCase(item.billingCycle)}` : ''}
                            </small>
                          </td>
                          <td className="cp-right">{formatMoney(item.totalPaise)}</td>
                          <td>{formatDateTime(item.updatedAt)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </TableShell>
            ) : null}
          </Panel>
        </>
      ) : null}

      {mode === 'create' ? (
        !canEdit ? (
          <Panel title="View-only access" description="Creating an onboarding or linking a partner needs edit permission.">
            <div className="cp-alert cp-alert-info">
              <AlertCircle size={18} />
              <div>
                <strong>You can still browse and track existing onboardings</strong>
                <p>Ask an Admin for edit permission to create clients or assign them to a partner.</p>
              </div>
            </div>
            <div>
              <button type="button" className="cp-btn cp-btn-primary" onClick={() => switchMode('list')}>
                <List size={15} /> View onboardings
              </button>
            </div>
          </Panel>
        ) : (
          <form className="cp-onboarding-layout" onSubmit={handleCreate}>
            <div className="cp-stack">
              <Panel
                title="1. Plan &amp; pricing"
                description="WA HRMS prices the client from the live Pricing page. A quote changes nothing and can be requested as often as you like."
              >
                <div className="cp-form-grid">
                  <label className="cp-field">
                    <span>Plan</span>
                    <select
                      value={form.planId}
                      onChange={(event) => updateField('planId', event.target.value)}
                      disabled={creating}
                      required
                    >
                      {PLAN_OPTIONS.map((option) => (
                        <option key={option.value} value={option.value}>{option.label}</option>
                      ))}
                    </select>
                  </label>
                  <label className="cp-field">
                    <span>Service type</span>
                    <select
                      value={form.serviceType}
                      onChange={(event) => updateField('serviceType', event.target.value)}
                      disabled={creating}
                      required
                    >
                      {SERVICE_TYPE_OPTIONS.map((option) => (
                        <option key={option.value} value={option.value}>{option.label}</option>
                      ))}
                    </select>
                  </label>
                  <label className="cp-field">
                    <span>Billing cycle</span>
                    <select
                      value={form.billingCycle}
                      onChange={(event) => updateField('billingCycle', event.target.value)}
                      disabled={creating}
                      required
                    >
                      {BILLING_CYCLE_OPTIONS.map((option) => (
                        <option key={option.value} value={option.value}>{option.label}</option>
                      ))}
                    </select>
                  </label>
                  <label className="cp-field">
                    <span>Employees</span>
                    <input
                      type="number"
                      min="5"
                      step="1"
                      value={form.employeeCount}
                      onChange={(event) => updateField('employeeCount', event.target.value)}
                      disabled={creating}
                      required
                    />
                    <small>At least 5 employees for Professional or Business.</small>
                  </label>
                  <div className="cp-field cp-span-2">
                    <span>Add-ons</span>
                    <AddOnEditor
                      addOns={form.addOns}
                      addOnSeats={form.addOnSeats}
                      onChangeAddOns={(next) => updateField('addOns', next)}
                      onChangeAddOnSeats={(next) => updateField('addOnSeats', next)}
                      disabled={creating}
                    />
                  </div>
                  <label className="cp-field">
                    <span>Locations</span>
                    <input
                      type="number"
                      min="0"
                      step="1"
                      value={form.locationCount}
                      placeholder="0"
                      onChange={(event) => updateField('locationCount', event.target.value)}
                      disabled={creating}
                    />
                    <small>Required when an add-on is billed per location.</small>
                  </label>
                  <label className="cp-field">
                    <span>Coupon code</span>
                    <input
                      type="text"
                      value={form.couponCode}
                      placeholder="Optional"
                      onChange={(event) => updateField('couponCode', event.target.value)}
                      disabled={creating}
                    />
                    <small>A coupon reserved for this client.</small>
                  </label>
                  <label className="cp-field">
                    <span>Manual discount (bps)</span>
                    <input
                      type="number"
                      min="0"
                      max="5000"
                      step="1"
                      value={form.manualDiscountBps}
                      placeholder="0"
                      onChange={(event) => updateField('manualDiscountBps', event.target.value)}
                      disabled={creating}
                    />
                    <small>Extra sales discount in basis points: 1000 = 10%, maximum 5000 (50%). Needs approval before the link goes out.</small>
                  </label>
                </div>
              </Panel>

              <Panel
                title="2. Client &amp; contact"
                description="This is the client record the WA HRMS team sees on the Onboarding page. One open onboarding is allowed per contact e-mail."
              >
                <div className="cp-form-grid">
                  <label className="cp-field cp-span-2">
                    <span>Company name</span>
                    <input
                      type="text"
                      value={form.companyName}
                      maxLength={200}
                      placeholder="Sri Lakshmi Textiles Pvt Ltd"
                      onChange={(event) => handleCompanyChange(event.target.value)}
                      disabled={creating}
                      required
                    />
                  </label>
                  <label className="cp-field">
                    <span>Contact name</span>
                    <input
                      type="text"
                      value={form.contactName}
                      maxLength={200}
                      placeholder="Karthik S"
                      onChange={(event) => updateField('contactName', event.target.value)}
                      disabled={creating}
                      required
                    />
                  </label>
                  <label className="cp-field">
                    <span>Contact e-mail</span>
                    <input
                      type="email"
                      value={form.contactEmail}
                      placeholder="karthik@srilakshmitextiles.in"
                      onChange={(event) => updateField('contactEmail', event.target.value)}
                      disabled={creating}
                      required
                    />
                    <small>The customer admin&apos;s work e-mail.</small>
                  </label>
                  <label className="cp-field">
                    <span>Contact phone</span>
                    <input
                      type="tel"
                      value={form.contactPhone}
                      maxLength={20}
                      placeholder="9876543210"
                      onChange={(event) => updateField('contactPhone', event.target.value)}
                      disabled={creating}
                      required
                    />
                  </label>
                  <label className="cp-field">
                    <span>GSTIN (optional)</span>
                    <input
                      type="text"
                      value={form.gstin}
                      maxLength={15}
                      placeholder="33AABCS1234F1Z5"
                      onChange={(event) => updateField('gstin', event.target.value.toUpperCase())}
                      disabled={creating}
                    />
                    <small>Printed on the invoice.</small>
                  </label>
                </div>
              </Panel>

              <Panel
                title="3. Billing address"
                description="Optional. The GST state code decides whether the invoice uses CGST + SGST or IGST."
              >
                <div className="cp-form-grid">
                  <label className="cp-field cp-span-2">
                    <span>Address line 1</span>
                    <input
                      type="text"
                      value={form.addressLine1}
                      maxLength={255}
                      placeholder="45 Avinashi Road"
                      onChange={(event) => updateField('addressLine1', event.target.value)}
                      disabled={creating}
                    />
                  </label>
                  <label className="cp-field cp-span-2">
                    <span>Address line 2</span>
                    <input
                      type="text"
                      value={form.addressLine2}
                      maxLength={255}
                      placeholder="Optional"
                      onChange={(event) => updateField('addressLine2', event.target.value)}
                      disabled={creating}
                    />
                  </label>
                  <label className="cp-field">
                    <span>City</span>
                    <input
                      type="text"
                      value={form.city}
                      maxLength={100}
                      placeholder="Coimbatore"
                      onChange={(event) => updateField('city', event.target.value)}
                      disabled={creating}
                    />
                  </label>
                  <label className="cp-field">
                    <span>Pincode</span>
                    <input
                      type="text"
                      value={form.pincode}
                      maxLength={10}
                      placeholder="641018"
                      onChange={(event) => updateField('pincode', event.target.value)}
                      disabled={creating}
                    />
                  </label>
                  <label className="cp-field cp-span-2">
                    <span>State</span>
                    <select
                      value={form.stateCode}
                      onChange={(event) => handleStateChange(event.target.value)}
                      disabled={creating}
                    >
                      {INDIAN_STATES.map((state) => (
                        <option key={state.code} value={state.code}>
                          {state.name} ({state.code})
                        </option>
                      ))}
                    </select>
                    <small>GST state code: {form.stateCode}</small>
                  </label>
                </div>
              </Panel>

              <Panel
                title="4. Workspace &amp; handover"
                description="The workspace is created when the free trial starts or the customer pays."
              >
                <div className="cp-form-grid">
                  <label className="cp-field cp-span-2">
                    <span>Workspace address</span>
                    <div className="cp-field-row">
                      <input
                        type="text"
                        value={form.requestedSubdomain}
                        maxLength={30}
                        pattern={"[a-z0-9\\-]{1,30}"}
                        placeholder="srilakshmi"
                        onChange={(event) => handleSubdomainChange(event.target.value)}
                        disabled={creating}
                        required
                      />
                      <button
                        type="button"
                        className="cp-btn cp-btn-secondary cp-btn-small"
                        onClick={() => {
                          setSubdomainTouched(false);
                          updateField('requestedSubdomain', slugify(form.companyName));
                        }}
                        disabled={creating || !form.companyName.trim()}
                      >
                        Use company name
                      </button>
                    </div>
                    <small>Lowercase letters, numbers and hyphens, up to 30 characters. It must not already be used.</small>
                  </label>
                  <label className="cp-field">
                    <span>Sales agent</span>
                    <input
                      type="text"
                      value={form.salesAgentName}
                      maxLength={200}
                      placeholder="Acme HR Consulting"
                      onChange={(event) => updateField('salesAgentName', event.target.value)}
                      disabled={creating}
                      required
                    />
                    <small>Who handles this customer on the Onboarding page.</small>
                  </label>
                  <label className="cp-field">
                    <span>Trial days</span>
                    <input
                      type="number"
                      min="0"
                      max="365"
                      step="1"
                      value={form.trialDays}
                      onChange={(event) => updateField('trialDays', event.target.value)}
                      disabled={creating}
                    />
                    <small>0 = no trial, pay first. Blank = 7 days.</small>
                  </label>

                  {requiresCapture ? (
                    <div className="cp-field cp-span-2">
                      <span>Attendance capture methods</span>
                      <div className="cp-check-grid">
                        {CAPTURE_METHOD_OPTIONS.map((option) => (
                          <label className="cp-check" key={option.value}>
                            <input
                              type="checkbox"
                              checked={form.captureMethods.includes(option.value)}
                              onChange={() => toggleCaptureMethod(option.value)}
                              disabled={creating}
                            />
                            {option.label}
                          </label>
                        ))}
                      </div>
                      <small>At least one method is required for HR + ATM. live_tracking needs Face ID, mobile app button or QR.</small>
                    </div>
                  ) : null}
                  {form.serviceType === 'biometric_payroll' ? (
                    <p className="cp-form-note cp-span-2">Biometric + Payroll always uses biometric attendance.</p>
                  ) : null}

                  <label className="cp-field cp-span-2">
                    <span>Lead reference (optional)</span>
                    <input
                      type="text"
                      value={form.leadRef}
                      placeholder="partner:{leadId}, website order ID or demo:{id}"
                      onChange={(event) => updateField('leadRef', event.target.value)}
                      disabled={creating}
                    />
                    <small>Use a partner lead to attribute the client from the lead registration date.</small>
                  </label>
                  <label className="cp-field cp-span-2">
                    <span>Internal notes</span>
                    <textarea
                      rows={3}
                      value={form.notes}
                      maxLength={5000}
                      placeholder="Shift details, payroll start month, quote context…"
                      onChange={(event) => updateField('notes', event.target.value)}
                      disabled={creating}
                      required
                    />
                    <small>Internal notes from the call. They are not shared with the customer.</small>
                  </label>
                </div>
              </Panel>
            </div>

            <aside className="cp-onboarding-aside">
              <Panel
                title="Price preview"
                description="A quote from WA HRMS. It is not binding until the onboarding is created."
              >
                {quoteLoading ? <LoadingState label="Pricing the client…" /> : null}
                {!quoteLoading && quote ? <QuoteBreakdown quote={quote} /> : null}
                {!quoteLoading && !quote ? (
                  <p className="cp-muted">
                    Fill in the plan and employee count, then get the price before creating the client.
                  </p>
                ) : null}
                {quoteError ? (
                  <div className="cp-alert cp-alert-error">
                    <AlertCircle size={16} />
                    <div><strong>Quote failed</strong><p>{quoteError}</p></div>
                  </div>
                ) : null}
                <div>
                  <button
                    type="button"
                    className="cp-btn cp-btn-secondary"
                    onClick={handleQuote}
                    disabled={quoteLoading || creating}
                  >
                    <RefreshCw size={15} className={quoteLoading ? 'cp-spin' : undefined} />
                    {quoteLoading ? 'Pricing…' : quote ? 'Recalculate price' : 'Get price'}
                  </button>
                </div>
              </Panel>

              <Panel
                title="Create onboarding"
                description="Creating the client does not charge or e-mail the customer."
              >
                {createError ? (
                  <div className="cp-alert cp-alert-error">
                    <AlertCircle size={16} />
                    <div><strong>Could not create onboarding</strong><p>{createError}</p></div>
                  </div>
                ) : null}
                <div className="cp-definitions">
                  <div><dt>Plan</dt><dd>{titleCase(form.planId)}</dd></div>
                  <div><dt>Employees</dt><dd>{valueOrDash(form.employeeCount)}</dd></div>
                  <div><dt>Billing</dt><dd>{titleCase(form.billingCycle)}</dd></div>
                  <div><dt>Workspace</dt><dd>{form.requestedSubdomain ? `${form.requestedSubdomain}.` : '—'}</dd></div>
                </div>
                <div>
                  <button type="submit" className="cp-btn cp-btn-primary" disabled={creating}>
                    {creating ? 'Creating…' : 'Create onboarding'}
                  </button>
                </div>
                <p className="cp-form-note">
                  After creation, the WA HRMS team sends the payment link or starts the free trial.
                  Follow the stage on the Track onboarding tab or in the Onboardings list.
                </p>
              </Panel>
            </aside>
          </form>
        )
      ) : null}

      {mode === 'track' ? (
        <>
          <Panel
            title="Find an onboarding"
            description="Poll the onboarding by its WA HRMS ID to see the stage, payment link, trial and workspace. Recently tracked IDs are remembered on this browser."
          >
            <form className="cp-filters" onSubmit={handleTrackSubmit}>
              <label className="cp-field cp-grow">
                <span>Onboarding ID</span>
                <input
                  type="text"
                  value={trackId}
                  placeholder="9b0e… (UUID from the create response or the list)"
                  onChange={(event) => setTrackId(event.target.value)}
                />
              </label>
              <button type="submit" className="cp-btn cp-btn-primary" disabled={trackLoading}>
                <Search size={15} /> Track
              </button>
              {tracked ? (
                <button
                  type="button"
                  className="cp-btn cp-btn-secondary"
                  onClick={handleRefresh}
                  disabled={refreshing}
                >
                  <RefreshCw size={15} className={refreshing ? 'cp-spin' : undefined} />
                  {refreshing ? 'Refreshing…' : 'Refresh'}
                </button>
              ) : null}
            </form>
            {recent.length ? (
              <div className="cp-recent">
                <span className="cp-muted">Recently tracked on this browser</span>
                <div className="cp-recent-list">
                  {recent.map((item) => (
                    <button
                      type="button"
                      className="cp-recent-chip"
                      key={item.id}
                      title={item.id}
                      onClick={() => loadOnboarding(item.id, { isRefresh: Boolean(tracked) })}
                    >
                      <strong>{item.companyName || 'Onboarding'}</strong>
                      <span>{item.id}</span>
                      {item.stage ? <StatusBadge status={item.stage} tone={STAGE_TONES[item.stage] || 'slate'} /> : null}
                    </button>
                  ))}
                </div>
              </div>
            ) : null}
          </Panel>

          {successMessage ? (
            <div className="cp-alert cp-alert-success">
              <CheckCircle2 size={18} />
              <div><strong>Onboarding created</strong><p>{successMessage}</p></div>
            </div>
          ) : null}

          {trackError ? (
            <div className="cp-alert cp-alert-error">
              <AlertCircle size={18} />
              <div><strong>Onboarding not loaded</strong><p>{trackError}</p></div>
            </div>
          ) : null}

          {trackLoading ? <Panel><LoadingState label="Loading onboarding…" /></Panel> : null}

          {!trackLoading && !tracked && !trackError ? (
            <Panel>
              <EmptyState
                title="No onboarding loaded"
                message="Enter an onboarding ID above, pick a recent one, choose one from the Onboardings list, or create a new onboarding."
              />
            </Panel>
          ) : null}

          {tracked ? (
            <>
              <Panel
                title={tracked.companyName || 'Client onboarding'}
                description={`Onboarding ${tracked.id}`}
                actions={(
                  <div className="cp-inline">
                    {canEdit ? (
                      <button type="button" className="cp-btn cp-btn-secondary cp-btn-small" onClick={openEditModal}>
                        <Pencil size={13} /> Edit
                      </button>
                    ) : null}
                    <button type="button" className="cp-btn cp-btn-secondary cp-btn-small" onClick={handleCopyId}>
                      <Copy size={13} /> {copiedId ? 'Copied' : 'Copy ID'}
                    </button>
                    {workspaceUrl ? (
                      <a
                        href={workspaceUrl}
                        className="cp-btn cp-btn-secondary cp-btn-small"
                        target="_blank"
                        rel="noreferrer"
                      >
                        <ExternalLink size={13} /> Open workspace
                      </a>
                    ) : null}
                  </div>
                )}
              >
                <div className="cp-onboarding-badges">
                  <span className="cp-muted">Stage</span>
                  <StatusBadge status={tracked.stage} tone={stageTone} />
                  <span className="cp-muted">Payment</span>
                  <StatusBadge status={tracked.paymentStatus || 'none'} tone={paymentTone} />
                  {tracked.onHold ? <StatusBadge status="On hold" tone="red" /> : null}
                  {tracked.source ? <span className="cp-raw-tag">{titleCase(tracked.source)}</span> : null}
                </div>
                {STAGE_HINTS[stage] ? <p className="cp-form-note">{STAGE_HINTS[stage]}</p> : null}

                <div className="cp-kpi-grid">
                  <KpiCard
                    icon={Wallet}
                    label="Total (incl. GST)"
                    value={formatMoney(tracked.totalPaise)}
                    hint={invoice.status ? `Invoice ${titleCase(invoice.status)}` : 'Not invoiced yet'}
                    tone="green"
                  />
                  <KpiCard
                    icon={Building2}
                    label="Employees"
                    value={Number(tracked.employeeCount || 0).toLocaleString('en-IN')}
                    hint={`${titleCase(tracked.planId)} · ${titleCase(tracked.billingCycle)}`}
                    tone="blue"
                  />
                  <KpiCard
                    icon={Clock}
                    label="Trial"
                    value={tracked.trialDays ? `${tracked.trialDays} days` : 'None'}
                    hint={tracked.trialEndsAt ? `Ends ${formatDateTime(tracked.trialEndsAt)}` : 'Not started'}
                    tone="amber"
                  />
                  <KpiCard
                    icon={ClipboardList}
                    label="Service"
                    value={titleCase(tracked.serviceType)}
                    hint={Array.isArray(tracked.captureMethods) && tracked.captureMethods.length
                      ? tracked.captureMethods.map((method) => titleCase(method)).join(', ')
                      : 'No capture methods'}
                    tone="violet"
                  />
                </div>
              </Panel>

              {actionNotice ? (
                <div className="cp-alert cp-alert-success">
                  <CheckCircle2 size={18} />
                  <div><strong>Action completed</strong><p>{actionNotice}</p></div>
                </div>
              ) : null}
              {actionError ? (
                <div className="cp-alert cp-alert-error">
                  <AlertCircle size={18} />
                  <div><strong>Action failed</strong><p>{actionError}</p></div>
                </div>
              ) : null}
              {actionResult !== null && actionResult !== undefined ? (
                <Panel
                  title={actionResultTitle || 'Latest action result'}
                  description="Response returned by the WA HRMS Onboarding API."
                  actions={(
                    <button
                      type="button"
                      className="cp-btn cp-btn-secondary cp-btn-small"
                      onClick={() => {
                        setActionResult(null);
                        setActionResultTitle('');
                      }}
                    >
                      <X size={13} /> Dismiss
                    </button>
                  )}
                >
                  <JsonBlock value={actionResult} label="Action response" />
                </Panel>
              ) : null}

              <div className="cp-grid-2">
                <Panel title="Client &amp; workspace" description="The customer record and the workspace created by WA HRMS.">
                  <DefinitionList items={[
                    { label: 'Contact', value: valueOrDash(tracked.contactName) },
                    { label: 'Email', value: valueOrDash(tracked.contactEmail) },
                    { label: 'Phone', value: valueOrDash(tracked.contactPhone) },
                    { label: 'Requested subdomain', value: valueOrDash(tracked.requestedSubdomain) },
                    {
                      label: 'Workspace',
                      value: workspaceUrl
                        ? <a href={workspaceUrl} target="_blank" rel="noreferrer">{tracked.workspaceUrl}</a>
                        : '—',
                    },
                    { label: 'Plan', value: titleCase(tracked.planId) },
                    { label: 'Service type', value: titleCase(tracked.serviceType) },
                    { label: 'Billing cycle', value: titleCase(tracked.billingCycle) },
                    { label: 'Sales agent', value: valueOrDash(tracked.salesAgentName) },
                    { label: 'Source', value: titleCase(tracked.source) },
                    {
                      label: 'Capture methods',
                      value: Array.isArray(tracked.captureMethods) && tracked.captureMethods.length
                        ? tracked.captureMethods.map((method) => titleCase(method)).join(', ')
                        : '—',
                    },
                    {
                      label: 'Add-ons',
                      value: Array.isArray(tracked.addOns) && tracked.addOns.length
                        ? tracked.addOns.map((code) => {
                          const option = ADD_ON_OPTIONS.find((item) => item.value === code);
                          const seats = tracked.addOnSeats && typeof tracked.addOnSeats === 'object'
                            ? tracked.addOnSeats[code]
                            : null;
                          return `${option?.label || code}${seats ? ` (${seats} seats)` : ''}`;
                        }).join(', ')
                        : '—',
                    },
                    { label: 'Lead reference', value: valueOrDash(tracked.leadRef) },
                    { label: 'Organization', value: valueOrDash(organizationName) },
                    { label: 'Created', value: formatDateTime(tracked.createdAt) },
                    { label: 'Updated', value: formatDateTime(tracked.updatedAt) },
                  ]} />
                </Panel>

                <Panel title="Payment &amp; invoice" description="Amounts are stored in paise. The total includes GST.">
                  <DefinitionList items={[
                    { label: 'Payment status', value: <StatusBadge status={tracked.paymentStatus || 'none'} tone={paymentTone} /> },
                    {
                      label: 'Payment link',
                      value: paymentLinkUrl
                        ? <a href={paymentLinkUrl} target="_blank" rel="noreferrer">Open payment link <ExternalLink size={12} /></a>
                        : 'Not sent',
                    },
                    { label: 'Link sent', value: formatDateTime(tracked.paymentLinkSentAt) },
                    { label: 'Link expires', value: formatDateTime(tracked.paymentLinkExpiresAt) },
                    { label: 'Paid at', value: formatDateTime(tracked.paidAt) },
                    { label: 'Invoice number', value: valueOrDash(invoice.number || tracked.invoiceNumber) },
                    { label: 'Invoice status', value: invoice.status ? titleCase(invoice.status) : '—' },
                    { label: 'Subtotal', value: formatMoney(tracked.subtotalPaise) },
                    { label: 'Discount', value: formatMoney(tracked.discountPaise) },
                    {
                      label: 'Manual discount',
                      value: tracked.manualDiscountBps !== null && tracked.manualDiscountBps !== undefined
                        ? formatBps(tracked.manualDiscountBps)
                        : '—',
                    },
                    { label: 'Taxable', value: formatMoney(invoice.subtotalPaise ?? tracked.subtotalPaise) },
                    { label: 'GST', value: formatMoney(invoice.taxPaise) },
                    { label: 'Invoice total', value: formatMoney(invoice.totalPaise ?? tracked.totalPaise) },
                    { label: 'Coupon', value: valueOrDash(tracked.couponCode) },
                    { label: 'Trial started', value: formatDateTime(tracked.trialStartedAt) },
                    { label: 'Trial ends', value: formatDateTime(tracked.trialEndsAt) },
                    { label: 'Form sent', value: formatDateTime(tracked.formSentAt) },
                    { label: 'Form received', value: formatDateTime(tracked.formUploadedAt) },
                    { label: 'Completed at', value: formatDateTime(tracked.completedAt) },
                    { label: 'Cancelled at', value: formatDateTime(tracked.cancelledAt) },
                  ]} />
                  {approvalEntries.length ? (
                    <JsonBlock
                      value={Object.fromEntries(approvalEntries)}
                      label="Approvals"
                    />
                  ) : (
                    <p className="cp-muted">No approvals are pending for this onboarding.</p>
                  )}
                </Panel>
              </div>

              <div className="cp-grid-2">
                <Panel
                  title="Payment link actions"
                  description="Preview who must approve a link and the price with GST, then send, resend, re-date or revoke the payment link."
                >
                  <div className="cp-action-block">
                    <h3>Preview payment link</h3>
                    <div className="cp-action-row">
                      <label className="cp-field">
                        <span>Validity days (optional)</span>
                        <input
                          type="number"
                          min="1"
                          max="90"
                          step="1"
                          value={previewDays}
                          placeholder="Tenant default"
                          onChange={(event) => setPreviewDays(event.target.value)}
                        />
                      </label>
                      <button
                        type="button"
                        className="cp-btn cp-btn-secondary"
                        onClick={handlePreviewLink}
                        disabled={busy}
                      >
                        <FileText size={14} />
                        {actionBusy === 'preview-link' ? 'Loading…' : 'Preview link'}
                      </button>
                    </div>
                    <p className="cp-form-note">Preview is a read-only request and changes nothing.</p>
                  </div>

                  {canEdit ? (
                    <>
                      <div className="cp-action-block">
                        <h3>Send payment link</h3>
                        <div className="cp-form-grid">
                          <label className="cp-field">
                            <span>Validity days (optional)</span>
                            <input
                              type="number"
                              min="1"
                              max="90"
                              step="1"
                              value={sendDays}
                              placeholder="Tenant default"
                              onChange={(event) => setSendDays(event.target.value)}
                              disabled={busy}
                            />
                          </label>
                          <label className="cp-field">
                            <span>Extra approver IDs (optional)</span>
                            <input
                              type="text"
                              value={sendApprovers}
                              placeholder="Comma-separated UUIDs"
                              onChange={(event) => setSendApprovers(event.target.value)}
                              disabled={busy}
                            />
                          </label>
                          <label className="cp-field cp-span-2">
                            <span>Note to approvers (optional)</span>
                            <input
                              type="text"
                              value={sendNote}
                              placeholder="Context for the approval"
                              onChange={(event) => setSendNote(event.target.value)}
                              disabled={busy}
                            />
                          </label>
                        </div>
                        <div className="cp-inline">
                          <button
                            type="button"
                            className="cp-btn cp-btn-primary"
                            onClick={handleSendLink}
                            disabled={busy}
                          >
                            <Send size={14} />
                            {actionBusy === 'send-link' ? 'Sending…' : 'Send link'}
                          </button>
                          <span className="cp-form-note">A discount or special price may return pending approval.</span>
                        </div>
                      </div>

                      <div className="cp-action-block">
                        <h3>Resend / re-date / revoke</h3>
                        <div className="cp-action-row">
                          <label className="cp-field">
                            <span>Resend validity days</span>
                            <input
                              type="number"
                              min="1"
                              max="90"
                              step="1"
                              value={resendDays}
                              placeholder="Default"
                              onChange={(event) => setResendDays(event.target.value)}
                              disabled={busy}
                            />
                          </label>
                          <button
                            type="button"
                            className="cp-btn cp-btn-secondary"
                            onClick={handleResendLink}
                            disabled={busy}
                          >
                            <RotateCcw size={14} />
                            {actionBusy === 'resend-link' ? 'Resending…' : 'Resend link'}
                          </button>
                        </div>
                        <div className="cp-action-row">
                          <label className="cp-field">
                            <span>Link expiry days (0 = now)</span>
                            <input
                              type="number"
                              min="0"
                              max="90"
                              step="1"
                              value={linkExpiryDays}
                              placeholder="3"
                              onChange={(event) => setLinkExpiryDays(event.target.value)}
                              disabled={busy}
                            />
                          </label>
                          <button
                            type="button"
                            className="cp-btn cp-btn-secondary"
                            onClick={handleLinkExpiry}
                            disabled={busy}
                          >
                            <CalendarClock size={14} />
                            {actionBusy === 'link-expiry' ? 'Updating…' : 'Update expiry'}
                          </button>
                        </div>
                        <div>
                          <button
                            type="button"
                            className="cp-btn cp-btn-danger cp-btn-small"
                            onClick={handleRevokeLink}
                            disabled={busy}
                          >
                            <Ban size={13} />
                            {actionBusy === 'revoke-link' ? 'Revoking…' : 'Revoke payment link'}
                          </button>
                        </div>
                      </div>
                    </>
                  ) : (
                    <p className="cp-muted">You need edit permission to send, resend, re-date or revoke payment links.</p>
                  )}
                </Panel>

                <div className="cp-stack">
                  <Panel
                    title="Free trial actions"
                    description="Start the trial to create the workspace now, or extend a running trial with a reason."
                  >
                    {canEdit ? (
                      <>
                        <div className="cp-action-block">
                          <div className="cp-inline">
                            <button
                              type="button"
                              className="cp-btn cp-btn-primary"
                              onClick={handleStartTrial}
                              disabled={busy}
                            >
                              <Play size={14} />
                              {actionBusy === 'start-trial' ? 'Starting…' : 'Start free trial'}
                            </button>
                            <span className="cp-form-note">Creates the workspace immediately.</span>
                          </div>
                        </div>
                        <div className="cp-action-block">
                          <h3>Extend trial</h3>
                          <div className="cp-action-row">
                            <label className="cp-field">
                              <span>Days</span>
                              <input
                                type="number"
                                min="1"
                                max="365"
                                step="1"
                                value={extendDays}
                                placeholder="7"
                                onChange={(event) => setExtendDays(event.target.value)}
                                disabled={busy}
                              />
                            </label>
                            <label className="cp-field cp-grow">
                              <span>Reason (required)</span>
                              <input
                                type="text"
                                value={extendReason}
                                placeholder="Customer requested time to collect documents"
                                onChange={(event) => setExtendReason(event.target.value)}
                                disabled={busy}
                              />
                            </label>
                            <button
                              type="button"
                              className="cp-btn cp-btn-secondary"
                              onClick={handleExtendTrial}
                              disabled={busy}
                            >
                              <Clock size={14} />
                              {actionBusy === 'extend-trial' ? 'Extending…' : 'Extend trial'}
                            </button>
                          </div>
                        </div>
                      </>
                    ) : (
                      <p className="cp-muted">You need edit permission to start or extend a trial.</p>
                    )}
                  </Panel>

                  <Panel
                    title="Hold &amp; cancellation"
                    description="Pause the onboarding with a reason, release the hold, or cancel the onboarding."
                  >
                    {canEdit ? (
                      <>
                        <div className="cp-action-block">
                          <div className="cp-current-state">
                            <span className="cp-muted">Current hold state</span>
                            <StatusBadge status={tracked.onHold ? 'On hold' : 'Not on hold'} tone={tracked.onHold ? 'red' : 'green'} />
                          </div>
                          <div className="cp-action-row">
                            <label className="cp-field cp-grow">
                              <span>Hold reason (optional)</span>
                              <input
                                type="text"
                                value={holdReason}
                                placeholder="Waiting for documents"
                                onChange={(event) => setHoldReason(event.target.value)}
                                disabled={busy}
                              />
                            </label>
                            <button
                              type="button"
                              className={`cp-btn ${tracked.onHold ? 'cp-btn-secondary' : 'cp-btn-secondary'}`}
                              onClick={handleToggleHold}
                              disabled={busy}
                            >
                              <PauseCircle size={14} />
                              {actionBusy === 'hold'
                                ? 'Updating…'
                                : tracked.onHold ? 'Take off hold' : 'Put on hold'}
                            </button>
                          </div>
                        </div>
                        <div className="cp-action-block">
                          <h3>Cancel onboarding</h3>
                          <div className="cp-action-row">
                            <label className="cp-field cp-grow">
                              <span>Cancellation reason (optional)</span>
                              <input
                                type="text"
                                value={cancelReason}
                                placeholder="Duplicate request"
                                onChange={(event) => setCancelReason(event.target.value)}
                                disabled={busy}
                              />
                            </label>
                            <button
                              type="button"
                              className="cp-btn cp-btn-danger"
                              onClick={handleCancel}
                              disabled={busy}
                            >
                              <Ban size={14} />
                              {actionBusy === 'cancel' ? 'Cancelling…' : 'Cancel onboarding'}
                            </button>
                          </div>
                        </div>
                      </>
                    ) : (
                      <p className="cp-muted">You need edit permission to hold or cancel this onboarding.</p>
                    )}
                  </Panel>
                </div>
              </div>

              <Panel
                title="Timeline note"
                description="Add a channel-tagged note to the WA HRMS onboarding timeline. The note is visible to the WA HRMS onboarding team."
              >
                {canEdit ? (
                  <div className="cp-form-grid">
                    <label className="cp-field">
                      <span>Channel</span>
                      <select
                        value={noteChannel}
                        onChange={(event) => setNoteChannel(event.target.value)}
                        disabled={busy}
                      >
                        {NOTE_CHANNELS.map((channel) => (
                          <option key={channel.value} value={channel.value}>{channel.label}</option>
                        ))}
                      </select>
                    </label>
                    <label className="cp-field cp-span-2">
                      <span>Note</span>
                      <textarea
                        rows={2}
                        value={noteText}
                        maxLength={5000}
                        placeholder="Called the customer; documents will be shared tomorrow."
                        onChange={(event) => setNoteText(event.target.value)}
                        disabled={busy}
                      />
                    </label>
                    <div className="cp-span-2 cp-inline">
                      <button
                        type="button"
                        className="cp-btn cp-btn-primary"
                        onClick={handleAddNote}
                        disabled={busy || !noteText.trim()}
                      >
                        <MessageSquare size={14} />
                        {actionBusy === 'note' ? 'Adding…' : 'Add note'}
                      </button>
                    </div>
                  </div>
                ) : (
                  <p className="cp-muted">You need edit permission to add timeline notes.</p>
                )}
              </Panel>

              <Panel
                title="Handover &amp; provisioning"
                description="Email the onboarding form, provision the workspace after payment, or complete the setup from the returned form."
              >
                {canEdit ? (
                  <div className="cp-handover-grid">
                    <div className="cp-action-block">
                      <h3>Send onboarding form</h3>
                      <p className="cp-form-note">E-mails the onboarding form to the client.</p>
                      <button
                        type="button"
                        className="cp-btn cp-btn-secondary"
                        onClick={handleSendForm}
                        disabled={busy}
                      >
                        <Send size={14} />
                        {actionBusy === 'send-form' ? 'Sending…' : 'Send form'}
                      </button>
                    </div>
                    <div className="cp-action-block">
                      <h3>Provision workspace</h3>
                      <p className="cp-form-note">Creates the workspace and sends the welcome e-mail. Retry after payment.</p>
                      <button
                        type="button"
                        className="cp-btn cp-btn-secondary"
                        onClick={handleProvision}
                        disabled={busy}
                      >
                        <Building2 size={14} />
                        {actionBusy === 'provision' ? 'Provisioning…' : 'Provision'}
                      </button>
                    </div>
                    <div className="cp-action-block">
                      <h3>Complete onboarding</h3>
                      <p className="cp-form-note">Finishes setup from the returned onboarding form.</p>
                      <button
                        type="button"
                        className="cp-btn cp-btn-primary"
                        onClick={handleComplete}
                        disabled={busy}
                      >
                        <CheckCircle2 size={14} />
                        {actionBusy === 'complete' ? 'Completing…' : 'Complete onboarding'}
                      </button>
                    </div>
                  </div>
                ) : (
                  <p className="cp-muted">You need edit permission for handover actions.</p>
                )}
              </Panel>

              <div className="cp-grid-2">
                <Panel title="Timeline" description="The onboarding activity recorded by WA HRMS, newest events included as returned by the API.">
                  {timeline.length ? (
                    <ol className="cp-timeline">
                      {timeline.map((item, index) => (
                        <li key={item.id || `${item.createdAt || 'event'}-${index}`}>
                          <span className="cp-timeline-dot" aria-hidden="true" />
                          <div className="cp-timeline-copy">
                            <strong>{titleCase(item.channel || 'system')}</strong>
                            <p>{valueOrDash(item.note)}</p>
                            <small>{formatDateTime(item.createdAt)}</small>
                          </div>
                        </li>
                      ))}
                    </ol>
                  ) : (
                    <p className="cp-muted">No timeline events have been recorded yet.</p>
                  )}
                </Panel>

                <Panel
                  title="Partner attribution (optional)"
                  description="Assign the client to a channel partner so their first paid invoice earns commission. Creating from a partner lead already assigns the client."
                >
                  <div className="cp-definitions">
                    <div><dt>Onboarding ID</dt><dd><span className="cp-code">{tracked.id}</span></dd></div>
                    <div><dt>Organization</dt><dd>{valueOrDash(organizationName)}</dd></div>
                  </div>
                  {canEdit ? (
                    <>
                      <div className="cp-filters">
                        <label className="cp-field cp-grow">
                          <span>Channel partner</span>
                          <select
                            value={partnerId}
                            onChange={(event) => {
                              setPartnerId(event.target.value);
                              setLinkError('');
                              setLinkMessage('');
                            }}
                            disabled={linking}
                          >
                            <option value="">Select a partner…</option>
                            {partnerOptions.map((option) => (
                              <option key={option.value} value={option.value}>{option.label}</option>
                            ))}
                          </select>
                        </label>
                        <button
                          type="button"
                          className="cp-btn cp-btn-primary"
                          onClick={handleLinkPartner}
                          disabled={linking || !partnerId}
                        >
                          <Link2 size={15} /> {linking ? 'Linking…' : 'Link to partner'}
                        </button>
                      </div>
                      {linkError ? (
                        <div className="cp-alert cp-alert-error">
                          <AlertCircle size={16} />
                          <div><strong>Could not link partner</strong><p>{linkError}</p></div>
                        </div>
                      ) : null}
                      {linkMessage ? (
                        <div className="cp-alert cp-alert-success">
                          <CheckCircle2 size={16} />
                          <div><strong>Partner attribution</strong><p>{linkMessage}</p></div>
                        </div>
                      ) : null}
                      <p className="cp-form-note">
                        This calls the WA HRMS partner-clients endpoint with the onboarding ID. The client is assigned
                        from the date the partner lead was registered, or from now when there is no lead.
                      </p>
                    </>
                  ) : (
                    <p className="cp-muted">You need edit permission to link this client to a partner.</p>
                  )}
                </Panel>
              </div>

              <JsonBlock value={tracked} label="Raw onboarding payload" />
            </>
          ) : null}
        </>
      ) : null}

      <Modal
        open={editOpen}
        title="Edit onboarding"
        subtitle={tracked?.id ? `PATCH /${tracked.id}` : 'Update the WA HRMS onboarding details or price.'}
        onClose={() => {
          if (!editSaving) setEditOpen(false);
        }}
        wide
        footer={(
          <>
            <button
              type="button"
              className="cp-btn cp-btn-secondary"
              onClick={() => setEditOpen(false)}
              disabled={editSaving}
            >
              Cancel
            </button>
            <button
              type="submit"
              form="onboarding-edit-form"
              className="cp-btn cp-btn-primary"
              disabled={editSaving || !editForm}
            >
              {editSaving ? 'Saving…' : 'Save changes'}
            </button>
          </>
        )}
      >
        {editForm ? (
          <form id="onboarding-edit-form" className="cp-stack" onSubmit={handleEditSubmit}>
            {editError ? (
              <div className="cp-alert cp-alert-error">
                <AlertCircle size={16} />
                <div><strong>Could not save onboarding</strong><p>{editError}</p></div>
              </div>
            ) : null}
            <div className="cp-form-grid">
              <label className="cp-field cp-span-2">
                <span>Company name</span>
                <input
                  type="text"
                  value={editForm.companyName}
                  maxLength={200}
                  onChange={(event) => updateEditField('companyName', event.target.value)}
                  disabled={editSaving}
                  required
                />
              </label>
              <label className="cp-field">
                <span>Contact name</span>
                <input
                  type="text"
                  value={editForm.contactName}
                  maxLength={200}
                  onChange={(event) => updateEditField('contactName', event.target.value)}
                  disabled={editSaving}
                  required
                />
              </label>
              <label className="cp-field">
                <span>Contact e-mail</span>
                <input
                  type="email"
                  value={editForm.contactEmail}
                  onChange={(event) => updateEditField('contactEmail', event.target.value)}
                  disabled={editSaving}
                  required
                />
              </label>
              <label className="cp-field">
                <span>Contact phone</span>
                <input
                  type="tel"
                  value={editForm.contactPhone}
                  maxLength={20}
                  onChange={(event) => updateEditField('contactPhone', event.target.value)}
                  disabled={editSaving}
                  required
                />
              </label>
              <label className="cp-field">
                <span>GSTIN (optional)</span>
                <input
                  type="text"
                  value={editForm.gstin}
                  maxLength={15}
                  onChange={(event) => updateEditField('gstin', event.target.value.toUpperCase())}
                  disabled={editSaving}
                />
              </label>
              <label className="cp-field">
                <span>Plan</span>
                <select
                  value={editForm.planId}
                  onChange={(event) => updateEditField('planId', event.target.value)}
                  disabled={editSaving}
                  required
                >
                  {PLAN_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>{option.label}</option>
                  ))}
                </select>
              </label>
              <label className="cp-field">
                <span>Service type</span>
                <select
                  value={editForm.serviceType}
                  onChange={(event) => updateEditField('serviceType', event.target.value)}
                  disabled={editSaving}
                  required
                >
                  {SERVICE_TYPE_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>{option.label}</option>
                  ))}
                </select>
              </label>
              <label className="cp-field">
                <span>Billing cycle</span>
                <select
                  value={editForm.billingCycle}
                  onChange={(event) => updateEditField('billingCycle', event.target.value)}
                  disabled={editSaving}
                  required
                >
                  {BILLING_CYCLE_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>{option.label}</option>
                  ))}
                </select>
              </label>
              <label className="cp-field">
                <span>Employees</span>
                <input
                  type="number"
                  min="5"
                  step="1"
                  value={editForm.employeeCount}
                  onChange={(event) => updateEditField('employeeCount', event.target.value)}
                  disabled={editSaving}
                  required
                />
              </label>
              <label className="cp-field">
                <span>Locations</span>
                <input
                  type="number"
                  min="0"
                  step="1"
                  value={editForm.locationCount}
                  placeholder="0"
                  onChange={(event) => updateEditField('locationCount', event.target.value)}
                  disabled={editSaving}
                />
              </label>
              <label className="cp-field">
                <span>Trial days</span>
                <input
                  type="number"
                  min="0"
                  max="365"
                  step="1"
                  value={editForm.trialDays}
                  onChange={(event) => updateEditField('trialDays', event.target.value)}
                  disabled={editSaving}
                />
              </label>
              <label className="cp-field">
                <span>Coupon code</span>
                <input
                  type="text"
                  value={editForm.couponCode}
                  onChange={(event) => updateEditField('couponCode', event.target.value)}
                  disabled={editSaving}
                />
              </label>
              <label className="cp-field">
                <span>Manual discount (bps)</span>
                <input
                  type="number"
                  min="0"
                  max="5000"
                  step="1"
                  value={editForm.manualDiscountBps}
                  placeholder="0"
                  onChange={(event) => updateEditField('manualDiscountBps', event.target.value)}
                  disabled={editSaving}
                />
                <small>0–5000 basis points (0–50%).</small>
              </label>
              <label className="cp-field">
                <span>Lead reference</span>
                <input
                  type="text"
                  value={editForm.leadRef}
                  onChange={(event) => updateEditField('leadRef', event.target.value)}
                  disabled={editSaving}
                />
              </label>
              <label className="cp-field cp-span-2">
                <span>Workspace address</span>
                <input
                  type="text"
                  value={editForm.requestedSubdomain}
                  maxLength={30}
                  onChange={(event) => updateEditField('requestedSubdomain', event.target.value.toLowerCase().replace(/[^a-z0-9-]/g, ''))}
                  disabled={editSaving}
                  required
                />
                <small>Lowercase letters, numbers and hyphens, up to 30 characters.</small>
              </label>
              <label className="cp-field">
                <span>Sales agent</span>
                <input
                  type="text"
                  value={editForm.salesAgentName}
                  maxLength={200}
                  onChange={(event) => updateEditField('salesAgentName', event.target.value)}
                  disabled={editSaving}
                  required
                />
              </label>
              <label className="cp-field cp-span-2">
                <span>Address line 1</span>
                <input
                  type="text"
                  value={editForm.addressLine1}
                  maxLength={255}
                  onChange={(event) => updateEditField('addressLine1', event.target.value)}
                  disabled={editSaving}
                />
              </label>
              <label className="cp-field cp-span-2">
                <span>Address line 2</span>
                <input
                  type="text"
                  value={editForm.addressLine2}
                  maxLength={255}
                  onChange={(event) => updateEditField('addressLine2', event.target.value)}
                  disabled={editSaving}
                />
              </label>
              <label className="cp-field">
                <span>City</span>
                <input
                  type="text"
                  value={editForm.city}
                  maxLength={100}
                  onChange={(event) => updateEditField('city', event.target.value)}
                  disabled={editSaving}
                />
              </label>
              <label className="cp-field">
                <span>Pincode</span>
                <input
                  type="text"
                  value={editForm.pincode}
                  maxLength={10}
                  onChange={(event) => updateEditField('pincode', event.target.value)}
                  disabled={editSaving}
                />
              </label>
              <label className="cp-field cp-span-2">
                <span>State</span>
                <select
                  value={editForm.stateCode}
                  onChange={(event) => handleEditStateChange(event.target.value)}
                  disabled={editSaving}
                >
                  {INDIAN_STATES.map((state) => (
                    <option key={state.code} value={state.code}>
                      {state.name} ({state.code})
                    </option>
                  ))}
                </select>
              </label>
              <div className="cp-field cp-span-2">
                <span>Add-ons</span>
                <AddOnEditor
                  addOns={editForm.addOns}
                  addOnSeats={editForm.addOnSeats}
                  onChangeAddOns={(next) => updateEditField('addOns', next)}
                  onChangeAddOnSeats={(next) => updateEditField('addOnSeats', next)}
                  disabled={editSaving}
                />
              </div>
              {editForm.serviceType === 'atm' || editForm.serviceType === 'both' ? (
                <div className="cp-field cp-span-2">
                  <span>Attendance capture methods</span>
                  <div className="cp-check-grid">
                    {CAPTURE_METHOD_OPTIONS.map((option) => (
                      <label className="cp-check" key={option.value}>
                        <input
                          type="checkbox"
                          checked={Array.isArray(editForm.captureMethods) && editForm.captureMethods.includes(option.value)}
                          onChange={() => toggleEditCaptureMethod(option.value)}
                          disabled={editSaving}
                        />
                        {option.label}
                      </label>
                    ))}
                  </div>
                </div>
              ) : null}
              <label className="cp-field cp-span-2">
                <span>Internal notes</span>
                <textarea
                  rows={3}
                  value={editForm.notes}
                  maxLength={5000}
                  onChange={(event) => updateEditField('notes', event.target.value)}
                  disabled={editSaving}
                />
              </label>
            </div>
            <p className="cp-form-note">
              Only changed fields are sent in the PATCH request. Changing the price withdraws a payment link that was already sent.
            </p>
          </form>
        ) : null}
      </Modal>
    </div>
  );
}
