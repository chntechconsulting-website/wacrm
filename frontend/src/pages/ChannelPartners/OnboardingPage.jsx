import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  AlertCircle,
  Building2,
  CheckCircle2,
  ClipboardList,
  Clock,
  Copy,
  ExternalLink,
  Link2,
  RefreshCw,
  Search,
  UserPlus,
  Wallet,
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
  PageHeader,
  Panel,
  StatusBadge,
  formatBps,
  formatDateTime,
  formatMoney,
  titleCase,
  usePartnerOptions,
  valueOrDash,
} from './ChannelPartnerShared';

const RECENT_KEY = 'cp_onboarding_recent_v1';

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

const PRICING_FIELDS = new Set([
  'planId',
  'serviceType',
  'billingCycle',
  'employeeCount',
  'addOnsText',
  'locationCount',
  'couponCode',
  'manualDiscountPercent',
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
  addOnsText: '',
  locationCount: '',
  captureMethods: ['face_id'],
  requestedSubdomain: '',
  salesAgentName: user?.name || user?.employee_name || user?.username || '',
  notes: '',
  trialDays: 7,
  couponCode: '',
  manualDiscountPercent: '',
  leadRef: '',
});

const slugify = (value) => String(value || '')
  .toLowerCase()
  .replace(/[^a-z0-9]+/g, '-')
  .replace(/^-+|-+$/g, '')
  .slice(0, 30);

const parseAddOns = (value) => String(value || '')
  .split(',')
  .map((item) => item.trim())
  .filter(Boolean);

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

const manualDiscountBps = (percent) => {
  if (percent === '' || percent === null || percent === undefined) return undefined;
  const number = Number(percent);
  return Number.isFinite(number) ? Math.round(number * 100) : undefined;
};

const optionalText = (value) => {
  const text = String(value || '').trim();
  return text || undefined;
};

const buildQuotePayload = (form) => {
  const addOns = parseAddOns(form.addOnsText);
  const locationCount = toInteger(form.locationCount);
  return {
    planId: form.planId,
    billingCycle: form.billingCycle,
    employeeCount: toInteger(form.employeeCount),
    serviceType: form.serviceType,
    addOns: addOns.length ? addOns : undefined,
    locationCount: locationCount && locationCount > 0 ? locationCount : undefined,
    couponCode: optionalText(form.couponCode),
    contactEmail: optionalText(form.contactEmail),
    gstin: optionalText(form.gstin),
    manualDiscountBps: manualDiscountBps(form.manualDiscountPercent),
  };
};

const buildCreatePayload = (form) => {
  const addOns = parseAddOns(form.addOnsText);
  const locationCount = toInteger(form.locationCount);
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
    addOns: addOns.length ? addOns : undefined,
    locationCount: locationCount && locationCount > 0 ? locationCount : undefined,
    trialDays: form.trialDays === '' ? undefined : toInteger(form.trialDays),
    couponCode: optionalText(form.couponCode),
    manualDiscountBps: manualDiscountBps(form.manualDiscountPercent),
    leadRef: optionalText(form.leadRef),
  };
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
      {Number(quote.manualDiscountPaise || 0) > 0 ? (
        <div className="cp-quote-row">
          <span>Manual discount</span>
          <strong className="cp-text-success">− {formatMoney(quote.manualDiscountPaise)}</strong>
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

export default function ChannelPartnerOnboardingPage() {
  const { user } = useAuth();
  const partnerOptions = usePartnerOptions();
  const [searchParams, setSearchParams] = useSearchParams();
  const initialId = searchParams.get('id') || '';
  const bootedRef = useRef(false);

  const [mode, setMode] = useState(initialId ? 'track' : 'create');
  const [form, setForm] = useState(() => emptyForm(user));
  const [subdomainTouched, setSubdomainTouched] = useState(false);
  const [quote, setQuote] = useState(null);
  const [quoteLoading, setQuoteLoading] = useState(false);
  const [quoteError, setQuoteError] = useState('');
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState('');
  const [successMessage, setSuccessMessage] = useState('');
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

  const permission = user?.permissions?.channel_partners;
  const canEdit = (user?.role || '').toUpperCase() === 'ADMIN'
    || permission?.can_edit === true;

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
    }
    setTrackError('');
    setSuccessMessage('');
    setLinkError('');
    setLinkMessage('');
    try {
      const response = await API.get(
        `/channel-partners/onboarding/${encodeURIComponent(clean)}`,
        { skipCache: true },
      );
      const data = response.data || null;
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
    if (nextMode === 'create') {
      setSearchParams({}, { replace: true });
    } else if (tracked?.id) {
      setSearchParams({ id: tracked.id }, { replace: true });
    }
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
    if (
      form.manualDiscountPercent !== ''
      && (!Number.isFinite(Number(form.manualDiscountPercent))
        || Number(form.manualDiscountPercent) < 0
        || Number(form.manualDiscountPercent) > 50)
    ) {
      setQuoteError('The extra discount must be between 0% and 50%.');
      return;
    }
    setQuoteLoading(true);
    try {
      const response = await API.post(
        '/channel-partners/onboarding/quote',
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
    if (
      form.manualDiscountPercent !== ''
      && (!Number.isFinite(Number(form.manualDiscountPercent))
        || Number(form.manualDiscountPercent) < 0
        || Number(form.manualDiscountPercent) > 50)
    ) {
      setCreateError('The extra discount must be between 0% and 50%.');
      return;
    }
    const trialDays = form.trialDays === '' ? null : toInteger(form.trialDays);
    if (trialDays !== null && (trialDays < 0 || trialDays > 365)) {
      setCreateError('Trial days must be between 0 and 365.');
      return;
    }

    setCreating(true);
    try {
      const response = await API.post(
        '/channel-partners/onboarding',
        buildCreatePayload(form),
      );
      const data = response.data || {};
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
          + 'Find it on the WA HRMS Onboarding page instead of creating it again.';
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

  return (
    <div className="cp-page">
      <PageHeader
        title="Client Onboarding"
        description="Price a client, create their WA HRMS onboarding and follow the payment link or trial stage. The Channel Partner API key stays on the CRM server."
      />

      <div className="cp-tabs" role="tablist" aria-label="Client onboarding">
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

      {mode === 'create' ? (
        !canEdit ? (
          <Panel title="View-only access" description="Creating an onboarding or linking a partner needs edit permission on the Channel Partners module.">
            <div className="cp-alert cp-alert-info">
              <AlertCircle size={18} />
              <div>
                <strong>You can still track an existing onboarding</strong>
                <p>Ask an Admin for Channel Partners edit permission to create clients or assign them to a partner.</p>
              </div>
            </div>
            <div>
              <button type="button" className="cp-btn cp-btn-primary" onClick={() => switchMode('track')}>
                <Search size={15} /> Track an onboarding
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
                  <label className="cp-field cp-span-2">
                    <span>Add-ons (comma-separated IDs)</span>
                    <input
                      type="text"
                      value={form.addOnsText}
                      placeholder="live_tracking"
                      onChange={(event) => updateField('addOnsText', event.target.value)}
                      disabled={creating}
                    />
                    <small>Add-on IDs come from Super Admin → Product catalog.</small>
                  </label>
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
                  <label className="cp-field cp-span-2">
                    <span>Extra discount (%)</span>
                    <input
                      type="number"
                      min="0"
                      max="50"
                      step="0.01"
                      value={form.manualDiscountPercent}
                      placeholder="0"
                      onChange={(event) => updateField('manualDiscountPercent', event.target.value)}
                      disabled={creating}
                    />
                    <small>A manual discount from 0% to 50% needs approval before the payment link is sent.</small>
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
                  Follow the stage on the Track onboarding tab.
                </p>
              </Panel>
            </aside>
          </form>
        )
      ) : (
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
                  placeholder="9b0e… (UUID from the create response)"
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
                message="Enter an onboarding ID above, pick a recent one, or create a new onboarding."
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
                    {
                      label: 'Capture methods',
                      value: Array.isArray(tracked.captureMethods) && tracked.captureMethods.length
                        ? tracked.captureMethods.map((method) => titleCase(method)).join(', ')
                        : '—',
                    },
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
                    { label: 'Taxable', value: formatMoney(invoice.subtotalPaise ?? tracked.subtotalPaise) },
                    { label: 'GST', value: formatMoney(invoice.taxPaise) },
                    { label: 'Invoice total', value: formatMoney(invoice.totalPaise ?? tracked.totalPaise) },
                    { label: 'Coupon', value: valueOrDash(tracked.couponCode) },
                    { label: 'Trial ends', value: formatDateTime(tracked.trialEndsAt) },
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
                  title="Channel partner attribution"
                  description="A partner earns commission only when the client is assigned to them. Creating from a partner lead already assigns the client."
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
                    <p className="cp-muted">You need Channel Partners edit permission to link this client to a partner.</p>
                  )}
                </Panel>
              </div>

              <JsonBlock value={tracked} label="Raw onboarding payload" />
            </>
          ) : null}
        </>
      )}
    </div>
  );
}
