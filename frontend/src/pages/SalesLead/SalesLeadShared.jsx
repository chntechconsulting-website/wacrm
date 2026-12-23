import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Activity,
  AlertCircle,
  ArrowLeft,
  Award,
  CalendarClock,
  CalendarDays,
  CheckCircle,
  Clock,
  FileText,
  Mail,
  Phone,
  PhoneCall,
  RefreshCw,
  Search,
  Target,
  TrendingUp,
  User,
  UserCheck,
  Users,
  XCircle
} from 'lucide-react';
import {
  ACTIVITY_TYPE_OPTIONS,
  LEAD_STATUS_OPTIONS,
  MONTH_OPTIONS,
  PERIOD_TYPE_OPTIONS,
  QUARTER_OPTIONS,
  formatCurrency,
  formatDateLabel,
  formatDateTime,
  formatDuration,
  formatFollowupTime,
  formatNumber,
  formatPercent,
  initialsFor,
  roleLabel
} from './salesLeadUtils';
import './SalesLead.css';

/* -------------------------------------------------------------------------- */
/* Basic state components                                                     */
/* -------------------------------------------------------------------------- */
export const LoadingState = ({ label = 'Loading...' }) => (
  <div className="sl-state-card">
    <RefreshCw size={22} className="sl-spin" />
    <span>{label}</span>
  </div>
);

export const ErrorState = ({ message, onRetry }) => (
  <div className="sl-state-card sl-state-error" role="alert">
    <AlertCircle size={22} />
    <div className="sl-state-text">
      <strong>Could not load this view</strong>
      <span>{message || 'Something went wrong. Please try again.'}</span>
    </div>
    {onRetry && (
      <button type="button" className="sl-btn sl-btn-outline" onClick={onRetry}>
        Retry
      </button>
    )}
  </div>
);

export const EmptyState = ({ title = 'No records found', hint = '', icon: Icon = FileText }) => (
  <div className="sl-empty-state">
    <Icon size={30} />
    <strong>{title}</strong>
    {hint && <span>{hint}</span>}
  </div>
);

/* -------------------------------------------------------------------------- */
/* Period filter                                                              */
/* -------------------------------------------------------------------------- */
export const PeriodFilter = ({
  period,
  onChange,
  showDateRange = true,
  dateRangeOnly = false,
  onRefresh,
  refreshing = false
}) => {
  const currentYear = new Date().getFullYear();
  const years = [];
  for (let y = currentYear + 1; y >= currentYear - 4; y -= 1) years.push(y);

  const update = (patch) => {
    onChange({ ...period, ...patch });
  };

  const handlePeriodType = (nextType) => {
    const currentMonth = Number(period.period_month) || new Date().getMonth() + 1;
    let nextMonth = currentMonth;
    if (nextType === 'quarterly' && period.period_type === 'monthly') {
      nextMonth = Math.floor((currentMonth - 1) / 3) + 1;
    } else if (nextType === 'monthly' && period.period_type === 'quarterly') {
      nextMonth = (currentMonth - 1) * 3 + 1;
    } else if (nextType === 'quarterly') {
      nextMonth = Math.min(4, Math.max(1, currentMonth));
    } else if (nextType === 'monthly') {
      nextMonth = Math.min(12, Math.max(1, currentMonth));
    }
    update({ period_type: nextType, period_month: nextMonth });
  };

  return (
    <div className="sl-filter-bar">
      {!dateRangeOnly && (
        <>
          <div className="sl-filter-field">
            <label>Period</label>
            <select
              value={period.period_type || 'monthly'}
              onChange={(e) => handlePeriodType(e.target.value)}
            >
              {PERIOD_TYPE_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
          {(period.period_type || 'monthly') === 'monthly' && (
            <div className="sl-filter-field">
              <label>Month</label>
              <select
                value={Number(period.period_month) || 1}
                onChange={(e) => update({ period_month: Number(e.target.value) })}
              >
                {MONTH_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
          )}
          {period.period_type === 'quarterly' && (
            <div className="sl-filter-field">
              <label>Quarter</label>
              <select
                value={Number(period.period_month) || 1}
                onChange={(e) => update({ period_month: Number(e.target.value) })}
              >
                {QUARTER_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
          )}
          <div className="sl-filter-field">
            <label>Year</label>
            <select
              value={Number(period.period_year) || currentYear}
              onChange={(e) => update({ period_year: Number(e.target.value) })}
            >
              {years.map((year) => (
                <option key={year} value={year}>
                  {year}
                </option>
              ))}
            </select>
          </div>
        </>
      )}

      {showDateRange && (
        <>
          <div className="sl-filter-field">
            <label>Activity from</label>
            <input
              type="date"
              value={period.start_date || ''}
              max={period.end_date || undefined}
              onChange={(e) => update({ start_date: e.target.value })}
            />
          </div>
          <div className="sl-filter-field">
            <label>Activity to</label>
            <input
              type="date"
              value={period.end_date || ''}
              min={period.start_date || undefined}
              onChange={(e) => update({ end_date: e.target.value })}
            />
          </div>
          {(period.start_date || period.end_date) && (
            <button
              type="button"
              className="sl-btn sl-btn-ghost sl-filter-clear"
              onClick={() => update({ start_date: '', end_date: '' })}
            >
              Clear dates
            </button>
          )}
        </>
      )}

      {onRefresh && (
        <button
          type="button"
          className="sl-btn sl-btn-outline sl-filter-refresh"
          onClick={onRefresh}
          disabled={refreshing}
        >
          <RefreshCw size={14} className={refreshing ? 'sl-spin' : ''} />
          {refreshing ? 'Refreshing...' : 'Refresh'}
        </button>
      )}
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Badges & metric cards                                                      */
/* -------------------------------------------------------------------------- */
const normToken = (value) =>
  String(value || '')
    .trim()
    .toUpperCase()
    .replace(/[^A-Z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '');

export const statusTone = (status) => {
  const token = normToken(status);
  if (!token) return 'slate';
  if (
    [
      'WON',
      'CONVERTED',
      'CLOSED_WON',
      'CONVERTED_TO_SUPPORT',
      'PENDING_ONBOARDING',
      'ONBOARDING_IN_PROGRESS',
      'COMPLETED_ONBOARDING',
      'COMPLETED',
      'ACTIVE',
      'ANSWERED',
      'CONNECTED'
    ].includes(token)
  ) {
    return 'green';
  }
  if (
    [
      'LOST',
      'LOST_LEAD',
      'NOT_INTERESTED',
      'JUNK',
      'INVALID',
      'MISSED',
      'FAILED',
      'BUSY',
      'CANCELLED',
      'CANCELED',
      'REJECTED',
      'NO_ANSWER',
      'OVERDUE',
      'INACTIVE'
    ].includes(token)
  ) {
    return 'red';
  }
  if (
    [
      'PENDING',
      'TRIAL',
      'TRIAL_LEAD',
      'INTERESTED',
      'QUALIFIED',
      'DEMO',
      'PROPOSAL_SENT',
      'NEGOTIATION',
      'FOLLOW_UP',
      'HIGH',
      'MEDIUM'
    ].includes(token)
  ) {
    return 'amber';
  }
  if (['NEW', 'NEW_LEAD', 'CONTACTED', 'RINGING'].includes(token)) return 'blue';
  return 'slate';
};

export const StatusPill = ({ status }) => (
  <span className={`sl-pill sl-pill-${statusTone(status)}`}>{status || '-'}</span>
);

export const MetricCard = ({
  label,
  value,
  sub,
  icon: Icon,
  tone = 'blue',
  onClick
}) => {
  const Wrapper = onClick ? 'button' : 'div';
  return (
    <Wrapper
      type={onClick ? 'button' : undefined}
      className={`sl-metric-card ${onClick ? 'sl-metric-clickable' : ''}`}
      onClick={onClick}
    >
      <div className="sl-metric-top">
        <span className="sl-metric-label">{label}</span>
        {Icon && (
          <span className={`sl-metric-icon sl-tone-${tone}`}>
            <Icon size={18} />
          </span>
        )}
      </div>
      <div className="sl-metric-value">{value}</div>
      {sub && <div className="sl-metric-sub">{sub}</div>}
    </Wrapper>
  );
};

/* -------------------------------------------------------------------------- */
/* Activity feed                                                              */
/* -------------------------------------------------------------------------- */
const ACTIVITY_META = {
  LEAD_CREATED: { label: 'Lead created', tone: 'blue' },
  LEAD_ASSIGNED: { label: 'Lead assigned', tone: 'blue' },
  LEAD_REASSIGNED: { label: 'Lead reassigned', tone: 'violet' },
  CALL: { label: 'Call', tone: 'green' },
  NOTE: { label: 'Note', tone: 'slate' },
  STATUS_CHANGED: { label: 'Status changed', tone: 'violet' },
  FOLLOWUP_CREATED: { label: 'Follow-up created', tone: 'amber' },
  FOLLOWUP_COMPLETED: { label: 'Follow-up completed', tone: 'green' },
  FOLLOWUP_UPDATED: { label: 'Follow-up updated', tone: 'amber' },
  FOLLOWUP_CANCELLED: { label: 'Follow-up cancelled', tone: 'red' },
  QUOTATION: { label: 'Quotation / proposal', tone: 'cyan' },
  TRIAL: { label: 'Trial scheduled', tone: 'amber' },
  WON: { label: 'Won', tone: 'green' },
  CONVERSION: { label: 'Converted', tone: 'green' },
  LOST: { label: 'Lost', tone: 'red' },
  LEAD_UPDATED: { label: 'Lead updated', tone: 'slate' },
  PAYMENT: { label: 'Payment', tone: 'green' },
  WHATSAPP: { label: 'WhatsApp', tone: 'green' },
  FIELD_VISIT: { label: 'Field visit', tone: 'blue' }
};

export const activityLabel = (type) =>
  ACTIVITY_META[String(type || '').toUpperCase()]?.label ||
  String(type || 'Activity')
    .toLowerCase()
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (ch) => ch.toUpperCase());

export const activityTone = (type) =>
  ACTIVITY_META[String(type || '').toUpperCase()]?.tone || 'slate';

export const ActivityList = ({ activities = [], emptyTitle = 'No activity yet' }) => {
  if (!activities.length) {
    return (
      <EmptyState
        icon={Activity}
        title={emptyTitle}
        hint="Calls, lead updates, notes and follow-ups will appear here."
      />
    );
  }
  return (
    <div className="sl-activity-list">
      {activities.map((item) => {
        const tone = activityTone(item.activity_type);
        const hasAudio = Boolean(item.recording_url);
        return (
          <div className="sl-activity-item" key={item.id || `${item.activity_type}-${item.created_at}`}>
            <span className={`sl-activity-dot sl-tone-bg-${tone}`} />
            <div className="sl-activity-body">
              <div className="sl-activity-head">
                <span className={`sl-activity-badge sl-tone-bg-${tone}`}>
                  {activityLabel(item.activity_type)}
                </span>
                {item.lead_name && (
                  <span className="sl-activity-lead">{item.lead_name}</span>
                )}
                <span className="sl-activity-time">{formatDateTime(item.created_at)}</span>
              </div>
              <p className="sl-activity-desc">{item.description || '-'}</p>
              <div className="sl-activity-meta">
                {item.employee_name && <span>By {item.employee_name}</span>}
                {item.old_status || item.new_status ? (
                  <span>
                    {item.old_status || '-'} {'\u2192'} {item.new_status || '-'}
                  </span>
                ) : null}
                {item.activity_type === 'CALL' && (
                  <span>
                    {item.call_status || 'Call'}
                    {item.duration_seconds ? ` \u00B7 ${formatDuration(item.duration_seconds)}` : ''}
                  </span>
                )}
                {item.assigned_to_name && <span>Assigned to {item.assigned_to_name}</span>}
                {item.followup_date && <span>Due {formatDateLabel(item.followup_date)}</span>}
              </div>
              {hasAudio && (
                <div className="sl-recording-inline">
                  <audio controls preload="none" src={item.recording_url} />
                  <a
                    href={item.recording_url}
                    target="_blank"
                    rel="noreferrer"
                    className="sl-link"
                  >
                    Open recording
                  </a>
                </div>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Follow-ups, calls, notes, leads                                            */
/* -------------------------------------------------------------------------- */
export const FollowupList = ({ items = [], emptyTitle = 'No follow-ups found', showOwner = false }) => {
  if (!items.length) {
    return <EmptyState icon={CalendarClock} title={emptyTitle} />;
  }
  return (
    <div className="sl-list-stack">
      {items.map((item) => {
        const effective = item.effective_status || item.status;
        return (
          <div
            className={`sl-followup-card ${statusTone(effective) === 'red' ? 'sl-followup-overdue' : ''}`}
            key={item.id}
          >
            <div className="sl-followup-main">
              <div className="sl-followup-title">
                <strong>{item.lead_name || 'Lead'}</strong>
                <span className="sl-muted">{item.lead_phone || ''}</span>
              </div>
              <div className="sl-followup-meta">
                <span>
                  <CalendarDays size={13} /> {formatDateLabel(item.followup_date)} at{' '}
                  {formatFollowupTime(item.followup_time)}
                </span>
                <span>{item.followup_type || 'CALL'}</span>
                {item.assigned_employee_name && (
                  <span>Assigned to {item.assigned_employee_name}</span>
                )}
                {showOwner && item.reminder_owner_name && (
                  <span>Reminder owner {item.reminder_owner_name}</span>
                )}
              </div>
              {item.notes && <p className="sl-followup-notes">{item.notes}</p>}
            </div>
            <div className="sl-followup-badges">
              {item.priority && <span className="sl-pill sl-pill-slate">{item.priority}</span>}
              <StatusPill status={effective} />
            </div>
          </div>
        );
      })}
    </div>
  );
};

export const CallsList = ({ calls = [], emptyTitle = 'No calls recorded' }) => {
  if (!calls.length) {
    return <EmptyState icon={PhoneCall} title={emptyTitle} />;
  }
  return (
    <div className="sl-list-stack">
      {calls.map((call) => (
        <div className="sl-call-card" key={call.id}>
          <div className="sl-call-main">
            <div className="sl-call-head">
              <strong>{call.lead_name || 'Direct call'}</strong>
              {call.lead_phone && <span className="sl-muted">{call.lead_phone}</span>}
              <StatusPill status={call.call_status || 'UNKNOWN'} />
            </div>
            <div className="sl-call-meta">
              <span>{call.call_direction || 'CALL'}</span>
              <span>Duration {formatDuration(call.duration_seconds)}</span>
              <span>{formatDateTime(call.started_at || call.created_at)}</span>
              {call.employee_name && <span>{call.employee_name}</span>}
            </div>
            {call.notes && <p className="sl-followup-notes">{call.notes}</p>}
          </div>
          <div className="sl-call-recording">
            {call.has_recording && call.recording_url ? (
              <>
                <audio controls preload="none" src={call.recording_url} />
                <a
                  href={call.recording_url}
                  target="_blank"
                  rel="noreferrer"
                  className="sl-link"
                >
                  Open recording
                </a>
              </>
            ) : (
              <span className="sl-recording-none">
                {call.recording_status || 'No recording available'}
              </span>
            )}
          </div>
        </div>
      ))}
    </div>
  );
};

export const NotesList = ({ notes = [], emptyTitle = 'No notes added' }) => {
  if (!notes.length) {
    return <EmptyState icon={FileText} title={emptyTitle} />;
  }
  return (
    <div className="sl-list-stack">
      {notes.map((note) => (
        <div className="sl-note-card" key={note.id}>
          <div className="sl-note-head">
            <strong>{note.lead_name || 'Lead'}</strong>
            <span className="sl-muted">{formatDateTime(note.created_at)}</span>
          </div>
          <p className="sl-note-body">{note.description || note.note}</p>
          {(note.employee_name || note.created_by_name) && (
            <div className="sl-note-meta">
              By {note.employee_name || note.created_by_name}
            </div>
          )}
        </div>
      ))}
    </div>
  );
};

export const LeadsTable = ({
  leads = [],
  showAssigned = true,
  onViewTimeline,
  emptyTitle = 'No leads found'
}) => {
  if (!leads.length) {
    return <EmptyState icon={Users} title={emptyTitle} />;
  }
  return (
    <div className="sl-table-wrap">
      <table className="sl-table">
        <thead>
          <tr>
            <th>Lead</th>
            <th>Status</th>
            <th>Source</th>
            {showAssigned && <th>Assigned to</th>}
            <th>Follow-up</th>
            <th>Updated</th>
            {onViewTimeline && <th>Action</th>}
          </tr>
        </thead>
        <tbody>
          {leads.map((lead) => (
            <tr key={lead.id}>
              <td>
                <div className="sl-table-primary">{lead.name || lead.lead_name}</div>
                <div className="sl-table-secondary">
                  {lead.phone || '-'}
                  {lead.email ? ` \u00B7 ${lead.email}` : ''}
                </div>
              </td>
              <td>
                <StatusPill status={lead.status || lead.lead_status} />
              </td>
              <td>{lead.source || '-'}</td>
              {showAssigned && (
                <td>{lead.assigned_employee_name || lead.assigned_to_name || '-'}</td>
              )}
              <td>
                {lead.followup_date ? formatDateLabel(lead.followup_date) : '-'}
              </td>
              <td>{formatDateTime(lead.updated_at || lead.created_at)}</td>
              {onViewTimeline && (
                <td>
                  <button
                    type="button"
                    className="sl-btn sl-btn-outline sl-btn-sm"
                    onClick={() => onViewTimeline(lead)}
                  >
                    Timeline
                  </button>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Employee detail view (My Team + Hierarchy)                                 */
/* -------------------------------------------------------------------------- */
const DETAIL_TABS = [
  { key: 'performance', label: 'Performance' },
  { key: 'leads', label: 'Leads' },
  { key: 'calls', label: 'Calls & Recordings' },
  { key: 'notes', label: 'Notes' },
  { key: 'followups', label: 'Follow-ups' },
  { key: 'timeline', label: 'Activity Timeline' }
];

export const EmployeeDetailView = ({ data, backTo, backLabel = 'Back' }) => {
  const [activeTab, setActiveTab] = useState('performance');
  const employeeId = data?.employee?.employee_id || data?.employee?.id;
  useEffect(() => {
    setActiveTab('performance');
  }, [employeeId]);

  if (!data) return null;
  const employee = data.employee || {};
  const metrics = data.metrics || data.performance || {};
  const leads = data.leads || [];
  const calls = data.calls || [];
  const notes = data.notes || [];
  const followups = data.followups || [];
  const timeline = data.timeline || data.activities || [];

  const tabCounts = {
    leads: data.leads_total ?? leads.length,
    calls: data.calls_total ?? calls.length,
    notes: notes.length,
    followups: data.followups_total ?? followups.length,
    timeline: data.timeline_total ?? timeline.length
  };

  return (
    <div className="sl-detail">
      <div className="sl-detail-header sl-card">
        <div className="sl-detail-head-left">
          {backTo && (
            <Link to={backTo} className="sl-btn sl-btn-ghost sl-btn-sm">
              <ArrowLeft size={14} /> {backLabel}
            </Link>
          )}
          <div className="sl-avatar sl-avatar-lg">{initialsFor(employee.name)}</div>
          <div>
            <div className="sl-detail-name-row">
              <h2>{employee.name || 'Employee'}</h2>
              <StatusPill status={employee.status || 'ACTIVE'} />
            </div>
            <div className="sl-detail-sub">
              {employee.designation || roleLabel(employee.role)} ({employee.role_label || roleLabel(employee.role)})
              {employee.employee_code ? ` \u00B7 ${employee.employee_code}` : ''}
            </div>
            <div className="sl-detail-contact">
              {employee.phone && (
                <span>
                  <Phone size={13} /> {employee.phone}
                </span>
              )}
              {employee.email && (
                <span>
                  <Mail size={13} /> {employee.email}
                </span>
              )}
              {employee.manager_name && <span>Reports to {employee.manager_name}</span>}
            </div>
          </div>
        </div>
        {data.period?.label && (
          <span className="sl-period-pill">{data.period.label}</span>
        )}
      </div>

      <div className="sl-tabs" role="tablist" aria-label="Employee detail sections">
        {DETAIL_TABS.map((tab) => (
          <button
            key={tab.key}
            type="button"
            role="tab"
            aria-selected={activeTab === tab.key}
            className={`sl-tab ${activeTab === tab.key ? 'active' : ''}`}
            onClick={() => setActiveTab(tab.key)}
          >
            {tab.label}
            {tabCounts[tab.key] !== undefined && (
              <span className="sl-tab-count">{formatNumber(tabCounts[tab.key])}</span>
            )}
          </button>
        ))}
      </div>

      {activeTab === 'performance' && (
        <div className="sl-section-stack">
          <div className="sl-metric-grid sl-metric-grid-4">
            <MetricCard
              label="Assigned Leads"
              value={formatNumber(metrics.total_leads ?? metrics.assigned_leads)}
              sub={`Contacted ${formatNumber(metrics.contacted_leads)} \u00B7 Interested ${formatNumber(metrics.interested_leads)}`}
              icon={Users}
              tone="blue"
            />
            <MetricCard
              label="Completed Calls"
              value={formatNumber(metrics.connected_calls ?? metrics.completed_calls)}
              sub={`Total ${formatNumber(metrics.total_calls)} \u00B7 Missed ${formatNumber(metrics.missed_calls)}`}
              icon={PhoneCall}
              tone="green"
            />
            <MetricCard
              label="Pending Follow-ups"
              value={formatNumber(metrics.pending_followups)}
              sub={`Overdue ${formatNumber(metrics.overdue_followups)} \u00B7 Today ${formatNumber(metrics.today_followups)}`}
              icon={CalendarClock}
              tone="amber"
            />
            <MetricCard
              label="Won / Lost"
              value={`${formatNumber(metrics.won_leads)} / ${formatNumber(metrics.lost_leads)}`}
              sub={`Conversion ${formatPercent(metrics.conversion_rate)}`}
              icon={Award}
              tone="violet"
            />
            <MetricCard
              label="Revenue"
              value={formatCurrency(metrics.revenue)}
              sub={`Collected ${formatCurrency(metrics.collected_revenue)}`}
              icon={TrendingUp}
              tone="green"
            />
            <MetricCard
              label="Sales Target"
              value={formatCurrency(metrics.target_amount)}
              sub={`Remaining ${formatCurrency(metrics.remaining_target)}`}
              icon={Target}
              tone="blue"
            />
            <MetricCard
              label="Achievement"
              value={formatPercent(metrics.achievement_percentage ?? metrics.sales_achievement)}
              sub="Revenue against assigned target"
              icon={Award}
              tone="cyan"
            />
            <MetricCard
              label="Connected Duration"
              value={formatDuration(metrics.connected_call_duration_seconds)}
              sub={`New leads ${formatNumber(metrics.new_leads)}`}
              icon={Clock}
              tone="slate"
            />
          </div>
          <div className="sl-card">
            <div className="sl-card-head">
              <h3>Recent Activity</h3>
              <span className="sl-muted">{formatNumber(timeline.length)} events</span>
            </div>
            <ActivityList
              activities={timeline.slice(0, 8)}
              emptyTitle="No recent activity for this employee"
            />
          </div>
        </div>
      )}

      {activeTab === 'leads' && (
        <div className="sl-card">
          <div className="sl-card-head">
            <h3>Customer Leads</h3>
            <span className="sl-muted">{formatNumber(data.leads_total ?? leads.length)} leads</span>
          </div>
          <LeadsTable leads={leads} showAssigned={false} emptyTitle="No leads assigned" />
        </div>
      )}

      {activeTab === 'calls' && (
        <div className="sl-card">
          <div className="sl-card-head">
            <h3>Calls & Recordings</h3>
            <span className="sl-muted">{formatNumber(data.calls_total ?? calls.length)} calls</span>
          </div>
          <CallsList calls={calls} emptyTitle="No calls recorded" />
        </div>
      )}

      {activeTab === 'notes' && (
        <div className="sl-card">
          <div className="sl-card-head">
            <h3>Notes</h3>
            <span className="sl-muted">{formatNumber(notes.length)} notes</span>
          </div>
          <NotesList notes={notes} emptyTitle="No notes added" />
        </div>
      )}

      {activeTab === 'followups' && (
        <div className="sl-card">
          <div className="sl-card-head">
            <h3>Follow-ups</h3>
            <span className="sl-muted">{formatNumber(followups.length)} records</span>
          </div>
          <FollowupList items={followups} emptyTitle="No follow-ups assigned" />
        </div>
      )}

      {activeTab === 'timeline' && (
        <div className="sl-card">
          <div className="sl-card-head">
            <h3>Activity Timeline</h3>
            <span className="sl-muted">{formatNumber(timeline.length)} events</span>
          </div>
          <ActivityList activities={timeline} emptyTitle="No activity recorded" />
        </div>
      )}
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Small shared filters                                                       */
/* -------------------------------------------------------------------------- */
export const SearchInput = ({ value, onChange, placeholder = 'Search...' }) => (
  <div className="sl-search-box">
    <Search size={15} />
    <input
      type="search"
      value={value}
      placeholder={placeholder}
      onChange={(e) => onChange(e.target.value)}
    />
  </div>
);

export const SelectField = ({ label, value, onChange, options, includeAll = true, allLabel = 'All' }) => (
  <div className="sl-filter-field">
    {label && <label>{label}</label>}
    <select value={value} onChange={(e) => onChange(e.target.value)}>
      {includeAll && <option value="">{allLabel}</option>}
      {options.map((opt) => (
        <option key={String(opt.value)} value={opt.value}>
          {opt.label}
        </option>
      ))}
    </select>
  </div>
);

export { ACTIVITY_TYPE_OPTIONS, LEAD_STATUS_OPTIONS };
