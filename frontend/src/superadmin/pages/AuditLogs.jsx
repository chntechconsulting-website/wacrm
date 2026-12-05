import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  Copy,
  Eye,
  Layers,
  RefreshCw,
  Search,
  ShieldCheck,
  Users,
  X,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import { formatDateTime, humanizeAction } from '../format';
import {
  EmptyState,
  ErrorBanner,
  Modal,
  PageLoader,
  Pagination,
  SectionCard,
  StatCard,
  SuccessBanner,
} from '../components/UI';

const PAGE_SIZE = 12;

const actionTone = (action) => {
  const value = String(action || '').toUpperCase();
  if (
    value.includes('DELETE') ||
    value.includes('REVOKE') ||
    value.includes('SUSPEND') ||
    value.includes('ARCHIVE') ||
    value.includes('VOID') ||
    value.includes('DEACTIVATE')
  ) {
    return 'danger';
  }
  if (
    value.includes('CREATE') ||
    value.includes('GRANT') ||
    value.includes('PUBLISH') ||
    value.includes('ACTIVATE')
  ) {
    return 'success';
  }
  if (
    value.includes('UPDATE') ||
    value.includes('EDIT') ||
    value.includes('RESET') ||
    value.includes('CHANGE')
  ) {
    return 'warning';
  }
  return 'indigo';
};

const prettyDetails = (details) => {
  if (details === null || details === undefined || details === '') return '—';
  if (typeof details === 'string') return details;
  try {
    return JSON.stringify(details, null, 2);
  } catch {
    return String(details);
  }
};

const eventPayload = (log) => ({
  event_id: log.id,
  created_at: log.created_at,
  actor: {
    id: log.actor_id,
    username: log.actor_username,
  },
  action: log.action,
  target: {
    type: log.target_type,
    id: log.target_id,
    tenant_id: log.target_tenant_id,
  },
  ip_address: log.ip_address,
  details: log.details,
});

const AuditLogs = () => {
  const [logs, setLogs] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [actionFilter, setActionFilter] = useState('ALL');
  const [targetFilter, setTargetFilter] = useState('ALL');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const [actions, setActions] = useState([]);
  const [summary, setSummary] = useState(null);
  const [selectedLog, setSelectedLog] = useState(null);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    setPage(1);
  }, [debouncedSearch, actionFilter, targetFilter, dateFrom, dateTo]);

  const loadMeta = useCallback(async () => {
    const results = await Promise.allSettled([
      platformApi.audit.actions(),
      platformApi.audit.summary(),
    ]);
    if (results[0].status === 'fulfilled') {
      setActions(results[0].value.data?.actions || []);
    }
    if (results[1].status === 'fulfilled') {
      setSummary(results[1].value.data || null);
    }
  }, []);

  const loadLogs = useCallback(async () => {
    if (dateFrom && dateTo && dateFrom > dateTo) {
      setError('The start date must be before or equal to the end date.');
      setLogs([]);
      setTotal(0);
      return;
    }
    setLoading(true);
    setError('');
    try {
      const params = { page, page_size: PAGE_SIZE };
      if (debouncedSearch) params.search = debouncedSearch;
      if (actionFilter !== 'ALL') params.action = actionFilter;
      if (targetFilter !== 'ALL') params.target_type = targetFilter;
      if (dateFrom) params.date_from = `${dateFrom}T00:00:00`;
      if (dateTo) params.date_to = `${dateTo}T23:59:59`;
      const response = await platformApi.audit.list(params);
      setLogs(response.data?.items || []);
      setTotal(response.data?.total || 0);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load the audit trail.'));
      setLogs([]);
      setTotal(0);
    } finally {
      setLoading(false);
    }
  }, [page, debouncedSearch, actionFilter, targetFilter, dateFrom, dateTo]);

  useEffect(() => {
    loadLogs();
  }, [loadLogs]);

  useEffect(() => {
    loadMeta();
  }, [loadMeta]);

  const targetTypes = useMemo(
    () =>
      (summary?.by_target_type || [])
        .map((row) => row.target_type)
        .filter(Boolean),
    [summary],
  );

  const hasFilters =
    Boolean(search) ||
    actionFilter !== 'ALL' ||
    targetFilter !== 'ALL' ||
    Boolean(dateFrom) ||
    Boolean(dateTo);

  const clearFilters = () => {
    setSearch('');
    setActionFilter('ALL');
    setTargetFilter('ALL');
    setDateFrom('');
    setDateTo('');
    setPage(1);
  };

  const handleCopyJson = async () => {
    if (!selectedLog) return;
    try {
      await navigator.clipboard.writeText(
        JSON.stringify(eventPayload(selectedLog), null, 2),
      );
      setSuccess('Copied the audit event JSON to the clipboard.');
    } catch {
      setError('The clipboard is unavailable in this browser.');
    }
  };

  const topActor = summary?.top_actors?.[0];

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Platform Audit Trail &amp; Accountability</h2>
          <p>
            Append-only record of Super Admin actions, company provisioning,
            billing changes, support access, and credential updates.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => {
              loadLogs();
              loadMeta();
            }}
            disabled={loading}
          >
            <RefreshCw size={15} className={loading ? 'sa-spin' : ''} /> Refresh
            Trail
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={loadLogs} />
      <SuccessBanner message={success} />

      <div className="sa-stats-grid">
        <StatCard
          label="Total Audit Events"
          value={summary?.total ?? '—'}
          hint="Append-only platform records"
          icon={Activity}
          tone="indigo"
        />
        <StatCard
          label="Distinct Actions"
          value={summary?.by_action?.length ?? '—'}
          hint="Action codes recorded by the platform"
          icon={Layers}
          tone="emerald"
        />
        <StatCard
          label="Target Types"
          value={summary?.by_target_type?.length ?? '—'}
          hint="Companies, invoices, settings, and more"
          icon={ShieldCheck}
          tone="blue"
        />
        <StatCard
          label="Top Actor"
          value={topActor?.actor_username || '—'}
          hint={
            topActor
              ? `${topActor.count} recorded action${topActor.count === 1 ? '' : 's'}`
              : 'No actor activity recorded'
          }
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
            placeholder="Search actor, action, target, or details…"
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
            value={actionFilter}
            onChange={(event) => setActionFilter(event.target.value)}
          >
            <option value="ALL">All Actions</option>
            {actions.map((action) => (
              <option key={action} value={action}>
                {humanizeAction(action)}
              </option>
            ))}
          </select>

          <select
            className="sa-select"
            value={targetFilter}
            onChange={(event) => setTargetFilter(event.target.value)}
          >
            <option value="ALL">All Target Types</option>
            {targetTypes.map((targetType) => (
              <option key={targetType} value={targetType}>
                {targetType}
              </option>
            ))}
          </select>

          <div className="sa-input-wrap" style={{ width: '160px' }}>
            <input
              type="date"
              value={dateFrom}
              onChange={(event) => setDateFrom(event.target.value)}
              aria-label="From date"
              title="From date"
            />
          </div>
          <div className="sa-input-wrap" style={{ width: '160px' }}>
            <input
              type="date"
              value={dateTo}
              onChange={(event) => setDateTo(event.target.value)}
              aria-label="To date"
              title="To date"
            />
          </div>

          {hasFilters ? (
            <button
              type="button"
              className="sa-btn sa-btn-secondary sa-btn-sm"
              onClick={clearFilters}
            >
              <X size={14} /> Clear Filters
            </button>
          ) : null}
        </div>
      </div>

      <SectionCard padded={false}>
        {loading ? (
          <PageLoader label="Loading the audit trail…" />
        ) : (
          <>
            <div className="sa-table-wrap">
              <table className="sa-table sa-table-clickable">
                <thead>
                  <tr>
                    <th>Timestamp</th>
                    <th>Administrator (Actor)</th>
                    <th>Action</th>
                    <th>Target Resource</th>
                    <th>IP Address</th>
                    <th className="sa-text-right">Details</th>
                  </tr>
                </thead>
                <tbody>
                  {logs.length === 0 ? (
                    <tr>
                      <td colSpan={6}>
                        <EmptyState
                          title="No audit events found"
                          description="No records match the current search, action, target, or date filters."
                          action={
                            hasFilters ? (
                              <button
                                type="button"
                                className="sa-btn sa-btn-secondary sa-btn-sm"
                                onClick={clearFilters}
                              >
                                Clear Filters
                              </button>
                            ) : null
                          }
                        />
                      </td>
                    </tr>
                  ) : (
                    logs.map((log) => (
                      <tr
                        key={log.id}
                        onClick={() => setSelectedLog(log)}
                        title="Click to view the full event JSON"
                      >
                        <td>
                          <span className="sa-text-mono">
                            {formatDateTime(log.created_at)}
                          </span>
                        </td>
                        <td>
                          <div className="sa-table-primary">
                            <strong>{log.actor_username || 'System'}</strong>
                            <span className="sa-text-muted">
                              {log.actor_id != null
                                ? `Actor ID: ${log.actor_id}`
                                : 'No actor ID'}
                            </span>
                          </div>
                        </td>
                        <td>
                          <span
                            className={`sa-badge sa-badge-${actionTone(log.action)}`}
                          >
                            {humanizeAction(log.action)}
                          </span>
                          <span className="sa-text-muted">
                            <code>{log.action}</code>
                          </span>
                        </td>
                        <td>
                          <strong>{log.target_type || '—'}</strong>
                          {log.target_id ? (
                            <span className="sa-text-muted">
                              {' '}
                              #{log.target_id}
                            </span>
                          ) : null}
                          {log.target_tenant_id ? (
                            <span className="sa-text-muted">
                              <br />
                              Tenant: {log.target_tenant_id}
                            </span>
                          ) : null}
                        </td>
                        <td>
                          <code>{log.ip_address || '—'}</code>
                        </td>
                        <td
                          className="sa-text-right"
                          onClick={(event) => event.stopPropagation()}
                        >
                          <button
                            type="button"
                            className="sa-btn sa-btn-ghost sa-btn-icon"
                            onClick={() => setSelectedLog(log)}
                            title="View Full Event Details"
                          >
                            <Eye size={16} />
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
                total={total}
                onChange={setPage}
              />
            </div>
          </>
        )}
      </SectionCard>

      <Modal
        isOpen={Boolean(selectedLog)}
        onClose={() => setSelectedLog(null)}
        title={`Audit Event: ${selectedLog ? humanizeAction(selectedLog.action) : ''}`}
        subtitle={
          selectedLog
            ? `Event ID: ${selectedLog.id} · ${formatDateTime(selectedLog.created_at)}`
            : undefined
        }
        maxWidth="700px"
      >
        {selectedLog ? (
          <div className="sa-audit-detail">
            <div className="sa-detail-badges">
              <span
                className={`sa-badge sa-badge-${actionTone(selectedLog.action)}`}
              >
                {selectedLog.action}
              </span>
              <span className="sa-badge sa-badge-neutral">
                {selectedLog.target_type || 'No target type'}
              </span>
              {selectedLog.target_tenant_id ? (
                <span className="sa-badge sa-badge-indigo">
                  Tenant {selectedLog.target_tenant_id}
                </span>
              ) : null}
            </div>

            <div className="sa-info-grid">
              <div className="sa-info-item">
                <span>Actor</span>
                <strong>{selectedLog.actor_username || 'System'}</strong>
              </div>
              <div className="sa-info-item">
                <span>Actor ID</span>
                <strong>{selectedLog.actor_id ?? '—'}</strong>
              </div>
              <div className="sa-info-item">
                <span>Target Type</span>
                <strong>{selectedLog.target_type || '—'}</strong>
              </div>
              <div className="sa-info-item">
                <span>Target ID</span>
                <strong>{selectedLog.target_id || '—'}</strong>
              </div>
              <div className="sa-info-item">
                <span>Tenant ID</span>
                <code>{selectedLog.target_tenant_id || '—'}</code>
              </div>
              <div className="sa-info-item">
                <span>Source IP</span>
                <code>{selectedLog.ip_address || '—'}</code>
              </div>
              <div className="sa-info-item">
                <span>Created At</span>
                <strong>{formatDateTime(selectedLog.created_at)}</strong>
              </div>
              <div className="sa-info-item">
                <span>Event ID</span>
                <strong>{selectedLog.id}</strong>
              </div>
            </div>

            <div className="sa-audit-desc-box">
              <span>Action Details</span>
              <pre className="sa-code-pre">
                {prettyDetails(selectedLog.details)}
              </pre>
            </div>

            <div className="sa-json-viewer">
              <div className="sa-json-bar">
                <span>JSON Event Payload</span>
                <button
                  type="button"
                  className="sa-btn sa-btn-ghost sa-btn-sm"
                  onClick={handleCopyJson}
                >
                  <Copy size={13} /> Copy Payload
                </button>
              </div>
              <pre className="sa-code-pre">
                {JSON.stringify(eventPayload(selectedLog), null, 2)}
              </pre>
            </div>

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-primary"
                onClick={() => setSelectedLog(null)}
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

export default AuditLogs;
