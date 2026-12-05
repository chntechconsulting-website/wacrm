import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  Cable,
  Database,
  HardDrive,
  Layers,
  RefreshCw,
  Server,
  ShieldCheck,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import {
  formatDateTime,
  formatNumber,
  formatUptime,
  humanBytes,
} from '../format';
import {
  ErrorBanner,
  PageLoader,
  SectionCard,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';

const bytesOrDash = (value) =>
  value === null || value === undefined ? '—' : humanBytes(value);

const numberOrDash = (value) =>
  value === null || value === undefined ? '—' : formatNumber(value);

const SystemHealth = () => {
  const [overview, setOverview] = useState(null);
  const [database, setDatabase] = useState(null);
  const [platformData, setPlatformData] = useState(null);
  const [integrationData, setIntegrationData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const loadAll = useCallback(async (announce = false) => {
    setLoading(true);
    setError('');
    if (announce) setSuccess('');

    const results = await Promise.allSettled([
      platformApi.systemHealth.overview(),
      platformApi.systemHealth.database(),
      platformApi.systemHealth.platformData(),
      platformApi.systemHealth.integrations(),
    ]);

    const failures = [];
    const apply = (result, setter, label) => {
      if (result.status === 'fulfilled') {
        setter(result.value.data);
      } else {
        failures.push(
          `${label}: ${getErrorMessage(result.reason, 'unavailable')}`,
        );
      }
    };

    apply(results[0], setOverview, 'System health');
    apply(results[1], setDatabase, 'Database');
    apply(results[2], setPlatformData, 'Platform data');
    apply(results[3], setIntegrationData, 'Integrations');

    if (failures.length) {
      setError(failures.join(' '));
    } else if (announce) {
      setSuccess(
        `Diagnostics refreshed at ${formatDateTime(new Date().toISOString())}.`,
      );
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const environmentIntegrations = overview?.integrations || [];
  const environmentConfigured = environmentIntegrations.filter(
    (item) => item.configured,
  ).length;

  const tenantRows = integrationData?.tenants || [];
  const tenantConnected = tenantRows.reduce(
    (sum, row) => sum + (row.connected || 0),
    0,
  );
  const tenantTotal = tenantRows.reduce(
    (sum, row) => sum + (row.total || 0),
    0,
  );

  const unconfigured = useMemo(
    () => environmentIntegrations.filter((item) => !item.configured),
    [environmentIntegrations],
  );

  const healthStatus = overview?.status
    ? String(overview.status).toUpperCase()
    : 'UNKNOWN';

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <div className="sa-intro-badge-row">
            <StatusBadge
              status={healthStatus}
              label={
                healthStatus === 'OK'
                  ? 'All Checks Passing'
                  : `${healthStatus} Status`
              }
            />
            <span className="sa-demo-text">
              Checked {overview?.checked_at ? formatDateTime(overview.checked_at) : '—'}
            </span>
          </div>
          <h2>System Infrastructure &amp; Health Telemetry</h2>
          <p>
            Live status of the application process, database connection, upload
            storage, platform row counts, and integration configuration.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={() => loadAll(true)}
            disabled={loading}
          >
            <RefreshCw size={15} className={loading ? 'sa-spin' : ''} />
            {loading ? 'Running Checks…' : 'Run Full Diagnostics'}
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={() => loadAll()} />
      <SuccessBanner message={success} />

      {loading && !overview ? (
        <PageLoader label="Running platform health checks…" />
      ) : (
        <>
          <div className="sa-health-cards-grid">
            <div className="sa-health-card">
              <div className="sa-health-head">
                <div className="sa-health-icon is-emerald">
                  <Activity size={22} />
                </div>
                <div>
                  <h4>Application Process</h4>
                  <span className="sa-text-muted">FastAPI runtime</span>
                </div>
                <StatusBadge status={healthStatus} />
              </div>
              <div className="sa-health-body">
                <div className="sa-health-metric-row">
                  <span>Uptime</span>
                  <strong>{formatUptime(overview?.process?.uptime_seconds)}</strong>
                </div>
                <div className="sa-health-metric-row">
                  <span>Environment</span>
                  <span>{overview?.process?.environment || '—'}</span>
                </div>
                <div className="sa-health-metric-row">
                  <span>Python</span>
                  <span>{overview?.process?.python_version || '—'}</span>
                </div>
                <div className="sa-health-metric-row">
                  <span>API Version</span>
                  <span>{overview?.process?.api_version || '—'}</span>
                </div>
                <div className="sa-health-metric-row">
                  <span>Platform</span>
                  <span>{overview?.process?.platform || '—'}</span>
                </div>
              </div>
            </div>

            <div className="sa-health-card">
              <div className="sa-health-head">
                <div className="sa-health-icon is-indigo">
                  <Database size={22} />
                </div>
                <div>
                  <h4>Database Connection</h4>
                  <span className="sa-text-muted">
                    {database?.dialect || 'SQL database'}
                  </span>
                </div>
                <StatusBadge
                  status={database?.connected ? 'CONNECTED' : 'DISCONNECTED'}
                  label={database?.connected ? 'Connected' : 'Disconnected'}
                />
              </div>
              <div className="sa-health-body">
                <div className="sa-health-metric-row">
                  <span>Query Latency</span>
                  <strong>
                    {database?.latency_ms != null
                      ? `${database.latency_ms} ms`
                      : '—'}
                  </strong>
                </div>
                <div className="sa-health-metric-row">
                  <span>Dialect</span>
                  <span>{database?.dialect || '—'}</span>
                </div>
                <div className="sa-health-metric-row">
                  <span>Connection State</span>
                  <strong>
                    {database?.connected ? 'SELECT 1 succeeded' : 'Unavailable'}
                  </strong>
                </div>
                {database?.error ? (
                  <div className="sa-health-metric-row">
                    <span>Error</span>
                    <span className="sa-text-danger">{database.error}</span>
                  </div>
                ) : null}
              </div>
            </div>

            <div className="sa-health-card">
              <div className="sa-health-head">
                <div className="sa-health-icon is-cyan">
                  <HardDrive size={22} />
                </div>
                <div>
                  <h4>Upload Storage</h4>
                  <span className="sa-text-muted">
                    {overview?.storage?.path || 'Upload directory'}
                  </span>
                </div>
                <StatusBadge
                  status={overview?.storage?.writable ? 'OK' : 'ERROR'}
                  label={overview?.storage?.writable ? 'Writable' : 'Read Only'}
                />
              </div>
              <div className="sa-health-body">
                <div className="sa-health-metric-row">
                  <span>Uploaded Size</span>
                  <strong>{overview?.storage?.human || '0 B'}</strong>
                </div>
                <div className="sa-health-metric-row">
                  <span>Uploaded Files</span>
                  <span>{numberOrDash(overview?.storage?.files)}</span>
                </div>
                <div className="sa-health-metric-row">
                  <span>Disk Used</span>
                  <strong>
                    {bytesOrDash(overview?.storage?.disk_used_bytes)}
                    {overview?.storage?.disk_used_percent != null
                      ? ` (${overview.storage.disk_used_percent}%)`
                      : ''}
                  </strong>
                </div>
                <div className="sa-health-metric-row">
                  <span>Disk Free</span>
                  <span>{bytesOrDash(overview?.storage?.disk_free_bytes)}</span>
                </div>
                <div className="sa-health-metric-row">
                  <span>Disk Capacity</span>
                  <span>{bytesOrDash(overview?.storage?.disk_total_bytes)}</span>
                </div>
              </div>
            </div>

            <div className="sa-health-card">
              <div className="sa-health-head">
                <div className="sa-health-icon is-blue">
                  <Layers size={22} />
                </div>
                <div>
                  <h4>Platform Data</h4>
                  <span className="sa-text-muted">Real row counts</span>
                </div>
                <StatusBadge
                  status="OK"
                  label={`${formatNumber(platformData?.companies || 0)} companies`}
                />
              </div>
              <div className="sa-health-body">
                <div className="sa-health-metric-row">
                  <span>Active Companies</span>
                  <strong>{numberOrDash(platformData?.active_companies)}</strong>
                </div>
                <div className="sa-health-metric-row">
                  <span>Platform Invoices</span>
                  <strong>{numberOrDash(platformData?.invoices)}</strong>
                </div>
                <div className="sa-health-metric-row">
                  <span>Platform Payments</span>
                  <strong>{numberOrDash(platformData?.payments)}</strong>
                </div>
                <div className="sa-health-metric-row">
                  <span>Support Requests</span>
                  <strong>{numberOrDash(platformData?.support_requests)}</strong>
                </div>
                <div className="sa-health-metric-row">
                  <span>Active Support Access</span>
                  <strong>
                    {numberOrDash(platformData?.active_support_access)}
                  </strong>
                </div>
              </div>
            </div>

            <div className="sa-health-card">
              <div className="sa-health-head">
                <div className="sa-health-icon is-violet">
                  <ShieldCheck size={22} />
                </div>
                <div>
                  <h4>Integration Configuration</h4>
                  <span className="sa-text-muted">Environment + tenants</span>
                </div>
                <StatusBadge
                  status={
                    unconfigured.length === 0 ? 'OK' : 'WARNING'
                  }
                  label={`${environmentConfigured}/${environmentIntegrations.length} configured`}
                />
              </div>
              <div className="sa-health-body">
                <div className="sa-health-metric-row">
                  <span>Environment Configured</span>
                  <strong>
                    {environmentConfigured} / {environmentIntegrations.length}
                  </strong>
                </div>
                <div className="sa-health-metric-row">
                  <span>Unconfigured</span>
                  <span>
                    {unconfigured.length
                      ? unconfigured.map((item) => item.name).join(', ')
                      : 'None'}
                  </span>
                </div>
                <div className="sa-health-metric-row">
                  <span>Tenant Credentials</span>
                  <strong>
                    {tenantConnected} / {tenantTotal} connected
                  </strong>
                </div>
                <div className="sa-health-metric-row">
                  <span>Tenant Companies</span>
                  <span>{numberOrDash(integrationData?.tenant_count)}</span>
                </div>
              </div>
            </div>
          </div>

          <div className="sa-grid-two">
            <SectionCard
              title="Environment Integrations"
              subtitle="Credentials configured for this platform deployment"
              icon={Cable}
            >
              {environmentIntegrations.length === 0 ? (
                <p className="sa-text-muted">
                  No environment integration status was returned.
                </p>
              ) : (
                <div className="sa-table-wrap">
                  <table className="sa-table">
                    <thead>
                      <tr>
                        <th>Integration</th>
                        <th>Key</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {environmentIntegrations.map((item) => (
                        <tr key={item.key}>
                          <td>
                            <strong>{item.name}</strong>
                          </td>
                          <td>
                            <code>{item.key}</code>
                          </td>
                          <td>
                            <StatusBadge
                              status={
                                item.configured ? 'CONNECTED' : 'NOT_CONFIGURED'
                              }
                              label={item.configured ? 'Configured' : 'Missing'}
                            />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </SectionCard>

            <SectionCard
              title="Tenant Integration Coverage"
              subtitle="Per-company credential records returned by the platform"
              icon={Server}
              padded={false}
            >
              {tenantRows.length === 0 ? (
                <p className="sa-text-muted" style={{ padding: '18px' }}>
                  No tenant integration records were returned.
                </p>
              ) : (
                <div className="sa-table-wrap">
                  <table className="sa-table">
                    <thead>
                      <tr>
                        <th>Company</th>
                        <th>Company Status</th>
                        <th>Connected</th>
                        <th>Total</th>
                        <th>Coverage</th>
                      </tr>
                    </thead>
                    <tbody>
                      {tenantRows.map((row) => (
                        <tr key={row.company_id}>
                          <td>
                            <strong>{row.company_name}</strong>
                            <span className="sa-text-muted">
                              {row.tenant_id || '—'}
                            </span>
                          </td>
                          <td>
                            <StatusBadge status={row.status} />
                          </td>
                          <td>{row.connected}</td>
                          <td>{row.total}</td>
                          <td>
                            {row.total
                              ? `${Math.round((row.connected / row.total) * 100)}%`
                              : '—'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </SectionCard>
          </div>

          <SectionCard
            title="Platform Record Snapshot"
            subtitle={`Counts generated at ${
              platformData?.generated_at
                ? formatDateTime(platformData.generated_at)
                : '—'
            }`}
            icon={Database}
          >
            <div className="sa-info-grid">
              <div className="sa-info-item">
                <span>Companies</span>
                <strong>{numberOrDash(platformData?.companies)}</strong>
              </div>
              <div className="sa-info-item">
                <span>Active Companies</span>
                <strong>{numberOrDash(platformData?.active_companies)}</strong>
              </div>
              <div className="sa-info-item">
                <span>Invoices</span>
                <strong>{numberOrDash(platformData?.invoices)}</strong>
              </div>
              <div className="sa-info-item">
                <span>Payments</span>
                <strong>{numberOrDash(platformData?.payments)}</strong>
              </div>
              <div className="sa-info-item">
                <span>Support Requests</span>
                <strong>{numberOrDash(platformData?.support_requests)}</strong>
              </div>
              <div className="sa-info-item">
                <span>Active Support Access</span>
                <strong>
                  {numberOrDash(platformData?.active_support_access)}
                </strong>
              </div>
            </div>
          </SectionCard>
        </>
      )}
    </div>
  );
};

export default SystemHealth;
