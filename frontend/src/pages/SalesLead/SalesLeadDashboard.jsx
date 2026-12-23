import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Activity,
  Award,
  CalendarClock,
  CheckCircle,
  Clock,
  PhoneCall,
  PhoneMissed,
  RefreshCw,
  Target,
  TrendingUp,
  UserCheck,
  Users,
  XCircle
} from 'lucide-react';
import API from '../../services/api';
import {
  ActivityList,
  ErrorState,
  FollowupList,
  LoadingState,
  MetricCard,
  PeriodFilter,
  StatusPill
} from './SalesLeadShared';
import {
  apiErrorMessage,
  buildPeriodParams,
  createDefaultPeriod,
  formatCurrency,
  formatDateTime,
  formatDuration,
  formatNumber,
  formatPercent,
  initialsFor,
  roleLabel
} from './salesLeadUtils';

const SalesLeadDashboard = ({ initialData = null }) => {
  const [period, setPeriod] = useState(() => createDefaultPeriod('monthly'));
  const [data, setData] = useState(initialData);
  const [loading, setLoading] = useState(!initialData);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [followupTab, setFollowupTab] = useState('today');

  const fetchDashboard = async (silent = false) => {
    if (silent) setRefreshing(true);
    else if (!data) setLoading(true);
    try {
      const res = await API.get('/sales-lead/dashboard', {
        params: { ...buildPeriodParams(period), activity_limit: 10 },
        skipCache: true
      });
      setData(res.data);
      setError('');
    } catch (err) {
      console.error('Failed to load Sales Lead dashboard:', err);
      setError(apiErrorMessage(err, 'Unable to load the Sales Lead dashboard.'));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    fetchDashboard();
  }, [
    period.period_type,
    period.period_year,
    period.period_month,
    period.start_date,
    period.end_date
  ]);

  useEffect(() => {
    let timer = null;
    const handleUpdate = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        fetchDashboard(true);
      }, 500);
    };
    window.addEventListener('leadStatsUpdated', handleUpdate);
    window.addEventListener('revenueUpdated', handleUpdate);
    window.addEventListener('followupReminderRefresh', handleUpdate);
    return () => {
      if (timer) clearTimeout(timer);
      window.removeEventListener('leadStatsUpdated', handleUpdate);
      window.removeEventListener('revenueUpdated', handleUpdate);
      window.removeEventListener('followupReminderRefresh', handleUpdate);
    };
  }, [
    period.period_type,
    period.period_year,
    period.period_month,
    period.start_date,
    period.end_date
  ]);

  if (loading && !data) {
    return (
      <div className="sl-page">
        <LoadingState label="Loading Sales Lead dashboard..." />
      </div>
    );
  }

  if (error && !data) {
    return (
      <div className="sl-page">
        <ErrorState message={error} onRetry={() => fetchDashboard()} />
      </div>
    );
  }

  if (!data) return null;

  const summary = data.summary || data.metrics || {};
  const my = data.my_performance || null;
  const teamRows = data.team_performance || [];
  const activities = data.recent_activities || [];
  const overdue = data.overdue_followups || [];
  const todayItems = data.today_followup_items || [];
  const upcoming = data.upcoming_followups || [];
  const periodLabel = data.period?.label || 'Current period';

  const followupTabs = [
    { key: 'today', label: 'Today', count: data.today_count ?? todayItems.length, items: todayItems },
    { key: 'overdue', label: 'Overdue', count: data.overdue_count ?? overdue.length, items: overdue },
    { key: 'upcoming', label: 'Upcoming', count: data.upcoming_count ?? upcoming.length, items: upcoming }
  ];
  const activeFollowups = followupTabs.find((tab) => tab.key === followupTab) || followupTabs[0];

  return (
    <div className="sl-page">
      <div className="sl-page-header">
        <div className="sl-page-header-left">
          <div className="sl-header-icon">
            <TrendingUp size={24} />
          </div>
          <div>
            <h1>Sales Lead Dashboard</h1>
            <p>
              {data.lead?.name ? `${data.lead.name} \u00B7 ` : ''}
              Team performance, follow-ups and activity for {periodLabel}
            </p>
          </div>
        </div>
        <div className="sl-page-header-actions">
          <Link to="/my-team" className="sl-btn sl-btn-primary">
            <Users size={15} /> My Team
          </Link>
        </div>
      </div>

      <PeriodFilter
        period={period}
        onChange={setPeriod}
        onRefresh={() => fetchDashboard(true)}
        refreshing={refreshing}
      />

      {error && (
        <div className="sl-inline-error" role="alert">
          {error}
        </div>
      )}

      <section className="sl-section">
        <div className="sl-section-head">
          <div>
            <h2>Team Overview</h2>
            <p>
              Assigned employees, lead pipeline, calls, follow-ups and target achievement
              {data.period?.start_date && data.period?.end_date
                ? ` \u00B7 ${data.period.start_date} to ${data.period.end_date}`
                : ''}
            </p>
          </div>
        </div>
        <div className="sl-metric-grid sl-metric-grid-4">
          <MetricCard
            label="Assigned Employees"
            value={formatNumber(summary.total_employees)}
            sub={`${formatNumber(summary.active_employees)} active`}
            icon={Users}
            tone="blue"
          />
          <MetricCard
            label="Total Leads"
            value={formatNumber(summary.total_leads)}
            sub={`New ${formatNumber(summary.new_leads)} \u00B7 Contacted ${formatNumber(summary.contacted_leads)}`}
            icon={UserCheck}
            tone="indigo"
          />
          <MetricCard
            label="Interested Leads"
            value={formatNumber(summary.interested_leads)}
            sub={`Conversion ${formatPercent(summary.conversion_rate)}`}
            icon={TrendingUp}
            tone="violet"
          />
          <MetricCard
            label="Pending Follow-ups"
            value={formatNumber(summary.pending_followups)}
            sub={`Overdue ${formatNumber(summary.overdue_followups)} \u00B7 Today ${formatNumber(summary.today_followups)}`}
            icon={CalendarClock}
            tone="amber"
          />
          <MetricCard
            label="Total Calls"
            value={formatNumber(summary.total_calls)}
            sub={`Connected ${formatNumber(summary.connected_calls ?? summary.completed_calls)} \u00B7 Missed ${formatNumber(summary.missed_calls)}`}
            icon={PhoneCall}
            tone="green"
          />
          <MetricCard
            label="Connected Calls"
            value={formatNumber(summary.connected_calls ?? summary.completed_calls)}
            sub={`Talk time ${formatDuration(summary.connected_call_duration_seconds)}`}
            icon={CheckCircle}
            tone="green"
          />
          <MetricCard
            label="Missed Calls"
            value={formatNumber(summary.missed_calls)}
            sub={`Failed ${formatNumber(summary.failed_calls)}`}
            icon={PhoneMissed}
            tone="red"
          />
          <MetricCard
            label="Won / Lost"
            value={`${formatNumber(summary.won_leads)} / ${formatNumber(summary.lost_leads)}`}
            sub={`Converted deals ${formatNumber(summary.converted_deals)}`}
            icon={Award}
            tone="cyan"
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
            label="Target Achievement"
            value={formatPercent(summary.achievement_percentage ?? summary.sales_achievement)}
            sub={`${formatCurrency(summary.revenue)} of ${formatCurrency(summary.target_amount)}`}
            icon={Award}
            tone="amber"
          />
          <MetricCard
            label="Completed Follow-ups"
            value={formatNumber(summary.completed_followups)}
            sub={`Total follow-ups ${formatNumber(summary.total_followups)}`}
            icon={CalendarClock}
            tone="slate"
          />
        </div>
      </section>

      {my && (
        <section className="sl-section">
          <div className="sl-card sl-my-performance">
            <div className="sl-card-head">
              <div>
                <h3>My Performance</h3>
                <span className="sl-muted">Your own contribution in this period</span>
              </div>
              <Link to="/communication/followups" className="sl-link">
                My follow-ups
              </Link>
            </div>
            <div className="sl-mini-stat-grid">
              <div className="sl-mini-stat">
                <span>Assigned Leads</span>
                <strong>{formatNumber(my.total_leads ?? my.assigned_leads)}</strong>
              </div>
              <div className="sl-mini-stat">
                <span>Completed Calls</span>
                <strong>{formatNumber(my.connected_calls ?? my.completed_calls)}</strong>
              </div>
              <div className="sl-mini-stat">
                <span>Pending Follow-ups</span>
                <strong>{formatNumber(my.pending_followups)}</strong>
              </div>
              <div className="sl-mini-stat">
                <span>Won / Lost</span>
                <strong>
                  {formatNumber(my.won_leads)} / {formatNumber(my.lost_leads)}
                </strong>
              </div>
              <div className="sl-mini-stat">
                <span>Revenue / Target</span>
                <strong>
                  {formatCurrency(my.revenue)} / {formatCurrency(my.target_amount)}
                </strong>
              </div>
              <div className="sl-mini-stat">
                <span>Achievement</span>
                <strong>{formatPercent(my.achievement_percentage)}</strong>
              </div>
            </div>
          </div>
        </section>
      )}

      <section className="sl-section">
        <div className="sl-card">
          <div className="sl-card-head">
            <div>
              <h3>Employee-wise Performance</h3>
              <span className="sl-muted">
                {formatNumber(teamRows.length)} assigned team employee
                {teamRows.length === 1 ? '' : 's'}
              </span>
            </div>
            <Link to="/my-team" className="sl-btn sl-btn-outline sl-btn-sm">
              View My Team
            </Link>
          </div>

          {teamRows.length === 0 ? (
            <div className="sl-empty-inline">
              <strong>No employees assigned yet</strong>
              <span>Sales Executives reporting to you will appear here.</span>
            </div>
          ) : (
            <div className="sl-table-wrap">
              <table className="sl-table">
                <thead>
                  <tr>
                    <th>Employee</th>
                    <th>Assigned Leads</th>
                    <th>Completed Calls</th>
                    <th>Pending Follow-ups</th>
                    <th>Won / Lost</th>
                    <th>Revenue</th>
                    <th>Target</th>
                    <th>Achievement</th>
                    <th>Last Activity</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {teamRows.map((row) => (
                    <tr key={row.employee_id || row.id}>
                      <td>
                        <div className="sl-emp-cell">
                          <span className="sl-avatar">{initialsFor(row.name)}</span>
                          <div>
                            <div className="sl-table-primary">{row.name}</div>
                            <div className="sl-table-secondary">
                              {row.employee_code ? `${row.employee_code} \u00B7 ` : ''}
                              {row.designation || roleLabel(row.role)}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td>{formatNumber(row.total_leads ?? row.assigned_leads)}</td>
                      <td>{formatNumber(row.connected_calls ?? row.completed_calls)}</td>
                      <td>
                        <span className="sl-strong-number">{formatNumber(row.pending_followups)}</span>
                        {Number(row.overdue_followups) > 0 && (
                          <span className="sl-danger-text">
                            {' '}
                            ({formatNumber(row.overdue_followups)} overdue)
                          </span>
                        )}
                      </td>
                      <td>
                        {formatNumber(row.won_leads)} / {formatNumber(row.lost_leads)}
                      </td>
                      <td>{formatCurrency(row.revenue)}</td>
                      <td>{formatCurrency(row.target_amount)}</td>
                      <td>
                        <div className="sl-progress-cell">
                          <span>{formatPercent(row.achievement_percentage)}</span>
                          <div className="sl-progress-bar">
                            <div
                              className="sl-progress-fill"
                              style={{
                                width: `${Math.min(
                                  100,
                                  Math.max(0, Number(row.achievement_percentage) || 0)
                                )}%`
                              }}
                            />
                          </div>
                        </div>
                      </td>
                      <td>{row.last_activity_at ? formatDateTime(row.last_activity_at) : '-'}</td>
                      <td>
                        <Link
                          to={`/my-team/${row.employee_id || row.id}`}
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

      <section className="sl-section">
        <div className="sl-two-col">
          <div className="sl-card">
            <div className="sl-card-head">
              <div>
                <h3>Recent Team Activity</h3>
                <span className="sl-muted">Latest calls, notes, status changes and assignments</span>
              </div>
              <Link to="/communication/activities" className="sl-link">
                All activities
              </Link>
            </div>
            <ActivityList
              activities={activities}
              emptyTitle="No team activity recorded yet"
            />
          </div>

          <div className="sl-card">
            <div className="sl-card-head">
              <div>
                <h3>Follow-ups</h3>
                <span className="sl-muted">
                  Personal reminders: {formatNumber(data.reminder_today_followups)} today,{' '}
                  {formatNumber(data.reminder_overdue_follow_ups)} overdue
                </span>
              </div>
            </div>
            <div className="sl-segmented">
              {followupTabs.map((tab) => (
                <button
                  key={tab.key}
                  type="button"
                  className={`sl-segment-btn ${followupTab === tab.key ? 'active' : ''}`}
                  onClick={() => setFollowupTab(tab.key)}
                >
                  {tab.label} ({formatNumber(tab.count)})
                </button>
              ))}
            </div>
            <FollowupList
              items={activeFollowups.items}
              emptyTitle={`No ${activeFollowups.label.toLowerCase()} follow-ups`}
            />
          </div>
        </div>
      </section>
    </div>
  );
};

export default SalesLeadDashboard;
