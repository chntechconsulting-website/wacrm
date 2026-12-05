import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  Archive,
  Bell,
  CheckCircle2,
  Edit2,
  Eye,
  Megaphone,
  Plus,
  Search,
  Send,
  Users,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import { formatDateTime } from '../format';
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
const STATUSES = ['DRAFT', 'SCHEDULED', 'PUBLISHED', 'ARCHIVED'];
const AUDIENCES = ['ALL', 'ACTIVE', 'TRIAL', 'PLAN', 'COMPANY'];
const PRIORITIES = ['INFO', 'WARNING', 'CRITICAL'];

const EMPTY_FORM = {
  title: '',
  body: '',
  audience: 'ALL',
  priority: 'INFO',
  status: 'DRAFT',
  plan_id: '',
  company_id: '',
  publish_at: '',
  expires_at: '',
};

const toLocalInput = (value) => {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 16);
};

const toIso = (value) => (value ? new Date(value).toISOString() : null);

const priorityTone = (priority) => {
  if (priority === 'CRITICAL') return 'danger';
  if (priority === 'WARNING') return 'warning';
  return 'info';
};

const audienceLabel = (audience) => {
  switch (audience) {
    case 'ALL':
      return 'All Companies';
    case 'ACTIVE':
      return 'Active Companies';
    case 'TRIAL':
      return 'Trial Companies';
    case 'PLAN':
      return 'Companies on a Plan';
    case 'COMPANY':
      return 'Single Company';
    default:
      return audience || '—';
  }
};

const Notifications = () => {
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const [metrics, setMetrics] = useState(null);
  const [companies, setCompanies] = useState([]);
  const [plans, setPlans] = useState([]);

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState(null);
  const [form, setForm] = useState(EMPTY_FORM);
  const [formError, setFormError] = useState('');
  const [saving, setSaving] = useState(false);
  const [targetPreview, setTargetPreview] = useState(null);
  const [previewLoading, setPreviewLoading] = useState(false);

  const [selected, setSelected] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');
  const [actionBusy, setActionBusy] = useState('');

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    setPage(1);
  }, [debouncedSearch, statusFilter]);

  const loadNotifications = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = { page, page_size: PAGE_SIZE };
      if (debouncedSearch) params.search = debouncedSearch;
      if (statusFilter !== 'ALL') params.status = statusFilter;
      const response = await platformApi.notifications.list(params);
      setItems(response.data?.items || []);
      setTotal(response.data?.total || 0);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load announcements.'));
      setItems([]);
      setTotal(0);
    } finally {
      setLoading(false);
    }
  }, [page, debouncedSearch, statusFilter]);

  const loadMetrics = useCallback(async () => {
    try {
      const response = await platformApi.notifications.metrics();
      setMetrics(response.data || null);
    } catch {
      setMetrics(null);
    }
  }, []);

  const loadTargets = useCallback(async () => {
    try {
      const [companyResponse, planResponse] = await Promise.all([
        platformApi.companies.list({ page_size: 100 }),
        platformApi.plans.list({ page_size: 100 }),
      ]);
      setCompanies(companyResponse.data?.items || []);
      setPlans(planResponse.data?.items || []);
    } catch {
      setCompanies([]);
      setPlans([]);
    }
  }, []);

  useEffect(() => {
    loadNotifications();
  }, [loadNotifications]);

  useEffect(() => {
    loadMetrics();
    loadTargets();
  }, [loadMetrics, loadTargets]);

  const openCreate = () => {
    setEditing(null);
    setForm({ ...EMPTY_FORM });
    setFormError('');
    setTargetPreview(null);
    setFormOpen(true);
  };

  const openEdit = (item) => {
    setEditing(item);
    setForm({
      title: item.title || '',
      body: item.body || '',
      audience: item.audience || 'ALL',
      priority: item.priority || 'INFO',
      status: item.status === 'ARCHIVED' ? 'DRAFT' : item.status || 'DRAFT',
      plan_id: item.plan_id ? String(item.plan_id) : '',
      company_id: item.company_id ? String(item.company_id) : '',
      publish_at: toLocalInput(item.publish_at),
      expires_at: toLocalInput(item.expires_at),
    });
    setFormError('');
    setTargetPreview(null);
    setFormOpen(true);
  };

  const buildPayload = () => {
    const payload = {
      title: form.title.trim(),
      body: form.body.trim(),
      audience: form.audience,
      priority: form.priority,
      status: form.status,
      publish_at: toIso(form.publish_at),
      expires_at: toIso(form.expires_at),
      plan_id: form.audience === 'PLAN' && form.plan_id ? Number(form.plan_id) : null,
      company_id:
        form.audience === 'COMPANY' && form.company_id
          ? Number(form.company_id)
          : null,
    };
    return payload;
  };

  const handlePreviewTargets = async () => {
    setPreviewLoading(true);
    setFormError('');
    setTargetPreview(null);
    try {
      const response = await platformApi.notifications.preview({
        ...buildPayload(),
        title: form.title.trim() || 'Preview',
        body: form.body.trim() || 'Preview',
      });
      setTargetPreview(response.data);
    } catch (err) {
      setFormError(getErrorMessage(err, 'Could not preview the audience.'));
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    setSaving(true);
    setFormError('');
    try {
      const payload = buildPayload();
      if (editing) {
        await platformApi.notifications.update(editing.id, payload);
        setSuccess('Announcement updated.');
      } else {
        await platformApi.notifications.create(payload);
        setSuccess('Announcement created.');
      }
      setFormOpen(false);
      setEditing(null);
      loadNotifications();
      loadMetrics();
    } catch (err) {
      setFormError(getErrorMessage(err, 'Could not save the announcement.'));
    } finally {
      setSaving(false);
    }
  };

  const openDetail = async (item) => {
    setSelected(item);
    setDetailLoading(true);
    setDetailError('');
    try {
      const response = await platformApi.notifications.get(item.id);
      setSelected(response.data);
    } catch (err) {
      setDetailError(getErrorMessage(err, 'Could not load the announcement.'));
    } finally {
      setDetailLoading(false);
    }
  };

  const handlePublish = async (item) => {
    setActionBusy(`publish-${item.id}`);
    try {
      const response = await platformApi.notifications.publish(item.id);
      setSelected((current) =>
        current?.id === response.data.id ? response.data : current,
      );
      setSuccess(`Announcement "${response.data.title}" published.`);
      loadNotifications();
      loadMetrics();
    } catch (err) {
      setError(getErrorMessage(err, 'Could not publish the announcement.'));
    } finally {
      setActionBusy('');
    }
  };

  const handleArchive = async (item) => {
    if (!window.confirm(`Archive "${item.title}"?`)) return;
    setActionBusy(`archive-${item.id}`);
    try {
      const response = await platformApi.notifications.archive(item.id);
      setSelected((current) =>
        current?.id === response.data.id ? response.data : current,
      );
      setSuccess('Announcement archived.');
      loadNotifications();
      loadMetrics();
    } catch (err) {
      setError(getErrorMessage(err, 'Could not archive the announcement.'));
    } finally {
      setActionBusy('');
    }
  };

  const handleDeliveryStatus = async (delivery, status) => {
    setActionBusy(`delivery-${delivery.id}`);
    try {
      await platformApi.notifications.updateDelivery(delivery.id, status);
      const response = await platformApi.notifications.get(selected.id);
      setSelected(response.data);
      loadMetrics();
    } catch (err) {
      setDetailError(getErrorMessage(err, 'Could not update the delivery.'));
    } finally {
      setActionBusy('');
    }
  };

  const summary = useMemo(
    () => ({
      total: metrics?.total || 0,
      published: metrics?.by_status?.PUBLISHED || 0,
      deliveries: metrics?.deliveries?.total || 0,
      read: metrics?.deliveries?.by_status?.READ || 0,
    }),
    [metrics],
  );

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Platform Announcements &amp; Broadcasts</h2>
          <p>
            Create targeted announcements, preview the exact audience, and track
            per-company delivery status.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={openCreate}
          >
            <Plus size={16} /> Create Announcement
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={loadNotifications} />
      <SuccessBanner message={success} />

      <div className="sa-stats-grid">
        <StatCard
          label="Total Announcements"
          value={summary.total}
          hint="All statuses"
          icon={Megaphone}
          tone="indigo"
        />
        <StatCard
          label="Published"
          value={summary.published}
          hint="Visible to targeted tenants"
          icon={Bell}
          tone="emerald"
        />
        <StatCard
          label="Deliveries"
          value={summary.deliveries}
          hint="Materialised per-company records"
          icon={Send}
          tone="blue"
        />
        <StatCard
          label="Read"
          value={summary.read}
          hint="Companies that opened the announcement"
          icon={Users}
          tone="amber"
        />
      </div>

      <div className="sa-filter-bar">
        <div className="sa-search-wrap">
          <Search size={16} className="sa-search-icon" />
          <input
            type="text"
            className="sa-search-input"
            placeholder="Search announcement title or body…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>

        <div className="sa-tab-pills">
          {['ALL', ...STATUSES].map((status) => (
            <button
              key={status}
              type="button"
              className={`sa-tab-pill ${statusFilter === status ? 'is-active' : ''}`}
              onClick={() => setStatusFilter(status)}
            >
              {status === 'ALL' ? 'All Broadcasts' : status}
            </button>
          ))}
        </div>
      </div>

      {loading ? (
        <PageLoader label="Loading announcements…" />
      ) : items.length === 0 ? (
        <SectionCard>
          <EmptyState
            icon={Megaphone}
            title="No announcements found"
            description="Create a draft, schedule a broadcast, or publish an operational notice."
            action={
              <button
                type="button"
                className="sa-btn sa-btn-secondary sa-btn-sm"
                onClick={openCreate}
              >
                Create Announcement
              </button>
            }
          />
        </SectionCard>
      ) : (
        <>
          <div className="sa-announcements-list">
            {items.map((item) => (
              <div key={item.id} className="sa-announcement-card">
                <div className="sa-ann-head">
                  <div className="sa-ann-title-group">
                    <span
                      className={`sa-badge sa-badge-${priorityTone(item.priority)}`}
                    >
                      {item.priority} Priority
                    </span>
                    <span className="sa-badge sa-badge-neutral">
                      {audienceLabel(item.audience)}
                    </span>
                    <StatusBadge status={item.status} />
                  </div>
                  <div className="sa-ann-actions">
                    <button
                      type="button"
                      className="sa-btn sa-btn-ghost sa-btn-icon"
                      onClick={() => openDetail(item)}
                      title="Preview Announcement"
                    >
                      <Eye size={16} />
                    </button>
                    {item.status !== 'ARCHIVED' ? (
                      <button
                        type="button"
                        className="sa-btn sa-btn-ghost sa-btn-icon"
                        onClick={() => openEdit(item)}
                        title="Edit Announcement"
                      >
                        <Edit2 size={16} />
                      </button>
                    ) : null}
                    {item.status === 'DRAFT' ||
                    item.status === 'SCHEDULED' ? (
                      <button
                        type="button"
                        className="sa-btn sa-btn-ghost sa-btn-icon"
                        onClick={() => handlePublish(item)}
                        disabled={actionBusy === `publish-${item.id}`}
                        title="Publish Now"
                      >
                        <Send size={16} />
                      </button>
                    ) : null}
                    {item.status !== 'ARCHIVED' ? (
                      <button
                        type="button"
                        className="sa-btn sa-btn-ghost sa-btn-icon is-danger"
                        onClick={() => handleArchive(item)}
                        disabled={actionBusy === `archive-${item.id}`}
                        title="Archive Announcement"
                      >
                        <Archive size={16} />
                      </button>
                    ) : null}
                  </div>
                </div>

                <div className="sa-ann-body">
                  <h4>{item.title}</h4>
                  <p>{item.body}</p>
                </div>

                <div className="sa-ann-foot">
                  <div className="sa-ann-meta">
                    <span>By {item.created_by || 'Platform Console'}</span>
                    <span className="sa-footer-sep">·</span>
                    <span>
                      {item.published_at
                        ? `Published ${formatDateTime(item.published_at)}`
                        : `Created ${formatDateTime(item.created_at)}`}
                    </span>
                    {item.publish_at && item.status === 'SCHEDULED' ? (
                      <>
                        <span className="sa-footer-sep">·</span>
                        <span>Scheduled {formatDateTime(item.publish_at)}</span>
                      </>
                    ) : null}
                  </div>
                  <div className="sa-ann-delivery">
                    <Send size={13} />
                    <strong>
                      {item.delivery_count} {item.delivery_count === 1 ? 'delivery' : 'deliveries'}
                    </strong>
                    {item.delivery_count > 0 ? (
                      <span className="sa-read-rate">
                        ({item.read_count} read)
                      </span>
                    ) : null}
                  </div>
                </div>
              </div>
            ))}
          </div>

          <div className="sa-card-foot">
            <Pagination
              page={page}
              pageSize={PAGE_SIZE}
              total={total}
              onChange={setPage}
            />
          </div>
        </>
      )}

      <Modal
        isOpen={formOpen}
        onClose={() => setFormOpen(false)}
        title={editing ? 'Edit Announcement' : 'Create Platform Announcement'}
        subtitle="Publishing materialises one delivery record per targeted company."
        maxWidth="680px"
      >
        <form onSubmit={handleSubmit} className="sa-form">
          <div className="sa-field">
            <label>Announcement Headline *</label>
            <input
              type="text"
              required
              value={form.title}
              onChange={(event) =>
                setForm({ ...form, title: event.target.value })
              }
              placeholder="e.g. Scheduled infrastructure maintenance window"
            />
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Target Audience</label>
              <select
                value={form.audience}
                onChange={(event) =>
                  setForm({
                    ...form,
                    audience: event.target.value,
                    plan_id: '',
                    company_id: '',
                  })
                }
              >
                {AUDIENCES.map((audience) => (
                  <option key={audience} value={audience}>
                    {audienceLabel(audience)}
                  </option>
                ))}
              </select>
            </div>
            <div className="sa-field">
              <label>Priority</label>
              <select
                value={form.priority}
                onChange={(event) =>
                  setForm({ ...form, priority: event.target.value })
                }
              >
                {PRIORITIES.map((priority) => (
                  <option key={priority} value={priority}>
                    {priority}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {form.audience === 'PLAN' ? (
            <div className="sa-field">
              <label>Plan *</label>
              <select
                required
                value={form.plan_id}
                onChange={(event) =>
                  setForm({ ...form, plan_id: event.target.value })
                }
              >
                <option value="">Select a plan</option>
                {plans.map((plan) => (
                  <option key={plan.id} value={plan.id}>
                    {plan.name}
                  </option>
                ))}
              </select>
            </div>
          ) : null}

          {form.audience === 'COMPANY' ? (
            <div className="sa-field">
              <label>Company *</label>
              <select
                required
                value={form.company_id}
                onChange={(event) =>
                  setForm({ ...form, company_id: event.target.value })
                }
              >
                <option value="">Select a company</option>
                {companies.map((company) => (
                  <option key={company.id} value={company.id}>
                    {company.name}
                  </option>
                ))}
              </select>
            </div>
          ) : null}

          <div className="sa-field">
            <label>Announcement Body *</label>
            <textarea
              rows={5}
              required
              value={form.body}
              onChange={(event) =>
                setForm({ ...form, body: event.target.value })
              }
              placeholder="Write the message that targeted tenant administrators will see."
            />
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Status</label>
              <select
                value={form.status}
                onChange={(event) =>
                  setForm({ ...form, status: event.target.value })
                }
              >
                <option value="DRAFT">DRAFT</option>
                <option value="SCHEDULED">SCHEDULED</option>
                <option value="PUBLISHED">PUBLISHED</option>
              </select>
            </div>
            <div className="sa-field">
              <label>Publish At</label>
              <input
                type="datetime-local"
                value={form.publish_at}
                onChange={(event) =>
                  setForm({ ...form, publish_at: event.target.value })
                }
              />
              <span className="sa-text-muted">
                Required when the status is SCHEDULED.
              </span>
            </div>
          </div>

          <div className="sa-field">
            <label>Expires At</label>
            <input
              type="datetime-local"
              value={form.expires_at}
              onChange={(event) =>
                setForm({ ...form, expires_at: event.target.value })
              }
            />
          </div>

          <div className="sa-test-connection-panel">
            <div className="sa-test-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={handlePreviewTargets}
                disabled={previewLoading}
              >
                <Users size={14} />
                {previewLoading ? 'Calculating…' : 'Preview Audience'}
              </button>
              <small className="sa-text-muted">
                Shows the exact companies that would receive this announcement.
              </small>
            </div>
            {targetPreview ? (
              <div className="sa-test-result-box is-success">
                <CheckCircle2 size={16} />
                <div>
                  <strong>
                    {targetPreview.total} target
                    {targetPreview.total === 1 ? '' : 's'} ·{' '}
                    {audienceLabel(targetPreview.audience)}
                  </strong>
                  <span>
                    {targetPreview.items?.length
                      ? targetPreview.items
                          .slice(0, 6)
                          .map((row) => row.name)
                          .join(', ') +
                        (targetPreview.items.length > 6 ? '…' : '')
                      : 'No companies match this audience.'}
                  </span>
                </div>
              </div>
            ) : null}
          </div>

          <ErrorBanner message={formError} />

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setFormOpen(false)}
            >
              Cancel
            </button>
            <button type="submit" className="sa-btn sa-btn-primary" disabled={saving}>
              {saving
                ? 'Saving…'
                : editing
                  ? 'Save Announcement'
                  : 'Create Announcement'}
            </button>
          </div>
        </form>
      </Modal>

      <Modal
        isOpen={Boolean(selected)}
        onClose={() => setSelected(null)}
        title={selected?.title || 'Announcement'}
        subtitle={
          selected
            ? `${audienceLabel(selected.audience)} · ${selected.status}`
            : undefined
        }
        maxWidth="720px"
      >
        {selected ? (
          <div className="sa-ann-preview-box">
            <div className={`sa-alert-banner is-${priorityTone(selected.priority)}`}>
              <AlertCircle size={20} />
              <div>
                <strong>{selected.title}</strong>
                <p>{selected.body}</p>
              </div>
            </div>

            <div className="sa-ann-stats-bar">
              <span>{selected.delivery_count} deliveries</span>
              <span>{selected.read_count} read</span>
              <span>{selected.dismissed_count} dismissed</span>
              <span>
                {selected.published_at
                  ? `Published ${formatDateTime(selected.published_at)}`
                  : `Created ${formatDateTime(selected.created_at)}`}
              </span>
            </div>

            <ErrorBanner message={detailError} />
            {detailLoading ? (
              <PageLoader label="Loading delivery records…" />
            ) : selected.deliveries?.length ? (
              <div className="sa-table-wrap">
                <table className="sa-table">
                  <thead>
                    <tr>
                      <th>Company</th>
                      <th>Status</th>
                      <th>Delivered</th>
                      <th>Read</th>
                      <th className="sa-text-right">Update</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selected.deliveries.map((delivery) => (
                      <tr key={delivery.id}>
                        <td>
                          <strong>{delivery.company_name || '—'}</strong>
                        </td>
                        <td>
                          <StatusBadge status={delivery.status} />
                        </td>
                        <td>{formatDateTime(delivery.delivered_at)}</td>
                        <td>{formatDateTime(delivery.read_at)}</td>
                        <td className="sa-text-right">
                          <select
                            className="sa-select"
                            value={delivery.status}
                            disabled={
                              actionBusy === `delivery-${delivery.id}` ||
                              delivery.status === 'READ'
                            }
                            onChange={(event) =>
                              handleDeliveryStatus(delivery, event.target.value)
                            }
                          >
                            <option value="DELIVERED">DELIVERED</option>
                            <option value="READ">READ</option>
                            <option value="DISMISSED">DISMISSED</option>
                          </select>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState
                title="No deliveries yet"
                description="Publish this announcement to create per-company delivery records."
              />
            )}

            <div className="sa-modal-actions">
              {selected.status === 'DRAFT' || selected.status === 'SCHEDULED' ? (
                <button
                  type="button"
                  className="sa-btn sa-btn-primary"
                  onClick={() => handlePublish(selected)}
                  disabled={actionBusy === `publish-${selected.id}`}
                >
                  <Send size={15} /> Publish Now
                </button>
              ) : null}
              {selected.status !== 'ARCHIVED' ? (
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary"
                  onClick={() => handleArchive(selected)}
                  disabled={actionBusy === `archive-${selected.id}`}
                >
                  <Archive size={15} /> Archive
                </button>
              ) : null}
            </div>
          </div>
        ) : null}
      </Modal>
    </div>
  );
};

export default Notifications;
