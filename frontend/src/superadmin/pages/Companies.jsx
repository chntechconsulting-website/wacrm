import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  Ban,
  Building2,
  CheckCircle2,
  Copy,
  Edit2,
  Eye,
  Globe,
  KeyRound,
  Layers,
  Plus,
  RefreshCw,
  Search,
  Users,
  X,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import {
  formatDate,
  formatNumber,
  formatQuota,
} from '../format';
import {
  Drawer,
  EmptyState,
  ErrorBanner,
  Modal,
  PageLoader,
  Pagination,
  SectionCard,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';

const PAGE_SIZE = 10;
const STATUS_TABS = ['ALL', 'ACTIVE', 'TRIAL', 'SUSPENDED', 'EXPIRED', 'DEACTIVATED'];

const EMPTY_FORM = {
  name: '',
  legal_name: '',
  subdomain: '',
  domain: '',
  email: '',
  contact_person: '',
  contact_number: '',
  city: '',
  state: '',
  country: 'India',
  website: '',
  plan_id: '',
  admin_name: '',
  admin_username: '',
  admin_email: '',
  admin_password: '',
};

const toForm = (company) => ({
  name: company.name || '',
  legal_name: company.legal_name || '',
  subdomain: company.subdomain || '',
  domain: company.domain || '',
  email: company.email || '',
  contact_person: company.contact_person || '',
  contact_number: company.contact_number || '',
  city: company.city || '',
  state: company.state || '',
  country: company.country || 'India',
  website: company.website || '',
  status: company.status || 'ACTIVE',
});

const Companies = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const [companies, setCompanies] = useState([]);
  const [total, setTotal] = useState(0);
  const [statuses, setStatuses] = useState([]);
  const [plans, setPlans] = useState([]);
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [planFilter, setPlanFilter] = useState('ALL');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const [selectedCompany, setSelectedCompany] = useState(null);
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [addForm, setAddForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState('');
  const [onboardResult, setOnboardResult] = useState(null);

  const [editCompany, setEditCompany] = useState(null);
  const [editForm, setEditForm] = useState(null);
  const [statusBusy, setStatusBusy] = useState(false);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    if (searchParams.get('onboard') === '1') {
      setAddModalOpen(true);
      setSearchParams({}, { replace: true });
    }
  }, [searchParams, setSearchParams]);

  const loadPlans = useCallback(async () => {
    try {
      const response = await platformApi.plans.list({ page_size: 100 });
      setPlans(response.data.items || []);
    } catch {
      setPlans([]);
    }
  }, []);

  const loadCompanies = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = {
        page,
        page_size: PAGE_SIZE,
      };
      if (debouncedSearch) params.search = debouncedSearch;
      if (statusFilter !== 'ALL') params.status = statusFilter;
      if (planFilter !== 'ALL') params.plan_id = planFilter;
      const response = await platformApi.companies.list(params);
      const data = response.data || {};
      setCompanies(data.items || []);
      setTotal(data.total || 0);
      setStatuses(data.statuses || []);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load companies.'));
      setCompanies([]);
      setTotal(0);
    } finally {
      setLoading(false);
    }
  }, [page, debouncedSearch, statusFilter, planFilter]);

  useEffect(() => {
    loadCompanies();
  }, [loadCompanies]);

  useEffect(() => {
    loadPlans();
  }, [loadPlans]);

  useEffect(() => {
    setPage(1);
  }, [debouncedSearch, statusFilter, planFilter]);

  const activePlans = useMemo(
    () => plans.filter((plan) => plan.status === 'ACTIVE'),
    [plans],
  );

  const openAddModal = () => {
    setAddForm({
      ...EMPTY_FORM,
      plan_id: activePlans[0] ? String(activePlans[0].id) : '',
    });
    setFormError('');
    setAddModalOpen(true);
  };

  const handleAddSubmit = async (event) => {
    event.preventDefault();
    setSaving(true);
    setFormError('');
    try {
      const payload = {
        name: addForm.name.trim(),
        legal_name: addForm.legal_name.trim() || null,
        subdomain: addForm.subdomain.trim() || null,
        domain: addForm.domain.trim() || null,
        email: addForm.email.trim() || null,
        contact_person: addForm.contact_person.trim() || null,
        contact_number: addForm.contact_number.trim() || null,
        city: addForm.city.trim() || null,
        state: addForm.state.trim() || null,
        country: addForm.country.trim() || 'India',
        website: addForm.website.trim() || null,
        plan_id: addForm.plan_id ? Number(addForm.plan_id) : null,
        admin: {
          name: addForm.admin_name.trim() || addForm.contact_person.trim(),
          username: addForm.admin_username.trim(),
          email: addForm.admin_email.trim(),
          password: addForm.admin_password.trim() || null,
          phone: addForm.contact_number.trim() || null,
        },
      };
      const response = await platformApi.companies.create(payload);
      setAddModalOpen(false);
      setOnboardResult(response.data);
      setSuccess(`Company "${response.data?.company?.name}" created.`);
      setPage(1);
      await Promise.all([loadCompanies(), loadPlans()]);
    } catch (err) {
      setFormError(getErrorMessage(err, 'Could not create the company.'));
    } finally {
      setSaving(false);
    }
  };

  const openEditModal = (company) => {
    setEditCompany(company);
    setEditForm(toForm(company));
    setFormError('');
  };

  const handleEditSubmit = async (event) => {
    event.preventDefault();
    if (!editCompany || !editForm) return;
    setSaving(true);
    setFormError('');
    try {
      const payload = {
        name: editForm.name.trim(),
        legal_name: editForm.legal_name.trim() || null,
        subdomain: editForm.subdomain.trim() || null,
        domain: editForm.domain.trim() || null,
        email: editForm.email.trim() || null,
        contact_person: editForm.contact_person.trim() || null,
        contact_number: editForm.contact_number.trim() || null,
        city: editForm.city.trim() || null,
        state: editForm.state.trim() || null,
        country: editForm.country.trim() || null,
        website: editForm.website.trim() || null,
        status: editForm.status,
      };
      const response = await platformApi.companies.update(editCompany.id, payload);
      setEditCompany(null);
      setEditForm(null);
      setSelectedCompany(response.data);
      setSuccess(`Saved changes for "${response.data.name}".`);
      await loadCompanies();
    } catch (err) {
      setFormError(getErrorMessage(err, 'Could not save the company.'));
    } finally {
      setSaving(false);
    }
  };

  const changeStatus = async (company, nextStatus) => {
    setStatusBusy(true);
    setError('');
    try {
      const response = await platformApi.companies.updateStatus(company.id, {
        status: nextStatus,
      });
      setSelectedCompany(response.data);
      setSuccess(`Company "${response.data.name}" is now ${nextStatus}.`);
      await loadCompanies();
    } catch (err) {
      setError(getErrorMessage(err, 'Could not update the company status.'));
    } finally {
      setStatusBusy(false);
    }
  };

  const copyCredentials = () => {
    if (!onboardResult?.admin) return;
    const lines = [
      `Company: ${onboardResult.company?.name}`,
      `Workspace: ${onboardResult.company?.subdomain || onboardResult.company?.slug}`,
      `Admin username: ${onboardResult.admin.username}`,
      `Admin email: ${onboardResult.admin.email}`,
      onboardResult.admin.initial_password
        ? `Initial password: ${onboardResult.admin.initial_password}`
        : 'Password: set by the Super Admin during onboarding',
    ];
    navigator.clipboard?.writeText(lines.join('\n'));
  };

  const resetFilters = () => {
    setSearch('');
    setStatusFilter('ALL');
    setPlanFilter('ALL');
  };

  const renderQuota = (used, limit, suffix = '') => {
    if (limit === null || limit === undefined) {
      return `${formatNumber(used)}${suffix} / Unlimited`;
    }
    return `${formatNumber(used)}${suffix} / ${formatNumber(limit)}${suffix}`;
  };

  const quotaWidth = (used, limit) => {
    if (!limit) return 0;
    return Math.min(100, Math.round((used / limit) * 100));
  };

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Companies Management</h2>
          <p>
            Register tenant workspaces, inspect real usage and control their
            commercial lifecycle. Every count below comes from the platform
            database.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={loadCompanies}
            disabled={loading}
          >
            <RefreshCw size={15} /> Refresh
          </button>
          <button type="button" className="sa-btn sa-btn-primary" onClick={openAddModal}>
            <Plus size={16} /> Add Company
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={loadCompanies} />
      <SuccessBanner message={success} />

      <div className="sa-filter-bar">
        <div className="sa-search-wrap">
          <Search size={16} className="sa-search-icon" />
          <input
            type="text"
            className="sa-search-input"
            placeholder="Search by company, tenant ID, domain, email or contact…"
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
                {status === 'ALL' ? 'All Status' : status}
              </button>
            ))}
          </div>

          <select
            className="sa-select"
            value={planFilter}
            onChange={(event) => setPlanFilter(event.target.value)}
          >
            <option value="ALL">All Plans</option>
            {plans.map((plan) => (
              <option key={plan.id} value={plan.id}>
                {plan.name} {plan.status !== 'ACTIVE' ? `(${plan.status})` : ''}
              </option>
            ))}
          </select>
        </div>
      </div>

      {loading && companies.length === 0 ? (
        <PageLoader label="Loading tenant companies…" />
      ) : (
        <SectionCard padded={false}>
          <div className="sa-table-wrap">
            <table className="sa-table sa-table-clickable">
              <thead>
                <tr>
                  <th>Company</th>
                  <th>Plan</th>
                  <th>Primary Contact</th>
                  <th>Users</th>
                  <th>Leads</th>
                  <th>Status</th>
                  <th className="sa-text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {companies.length === 0 ? (
                  <tr>
                    <td colSpan={7}>
                      <EmptyState
                        icon={Building2}
                        title="No companies found"
                        description="Adjust the search or filters, or register the first tenant company."
                        action={
                          <button
                            type="button"
                            className="sa-btn sa-btn-secondary sa-btn-sm"
                            onClick={resetFilters}
                          >
                            Reset Filters
                          </button>
                        }
                      />
                    </td>
                  </tr>
                ) : (
                  companies.map((company) => (
                    <tr
                      key={company.id}
                      onClick={() => setSelectedCompany(company)}
                      title="Click to view company details"
                    >
                      <td>
                        <div className="sa-company-cell">
                          <div className="sa-company-avatar">
                            {(company.name || 'CO').slice(0, 2).toUpperCase()}
                          </div>
                          <div className="sa-table-primary">
                            <strong>{company.name}</strong>
                            <span className="sa-domain-tag">
                              <Globe size={11} />
                              {company.subdomain
                                ? `${company.subdomain}.wapluscrm.in`
                                : company.domain || company.tenant_id}
                            </span>
                          </div>
                        </div>
                      </td>
                      <td>
                        {company.plan_name ? (
                          <span className="sa-badge sa-badge-indigo">
                            {company.plan_name}
                          </span>
                        ) : (
                          <span className="sa-text-muted">No plan</span>
                        )}
                      </td>
                      <td>
                        <div className="sa-table-compact-text">
                          <strong>{company.contact_person || '—'}</strong>
                          <span className="sa-text-muted">{company.email || '—'}</span>
                        </div>
                      </td>
                      <td>
                        <div className="sa-table-compact-text">
                          <strong>{formatNumber(company.user_count)}</strong>
                          <span className="sa-text-muted">
                            of {formatQuota(company.max_users)}
                          </span>
                        </div>
                      </td>
                      <td>
                        <div className="sa-table-compact-text">
                          <strong>{formatNumber(company.lead_count)}</strong>
                          <span className="sa-text-muted">
                            of {formatQuota(company.max_leads)}
                          </span>
                        </div>
                      </td>
                      <td>
                        <StatusBadge status={company.status} />
                      </td>
                      <td className="sa-text-right" onClick={(event) => event.stopPropagation()}>
                        <div className="sa-row-actions">
                          <button
                            type="button"
                            className="sa-btn sa-btn-ghost sa-btn-icon"
                            onClick={() => setSelectedCompany(company)}
                            title="View company details"
                          >
                            <Eye size={16} />
                          </button>
                          <button
                            type="button"
                            className="sa-btn sa-btn-ghost sa-btn-icon"
                            onClick={() => openEditModal(company)}
                            title="Edit company"
                          >
                            <Edit2 size={16} />
                          </button>
                          <Link
                            to={`/modules?company=${company.id}`}
                            className="sa-btn sa-btn-ghost sa-btn-icon"
                            title="Manage modules"
                          >
                            <Layers size={16} />
                          </Link>
                        </div>
                      </td>
                    </tr>
                  ))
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

      <Drawer
        isOpen={Boolean(selectedCompany)}
        onClose={() => setSelectedCompany(null)}
        title={selectedCompany?.name || 'Company Details'}
        subtitle={selectedCompany?.legal_name || selectedCompany?.tenant_id}
        footer={
          selectedCompany ? (
            <div className="sa-drawer-actions">
              {selectedCompany.status === 'ACTIVE' || selectedCompany.status === 'TRIAL' ? (
                <button
                  type="button"
                  className="sa-btn sa-btn-danger-soft"
                  disabled={statusBusy}
                  onClick={() => changeStatus(selectedCompany, 'SUSPENDED')}
                >
                  <Ban size={14} /> Suspend Tenant
                </button>
              ) : (
                <button
                  type="button"
                  className="sa-btn sa-btn-primary"
                  disabled={statusBusy}
                  onClick={() => changeStatus(selectedCompany, 'ACTIVE')}
                >
                  <CheckCircle2 size={14} /> Reactivate Tenant
                </button>
              )}
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => openEditModal(selectedCompany)}
              >
                <Edit2 size={14} /> Edit Company
              </button>
            </div>
          ) : null
        }
      >
        {selectedCompany ? (
          <div className="sa-drawer-content">
            <div className="sa-detail-badges">
              <StatusBadge status={selectedCompany.status} />
              <span className="sa-badge sa-badge-neutral">
                {selectedCompany.tenant_id}
              </span>
              {selectedCompany.plan_name ? (
                <span className="sa-badge sa-badge-indigo">
                  {selectedCompany.plan_name}
                </span>
              ) : (
                <span className="sa-badge sa-badge-neutral">No plan assigned</span>
              )}
            </div>

            <div className="sa-drawer-stat-grid">
              <div className="sa-drawer-stat-box">
                <span className="sa-stat-label">Users</span>
                <strong>{renderQuota(selectedCompany.user_count, selectedCompany.max_users)}</strong>
                <small className="sa-text-muted">Plan seat quota</small>
              </div>
              <div className="sa-drawer-stat-box">
                <span className="sa-stat-label">Leads</span>
                <strong>{renderQuota(selectedCompany.lead_count, selectedCompany.max_leads)}</strong>
                <small className="sa-text-muted">Plan lead quota</small>
              </div>
            </div>

            <div className="sa-drawer-section">
              <h4>Resource Utilization</h4>
              <div className="sa-quota-item">
                <div className="sa-quota-head">
                  <span>User Accounts</span>
                  <strong>{renderQuota(selectedCompany.user_count, selectedCompany.max_users)}</strong>
                </div>
                <div className="sa-progress-bar">
                  <div
                    className="sa-progress-fill"
                    style={{
                      width: `${quotaWidth(selectedCompany.user_count, selectedCompany.max_users)}%`,
                    }}
                  />
                </div>
              </div>

              <div className="sa-quota-item">
                <div className="sa-quota-head">
                  <span>Lead Capacity</span>
                  <strong>{renderQuota(selectedCompany.lead_count, selectedCompany.max_leads)}</strong>
                </div>
                <div className="sa-progress-bar">
                  <div
                    className="sa-progress-fill"
                    style={{
                      width: `${quotaWidth(selectedCompany.lead_count, selectedCompany.max_leads)}%`,
                    }}
                  />
                </div>
              </div>

              <div className="sa-quota-item">
                <div className="sa-quota-head">
                  <span>Storage Allowance</span>
                  <strong>{formatQuota(selectedCompany.max_storage_gb, ' GB')}</strong>
                </div>
                <div className="sa-progress-bar">
                  <div className="sa-progress-fill" style={{ width: '0%' }} />
                </div>
                <small className="sa-text-muted">
                  Storage enforcement is delivered in Phase 5.
                </small>
              </div>
            </div>

            <div className="sa-drawer-section">
              <h4>Tenant &amp; Contact Information</h4>
              <div className="sa-info-grid">
                <div className="sa-info-item">
                  <span>Legal Registered Name</span>
                  <strong>{selectedCompany.legal_name || '—'}</strong>
                </div>
                <div className="sa-info-item">
                  <span>Workspace URL</span>
                  <code>
                    {selectedCompany.subdomain
                      ? `https://${selectedCompany.subdomain}.wapluscrm.in`
                      : selectedCompany.domain
                      ? `https://${selectedCompany.domain}`
                      : 'Not configured'}
                  </code>
                </div>
                <div className="sa-info-item">
                  <span>Primary Contact</span>
                  <strong>{selectedCompany.contact_person || '—'}</strong>
                </div>
                <div className="sa-info-item">
                  <span>Contact Email</span>
                  <span>{selectedCompany.email || '—'}</span>
                </div>
                <div className="sa-info-item">
                  <span>Contact Phone</span>
                  <span>{selectedCompany.contact_number || '—'}</span>
                </div>
                <div className="sa-info-item">
                  <span>Location</span>
                  <span>
                    {[selectedCompany.city, selectedCompany.state, selectedCompany.country]
                      .filter(Boolean)
                      .join(', ') || '—'}
                  </span>
                </div>
                <div className="sa-info-item">
                  <span>Subscription</span>
                  <span>
                    {selectedCompany.subscription_status ? (
                      <StatusBadge status={selectedCompany.subscription_status} />
                    ) : (
                      'No current subscription'
                    )}
                  </span>
                </div>
                <div className="sa-info-item">
                  <span>Provisioned On</span>
                  <span>{formatDate(selectedCompany.created_at)}</span>
                </div>
              </div>
            </div>

            <div className="sa-drawer-section">
              <h4>Commercial Actions</h4>
              <div className="sa-row-actions" style={{ flexWrap: 'wrap' }}>
                <Link
                  to={`/modules?company=${selectedCompany.id}`}
                  className="sa-btn sa-btn-secondary sa-btn-sm"
                >
                  <Layers size={14} /> Manage Modules
                </Link>
                <Link
                  to={`/subscriptions?company=${selectedCompany.id}`}
                  className="sa-btn sa-btn-secondary sa-btn-sm"
                >
                  <Users size={14} /> Subscription
                </Link>
                <button
                  type="button"
                  className="sa-btn sa-btn-danger-soft sa-btn-sm"
                  disabled={statusBusy || selectedCompany.status === 'DEACTIVATED'}
                  onClick={() => changeStatus(selectedCompany, 'DEACTIVATED')}
                >
                  <AlertTriangle size={14} /> Soft Deactivate
                </button>
              </div>
              <p className="sa-text-muted" style={{ marginTop: 10 }}>
                Deactivation is reversible and never deletes CRM data.
              </p>
            </div>
          </div>
        ) : null}
      </Drawer>

      <Modal
        isOpen={addModalOpen}
        onClose={() => setAddModalOpen(false)}
        title="Register Tenant Company"
        subtitle="Create the platform company, optional subscription and first CRM Admin login."
        maxWidth="760px"
      >
        <form onSubmit={handleAddSubmit} className="sa-form">
          <ErrorBanner message={formError} />

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Company Name *</label>
              <input
                type="text"
                required
                placeholder="Acme Industrial Technologies"
                value={addForm.name}
                onChange={(event) => setAddForm({ ...addForm, name: event.target.value })}
              />
            </div>
            <div className="sa-field">
              <label>Legal Name</label>
              <input
                type="text"
                placeholder="Acme Industrial Technologies Pvt Ltd"
                value={addForm.legal_name}
                onChange={(event) =>
                  setAddForm({ ...addForm, legal_name: event.target.value })
                }
              />
            </div>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Subdomain</label>
              <div className="sa-input-wrap">
                <input
                  type="text"
                  placeholder="acme"
                  value={addForm.subdomain}
                  onChange={(event) =>
                    setAddForm({ ...addForm, subdomain: event.target.value })
                  }
                />
                <span className="sa-input-suffix">.wapluscrm.in</span>
              </div>
            </div>
            <div className="sa-field">
              <label>Custom Domain</label>
              <input
                type="text"
                placeholder="crm.acme.com"
                value={addForm.domain}
                onChange={(event) =>
                  setAddForm({ ...addForm, domain: event.target.value })
                }
              />
            </div>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Plan</label>
              <select
                value={addForm.plan_id}
                onChange={(event) =>
                  setAddForm({ ...addForm, plan_id: event.target.value })
                }
              >
                <option value="">No plan (unrestricted)</option>
                {activePlans.map((plan) => (
                  <option key={plan.id} value={plan.id}>
                    {plan.name} — {plan.billing_cycle}
                    {plan.trial_days ? ` · ${plan.trial_days}-day trial` : ''}
                  </option>
                ))}
              </select>
            </div>
            <div className="sa-field">
              <label>Company Email</label>
              <input
                type="email"
                placeholder="owner@acme.com"
                value={addForm.email}
                onChange={(event) =>
                  setAddForm({ ...addForm, email: event.target.value })
                }
              />
            </div>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Contact Person</label>
              <input
                type="text"
                placeholder="Rajesh Sharma"
                value={addForm.contact_person}
                onChange={(event) =>
                  setAddForm({ ...addForm, contact_person: event.target.value })
                }
              />
            </div>
            <div className="sa-field">
              <label>Contact Number</label>
              <input
                type="text"
                placeholder="+91 98200 12345"
                value={addForm.contact_number}
                onChange={(event) =>
                  setAddForm({ ...addForm, contact_number: event.target.value })
                }
              />
            </div>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>City</label>
              <input
                type="text"
                placeholder="Mumbai"
                value={addForm.city}
                onChange={(event) => setAddForm({ ...addForm, city: event.target.value })}
              />
            </div>
            <div className="sa-field">
              <label>State</label>
              <input
                type="text"
                placeholder="Maharashtra"
                value={addForm.state}
                onChange={(event) => setAddForm({ ...addForm, state: event.target.value })}
              />
            </div>
          </div>

          <div className="sa-drawer-section">
            <h4>First Company Admin</h4>
            <p className="sa-text-muted">
              This login is created inside the new tenant. Leave the password blank
              to generate a one-time password shown after creation.
            </p>
            <div className="sa-form-row">
              <div className="sa-field">
                <label>Admin Name *</label>
                <input
                  type="text"
                  required
                  placeholder="Acme Admin"
                  value={addForm.admin_name}
                  onChange={(event) =>
                    setAddForm({ ...addForm, admin_name: event.target.value })
                  }
                />
              </div>
              <div className="sa-field">
                <label>Admin Username *</label>
                <input
                  type="text"
                  required
                  placeholder="acme.admin"
                  value={addForm.admin_username}
                  onChange={(event) =>
                    setAddForm({ ...addForm, admin_username: event.target.value })
                  }
                />
              </div>
            </div>
            <div className="sa-form-row">
              <div className="sa-field">
                <label>Admin Email *</label>
                <input
                  type="email"
                  required
                  placeholder="admin@acme.com"
                  value={addForm.admin_email}
                  onChange={(event) =>
                    setAddForm({ ...addForm, admin_email: event.target.value })
                  }
                />
              </div>
              <div className="sa-field">
                <label>Initial Password</label>
                <input
                  type="text"
                  placeholder="Leave blank to generate"
                  value={addForm.admin_password}
                  onChange={(event) =>
                    setAddForm({ ...addForm, admin_password: event.target.value })
                  }
                />
              </div>
            </div>
          </div>

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setAddModalOpen(false)}
            >
              Cancel
            </button>
            <button type="submit" className="sa-btn sa-btn-primary" disabled={saving}>
              {saving ? 'Creating…' : 'Create Company'}
            </button>
          </div>
        </form>
      </Modal>

      <Modal
        isOpen={Boolean(editCompany)}
        onClose={() => {
          setEditCompany(null);
          setEditForm(null);
        }}
        title={`Edit Company: ${editCompany?.name || ''}`}
        subtitle="Profile and lifecycle details. Plan changes are handled from Subscriptions."
        maxWidth="720px"
      >
        {editForm ? (
          <form onSubmit={handleEditSubmit} className="sa-form">
            <ErrorBanner message={formError} />
            <div className="sa-form-row">
              <div className="sa-field">
                <label>Company Name</label>
                <input
                  type="text"
                  required
                  value={editForm.name}
                  onChange={(event) =>
                    setEditForm({ ...editForm, name: event.target.value })
                  }
                />
              </div>
              <div className="sa-field">
                <label>Legal Name</label>
                <input
                  type="text"
                  value={editForm.legal_name}
                  onChange={(event) =>
                    setEditForm({ ...editForm, legal_name: event.target.value })
                  }
                />
              </div>
            </div>
            <div className="sa-form-row">
              <div className="sa-field">
                <label>Subdomain</label>
                <input
                  type="text"
                  value={editForm.subdomain}
                  onChange={(event) =>
                    setEditForm({ ...editForm, subdomain: event.target.value })
                  }
                />
              </div>
              <div className="sa-field">
                <label>Custom Domain</label>
                <input
                  type="text"
                  value={editForm.domain}
                  onChange={(event) =>
                    setEditForm({ ...editForm, domain: event.target.value })
                  }
                />
              </div>
            </div>
            <div className="sa-form-row">
              <div className="sa-field">
                <label>Contact Person</label>
                <input
                  type="text"
                  value={editForm.contact_person}
                  onChange={(event) =>
                    setEditForm({ ...editForm, contact_person: event.target.value })
                  }
                />
              </div>
              <div className="sa-field">
                <label>Contact Email</label>
                <input
                  type="email"
                  value={editForm.email}
                  onChange={(event) =>
                    setEditForm({ ...editForm, email: event.target.value })
                  }
                />
              </div>
            </div>
            <div className="sa-form-row">
              <div className="sa-field">
                <label>Contact Number</label>
                <input
                  type="text"
                  value={editForm.contact_number}
                  onChange={(event) =>
                    setEditForm({ ...editForm, contact_number: event.target.value })
                  }
                />
              </div>
              <div className="sa-field">
                <label>Lifecycle Status</label>
                <select
                  value={editForm.status}
                  onChange={(event) =>
                    setEditForm({ ...editForm, status: event.target.value })
                  }
                >
                  {(statuses.length ? statuses : STATUS_TABS.filter((s) => s !== 'ALL')).map(
                    (status) => (
                      <option key={status} value={status}>
                        {status}
                      </option>
                    ),
                  )}
                </select>
              </div>
            </div>
            <div className="sa-form-row">
              <div className="sa-field">
                <label>City</label>
                <input
                  type="text"
                  value={editForm.city}
                  onChange={(event) =>
                    setEditForm({ ...editForm, city: event.target.value })
                  }
                />
              </div>
              <div className="sa-field">
                <label>State</label>
                <input
                  type="text"
                  value={editForm.state}
                  onChange={(event) =>
                    setEditForm({ ...editForm, state: event.target.value })
                  }
                />
              </div>
            </div>
            <div className="sa-form-row">
              <div className="sa-field">
                <label>Country</label>
                <input
                  type="text"
                  value={editForm.country}
                  onChange={(event) =>
                    setEditForm({ ...editForm, country: event.target.value })
                  }
                />
              </div>
              <div className="sa-field">
                <label>Website</label>
                <input
                  type="text"
                  value={editForm.website}
                  onChange={(event) =>
                    setEditForm({ ...editForm, website: event.target.value })
                  }
                />
              </div>
            </div>
            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => {
                  setEditCompany(null);
                  setEditForm(null);
                }}
              >
                Cancel
              </button>
              <button type="submit" className="sa-btn sa-btn-primary" disabled={saving}>
                {saving ? 'Saving…' : 'Save Changes'}
              </button>
            </div>
          </form>
        ) : null}
      </Modal>

      <Modal
        isOpen={Boolean(onboardResult)}
        onClose={() => setOnboardResult(null)}
        title="Company Created"
        subtitle="Share these one-time credentials securely. The password is never stored in plaintext."
      >
        {onboardResult ? (
          <div className="sa-form">
            <div className="sa-info-grid">
              <div className="sa-info-item">
                <span>Company</span>
                <strong>{onboardResult.company?.name}</strong>
              </div>
              <div className="sa-info-item">
                <span>Tenant ID</span>
                <code>{onboardResult.company?.tenant_id}</code>
              </div>
              <div className="sa-info-item">
                <span>Status</span>
                <StatusBadge status={onboardResult.company?.status} />
              </div>
              <div className="sa-info-item">
                <span>Subscription</span>
                <span>
                  {onboardResult.subscription
                    ? `${onboardResult.subscription.subscription_number} · ${onboardResult.subscription.status}`
                    : 'No subscription'}
                </span>
              </div>
              <div className="sa-info-item">
                <span>Admin Username</span>
                <strong>{onboardResult.admin?.username || '—'}</strong>
              </div>
              <div className="sa-info-item">
                <span>Admin Email</span>
                <span>{onboardResult.admin?.email || '—'}</span>
              </div>
              {onboardResult.admin?.initial_password ? (
                <div className="sa-info-item">
                  <span>Initial Password (shown once)</span>
                  <code>{onboardResult.admin.initial_password}</code>
                </div>
              ) : null}
            </div>
            <div className="sa-modal-actions">
              {onboardResult.admin ? (
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary"
                  onClick={copyCredentials}
                >
                  <Copy size={14} /> Copy Credentials
                </button>
              ) : null}
              <button
                type="button"
                className="sa-btn sa-btn-primary"
                onClick={() => setOnboardResult(null)}
              >
                Done
              </button>
            </div>
          </div>
        ) : null}
      </Modal>

      <div className="sa-inline-note">
        <KeyRound size={14} />
        <span>
          Initial passwords are returned once and excluded from the platform audit
          trail. Existing CRM data is never deleted by company deactivation.
        </span>
      </div>
    </div>
  );
};

export default Companies;
