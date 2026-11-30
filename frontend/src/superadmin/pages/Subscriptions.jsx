import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  CreditCard,
  Edit2,
  Eye,
  Plus,
  RefreshCw,
  Search,
  TrendingUp,
  X,
  Zap,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import {
  daysUntil,
  formatCurrency,
  formatDate,
} from '../format';
import {
  EmptyState,
  ErrorBanner,
  Modal,
  PageLoader,
  Pagination,
  SectionCard,
  StatCard,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';

const PAGE_SIZE = 10;
const STATUS_TABS = [
  'ALL',
  'ACTIVE',
  'TRIAL',
  'PAST_DUE',
  'SUSPENDED',
  'CANCELLED',
  'EXPIRED',
];

const EMPTY_FORM = {
  company_id: '',
  plan_id: '',
  status: '',
  billing_cycle: '',
  amount: '',
  current_period_end: '',
  notes: '',
};

const toDateInput = (value) => {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return date.toISOString().slice(0, 10);
};

const Subscriptions = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const companyFilter = searchParams.get('company') || '';

  const [subscriptions, setSubscriptions] = useState([]);
  const [summary, setSummary] = useState(null);
  const [companies, setCompanies] = useState([]);
  const [plans, setPlans] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [cycleFilter, setCycleFilter] = useState('ALL');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const [selectedSub, setSelectedSub] = useState(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editingSub, setEditingSub] = useState(null);
  const [form, setForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState('');
  const [cancelTarget, setCancelTarget] = useState(null);
  const [cancelReason, setCancelReason] = useState('');

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);

  const loadSubscriptions = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = { page, page_size: PAGE_SIZE };
      if (debouncedSearch) params.search = debouncedSearch;
      if (statusFilter !== 'ALL') params.status = statusFilter;
      if (cycleFilter !== 'ALL') params.billing_cycle = cycleFilter;
      if (companyFilter) params.company_id = companyFilter;
      const response = await platformApi.subscriptions.list(params);
      const data = response.data || {};
      setSubscriptions(data.items || []);
      setTotal(data.total || 0);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load subscriptions.'));
      setSubscriptions([]);
      setTotal(0);
    } finally {
      setLoading(false);
    }
  }, [page, debouncedSearch, statusFilter, cycleFilter, companyFilter]);

  const loadSummary = useCallback(async () => {
    try {
      const response = await platformApi.subscriptions.summary();
      setSummary(response.data);
    } catch {
      setSummary(null);
    }
  }, []);

  const loadLookups = useCallback(async () => {
    try {
      const [companyResponse, planResponse] = await Promise.all([
        platformApi.companies.list({ page_size: 100 }),
        platformApi.plans.list({ page_size: 100 }),
      ]);
      setCompanies(companyResponse.data.items || []);
      setPlans(planResponse.data.items || []);
    } catch {
      setCompanies([]);
      setPlans([]);
    }
  }, []);

  useEffect(() => {
    loadSubscriptions();
  }, [loadSubscriptions]);

  useEffect(() => {
    loadSummary();
  }, [loadSummary]);

  useEffect(() => {
    loadLookups();
  }, [loadLookups]);

  useEffect(() => {
    setPage(1);
  }, [debouncedSearch, statusFilter, cycleFilter, companyFilter]);

  const activePlans = useMemo(
    () => plans.filter((plan) => plan.status === 'ACTIVE'),
    [plans],
  );

  const filteredCompany = useMemo(
    () => companies.find((company) => String(company.id) === String(companyFilter)),
    [companies, companyFilter],
  );

  const clearCompanyFilter = () => {
    const next = new URLSearchParams(searchParams);
    next.delete('company');
    setSearchParams(next, { replace: true });
  };

  const openCreate = () => {
    setEditingSub(null);
    setForm({
      ...EMPTY_FORM,
      company_id: companyFilter || '',
      plan_id: activePlans[0] ? String(activePlans[0].id) : '',
    });
    setFormError('');
    setFormOpen(true);
  };

  const openEdit = (subscription) => {
    setEditingSub(subscription);
    setForm({
      company_id: String(subscription.company_id),
      plan_id: subscription.plan_id ? String(subscription.plan_id) : '',
      status: subscription.status || '',
      billing_cycle: subscription.billing_cycle || '',
      amount: subscription.amount ?? '',
      current_period_end: toDateInput(subscription.current_period_end),
      notes: subscription.notes || '',
    });
    setFormError('');
    setFormOpen(true);
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    setSaving(true);
    setFormError('');
    try {
      if (editingSub) {
        const payload = {
          plan_id: form.plan_id ? Number(form.plan_id) : null,
          status: form.status || undefined,
          billing_cycle: form.billing_cycle || undefined,
          amount: form.amount === '' ? null : Number(form.amount),
          notes: form.notes.trim() || null,
        };
        if (form.current_period_end) {
          payload.current_period_end = `${form.current_period_end}T00:00:00`;
        }
        const response = await platformApi.subscriptions.update(editingSub.id, payload);
        setSelectedSub(response.data);
        setSuccess(`Subscription ${response.data.subscription_number} updated.`);
      } else {
        const payload = {
          company_id: Number(form.company_id),
          plan_id: form.plan_id ? Number(form.plan_id) : null,
          notes: form.notes.trim() || null,
        };
        if (form.status) payload.status = form.status;
        if (form.billing_cycle) payload.billing_cycle = form.billing_cycle;
        if (form.amount !== '') payload.amount = Number(form.amount);
        if (form.current_period_end) {
          payload.current_period_end = `${form.current_period_end}T00:00:00`;
        }
        const response = await platformApi.subscriptions.create(payload);
        setSelectedSub(response.data);
        setSuccess(`Subscription ${response.data.subscription_number} created.`);
      }
      setFormOpen(false);
      setEditingSub(null);
      await Promise.all([loadSubscriptions(), loadSummary(), loadLookups()]);
    } catch (err) {
      setFormError(getErrorMessage(err, 'Could not save the subscription.'));
    } finally {
      setSaving(false);
    }
  };

  const handleCancel = async () => {
    if (!cancelTarget) return;
    setSaving(true);
    setError('');
    try {
      const response = await platformApi.subscriptions.cancel(cancelTarget.id, {
        reason: cancelReason.trim() || null,
      });
      setSelectedSub(response.data);
      setCancelTarget(null);
      setCancelReason('');
      setSuccess(`Subscription ${response.data.subscription_number} cancelled.`);
      await Promise.all([loadSubscriptions(), loadSummary()]);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not cancel the subscription.'));
    } finally {
      setSaving(false);
    }
  };

  const summaryCards = [
    {
      label: 'Active Subscriptions',
      value: summary?.active ?? '—',
      hint: 'Paid commercial accounts',
      icon: CheckCircle2,
      tone: 'emerald',
    },
    {
      label: 'Active Trials',
      value: summary?.trial ?? '—',
      hint: 'Trial subscriptions in progress',
      icon: Zap,
      tone: 'amber',
    },
    {
      label: 'Suspended / Past Due',
      value: summary ? (summary.suspended || 0) + (summary.past_due || 0) : '—',
      hint: 'Require commercial follow-up',
      icon: AlertTriangle,
      tone: 'rose',
    },
    {
      label: 'Monthly Run Rate',
      value: summary
        ? summary.amounts_configured
          ? formatCurrency(summary.mrr, summary.currency)
          : 'Not priced'
        : '—',
      hint: summary
        ? `${formatCurrency(summary.arr, summary.currency)} annualised`
        : 'From subscription amounts',
      icon: TrendingUp,
      tone: 'indigo',
    },
  ];

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Subscriptions Management</h2>
          <p>
            Track real subscription lifecycles, renewal dates and plan changes.
            Suspending or cancelling a subscription immediately changes CRM access.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => Promise.all([loadSubscriptions(), loadSummary()])}
            disabled={loading}
          >
            <RefreshCw size={15} /> Refresh
          </button>
          <button type="button" className="sa-btn sa-btn-primary" onClick={openCreate}>
            <Plus size={16} /> New Subscription
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={loadSubscriptions} />
      <SuccessBanner message={success} />

      {companyFilter ? (
        <div className="sa-inline-note">
          <CreditCard size={14} />
          <span>
            Showing subscriptions for{' '}
            <strong>{filteredCompany?.name || `company #${companyFilter}`}</strong>.{' '}
            <button type="button" className="sa-link-btn" onClick={clearCompanyFilter}>
              Clear company filter
            </button>
          </span>
        </div>
      ) : null}

      <div className="sa-stats-grid">
        {summaryCards.map((card) => (
          <StatCard
            key={card.label}
            label={card.label}
            value={card.value}
            hint={card.hint}
            icon={card.icon}
            tone={card.tone}
          />
        ))}
      </div>

      <div className="sa-filter-bar">
        <div className="sa-search-wrap">
          <Search size={16} className="sa-search-icon" />
          <input
            type="text"
            className="sa-search-input"
            placeholder="Search company, tenant, plan or subscription number…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
          {search ? (
            <button
              type="button"
              className="sa-search-clear"
              onClick={() => setSearch('')}
              aria-label="Clear search"
            >
              <X size={14} />
            </button>
          ) : null}
        </div>

        <div className="sa-filter-group">
          <div className="sa-tab-pills">
            {STATUS_TABS.map((status) => (
              <button
                key={status}
                type="button"
                className={`sa-tab-pill ${statusFilter === status ? 'is-active' : ''}`}
                onClick={() => setStatusFilter(status)}
              >
                {status === 'ALL' ? 'All Status' : status.replace('_', ' ')}
              </button>
            ))}
          </div>
          <select
            className="sa-select"
            value={cycleFilter}
            onChange={(event) => setCycleFilter(event.target.value)}
          >
            <option value="ALL">All Cycles</option>
            <option value="MONTHLY">Monthly</option>
            <option value="YEARLY">Yearly</option>
            <option value="CUSTOM">Custom</option>
          </select>
        </div>
      </div>

      {loading && subscriptions.length === 0 ? (
        <PageLoader label="Loading subscriptions…" />
      ) : (
        <SectionCard padded={false}>
          <div className="sa-table-wrap">
            <table className="sa-table sa-table-clickable">
              <thead>
                <tr>
                  <th>Subscription &amp; Company</th>
                  <th>Plan</th>
                  <th>Billing Cycle</th>
                  <th>Amount</th>
                  <th>Period End</th>
                  <th>Status</th>
                  <th className="sa-text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {subscriptions.length === 0 ? (
                  <tr>
                    <td colSpan={7}>
                      <EmptyState
                        icon={CreditCard}
                        title="No subscriptions found"
                        description="Create a subscription for an existing company, or clear the filters."
                        action={
                          <button
                            type="button"
                            className="sa-btn sa-btn-primary sa-btn-sm"
                            onClick={openCreate}
                          >
                            <Plus size={14} /> New Subscription
                          </button>
                        }
                      />
                    </td>
                  </tr>
                ) : (
                  subscriptions.map((subscription) => {
                    const remaining = daysUntil(subscription.current_period_end);
                    return (
                      <tr
                        key={subscription.id}
                        onClick={() => setSelectedSub(subscription)}
                        title="Click to view subscription details"
                      >
                        <td>
                          <div className="sa-table-primary">
                            <strong>{subscription.company_name || `Company #${subscription.company_id}`}</strong>
                            <span className="sa-code-tag">
                              {subscription.subscription_number}
                            </span>
                          </div>
                        </td>
                        <td>
                          {subscription.plan_name ? (
                            <span className="sa-badge sa-badge-indigo">
                              {subscription.plan_name}
                            </span>
                          ) : (
                            <span className="sa-text-muted">Custom / no plan</span>
                          )}
                        </td>
                        <td>{subscription.billing_cycle}</td>
                        <td>
                          <strong>
                            {formatCurrency(subscription.amount, subscription.currency)}
                          </strong>
                        </td>
                        <td>
                          <div className="sa-renewal-cell">
                            <div>{formatDate(subscription.current_period_end)}</div>
                            {remaining === null ? (
                              <span className="sa-expiry-pill is-normal">Not set</span>
                            ) : remaining < 0 ? (
                              <span className="sa-expiry-pill is-overdue">
                                {Math.abs(remaining)} days overdue
                              </span>
                            ) : remaining <= 7 ? (
                              <span className="sa-expiry-pill is-critical">
                                In {remaining} days
                              </span>
                            ) : (
                              <span className="sa-expiry-pill is-normal">
                                In {remaining} days
                              </span>
                            )}
                          </div>
                        </td>
                        <td>
                          <StatusBadge status={subscription.status} />
                        </td>
                        <td
                          className="sa-text-right"
                          onClick={(event) => event.stopPropagation()}
                        >
                          <div className="sa-row-actions">
                            <button
                              type="button"
                              className="sa-btn sa-btn-ghost sa-btn-icon"
                              onClick={() => setSelectedSub(subscription)}
                              title="View subscription"
                            >
                              <Eye size={16} />
                            </button>
                            <button
                              type="button"
                              className="sa-btn sa-btn-ghost sa-btn-icon"
                              onClick={() => openEdit(subscription)}
                              title="Change plan or status"
                            >
                              <Edit2 size={16} />
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>

          <div className="sa-card-foot">
            <Pagination
              page={page}
              pageSize={PAGE_SIZE}
              total={total}
              onChange={(nextPage) => setPage(nextPage)}
            />
          </div>
        </SectionCard>
      )}

      <Modal
        isOpen={Boolean(selectedSub)}
        onClose={() => setSelectedSub(null)}
        title={selectedSub?.company_name || 'Subscription Details'}
        subtitle={selectedSub?.subscription_number}
        maxWidth="680px"
      >
        {selectedSub ? (
          <div className="sa-sub-detail">
            <div className="sa-detail-badges">
              <StatusBadge status={selectedSub.status} />
              {selectedSub.plan_name ? (
                <span className="sa-badge sa-badge-indigo">
                  {selectedSub.plan_name}
                </span>
              ) : null}
              <span className="sa-badge sa-badge-neutral">
                {selectedSub.billing_cycle}
              </span>
            </div>

            <div className="sa-drawer-stat-grid">
              <div className="sa-drawer-stat-box">
                <span className="sa-stat-label">Billed Amount</span>
                <strong>
                  {formatCurrency(selectedSub.amount, selectedSub.currency)}
                </strong>
                <small className="sa-text-muted">
                  {selectedSub.billing_cycle} billing cycle
                </small>
              </div>
              <div className="sa-drawer-stat-box">
                <span className="sa-stat-label">Current Period End</span>
                <strong>{formatDate(selectedSub.current_period_end)}</strong>
                <small className="sa-text-muted">
                  {daysUntil(selectedSub.current_period_end) === null
                    ? 'No period configured'
                    : `${daysUntil(selectedSub.current_period_end)} days remaining`}
                </small>
              </div>
            </div>

            <div className="sa-info-grid">
              <div className="sa-info-item">
                <span>Company</span>
                <strong>{selectedSub.company_name || '—'}</strong>
              </div>
              <div className="sa-info-item">
                <span>Tenant ID</span>
                <code>{selectedSub.company_tenant_id || '—'}</code>
              </div>
              <div className="sa-info-item">
                <span>Trial Start</span>
                <span>{formatDate(selectedSub.trial_start)}</span>
              </div>
              <div className="sa-info-item">
                <span>Trial End</span>
                <span>{formatDate(selectedSub.trial_end)}</span>
              </div>
              <div className="sa-info-item">
                <span>Period Start</span>
                <span>{formatDate(selectedSub.current_period_start)}</span>
              </div>
              <div className="sa-info-item">
                <span>Cancelled At</span>
                <span>{formatDate(selectedSub.cancelled_at)}</span>
              </div>
              <div className="sa-info-item">
                <span>Created</span>
                <span>{formatDate(selectedSub.created_at)}</span>
              </div>
              <div className="sa-info-item">
                <span>Last Updated</span>
                <span>{formatDate(selectedSub.updated_at)}</span>
              </div>
            </div>

            {selectedSub.notes ? (
              <div className="sa-audit-desc-box">
                <span>Notes</span>
                <p>{selectedSub.notes}</p>
              </div>
            ) : null}

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => openEdit(selectedSub)}
              >
                <Edit2 size={15} /> Change Plan / Status
              </button>
              <button
                type="button"
                className="sa-btn sa-btn-danger-soft"
                disabled={selectedSub.status === 'CANCELLED'}
                onClick={() => {
                  setCancelTarget(selectedSub);
                  setCancelReason('');
                }}
              >
                <Ban size={15} /> Cancel Subscription
              </button>
            </div>
          </div>
        ) : null}
      </Modal>

      <Modal
        isOpen={formOpen}
        onClose={() => {
          setFormOpen(false);
          setEditingSub(null);
        }}
        title={editingSub ? 'Update Subscription' : 'Create Subscription'}
        subtitle={
          editingSub
            ? 'Plan changes take effect immediately for CRM module access.'
            : 'A company can have one current subscription at a time.'
        }
        maxWidth="720px"
      >
        <form onSubmit={handleSubmit} className="sa-form">
          <ErrorBanner message={formError} />

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Company *</label>
              <select
                required
                disabled={Boolean(editingSub)}
                value={form.company_id}
                onChange={(event) => setForm({ ...form, company_id: event.target.value })}
              >
                <option value="">Select a company</option>
                {companies.map((company) => (
                  <option key={company.id} value={company.id}>
                    {company.name} ({company.tenant_id})
                  </option>
                ))}
              </select>
            </div>
            <div className="sa-field">
              <label>Plan</label>
              <select
                value={form.plan_id}
                onChange={(event) => setForm({ ...form, plan_id: event.target.value })}
              >
                <option value="">No plan / custom</option>
                {activePlans.map((plan) => (
                  <option key={plan.id} value={plan.id}>
                    {plan.name} — {formatCurrency(plan.base_price, plan.currency)} /{' '}
                    {plan.billing_cycle.toLowerCase()}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {editingSub ? (
            <div className="sa-form-row">
              <div className="sa-field">
                <label>Status</label>
                <select
                  value={form.status}
                  onChange={(event) => setForm({ ...form, status: event.target.value })}
                >
                  {STATUS_TABS.filter((status) => status !== 'ALL').map((status) => (
                    <option key={status} value={status}>
                      {status.replace('_', ' ')}
                    </option>
                  ))}
                </select>
              </div>
              <div className="sa-field">
                <label>Billing Cycle</label>
                <select
                  value={form.billing_cycle}
                  onChange={(event) =>
                    setForm({ ...form, billing_cycle: event.target.value })
                  }
                >
                  <option value="MONTHLY">MONTHLY</option>
                  <option value="YEARLY">YEARLY</option>
                  <option value="CUSTOM">CUSTOM</option>
                </select>
              </div>
            </div>
          ) : null}

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Amount</label>
              <input
                type="number"
                min="0"
                step="0.01"
                placeholder="Leave blank if not priced"
                value={form.amount}
                onChange={(event) => setForm({ ...form, amount: event.target.value })}
              />
            </div>
            <div className="sa-field">
              <label>Current Period End</label>
              <input
                type="date"
                value={form.current_period_end}
                onChange={(event) =>
                  setForm({ ...form, current_period_end: event.target.value })
                }
              />
            </div>
          </div>

          <div className="sa-field">
            <label>Notes</label>
            <textarea
              rows={3}
              placeholder="Commercial notes, PO reference or negotiation context"
              value={form.notes}
              onChange={(event) => setForm({ ...form, notes: event.target.value })}
            />
          </div>

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => {
                setFormOpen(false);
                setEditingSub(null);
              }}
            >
              Cancel
            </button>
            <button type="submit" className="sa-btn sa-btn-primary" disabled={saving}>
              {saving
                ? 'Saving…'
                : editingSub
                ? 'Save Subscription'
                : 'Create Subscription'}
            </button>
          </div>
        </form>
      </Modal>

      <Modal
        isOpen={Boolean(cancelTarget)}
        onClose={() => setCancelTarget(null)}
        title={`Cancel Subscription: ${cancelTarget?.subscription_number || ''}`}
        subtitle="Cancelling sets the company to EXPIRED and blocks CRM access until a new subscription is activated."
      >
        <div className="sa-form">
          <div className="sa-field">
            <label>Reason</label>
            <textarea
              rows={3}
              placeholder="Customer churn, non-payment, migration…"
              value={cancelReason}
              onChange={(event) => setCancelReason(event.target.value)}
            />
          </div>
          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setCancelTarget(null)}
            >
              Keep Subscription
            </button>
            <button
              type="button"
              className="sa-btn sa-btn-danger-soft"
              disabled={saving}
              onClick={handleCancel}
            >
              <Ban size={14} /> {saving ? 'Cancelling…' : 'Cancel Subscription'}
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
};

export default Subscriptions;
