import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Archive,
  Check,
  CheckCircle2,
  Edit2,
  Package,
  Plus,
  RefreshCw,
  Search,
  Users,
  X,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import {
  formatCurrency,
  formatDate,
  formatNumber,
  formatQuota,
} from '../format';
import {
  EmptyState,
  ErrorBanner,
  Modal,
  PageLoader,
  SectionCard,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';

const EMPTY_FORM = {
  code: '',
  name: '',
  description: '',
  status: 'ACTIVE',
  billing_cycle: 'MONTHLY',
  currency: 'INR',
  base_price: '',
  per_user_price: '',
  trial_days: '',
  max_users: '',
  max_leads: '',
  max_storage_gb: '',
  features: '',
  module_keys: [],
  is_public: true,
  sort_order: 0,
};

const toForm = (plan) => ({
  code: plan.code || '',
  name: plan.name || '',
  description: plan.description || '',
  status: plan.status || 'ACTIVE',
  billing_cycle: plan.billing_cycle || 'MONTHLY',
  currency: plan.currency || 'INR',
  base_price: plan.base_price ?? '',
  per_user_price: plan.per_user_price ?? '',
  trial_days: plan.trial_days ?? '',
  max_users: plan.max_users ?? '',
  max_leads: plan.max_leads ?? '',
  max_storage_gb: plan.max_storage_gb ?? '',
  features: (plan.features || []).join('\n'),
  module_keys: plan.module_keys || [],
  is_public: Boolean(plan.is_public),
  sort_order: plan.sort_order ?? 0,
});

const numberOrNull = (value) => {
  if (value === '' || value === null || value === undefined) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
};

const splitFeatures = (value) =>
  String(value || '')
    .split(/[\n,]/)
    .map((item) => item.trim())
    .filter(Boolean);

const Plans = () => {
  const [plans, setPlans] = useState([]);
  const [modules, setModules] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [cycleFilter, setCycleFilter] = useState('ALL');

  const [formOpen, setFormOpen] = useState(false);
  const [editingPlan, setEditingPlan] = useState(null);
  const [form, setForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState('');
  const [archiveTarget, setArchiveTarget] = useState(null);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);

  const loadPlans = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = { page_size: 100 };
      if (debouncedSearch) params.search = debouncedSearch;
      if (statusFilter !== 'ALL') params.status = statusFilter;
      if (cycleFilter !== 'ALL') params.billing_cycle = cycleFilter;
      const response = await platformApi.plans.list(params);
      setPlans(response.data.items || []);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load plans.'));
      setPlans([]);
    } finally {
      setLoading(false);
    }
  }, [debouncedSearch, statusFilter, cycleFilter]);

  const loadModules = useCallback(async () => {
    try {
      const response = await platformApi.modules.catalog();
      setModules(response.data.items || []);
    } catch {
      setModules([]);
    }
  }, []);

  useEffect(() => {
    loadPlans();
  }, [loadPlans]);

  useEffect(() => {
    loadModules();
  }, [loadModules]);

  const moduleLabels = useMemo(() => {
    const map = {};
    modules.forEach((module) => {
      map[module.key] = module.label || module.name || module.key;
    });
    return map;
  }, [modules]);

  const openCreate = () => {
    setEditingPlan(null);
    setForm({ ...EMPTY_FORM, module_keys: [] });
    setFormError('');
    setFormOpen(true);
  };

  const openEdit = (plan) => {
    setEditingPlan(plan);
    setForm(toForm(plan));
    setFormError('');
    setFormOpen(true);
  };

  const toggleModule = (key) => {
    setForm((current) => {
      const selected = new Set(current.module_keys);
      if (selected.has(key)) selected.delete(key);
      else selected.add(key);
      return { ...current, module_keys: Array.from(selected) };
    });
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    setSaving(true);
    setFormError('');
    try {
      const payload = {
        code: form.code.trim().toUpperCase(),
        name: form.name.trim(),
        description: form.description.trim() || null,
        status: form.status,
        billing_cycle: form.billing_cycle,
        currency: form.currency.trim().toUpperCase() || 'INR',
        base_price: numberOrNull(form.base_price),
        per_user_price: numberOrNull(form.per_user_price),
        trial_days: numberOrNull(form.trial_days),
        max_users: numberOrNull(form.max_users),
        max_leads: numberOrNull(form.max_leads),
        max_storage_gb: numberOrNull(form.max_storage_gb),
        features: splitFeatures(form.features),
        module_keys: form.module_keys,
        is_public: Boolean(form.is_public),
        sort_order: numberOrNull(form.sort_order) ?? 0,
      };

      if (editingPlan) {
        const response = await platformApi.plans.update(editingPlan.id, payload);
        setSuccess(`Plan "${response.data.name}" updated.`);
      } else {
        const response = await platformApi.plans.create(payload);
        setSuccess(`Plan "${response.data.name}" created.`);
      }
      setFormOpen(false);
      setEditingPlan(null);
      await loadPlans();
    } catch (err) {
      setFormError(getErrorMessage(err, 'Could not save the plan.'));
    } finally {
      setSaving(false);
    }
  };

  const handleArchive = async () => {
    if (!archiveTarget) return;
    setSaving(true);
    setFormError('');
    try {
      await platformApi.plans.archive(archiveTarget.id);
      setSuccess(
        `Plan "${archiveTarget.name}" archived. Existing subscriptions keep their history.`,
      );
      setArchiveTarget(null);
      await loadPlans();
    } catch (err) {
      setError(getErrorMessage(err, 'Could not archive the plan.'));
    } finally {
      setSaving(false);
    }
  };

  const activeCount = plans.filter((plan) => plan.status === 'ACTIVE').length;

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Commercial Plans &amp; Packaging</h2>
          <p>
            Define real prices, quotas and module bundles. Plans are archived
            instead of deleted so subscription history stays intact.
          </p>
        </div>
        <div className="sa-intro-actions">
          <div className="sa-cycle-switcher">
            {['ALL', 'MONTHLY', 'YEARLY', 'CUSTOM'].map((cycle) => (
              <button
                key={cycle}
                type="button"
                className={`sa-cycle-btn ${cycleFilter === cycle ? 'is-active' : ''}`}
                onClick={() => setCycleFilter(cycle)}
              >
                {cycle === 'ALL' ? 'All Cycles' : cycle.charAt(0) + cycle.slice(1).toLowerCase()}
              </button>
            ))}
          </div>
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={loadPlans}
            disabled={loading}
          >
            <RefreshCw size={15} /> Refresh
          </button>
          <button type="button" className="sa-btn sa-btn-primary" onClick={openCreate}>
            <Plus size={16} /> Create Plan
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={loadPlans} />
      <SuccessBanner message={success} />

      <div className="sa-filter-bar">
        <div className="sa-search-wrap">
          <Search size={16} className="sa-search-icon" />
          <input
            type="text"
            className="sa-search-input"
            placeholder="Search plan code, name or description…"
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
            {['ALL', 'ACTIVE', 'INACTIVE', 'ARCHIVED'].map((status) => (
              <button
                key={status}
                type="button"
                className={`sa-tab-pill ${statusFilter === status ? 'is-active' : ''}`}
                onClick={() => setStatusFilter(status)}
              >
                {status === 'ALL' ? 'All Status' : status}
              </button>
            ))}
          </div>
          <span className="sa-badge sa-badge-neutral">
            {activeCount} active of {plans.length}
          </span>
        </div>
      </div>

      {loading && plans.length === 0 ? (
        <PageLoader label="Loading commercial plans…" />
      ) : plans.length === 0 ? (
        <SectionCard>
          <EmptyState
            icon={Package}
            title="No plans configured yet"
            description="Create the first commercial plan with real pricing, quotas and module entitlements. Until then, companies without a plan remain unrestricted."
            action={
              <button type="button" className="sa-btn sa-btn-primary" onClick={openCreate}>
                <Plus size={16} /> Create Plan
              </button>
            }
          />
        </SectionCard>
      ) : (
        <div className="sa-plans-grid">
          {plans.map((plan) => (
            <div
              key={plan.id}
              className={`sa-plan-card ${plan.status === 'ACTIVE' ? 'is-featured' : ''}`}
            >
              <div className="sa-plan-ribbon">
                {plan.status === 'ACTIVE'
                  ? plan.is_public
                    ? 'PUBLIC'
                    : 'ACTIVE'
                  : plan.status}
              </div>
              <div className="sa-plan-head">
                <span className="sa-plan-name">{plan.name}</span>
                <p className="sa-plan-desc">
                  {plan.description || `${plan.code} · No description configured`}
                </p>
                <div className="sa-plan-pricing">
                  <span className="sa-plan-price">
                    {formatCurrency(plan.base_price, plan.currency)}
                  </span>
                  <span className="sa-plan-cycle">
                    {plan.billing_cycle.toLowerCase()} billing
                    {plan.per_user_price !== null
                      ? ` · ${formatCurrency(plan.per_user_price, plan.currency)} per user`
                      : ''}
                  </span>
                </div>
              </div>

              <div className="sa-plan-specs">
                <div className="sa-plan-spec-item">
                  <span className="sa-spec-label">User Quota</span>
                  <strong>{formatQuota(plan.max_users, ' seats')}</strong>
                </div>
                <div className="sa-plan-spec-item">
                  <span className="sa-spec-label">Lead Quota</span>
                  <strong>{formatQuota(plan.max_leads, ' leads')}</strong>
                </div>
                <div className="sa-plan-spec-item">
                  <span className="sa-spec-label">Cloud Storage</span>
                  <strong>{formatQuota(plan.max_storage_gb, ' GB')}</strong>
                </div>
                <div className="sa-plan-spec-item">
                  <span className="sa-spec-label">Trial</span>
                  <strong>
                    {plan.trial_days === null ? 'Not configured' : `${plan.trial_days} days`}
                  </strong>
                </div>
              </div>

              <div className="sa-plan-features-list">
                <p className="sa-features-title">
                  Modules ({plan.module_keys.length || 'unrestricted'})
                </p>
                {plan.module_keys.length === 0 ? (
                  <div className="sa-feature-row is-included">
                    <Check size={14} className="sa-feat-check" />
                    <span>No module restriction</span>
                  </div>
                ) : (
                  plan.module_keys.slice(0, 6).map((key) => (
                    <div key={key} className="sa-feature-row is-included">
                      <Check size={14} className="sa-feat-check" />
                      <span>{moduleLabels[key] || key}</span>
                    </div>
                  ))
                )}
                {plan.module_keys.length > 6 ? (
                  <span className="sa-text-muted">
                    +{plan.module_keys.length - 6} more modules
                  </span>
                ) : null}

                {plan.features.length ? (
                  <>
                    <p className="sa-features-title" style={{ marginTop: 10 }}>
                      Included features
                    </p>
                    {plan.features.slice(0, 5).map((feature) => (
                      <div key={feature} className="sa-feature-row is-included">
                        <CheckCircle2 size={14} className="sa-feat-check" />
                        <span>{feature}</span>
                      </div>
                    ))}
                  </>
                ) : null}
              </div>

              <div className="sa-plan-footer">
                <div className="sa-plan-adoption">
                  <Users size={14} />
                  <span>
                    <strong>{formatNumber(plan.active_subscriptions)}</strong>{' '}
                    current subscriptions
                  </span>
                </div>
                <div className="sa-row-actions">
                  <button
                    type="button"
                    className="sa-btn sa-btn-secondary sa-btn-sm"
                    onClick={() => openEdit(plan)}
                  >
                    <Edit2 size={14} /> Configure
                  </button>
                  <button
                    type="button"
                    className="sa-btn sa-btn-danger-soft sa-btn-sm"
                    disabled={plan.status === 'ARCHIVED'}
                    onClick={() => setArchiveTarget(plan)}
                  >
                    <Archive size={14} /> Archive
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      <SectionCard
        title="Plan Catalogue"
        subtitle="Exact quotas and entitlements stored on each platform plan"
        icon={Package}
        padded={false}
      >
        <div className="sa-table-wrap">
          <table className="sa-table">
            <thead>
              <tr>
                <th>Plan</th>
                <th>Status</th>
                <th>Billing</th>
                <th>Base Price</th>
                <th>Users</th>
                <th>Leads</th>
                <th>Storage</th>
                <th>Modules</th>
                <th>Subscriptions</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody>
              {plans.length === 0 ? (
                <tr>
                  <td colSpan={10}>
                    <EmptyState title="No plans to display" description="Create a plan to see it here." />
                  </td>
                </tr>
              ) : (
                plans.map((plan) => (
                  <tr key={plan.id}>
                    <td>
                      <div className="sa-table-primary">
                        <strong>{plan.name}</strong>
                        <span className="sa-code-tag">{plan.code}</span>
                      </div>
                    </td>
                    <td>
                      <StatusBadge status={plan.status} />
                    </td>
                    <td>{plan.billing_cycle}</td>
                    <td>{formatCurrency(plan.base_price, plan.currency)}</td>
                    <td>{formatQuota(plan.max_users)}</td>
                    <td>{formatQuota(plan.max_leads)}</td>
                    <td>{formatQuota(plan.max_storage_gb, ' GB')}</td>
                    <td>{plan.module_keys.length || 'Unrestricted'}</td>
                    <td>{formatNumber(plan.active_subscriptions)}</td>
                    <td>{formatDate(plan.updated_at)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </SectionCard>

      <Modal
        isOpen={formOpen}
        onClose={() => setFormOpen(false)}
        title={editingPlan ? `Configure Plan: ${editingPlan.name}` : 'Create Commercial Plan'}
        subtitle="Only real commercial values are stored. Leave a quota blank for unlimited."
        maxWidth="820px"
      >
        <form onSubmit={handleSubmit} className="sa-form">
          <ErrorBanner message={formError} />

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Plan Code *</label>
              <input
                type="text"
                required
                placeholder="GROWTH"
                value={form.code}
                onChange={(event) => setForm({ ...form, code: event.target.value })}
              />
            </div>
            <div className="sa-field">
              <label>Plan Name *</label>
              <input
                type="text"
                required
                placeholder="Growth"
                value={form.name}
                onChange={(event) => setForm({ ...form, name: event.target.value })}
              />
            </div>
          </div>

          <div className="sa-field">
            <label>Description</label>
            <textarea
              rows={2}
              placeholder="Commercial positioning for this plan"
              value={form.description}
              onChange={(event) => setForm({ ...form, description: event.target.value })}
            />
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Status</label>
              <select
                value={form.status}
                onChange={(event) => setForm({ ...form, status: event.target.value })}
              >
                <option value="ACTIVE">ACTIVE</option>
                <option value="INACTIVE">INACTIVE</option>
                <option value="ARCHIVED">ARCHIVED</option>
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

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Base Price</label>
              <input
                type="number"
                min="0"
                step="0.01"
                placeholder="Leave blank if not priced"
                value={form.base_price}
                onChange={(event) => setForm({ ...form, base_price: event.target.value })}
              />
            </div>
            <div className="sa-field">
              <label>Per-User Price</label>
              <input
                type="number"
                min="0"
                step="0.01"
                placeholder="Leave blank if not configured"
                value={form.per_user_price}
                onChange={(event) =>
                  setForm({ ...form, per_user_price: event.target.value })
                }
              />
            </div>
            <div className="sa-field">
              <label>Currency</label>
              <input
                type="text"
                maxLength={10}
                value={form.currency}
                onChange={(event) => setForm({ ...form, currency: event.target.value })}
              />
            </div>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>User Quota</label>
              <input
                type="number"
                min="0"
                placeholder="Unlimited"
                value={form.max_users}
                onChange={(event) => setForm({ ...form, max_users: event.target.value })}
              />
            </div>
            <div className="sa-field">
              <label>Lead Quota</label>
              <input
                type="number"
                min="0"
                placeholder="Unlimited"
                value={form.max_leads}
                onChange={(event) => setForm({ ...form, max_leads: event.target.value })}
              />
            </div>
            <div className="sa-field">
              <label>Storage Quota (GB)</label>
              <input
                type="number"
                min="0"
                placeholder="Unlimited"
                value={form.max_storage_gb}
                onChange={(event) =>
                  setForm({ ...form, max_storage_gb: event.target.value })
                }
              />
            </div>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Trial Days</label>
              <input
                type="number"
                min="0"
                placeholder="No trial"
                value={form.trial_days}
                onChange={(event) => setForm({ ...form, trial_days: event.target.value })}
              />
            </div>
            <div className="sa-field">
              <label>Sort Order</label>
              <input
                type="number"
                value={form.sort_order}
                onChange={(event) => setForm({ ...form, sort_order: event.target.value })}
              />
            </div>
            <div className="sa-field">
              <label>Visibility</label>
              <select
                value={form.is_public ? 'public' : 'private'}
                onChange={(event) =>
                  setForm({ ...form, is_public: event.target.value === 'public' })
                }
              >
                <option value="public">Public catalogue</option>
                <option value="private">Private / negotiated</option>
              </select>
            </div>
          </div>

          <div className="sa-field">
            <label>Included Features (one per line or comma separated)</label>
            <textarea
              rows={3}
              placeholder={'Lead management\nCustomer management\nReports'}
              value={form.features}
              onChange={(event) => setForm({ ...form, features: event.target.value })}
            />
          </div>

          <div className="sa-field">
            <label>Module Entitlements</label>
            <p className="sa-text-muted">
              Selecting no modules keeps the plan unrestricted. Selecting modules
              enables only those CRM modules for companies on this plan.
            </p>
            <div className="sa-module-check-grid">
              {modules.map((module) => {
                const checked = form.module_keys.includes(module.key);
                return (
                  <label
                    key={module.key}
                    className={`sa-module-check ${checked ? 'is-checked' : ''}`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleModule(module.key)}
                    />
                    <span>
                      <strong>{module.label || module.name}</strong>
                      <small>{module.category || 'Uncategorised'}</small>
                    </span>
                  </label>
                );
              })}
              {modules.length === 0 ? (
                <span className="sa-text-muted">
                  No module catalog available. The plan will remain unrestricted.
                </span>
              ) : null}
            </div>
          </div>

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setFormOpen(false)}
            >
              Cancel
            </button>
            <button type="submit" className="sa-btn sa-btn-primary" disabled={saving}>
              {saving ? 'Saving…' : editingPlan ? 'Save Plan' : 'Create Plan'}
            </button>
          </div>
        </form>
      </Modal>

      <Modal
        isOpen={Boolean(archiveTarget)}
        onClose={() => setArchiveTarget(null)}
        title={`Archive Plan: ${archiveTarget?.name || ''}`}
        subtitle="Archived plans are removed from onboarding but existing subscriptions keep their history."
      >
        <div className="sa-form">
          <p>
            Archiving is the supported alternative to deletion. Companies already
            subscribed to this plan are not changed automatically; move them to
            another plan from Subscriptions if required.
          </p>
          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setArchiveTarget(null)}
            >
              Cancel
            </button>
            <button
              type="button"
              className="sa-btn sa-btn-danger-soft"
              disabled={saving}
              onClick={handleArchive}
            >
              <Archive size={14} /> {saving ? 'Archiving…' : 'Archive Plan'}
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
};

export default Plans;
