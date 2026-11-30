import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Building2,
  CheckCircle2,
  Clock,
  CreditCard,
  HardDrive,
  HeartPulse,
  Package,
  Plus,
  RefreshCw,
  ShieldCheck,
  TrendingUp,
  Users,
  Zap,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import {
  formatCurrency,
  formatDate,
  formatDateTime,
  formatNumber,
  formatUptime,
  humanBytes,
  humanizeAction,
  timeAgo,
} from '../format';
import {
  EmptyState,
  ErrorBanner,
  PageLoader,
  SectionCard,
  StatCard,
  StatusBadge,
} from '../components/UI';

const SUBSCRIPTION_ROWS = [
  { key: 'ACTIVE', label: 'Active', icon: CheckCircle2, tone: 'success' },
  { key: 'TRIAL', label: 'Trial', icon: Zap, tone: 'warning' },
  { key: 'PAST_DUE', label: 'Past due', icon: AlertTriangle, tone: 'warning' },
  { key: 'SUSPENDED', label: 'Suspended', icon: AlertTriangle, tone: 'danger' },
  { key: 'CANCELLED', label: 'Cancelled', icon: CreditCard, tone: 'neutral' },
  { key: 'EXPIRED', label: 'Expired', icon: Clock, tone: 'danger' },
];

const activityTone = (action) => {
  const value = String(action || '').toLowerCase();
  if (
    value.includes('create') ||
    value.includes('activate') ||
    value.includes('login') ||
    value.includes('enable')
  ) {
    return 'success';
  }
  if (
    value.includes('suspend') ||
    value.includes('cancel') ||
    value.includes('delete') ||
    value.includes('deactivate')
  ) {
    return 'danger';
  }
  if (value.includes('update') || value.includes('change') || value.includes('reset')) {
    return 'info';
  }
  return 'warning';
};

const healthTone = (status) => {
  if (status === 'ok') return 'success';
  if (status === 'critical') return 'danger';
  return 'warning';
};

const Dashboard = () => {
  const [data, setData] = useState(null);
  const [summary, setSummary] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');

  const loadDashboard = useCallback(async (background = false) => {
    if (background) setRefreshing(true);
    else setLoading(true);
    setError('');
    try {
      const [dashboardResult, summaryResult] = await Promise.allSettled([
        platformApi.dashboard(),
        platformApi.subscriptions.summary(),
      ]);
      if (dashboardResult.status === 'rejected') {
        throw dashboardResult.reason;
      }
      setData(dashboardResult.value.data || null);
      setSummary(
        summaryResult.status === 'fulfilled'
          ? summaryResult.value.data || null
          : null,
      );
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load the platform dashboard.'));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    loadDashboard();
  }, [loadDashboard]);

  const companies = data?.companies || {};
  const users = data?.users || {};
  const subscriptions = summary || data?.subscriptions || {};
  const health = data?.health || {};
  const storage = data?.storage || health.storage || {};
  const recentCompanies = data?.recent_companies || [];
  const recentActivities = data?.recent_activities || [];

  const activeShare = useMemo(() => {
    if (!companies.total) return 0;
    return Math.round(((companies.active || 0) / companies.total) * 100);
  }, [companies.active, companies.total]);

  const suspendedTotal = (companies.suspended || 0) + (companies.expired || 0);
  const unconfigured = health.unconfigured_integrations || [];
  const storagePercent =
    storage.disk_used_percent === null || storage.disk_used_percent === undefined
      ? null
      : storage.disk_used_percent;

  const subscriptionCount = (key) => {
    const value = subscriptions?.[key.toLowerCase()];
    return Number.isFinite(Number(value)) ? Number(value) : 0;
  };

  if (loading && !data) {
    return (
      <div className="sa-page">
        <PageLoader label="Loading live platform metrics…" />
      </div>
    );
  }

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <div className="sa-intro-badge-row">
            <span className="sa-badge sa-badge-success">
              <span className="sa-badge-dot" /> Live platform data
            </span>
            {data?.generated_at ? (
              <span className="sa-date-chip">
                Generated {formatDateTime(data.generated_at)}
              </span>
            ) : null}
          </div>
          <h2>Platform Overview Dashboard</h2>
          <p>
            Tenant companies, commercial subscriptions, storage capacity and
            runtime health read directly from the platform database. Billing and
            invoice figures arrive in Phase 5.
          </p>
        </div>

        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => loadDashboard(true)}
            disabled={refreshing}
          >
            <RefreshCw size={15} /> {refreshing ? 'Refreshing…' : 'Refresh Data'}
          </button>
          <Link to="/companies?onboard=1" className="sa-btn sa-btn-primary">
            <Plus size={16} /> Register Company
          </Link>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={() => loadDashboard()} />

      <div className="sa-dashboard-kpi-grid">
        <StatCard
          label="Total Companies"
          value={formatNumber(companies.total)}
          hint="All registered tenant companies"
          icon={Building2}
          tone="indigo"
          footer={
            <Link to="/companies" className="sa-stat-link">
              View tenant registry <ArrowRight size={13} />
            </Link>
          }
        />

        <StatCard
          label="Active Companies"
          value={formatNumber(companies.active)}
          hint={`${activeShare}% of registered tenants`}
          icon={CheckCircle2}
          tone="emerald"
          footer={
            <Link to="/companies" className="sa-stat-link">
              Inspect active tenants <ArrowRight size={13} />
            </Link>
          }
        />

        <StatCard
          label="Trial Companies"
          value={formatNumber(companies.trial)}
          hint="Evaluation workspaces"
          icon={Zap}
          tone="amber"
          footer={
            <Link to="/companies" className="sa-stat-link">
              Review trials <ArrowRight size={13} />
            </Link>
          }
        />

        <StatCard
          label="Suspended / Expired"
          value={formatNumber(suspendedTotal)}
          hint={`${formatNumber(companies.suspended)} suspended · ${formatNumber(
            companies.expired,
          )} expired`}
          icon={AlertTriangle}
          tone="rose"
          footer={
            <Link to="/companies" className="sa-stat-link">
              Review at-risk tenants <ArrowRight size={13} />
            </Link>
          }
        />

        <StatCard
          label="Total Users"
          value={formatNumber(users.total)}
          hint={`${formatNumber(users.active)} active user accounts`}
          icon={Users}
          tone="indigo"
          footer={
            <Link to="/users" className="sa-stat-link">
              Manage platform users <ArrowRight size={13} />
            </Link>
          }
        />

        <StatCard
          label="Active Subscriptions"
          value={formatNumber(subscriptions.active)}
          hint={`${formatNumber(subscriptions.trial)} trial subscriptions in progress`}
          icon={CreditCard}
          tone="violet"
          footer={
            <Link to="/subscriptions" className="sa-stat-link">
              View subscriptions <ArrowRight size={13} />
            </Link>
          }
        />

        <StatCard
          label="Monthly Run Rate"
          value={
            subscriptions.amounts_configured
              ? formatCurrency(subscriptions.mrr, subscriptions.currency)
              : 'Not priced'
          }
          hint={
            subscriptions.amounts_configured
              ? `${formatCurrency(subscriptions.arr, subscriptions.currency)} annualised`
              : 'No subscription amounts configured yet'
          }
          icon={TrendingUp}
          tone="emerald"
          footer={
            <Link to="/subscriptions" className="sa-stat-link">
              Subscription revenue <ArrowRight size={13} />
            </Link>
          }
        />

        <StatCard
          label="Storage Usage"
          value={storagePercent === null ? '—' : `${storagePercent}%`}
          hint={`${humanBytes(storage.disk_used_bytes)} used of ${humanBytes(
            storage.disk_total_bytes,
          )}`}
          icon={HardDrive}
          tone="cyan"
          footer={
            <Link to="/usage" className="sa-stat-link">
              Storage breakdown <ArrowRight size={13} />
            </Link>
          }
        />
      </div>

      <div className="sa-grid-two">
        <SectionCard
          title="Subscription Health"
          subtitle="Real lifecycle counts across every current and historical subscription"
          icon={CreditCard}
          action={
            <Link to="/subscriptions" className="sa-btn sa-btn-ghost sa-btn-sm">
              All Subscriptions <ArrowRight size={14} />
            </Link>
          }
        >
          <div className="sa-expiry-list">
            {SUBSCRIPTION_ROWS.map((row) => {
              const Icon = row.icon;
              return (
                <div key={row.key} className="sa-expiry-item">
                  <div className="sa-expiry-info">
                    <strong>
                      <Icon size={14} style={{ marginRight: 6, verticalAlign: -2 }} />
                      {row.label}
                    </strong>
                    <span>{subscriptionCount(row.key)} subscriptions</span>
                  </div>
                  <div className="sa-expiry-badge-col">
                    <span className={`sa-badge sa-badge-${row.tone}`}>
                      {formatNumber(subscriptionCount(row.key))}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
          <div className="sa-inline-note">
            <TrendingUp size={14} />
            <span>
              {subscriptions.amounts_configured
                ? `MRR ${formatCurrency(
                    subscriptions.mrr,
                    subscriptions.currency,
                  )} · ARR ${formatCurrency(
                    subscriptions.arr,
                    subscriptions.currency,
                  )}`
                : 'Run-rate is unavailable until subscription amounts are configured.'}
            </span>
          </div>
        </SectionCard>

        <SectionCard
          title="System Health"
          subtitle="Runtime, database and integration readiness"
          icon={HeartPulse}
          action={
            <Link to="/system-health" className="sa-btn sa-btn-ghost sa-btn-sm">
              Full Health Report <ArrowRight size={14} />
            </Link>
          }
        >
          <div className="sa-info-grid">
            <div className="sa-info-item">
              <span>Overall Status</span>
              <strong>
                <span className={`sa-badge sa-badge-${healthTone(health.status)}`}>
                  <span className="sa-badge-dot" />
                  {String(health.status || 'unknown').toUpperCase()}
                </span>
              </strong>
            </div>
            <div className="sa-info-item">
              <span>Database</span>
              <strong>
                {health.database?.connected ? 'Connected' : 'Unavailable'}
                {health.database?.latency_ms !== undefined
                  ? ` · ${health.database.latency_ms} ms`
                  : ''}
              </strong>
            </div>
            <div className="sa-info-item">
              <span>Process Uptime</span>
              <strong>{formatUptime(health.process?.uptime_seconds)}</strong>
            </div>
            <div className="sa-info-item">
              <span>Environment</span>
              <strong>{health.process?.environment || '—'}</strong>
            </div>
            <div className="sa-info-item">
              <span>Storage Writable</span>
              <strong>{storage.writable ? 'Yes' : 'No'}</strong>
            </div>
            <div className="sa-info-item">
              <span>API Version</span>
              <strong>{health.process?.api_version || '—'}</strong>
            </div>
          </div>

          <div className="sa-inline-note" style={{ marginTop: 12 }}>
            <ShieldCheck size={14} />
            <span>
              {unconfigured.length
                ? `Integrations needing configuration: ${unconfigured.join(', ')}.`
                : 'All monitored platform integrations are configured.'}
            </span>
          </div>
        </SectionCard>
      </div>

      <div className="sa-grid-two">
        <SectionCard
          title="Recent Company Registrations"
          subtitle="Latest tenant workspaces created on the platform"
          icon={Building2}
          padded={false}
          action={
            <Link to="/companies" className="sa-btn sa-btn-secondary sa-btn-sm">
              View All Companies <ArrowRight size={14} />
            </Link>
          }
        >
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead>
                <tr>
                  <th>Company</th>
                  <th>Plan</th>
                  <th>Contact</th>
                  <th>Status</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {recentCompanies.length === 0 ? (
                  <tr>
                    <td colSpan={5}>
                      <EmptyState
                        icon={Building2}
                        title="No companies yet"
                        description="Register the first tenant company to start the platform."
                        action={
                          <Link
                            to="/companies?onboard=1"
                            className="sa-btn sa-btn-primary sa-btn-sm"
                          >
                            <Plus size={14} /> Register Company
                          </Link>
                        }
                      />
                    </td>
                  </tr>
                ) : (
                  recentCompanies.map((company) => (
                    <tr key={company.id}>
                      <td>
                        <div className="sa-table-primary">
                          <strong>{company.name}</strong>
                          <span>{company.slug || company.tenant_id}</span>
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
                          <span>{company.contact_person || '—'}</span>
                          <small className="sa-text-muted">
                            {company.email || '—'}
                          </small>
                        </div>
                      </td>
                      <td>
                        <StatusBadge status={company.status} />
                      </td>
                      <td>{formatDate(company.created_at)}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </SectionCard>

        <SectionCard
          title="Recent Platform Activities"
          subtitle="Audit trail of Super Admin actions"
          icon={Activity}
          action={
            <Link to="/audit-logs" className="sa-btn sa-btn-ghost sa-btn-sm">
              Full Audit Trail <ArrowRight size={14} />
            </Link>
          }
        >
          {recentActivities.length === 0 ? (
            <EmptyState
              icon={Activity}
              title="No platform activity yet"
              description="Super Admin actions will appear here as they are recorded."
            />
          ) : (
            <div className="sa-activity-feed">
              {recentActivities.map((activity) => (
                <div key={activity.id} className="sa-activity-item">
                  <span
                    className={`sa-activity-dot is-${activityTone(activity.action)}`}
                  />
                  <div className="sa-activity-body">
                    <div className="sa-activity-head">
                      <strong>{activity.actor_username || 'system'}</strong>
                      <span className="sa-activity-time">
                        {timeAgo(activity.created_at)}
                      </span>
                    </div>
                    <p>{humanizeAction(activity.action)}</p>
                    <span className="sa-activity-target">
                      {[activity.target_type, activity.target_id]
                        .filter(Boolean)
                        .join(' #') || 'Platform'}
                      {activity.target_tenant_id
                        ? ` · ${activity.target_tenant_id}`
                        : ''}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </SectionCard>
      </div>

      <SectionCard
        title="Super Admin Quick Actions"
        subtitle="Jump directly into real platform workflows"
        icon={Zap}
      >
        <div className="sa-quick-actions-grid">
          <Link to="/companies?onboard=1" className="sa-quick-action-card">
            <div className="sa-quick-icon is-primary">
              <Building2 size={20} />
            </div>
            <strong>Register Company</strong>
            <span>Create a tenant workspace, plan subscription and first Admin login</span>
          </Link>

          <Link to="/plans" className="sa-quick-action-card">
            <div className="sa-quick-icon is-amber">
              <Package size={20} />
            </div>
            <strong>Configure Plans</strong>
            <span>Define real pricing, quotas and module bundles per commercial tier</span>
          </Link>

          <Link to="/subscriptions" className="sa-quick-action-card">
            <div className="sa-quick-icon is-violet">
              <CreditCard size={20} />
            </div>
            <strong>Manage Subscriptions</strong>
            <span>Create, upgrade or cancel subscriptions and track renewals</span>
          </Link>

          <Link to="/modules" className="sa-quick-action-card">
            <div className="sa-quick-icon is-emerald">
              <Zap size={20} />
            </div>
            <strong>Module Entitlements</strong>
            <span>Control per-company module overrides and plan inheritance</span>
          </Link>

          <Link to="/audit-logs" className="sa-quick-action-card">
            <div className="sa-quick-icon is-cyan">
              <Activity size={20} />
            </div>
            <strong>Audit Logs</strong>
            <span>Review the immutable record of administrative actions</span>
          </Link>

          <Link to="/system-health" className="sa-quick-action-card">
            <div className="sa-quick-icon is-primary">
              <HeartPulse size={20} />
            </div>
            <strong>System Health</strong>
            <span>Inspect database latency, storage capacity and integration readiness</span>
          </Link>
        </div>
      </SectionCard>
    </div>
  );
};

export default Dashboard;
