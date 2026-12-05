import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Gauge,
  HardDrive,
  Layers,
  RefreshCw,
  Search,
  Users,
  X,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import {
  formatDateTime,
  formatNumber,
  formatQuota,
  humanBytes,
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
const COMPANY_STATUSES = [
  'TRIAL',
  'ACTIVE',
  'SUSPENDED',
  'EXPIRED',
  'DEACTIVATED',
];

const quotaTone = (state) => {
  switch (String(state || '').toLowerCase()) {
    case 'exceeded':
      return 'danger';
    case 'warning':
      return 'warning';
    case 'unlimited':
      return 'neutral';
    default:
      return 'success';
  }
};

const quotaLabel = (state) => {
  switch (String(state || '').toLowerCase()) {
    case 'exceeded':
      return 'Exceeded';
    case 'warning':
      return 'Approaching';
    case 'unlimited':
      return 'Unlimited';
    default:
      return 'Healthy';
  }
};

const worstState = (item) => {
  const states = [item.users?.state, item.leads?.state, item.storage?.state];
  if (states.includes('exceeded')) return 'exceeded';
  if (states.includes('warning')) return 'warning';
  if (states.every((state) => state === 'unlimited')) return 'unlimited';
  return 'ok';
};

const UsageMonitoring = () => {
  const [allItems, setAllItems] = useState([]);
  const [totalCompanies, setTotalCompanies] = useState(0);
  const [totals, setTotals] = useState(null);
  const [alerts, setAlerts] = useState({});
  const [generatedAt, setGeneratedAt] = useState(null);
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const [detailItem, setDetailItem] = useState(null);
  const [detailUsage, setDetailUsage] = useState(null);
  const [detailStorage, setDetailStorage] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');

  const loadUsage = useCallback(async (announce = false) => {
    setLoading(true);
    setError('');
    if (announce) setSuccess('');
    try {
      const response = await platformApi.usage.list({
        page: 1,
        page_size: 100,
      });
      const data = response.data || {};
      setAllItems(data.items || []);
      setTotalCompanies(data.total || 0);
      setTotals(data.totals || null);
      setAlerts(data.alerts || {});
      setGeneratedAt(data.generated_at || null);
      if (announce) {
        setSuccess('Usage counters recalculated from live tenant data.');
      }
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load platform usage.'));
      setAllItems([]);
      setTotalCompanies(0);
      setTotals(null);
      setAlerts({});
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadUsage();
  }, [loadUsage]);

  useEffect(() => {
    setPage(1);
  }, [search, statusFilter]);

  const filteredItems = useMemo(() => {
    const term = search.trim().toLowerCase();
    return allItems.filter((item) => {
      const matchSearch =
        !term ||
        String(item.company_name || '')
          .toLowerCase()
          .includes(term) ||
        String(item.company_slug || '')
          .toLowerCase()
          .includes(term) ||
        String(item.tenant_id || '')
          .toLowerCase()
          .includes(term);
      const matchStatus =
        statusFilter === 'ALL' || item.company_status === statusFilter;
      return matchSearch && matchStatus;
    });
  }, [allItems, search, statusFilter]);

  const pageItems = useMemo(() => {
    const start = (page - 1) * PAGE_SIZE;
    return filteredItems.slice(start, start + PAGE_SIZE);
  }, [filteredItems, page]);

  const alertTotal = Object.values(alerts).reduce(
    (sum, value) => sum + (Number(value) || 0),
    0,
  );

  const openDetail = async (item) => {
    setDetailItem(item);
    setDetailUsage(null);
    setDetailStorage(null);
    setDetailError('');
    setDetailLoading(true);
    const results = await Promise.allSettled([
      platformApi.usage.company(item.company_id),
      platformApi.usage.companyStorage(item.company_id),
    ]);
    const failures = [];
    if (results[0].status === 'fulfilled') {
      setDetailUsage(results[0].value.data);
    } else {
      failures.push(
        getErrorMessage(results[0].reason, 'Could not load company usage.'),
      );
    }
    if (results[1].status === 'fulfilled') {
      setDetailStorage(results[1].value.data);
    } else {
      failures.push(
        getErrorMessage(results[1].reason, 'Could not load storage breakdown.'),
      );
    }
    if (failures.length) setDetailError(failures.join(' '));
    setDetailLoading(false);
  };

  const closeDetail = () => {
    setDetailItem(null);
    setDetailUsage(null);
    setDetailStorage(null);
    setDetailError('');
  };

  const storageCategories = useMemo(() => {
    const rows = Object.entries(detailStorage?.by_category_bytes || {});
    return rows.sort((a, b) => Number(b[1]) - Number(a[1]));
  }, [detailStorage]);

  const renderQuotaBar = (label, metric, tone) => {
    if (!metric) return null;
    const percent =
      metric.percent === null || metric.percent === undefined
        ? null
        : Math.min(100, Number(metric.percent));
    return (
      <div className="sa-field">
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '12px',
          }}
        >
          <label style={{ marginBottom: 0 }}>{label}</label>
          <span className={`sa-badge sa-badge-${quotaTone(metric.state)}`}>
            {quotaLabel(metric.state)}
          </span>
        </div>
        <div className="sa-progress-bar sa-progress-lg">
          <div
            className={`sa-progress-fill ${tone}`}
            style={{ width: `${percent || 0}%` }}
          />
        </div>
        <span className="sa-text-muted">
          {formatNumber(metric.used)} used
          {metric.limit === null || metric.limit === undefined
            ? ' · unlimited plan'
            : ` of ${formatNumber(metric.limit)}`}
          {percent !== null ? ` (${metric.percent}%)` : ''}
        </span>
      </div>
    );
  };

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Usage &amp; Capacity Monitoring</h2>
          <p>
            Real per-tenant consumption measured from CRM users, leads, and files
            that actually exist on disk.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => loadUsage(true)}
            disabled={loading}
          >
            <RefreshCw size={15} className={loading ? 'sa-spin' : ''} />{' '}
            Recalculate Usage
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={() => loadUsage()} />
      <SuccessBanner message={success} />

      <div className="sa-stats-grid">
        <StatCard
          label="Tenant Companies"
          value={formatNumber(totalCompanies)}
          hint={
            allItems.length < totalCompanies
              ? `${allItems.length} companies analysed (API limit 100)`
              : `${allItems.length} companies analysed`
          }
          icon={Layers}
          tone="indigo"
        />
        <StatCard
          label="User Seats In Use"
          value={formatNumber(totals?.users || 0)}
          hint={`${alerts.users_warning || 0} approaching · ${alerts.users_exceeded || 0} exceeded`}
          icon={Users}
          tone="emerald"
        />
        <StatCard
          label="Leads Stored"
          value={formatNumber(totals?.leads || 0)}
          hint={`${alerts.leads_warning || 0} approaching · ${alerts.leads_exceeded || 0} exceeded`}
          icon={Gauge}
          tone="blue"
        />
        <StatCard
          label="Storage Consumed"
          value={totals?.storage_human || '0 B'}
          hint={`${formatNumber(totals?.storage_files || 0)} files tracked on disk`}
          icon={HardDrive}
          tone="amber"
        />
      </div>

      {alertTotal > 0 ? (
        <SectionCard
          title="Quota Alerts"
          subtitle={`${alertTotal} quota condition${alertTotal === 1 ? '' : 's'} detected across the analysed companies`}
          icon={AlertTriangle}
        >
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px' }}>
            <span className="sa-badge sa-badge-warning">
              Users: {alerts.users_warning || 0} approaching ·{' '}
              {alerts.users_exceeded || 0} exceeded
            </span>
            <span className="sa-badge sa-badge-warning">
              Leads: {alerts.leads_warning || 0} approaching ·{' '}
              {alerts.leads_exceeded || 0} exceeded
            </span>
            <span className="sa-badge sa-badge-warning">
              Storage: {alerts.storage_warning || 0} approaching ·{' '}
              {alerts.storage_exceeded || 0} exceeded
            </span>
          </div>
        </SectionCard>
      ) : null}

      <div className="sa-filter-bar">
        <div className="sa-search-wrap">
          <Search size={16} className="sa-search-icon" />
          <input
            type="text"
            className="sa-search-input"
            placeholder="Search company, slug, or tenant ID…"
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
          <select
            className="sa-select"
            value={statusFilter}
            onChange={(event) => setStatusFilter(event.target.value)}
          >
            <option value="ALL">All Company Statuses</option>
            {COMPANY_STATUSES.map((status) => (
              <option key={status} value={status}>
                {status}
              </option>
            ))}
          </select>
        </div>
      </div>

      <SectionCard
        title="Tenant Consumption"
        subtitle={
          generatedAt
            ? `Measured at ${formatDateTime(generatedAt)}`
            : 'Live usage by tenant'
        }
        icon={Gauge}
        padded={false}
      >
        {loading ? (
          <PageLoader label="Measuring tenant usage…" />
        ) : (
          <>
            <div className="sa-table-wrap">
              <table className="sa-table sa-table-clickable">
                <thead>
                  <tr>
                    <th>Company</th>
                    <th>Plan</th>
                    <th>Status</th>
                    <th>Users</th>
                    <th>Leads</th>
                    <th>Storage</th>
                    <th>Quota State</th>
                    <th className="sa-text-right">Details</th>
                  </tr>
                </thead>
                <tbody>
                  {pageItems.length === 0 ? (
                    <tr>
                      <td colSpan={8}>
                        <EmptyState
                          title="No tenant usage records"
                          description="No company matches the current search and status filters."
                          action={
                            <button
                              type="button"
                              className="sa-btn sa-btn-secondary sa-btn-sm"
                              onClick={() => {
                                setSearch('');
                                setStatusFilter('ALL');
                              }}
                            >
                              Reset Filters
                            </button>
                          }
                        />
                      </td>
                    </tr>
                  ) : (
                    pageItems.map((item) => (
                      <tr
                        key={item.company_id}
                        onClick={() => openDetail(item)}
                        title="Click to inspect company usage"
                      >
                        <td>
                          <span className="sa-table-primary">
                            <strong>{item.company_name}</strong>
                            <span className="sa-text-muted">
                              {item.tenant_id || '—'}
                            </span>
                          </span>
                        </td>
                        <td>
                          <span className="sa-badge sa-badge-indigo">
                            {item.plan_name || 'No plan'}
                          </span>
                        </td>
                        <td>
                          <StatusBadge status={item.company_status} />
                        </td>
                        <td>
                          <strong>{formatNumber(item.users?.used || 0)}</strong>
                          <span className="sa-text-muted">
                            {' '}
                            / {formatQuota(item.users?.limit)}
                          </span>
                          <span
                            className={`sa-badge sa-badge-${quotaTone(item.users?.state)}`}
                          >
                            {quotaLabel(item.users?.state)}
                          </span>
                        </td>
                        <td>
                          <strong>{formatNumber(item.leads?.used || 0)}</strong>
                          <span className="sa-text-muted">
                            {' '}
                            / {formatQuota(item.leads?.limit)}
                          </span>
                          <span
                            className={`sa-badge sa-badge-${quotaTone(item.leads?.state)}`}
                          >
                            {quotaLabel(item.leads?.state)}
                          </span>
                        </td>
                        <td>
                          <strong>{item.storage?.used_human || '0 B'}</strong>
                          <span className="sa-text-muted">
                            {' '}
                            · {formatNumber(item.storage?.files || 0)} files
                          </span>
                        </td>
                        <td>
                          <span
                            className={`sa-badge sa-badge-${quotaTone(worstState(item))}`}
                          >
                            {quotaLabel(worstState(item))}
                          </span>
                        </td>
                        <td className="sa-text-right">
                          <button
                            type="button"
                            className="sa-btn sa-btn-ghost sa-btn-sm"
                            onClick={(event) => {
                              event.stopPropagation();
                              openDetail(item);
                            }}
                          >
                            View
                          </button>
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
                total={filteredItems.length}
                onChange={setPage}
              />
            </div>
          </>
        )}
      </SectionCard>

      <Modal
        isOpen={Boolean(detailItem)}
        onClose={closeDetail}
        title={detailItem?.company_name || 'Company Usage'}
        subtitle={
          detailItem
            ? `${detailItem.plan_name || 'No plan'} · ${detailItem.tenant_id || '—'}`
            : undefined
        }
        maxWidth="680px"
      >
        {detailItem ? (
          <div className="sa-form">
            <div className="sa-detail-badges">
              <StatusBadge status={detailItem.company_status} />
              <span
                className={`sa-badge sa-badge-${quotaTone(worstState(detailItem))}`}
              >
                {quotaLabel(worstState(detailItem))} quota state
              </span>
              <span className="sa-badge sa-badge-indigo">
                {detailItem.plan_name || 'No plan'}
              </span>
            </div>

            <ErrorBanner
              message={detailError}
              onRetry={() => openDetail(detailItem)}
            />

            {detailLoading ? (
              <p className="sa-text-muted">Loading company usage…</p>
            ) : detailUsage ? (
              <>
                <div className="sa-info-grid">
                  <div className="sa-info-item">
                    <span>Company ID</span>
                    <strong>{detailUsage.company_id}</strong>
                  </div>
                  <div className="sa-info-item">
                    <span>Tenant ID</span>
                    <code>{detailUsage.tenant_id || '—'}</code>
                  </div>
                  <div className="sa-info-item">
                    <span>New Leads (30 days)</span>
                    <strong>
                      {formatNumber(detailUsage.leads?.new_last_30_days || 0)}
                    </strong>
                  </div>
                  <div className="sa-info-item">
                    <span>Active / Inactive Users</span>
                    <strong>
                      {formatNumber(detailUsage.users?.active || 0)} /{' '}
                      {formatNumber(detailUsage.users?.inactive || 0)}
                    </strong>
                  </div>
                </div>

                {renderQuotaBar(
                  'User Seats',
                  detailUsage.users,
                  'is-indigo',
                )}
                {renderQuotaBar('Lead Storage', detailUsage.leads, 'is-blue')}

                <div className="sa-field">
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: '12px',
                    }}
                  >
                    <label style={{ marginBottom: 0 }}>File Storage</label>
                    <span
                      className={`sa-badge sa-badge-${quotaTone(detailUsage.storage?.state)}`}
                    >
                      {quotaLabel(detailUsage.storage?.state)}
                    </span>
                  </div>
                  <div className="sa-progress-bar sa-progress-lg">
                    <div
                      className="sa-progress-fill is-cyan"
                      style={{
                        width: `${Math.min(100, Number(detailUsage.storage?.percent) || 0)}%`,
                      }}
                    />
                  </div>
                  <span className="sa-text-muted">
                    {detailUsage.storage?.used_human || '0 B'} used
                    {detailUsage.storage?.limit_gb === null ||
                    detailUsage.storage?.limit_gb === undefined
                      ? ' · unlimited plan'
                      : ` of ${formatNumber(detailUsage.storage.limit_gb)} GB`}
                    {detailUsage.storage?.percent !== null &&
                    detailUsage.storage?.percent !== undefined
                      ? ` (${detailUsage.storage.percent}%)`
                      : ''}
                  </span>
                </div>
              </>
            ) : null}

            {detailStorage ? (
              <div className="sa-audit-desc-box">
                <span>Storage Breakdown</span>
                <div className="sa-info-grid">
                  <div className="sa-info-item">
                    <span>Total Files</span>
                    <strong>{formatNumber(detailStorage.files || 0)}</strong>
                  </div>
                  <div className="sa-info-item">
                    <span>Total Size</span>
                    <strong>{detailStorage.human || '0 B'}</strong>
                  </div>
                  <div className="sa-info-item">
                    <span>Missing References</span>
                    <strong>{formatNumber(detailStorage.missing_references || 0)}</strong>
                  </div>
                  <div className="sa-info-item">
                    <span>Measured At</span>
                    <strong>{formatDateTime(detailUsage?.generated_at)}</strong>
                  </div>
                </div>

                {storageCategories.length ? (
                  <div className="sa-table-wrap">
                    <table className="sa-table">
                      <thead>
                        <tr>
                          <th>Category</th>
                          <th>Size</th>
                          <th>Share</th>
                        </tr>
                      </thead>
                      <tbody>
                        {storageCategories.map(([category, bytes]) => (
                          <tr key={category}>
                            <td>
                              <strong>{category.replace(/_/g, ' ')}</strong>
                            </td>
                            <td>{humanBytes(bytes)}</td>
                            <td>
                              {detailStorage.bytes
                                ? `${Math.round((Number(bytes) / detailStorage.bytes) * 100)}%`
                                : '—'}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p className="sa-text-muted">
                    No tenant-owned files are currently counted for this company.
                  </p>
                )}
              </div>
            ) : null}

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-primary"
                onClick={closeDetail}
              >
                Close
              </button>
            </div>
          </div>
        ) : null}
      </Modal>
    </div>
  );
};

export default UsageMonitoring;
