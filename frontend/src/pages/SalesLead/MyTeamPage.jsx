import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Activity,
  Award,
  CalendarClock,
  PhoneCall,
  RefreshCw,
  Target,
  TrendingUp,
  UserCheck,
  Users
} from 'lucide-react';
import API from '../../services/api';
import {
  EmptyState,
  ErrorState,
  LoadingState,
  MetricCard,
  PeriodFilter,
  SearchInput
} from './SalesLeadShared';
import {
  apiErrorMessage,
  buildPeriodParams,
  createDefaultPeriod,
  formatCurrency,
  formatDateTime,
  formatNumber,
  formatPercent,
  initialsFor,
  roleLabel
} from './salesLeadUtils';

const MyTeamPage = () => {
  const [period, setPeriod] = useState(() => createDefaultPeriod('monthly'));
  const [filters, setFilters] = useState({
    search: '',
    status: '',
    role: '',
    salesLeadId: ''
  });
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');

  const fetchTeam = async (silent = false) => {
    if (silent) setRefreshing(true);
    else setLoading(true);
    try {
      const params = {
        ...buildPeriodParams(period),
        ...(filters.search.trim() ? { search: filters.search.trim() } : {}),
        ...(filters.status ? { status: filters.status } : {}),
        ...(filters.role ? { role: filters.role } : {}),
        ...(filters.salesLeadId ? { sales_lead_id: filters.salesLeadId } : {})
      };
      const res = await API.get('/sales-lead/team', { params, skipCache: true });
      setData(res.data);
      setError('');
    } catch (err) {
      console.error('Failed to load My Team:', err);
      setError(apiErrorMessage(err, 'Unable to load your team.'));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    fetchTeam();
  }, [
    period.period_type,
    period.period_year,
    period.period_month,
    period.start_date,
    period.end_date,
    filters.search,
    filters.status,
    filters.role,
    filters.salesLeadId
  ]);

  const employees = data?.employees || data?.team || [];
  const summary = data?.summary || data?.metrics || {};
  const salesLeads = data?.sales_leads || [];

  return (
    <div className="sl-page">
      <div className="sl-page-header">
        <div className="sl-page-header-left">
          <div className="sl-header-icon">
            <Users size={24} />
          </div>
          <div>
            <h1>My Team</h1>
            <p>
              Assigned Sales Leads and Executives, live workload, calls and
              performance
              {data?.period?.label ? ` \u00B7 ${data.period.label}` : ''}
            </p>
          </div>
        </div>
      </div>

      <PeriodFilter
        period={period}
        onChange={setPeriod}
        onRefresh={() => fetchTeam(true)}
        refreshing={refreshing}
      />

      <div className="sl-card sl-toolbar-card">
        <SearchInput
          value={filters.search}
          onChange={(value) => setFilters((prev) => ({ ...prev, search: value }))}
          placeholder="Search by name, ID, phone or email..."
        />
        <div className="sl-toolbar-selects">
          <div className="sl-filter-field">
            <label>Sales Lead</label>
            <select
              value={filters.salesLeadId}
              onChange={(e) => setFilters((prev) => ({ ...prev, salesLeadId: e.target.value }))}
            >
              <option value="">All Sales Leads</option>
              {salesLeads.map((lead) => (
                <option key={lead.employee_id || lead.id} value={lead.employee_id || lead.id}>
                  {lead.name}
                </option>
              ))}
            </select>
          </div>
          <div className="sl-filter-field">
            <label>Status</label>
            <select
              value={filters.status}
              onChange={(e) => setFilters((prev) => ({ ...prev, status: e.target.value }))}
            >
              <option value="">All statuses</option>
              <option value="ACTIVE">Active</option>
              <option value="INACTIVE">Inactive</option>
            </select>
          </div>
          <div className="sl-filter-field">
            <label>Role</label>
            <select
              value={filters.role}
              onChange={(e) => setFilters((prev) => ({ ...prev, role: e.target.value }))}
            >
              <option value="">All roles</option>
              <option value="SALES_EXECUTIVE">Sales Executive</option>
              <option value="SALES_LEAD">Sales Lead</option>
            </select>
          </div>
        </div>
      </div>

      {loading && !data ? (
        <LoadingState label="Loading your team..." />
      ) : error && !data ? (
        <ErrorState message={error} onRetry={() => fetchTeam()} />
      ) : (
        <>
          {error && (
            <div className="sl-inline-error" role="alert">
              {error}
            </div>
          )}

          <section className="sl-section">
            <div className="sl-metric-grid sl-metric-grid-4">
              <MetricCard
                label="Team Employees"
                value={formatNumber(summary.total_employees ?? employees.length)}
                sub={`${formatNumber(summary.active_employees)} active`}
                icon={Users}
                tone="blue"
              />
              <MetricCard
                label="Assigned Leads"
                value={formatNumber(summary.total_leads)}
                sub={`New ${formatNumber(summary.new_leads)} \u00B7 Contacted ${formatNumber(summary.contacted_leads)}`}
                icon={UserCheck}
                tone="indigo"
              />
              <MetricCard
                label="Completed Calls"
                value={formatNumber(summary.connected_calls ?? summary.completed_calls)}
                sub={`Total ${formatNumber(summary.total_calls)} \u00B7 Missed ${formatNumber(summary.missed_calls)}`}
                icon={PhoneCall}
                tone="green"
              />
              <MetricCard
                label="Pending Follow-ups"
                value={formatNumber(summary.pending_followups)}
                sub={`Overdue ${formatNumber(summary.overdue_followups)} \u00B7 Today ${formatNumber(summary.today_followups)}`}
                icon={CalendarClock}
                tone="amber"
              />
              <MetricCard
                label="Won / Lost"
                value={`${formatNumber(summary.won_leads)} / ${formatNumber(summary.lost_leads)}`}
                sub={`Conversion ${formatPercent(summary.conversion_rate)}`}
                icon={Award}
                tone="violet"
              />
              <MetricCard
                label="Revenue Achieved"
                value={formatCurrency(summary.revenue)}
                sub={`Collected ${formatCurrency(summary.collected_revenue)}`}
                icon={TrendingUp}
                tone="green"
              />
              <MetricCard
                label="Target Amount"
                value={formatCurrency(summary.target_amount)}
                sub={`Remaining ${formatCurrency(summary.remaining_target)}`}
                icon={Target}
                tone="blue"
              />
              <MetricCard
                label="Achievement"
                value={formatPercent(summary.achievement_percentage ?? summary.sales_achievement)}
                sub="Revenue against target"
                icon={Activity}
                tone="cyan"
              />
            </div>
          </section>

          <section className="sl-section">
            <div className="sl-card">
              <div className="sl-card-head">
                <div>
                  <h3>Team Members</h3>
                  <span className="sl-muted">
                    {formatNumber(employees.length)} employee{employees.length === 1 ? '' : 's'} found
                    {refreshing ? ' \u00B7 refreshing...' : ''}
                  </span>
                </div>
              </div>

              {employees.length === 0 ? (
                <EmptyState
                  icon={Users}
                  title="No team members found"
                  hint={
                    filters.search || filters.status || filters.role || filters.salesLeadId
                      ? 'Try clearing the search or filters.'
                      : 'Sales Leads and Executives reporting to you will appear here.'
                  }
                />
              ) : (
                <div className="sl-table-wrap">
                  <table className="sl-table">
                    <thead>
                      <tr>
                        <th>Employee</th>
                        <th>Designation</th>
                        <th>Reporting To</th>
                        <th>Contact</th>
                        <th>Assigned Leads</th>
                        <th>Completed Calls</th>
                        <th>Pending Follow-ups</th>
                        <th>Last Activity</th>
                        <th>Won / Lost</th>
                        <th>Sales Achievement</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {employees.map((emp) => (
                        <tr key={emp.employee_id || emp.id}>
                          <td>
                            <div className="sl-emp-cell">
                              <span className="sl-avatar">{initialsFor(emp.name)}</span>
                              <div>
                                <div className="sl-table-primary">{emp.name}</div>
                                <div className="sl-table-secondary">
                                  {emp.employee_code || `#${emp.employee_id || emp.id}`}
                                </div>
                              </div>
                            </div>
                          </td>
                          <td>
                            <div>{emp.designation || roleLabel(emp.role)}</div>
                            <div className="sl-table-secondary">{emp.role_label || roleLabel(emp.role)}</div>
                          </td>
                          <td>
                            {(() => {
                              const reportingToName = emp.reporting_to_name || emp.manager_name;
                              const reportingToRole = emp.reporting_to_role || emp.manager_role;
                              if (!reportingToName) return '-';
                              return (
                                <>
                                  <div>{reportingToName}</div>
                                  {reportingToRole && (
                                    <div className="sl-table-secondary">
                                      {roleLabel(reportingToRole)}
                                    </div>
                                  )}
                                </>
                              );
                            })()}
                          </td>
                          <td>
                            <div>{emp.phone || '-'}</div>
                            <div className="sl-table-secondary">{emp.email || '-'}</div>
                          </td>
                          <td>{formatNumber(emp.total_leads ?? emp.assigned_leads)}</td>
                          <td>
                            {formatNumber(emp.connected_calls ?? emp.completed_calls)}
                            <div className="sl-table-secondary">
                              of {formatNumber(emp.total_calls)} calls
                            </div>
                          </td>
                          <td>
                            <span className="sl-strong-number">
                              {formatNumber(emp.pending_followups)}
                            </span>
                            {Number(emp.overdue_followups) > 0 && (
                              <div className="sl-danger-text">
                                {formatNumber(emp.overdue_followups)} overdue
                              </div>
                            )}
                          </td>
                          <td>{emp.last_activity_at ? formatDateTime(emp.last_activity_at) : '-'}</td>
                          <td>
                            {formatNumber(emp.won_leads)} / {formatNumber(emp.lost_leads)}
                          </td>
                          <td>
                            <div className="sl-achievement-cell">
                              <strong>{formatPercent(emp.achievement_percentage)}</strong>
                              <span>
                                {formatCurrency(emp.revenue)} / {formatCurrency(emp.target_amount)}
                              </span>
                              <div className="sl-progress-bar">
                                <div
                                  className="sl-progress-fill"
                                  style={{
                                    width: `${Math.min(
                                      100,
                                      Math.max(0, Number(emp.achievement_percentage) || 0)
                                    )}%`
                                  }}
                                />
                              </div>
                            </div>
                          </td>
                          <td>
                            <Link
                              to={`/my-team/${emp.employee_id || emp.id}`}
                              className="sl-btn sl-btn-outline sl-btn-sm"
                            >
                              View Details
                            </Link>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </section>
        </>
      )}
    </div>
  );
};

export default MyTeamPage;
