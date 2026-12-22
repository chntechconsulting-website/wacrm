import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  LifeBuoy,
  Clock,
  CheckCircle,
  AlertCircle,
  PhoneCall,
  Users,
  ArrowUpRight,
  Layers,
  Calendar,
  CalendarClock,
  MessageCircle,
  Award,
  Eye,
  X,
  Package,
  Building2,
  Phone,
  Mail,
  UserCheck,
  Check,
  RotateCcw,
  XCircle
} from 'lucide-react';
import API from '../../services/api';
import { formatDateDDMMYYYY, formatTime12Hour } from '../../utils/dateUtils';
import PingoEmptyState from '../../components/Common/PingoEmptyState';
import CustomerPurchaseDetails from '../../components/Support/CustomerPurchaseDetails';
import BackupCustomersPanel from '../../components/Support/BackupCustomersPanel';
import CallFollowupModal from '../../components/Followups/CallFollowupModal';

const localToday = () => {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 10);
};

const SupportFollowupItem = ({
  item,
  overdue = false,
  busy = false,
  onOpen,
  onComplete,
  onCancel,
  onReschedule,
}) => {
  const type = String(item.followup_type || item.type || 'CALL').toUpperCase();
  const isWhatsApp = type === 'WHATSAPP';
  return (
    <div className={`dashboard-followup-item ${overdue ? 'overdue' : ''}`}>
      <div
        className="dashboard-followup-item-main"
        onClick={onOpen}
        role="button"
        tabIndex={0}
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            onOpen?.();
          }
        }}
        title={item.lead_name ? `View ${item.lead_name}` : 'View follow-up'}
        style={{ cursor: onOpen ? 'pointer' : 'default', flex: 1 }}
      >
        <div className="dashboard-followup-item-icon">
          {isWhatsApp ? <MessageCircle size={16} /> : <PhoneCall size={16} />}
        </div>
        <div style={{ minWidth: 0 }}>
          <div className="dashboard-followup-item-title">{item.lead_name || 'Customer'}</div>
          <div className="dashboard-followup-item-notes">
            {item.notes || `${type.charAt(0)}${type.slice(1).toLowerCase()} follow-up`}
          </div>
        </div>
      </div>
      <div className="dashboard-followup-item-side">
        <span className="dashboard-followup-item-when">
          {item.followup_date
            ? `${formatDateDDMMYYYY(item.followup_date)} ${formatTime12Hour(item.followup_time)}`
            : '-'}
        </span>
        <span className={`ci-pill priority-${String(item.priority || 'MEDIUM').toLowerCase()}`}>
          {item.priority || 'Medium'}
        </span>
        <div className="dashboard-followup-actions" onClick={(event) => event.stopPropagation()}>
          <button
            type="button"
            className="ci-mini-btn success"
            disabled={busy}
            onClick={() => onComplete(item)}
            title="Mark completed"
            aria-label="Mark follow-up completed"
          >
            <Check size={12} /> <span>Done</span>
          </button>
          <button
            type="button"
            className="ci-mini-btn"
            disabled={busy}
            onClick={() => onReschedule(item)}
            title="Reschedule"
            aria-label="Reschedule follow-up"
          >
            <RotateCcw size={12} /> <span>Reschedule</span>
          </button>
          <button
            type="button"
            className="ci-mini-btn danger"
            disabled={busy}
            onClick={() => onCancel(item)}
            title="Cancel follow-up"
            aria-label="Cancel follow-up"
          >
            <XCircle size={12} /> <span>Cancel</span>
          </button>
        </div>
      </div>
    </div>
  );
};

const SupportDashboard = ({ data, onFollowupChanged }) => {
  const navigate = useNavigate();
  const support = data || {};
  const [selectedCustomerTicket, setSelectedCustomerTicket] = useState(null);
  const [followupBusyId, setFollowupBusyId] = useState(null);
  const [rescheduleFollowup, setRescheduleFollowup] = useState(null);

  const totalTickets = support.total_tickets ?? 0;
  const openTickets = support.open_tickets ?? 0;
  const resolvedTickets = support.resolved_tickets ?? 0;
  const pendingTickets = support.pending_tickets ?? 0;
  const customerFollowups = support.customer_followups ?? 0;
  const averageResolution = support.average_resolution_display || '—';
  const statusBreakdown = support.status_breakdown || [];
  const agentWorkload = support.agent_workload || [];
  const recentTickets = support.recent_tickets || [];
  // Creator-only reminder queue. The Support monitoring lists remain
  // team/department scoped on the backend.
  const upcomingFollowups = Array.isArray(support.reminder_upcoming_followups)
    ? support.reminder_upcoming_followups
    : Array.isArray(support.upcoming_followups)
    ? support.upcoming_followups
    : [];
  const overdueFollowups = Array.isArray(support.reminder_overdue_followups)
    ? support.reminder_overdue_followups
    : Array.isArray(support.overdue_followups)
    ? support.overdue_followups
    : [];
  const followupSummary = support.reminder_followup_summary || support.followup_summary || {};
  const todayIso = localToday();
  const reminderTodayItems = Array.isArray(support.reminder_today_followup_items)
    ? support.reminder_today_followup_items
    : null;
  const todayFollowupItems =
    reminderTodayItems && reminderTodayItems.length > 0
      ? reminderTodayItems
      : upcomingFollowups.filter(
          (item) => String(item.followup_date || '').slice(0, 10) === todayIso
        );
  const todayFollowupCount =
    Number(followupSummary.today ?? support.today_followups ?? todayFollowupItems.length) || 0;
  const overdueFollowupCount =
    Number(followupSummary.overdue ?? support.overdue_follow_ups ?? overdueFollowups.length) || 0;
  const upcomingFollowupCount =
    Number(followupSummary.upcoming ?? upcomingFollowups.length) || 0;
  const laterFollowupCount = Math.max(upcomingFollowupCount - todayFollowupCount, 0);
  const laterFollowups = upcomingFollowups.filter(
    (item) => String(item.followup_date || '').slice(0, 10) > todayIso
  );
  const hasFollowupWork =
    overdueFollowups.length > 0 || todayFollowupItems.length > 0 || laterFollowups.length > 0;

  const notifyFollowupChanged = () => {
    if (onFollowupChanged) {
      onFollowupChanged();
    } else {
      window.dispatchEvent(new Event('followupReminderRefresh'));
    }
  };

  const handleCompleteFollowup = async (item) => {
    if (!window.confirm(`Mark this ${item.followup_type || 'call'} follow-up as completed?`)) return;
    setFollowupBusyId(item.id);
    try {
      await API.post(`/followups/${item.id}/complete`);
      notifyFollowupChanged();
    } catch (err) {
      window.alert(err.response?.data?.detail || 'Could not complete the follow-up.');
    } finally {
      setFollowupBusyId(null);
    }
  };

  const handleCancelFollowup = async (item) => {
    const reason = window.prompt('Why is this follow-up being cancelled? (optional)');
    if (reason === null) return;
    setFollowupBusyId(item.id);
    try {
      await API.post(`/followups/${item.id}/cancel`, { reason });
      notifyFollowupChanged();
    } catch (err) {
      window.alert(err.response?.data?.detail || 'Could not cancel the follow-up.');
    } finally {
      setFollowupBusyId(null);
    }
  };

  const openFollowupLead = (item) => {
    navigate(item.lead_id ? `/leads?openLeadId=${item.lead_id}` : '/communication/followups');
  };

  const completionRate = totalTickets > 0
    ? Math.round((resolvedTickets / totalTickets) * 100)
    : 0;

  const kpis = [
    {
      key: 'total',
      label: 'Total Support Tickets',
      value: totalTickets,
      subtext: 'All tickets in your scope',
      icon: LifeBuoy,
      color: '#2563eb',
      bg: 'rgba(37, 99, 235, 0.12)',
      onClick: () => navigate('/support'),
    },
    {
      key: 'open',
      label: 'Open Tickets',
      value: openTickets,
      subtext: 'Onboarding, training or issues',
      icon: Clock,
      color: '#8b5cf6',
      bg: 'rgba(139, 92, 246, 0.12)',
      onClick: () => navigate('/support'),
    },
    {
      key: 'resolved',
      label: 'Resolved Tickets',
      value: resolvedTickets,
      subtext: 'Support lifecycle resolved',
      icon: CheckCircle,
      color: '#16a34a',
      bg: 'rgba(22, 163, 74, 0.12)',
      onClick: () => navigate('/support?status=RESOLVED'),
    },
    {
      key: 'pending',
      label: 'Pending Tickets',
      value: pendingTickets,
      subtext: 'Awaiting first contact',
      icon: AlertCircle,
      color: '#f59e0b',
      bg: 'rgba(245, 158, 11, 0.12)',
      onClick: () => navigate('/support?status=NEW'),
    },
    {
      key: 'followups',
      label: 'Customer Follow-ups',
      value: customerFollowups,
      subtext: customerFollowups > 0
        ? `${overdueFollowupCount} overdue · ${todayFollowupCount} due today`
        : 'Pending customer follow-ups',
      icon: PhoneCall,
      color: '#0ea5e9',
      bg: 'rgba(14, 165, 233, 0.12)',
      onClick: () => navigate('/communication/followups'),
    },
    {
      key: 'resolution',
      label: 'Average Resolution Time',
      value: averageResolution,
      subtext: 'Completed tickets only',
      icon: Award,
      color: '#db2777',
      bg: 'rgba(219, 39, 119, 0.12)',
      onClick: null,
    },
  ];

  // Canonical Support statuses; legacy values are normalised only for display
  // so historical rows remain readable without changing stored data.
  const getStatusStyle = (status) => {
    const key = String(status || 'NEW').toUpperCase().replace(/[\s-]/g, '_');
    const normalized =
      {
        PENDING_ONBOARDING: 'NEW',
        PENDING_CONTACT: 'NEW',
        CONTACTED: 'ONBOARDING',
        ONBOARDING_IN_PROGRESS: 'ONBOARDING',
        IN_PROGRESS: 'ONBOARDING',
        IN_TRAINING: 'TRAINING',
        LIVE: 'ACTIVE',
        COMPLETED: 'RESOLVED',
        COMPLETE: 'RESOLVED',
        DONE: 'RESOLVED',
      }[key] || key;

    if (normalized === 'RESOLVED' || normalized === 'ACTIVE') {
      return { backgroundColor: '#dcfce7', color: '#15803d' };
    }
    if (normalized === 'ISSUE_RAISED') {
      return { backgroundColor: '#fee2e2', color: '#b91c1c' };
    }
    if (normalized === 'ONBOARDING') {
      return { backgroundColor: '#dbeafe', color: '#1d4ed8' };
    }
    if (normalized === 'TRAINING') {
      return { backgroundColor: '#e0e7ff', color: '#4338ca' };
    }
    if (
      normalized === 'INSTALLATION_PENDING' ||
      normalized === 'INSTALLATION_COMPLETED'
    ) {
      return { backgroundColor: '#ede9fe', color: '#6d28d9' };
    }
    return { backgroundColor: '#fef3c7', color: '#b45309' };
  };

  return (
    <div>
      {/* SUPPORT KPI CARDS */}
      <div className="dashboard-kpi-grid">
        {kpis.map((kpi) => {
          const Icon = kpi.icon;
          const isClickable = typeof kpi.onClick === 'function';
          return (
            <div
              key={kpi.key}
              className="stat-card"
              onClick={kpi.onClick || undefined}
              role={isClickable ? 'button' : undefined}
              tabIndex={isClickable ? 0 : undefined}
              onKeyDown={isClickable ? (event) => {
                if (event.key === 'Enter' || event.key === ' ') {
                  event.preventDefault();
                  kpi.onClick();
                }
              } : undefined}
              style={{
                padding: '18px 20px',
                borderRadius: '16px',
                cursor: isClickable ? 'pointer' : 'default',
                transition: 'all 0.2s ease',
              }}
              title={isClickable ? kpi.subtext : undefined}
            >
              <div style={{
                width: '46px',
                height: '46px',
                borderRadius: '14px',
                backgroundColor: kpi.bg,
                color: kpi.color,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0,
              }}>
                <Icon size={22} />
              </div>
              <div>
                <div style={{ fontSize: '0.78rem', color: '#64748b', fontWeight: '600' }}>
                  {kpi.label}
                </div>
                <div style={{ fontSize: '1.5rem', fontWeight: '800', color: '#0f172a', lineHeight: '1.2' }}>
                  {typeof kpi.value === 'number' ? kpi.value.toLocaleString() : kpi.value}
                </div>
                <div style={{ fontSize: '0.72rem', color: '#94a3b8', marginTop: '2px', fontWeight: '500' }}>
                  {kpi.subtext}
                </div>
              </div>
            </div>
          );
        })}
      </div>

      {/* TEMPORARY LEAVE COVERAGE (READ-ONLY OWNERSHIP + AUTHORIZED SUPPORT HISTORY) */}
      <div style={{ marginTop: '20px' }}>
        <BackupCustomersPanel compact />
      </div>

      {/* SUPPORT VISUALS */}
      <div className="dashboard-charts-grid">
        {/* Ticket status breakdown */}
        <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '18px' }}>
            <h3 style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Layers size={20} style={{ color: '#2563eb' }} />
              <span>Ticket Status Breakdown</span>
            </h3>
            <span style={{ fontSize: '0.74rem', fontWeight: '700', color: '#475569', backgroundColor: '#f1f5f9', borderRadius: '9999px', padding: '4px 10px' }}>
              {totalTickets} total
            </span>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', flex: 1, justifyContent: 'center' }}>
            {totalTickets === 0 ? (
              <PingoEmptyState
                pose="playful"
                height={90}
                compact={true}
                title="No Support Tickets Yet"
                description="New onboarding tickets will appear here automatically."
              />
            ) : (
              statusBreakdown.map((item) => (
                <div key={item.status}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <span style={{ width: '9px', height: '9px', borderRadius: '50%', backgroundColor: item.color, flexShrink: 0 }} />
                      <span style={{ fontSize: '0.82rem', fontWeight: '700', color: '#334155' }}>{item.label}</span>
                    </div>
                    <span style={{ fontSize: '0.8rem', fontWeight: '700', color: '#0f172a' }}>
                      {item.count}
                      <span style={{ color: '#94a3b8', fontWeight: '500' }}> ({item.percentage}%)</span>
                    </span>
                  </div>
                  <div style={{ width: '100%', height: '8px', backgroundColor: '#f1f5f9', borderRadius: '9999px', overflow: 'hidden' }}>
                    <div style={{
                      width: `${Math.min(100, Math.max(0, item.percentage))}%`,
                      height: '100%',
                      backgroundColor: item.color,
                      borderRadius: '9999px',
                      transition: 'width 0.4s ease',
                    }} />
                  </div>
                </div>
              ))
            )}
          </div>
        </div>

        {/* Agent workload */}
        <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '18px' }}>
            <h3 style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Users size={20} style={{ color: '#10b981' }} />
              <span>Agent Workload</span>
            </h3>
            <button
              type="button"
              onClick={() => navigate('/support')}
              style={{ border: 'none', background: 'transparent', color: '#2563eb', fontSize: '0.78rem', fontWeight: '700', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: '4px' }}
            >
              View Queue <ArrowUpRight size={14} />
            </button>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', flex: 1 }}>
            {agentWorkload.length === 0 ? (
              <PingoEmptyState
                pose="playful"
                height={90}
                compact={true}
                title="No Agent Assignments"
                description="Tickets assigned to support agents will show here."
              />
            ) : (
              agentWorkload.map((agent, index) => (
                <div
                  key={`${agent.name}-${index}`}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: '12px',
                    padding: '10px 12px',
                    backgroundColor: '#f8fafc',
                    borderRadius: '12px',
                    border: '1px solid #e2e8f0',
                  }}
                >
                  <div style={{
                    width: '34px',
                    height: '34px',
                    borderRadius: '50%',
                    backgroundColor: '#dbeafe',
                    color: '#1d4ed8',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    fontSize: '0.8rem',
                    fontWeight: '800',
                    flexShrink: 0,
                  }}>
                    {(agent.name || 'U')[0].toUpperCase()}
                  </div>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                      <span style={{ fontSize: '0.82rem', fontWeight: '700', color: '#334155', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                        {agent.name}
                      </span>
                      <span style={{ fontSize: '0.78rem', fontWeight: '700', color: '#0f172a', flexShrink: 0 }}>
                        {agent.count}
                      </span>
                    </div>
                    <div style={{ width: '100%', height: '5px', backgroundColor: '#e2e8f0', borderRadius: '9999px', overflow: 'hidden', marginTop: '5px' }}>
                      <div style={{
                        width: `${Math.min(100, Math.max(0, agent.percentage))}%`,
                        height: '100%',
                        backgroundColor: '#3b82f6',
                        borderRadius: '9999px',
                      }} />
                    </div>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>

        {/* Resolution performance */}
        <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
            <h3 style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Clock size={20} style={{ color: '#db2777' }} />
              <span>Resolution Performance</span>
            </h3>
          </div>

          <div style={{ textAlign: 'center', padding: '10px 0 18px' }}>
            <div style={{ fontSize: '2.2rem', fontWeight: '800', color: '#be185d', lineHeight: 1.1 }}>
              {averageResolution}
            </div>
            <div style={{ fontSize: '0.78rem', color: '#64748b', fontWeight: '600', marginTop: '5px' }}>
              Average Resolution Time
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: '10px', marginBottom: '14px' }}>
            <div style={{ padding: '10px 12px', backgroundColor: '#f0fdf4', borderRadius: '10px', border: '1px solid #dcfce7' }}>
              <div style={{ fontSize: '0.7rem', color: '#64748b', fontWeight: '700', textTransform: 'uppercase' }}>Resolved</div>
              <div style={{ fontSize: '1.15rem', fontWeight: '800', color: '#15803d' }}>{resolvedTickets}</div>
            </div>
            <div style={{ padding: '10px 12px', backgroundColor: '#fff7ed', borderRadius: '10px', border: '1px solid #ffedd5' }}>
              <div style={{ fontSize: '0.7rem', color: '#64748b', fontWeight: '700', textTransform: 'uppercase' }}>Open Load</div>
              <div style={{ fontSize: '1.15rem', fontWeight: '800', color: '#c2410c' }}>{openTickets + pendingTickets}</div>
            </div>
          </div>

          <div style={{ marginTop: 'auto' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
              <span style={{ fontSize: '0.78rem', fontWeight: '700', color: '#475569' }}>Completion Rate</span>
              <span style={{ fontSize: '0.8rem', fontWeight: '800', color: completionRate >= 100 ? '#16a34a' : '#2563eb' }}>
                {completionRate}%
              </span>
            </div>
            <div style={{ width: '100%', height: '8px', backgroundColor: '#e2e8f0', borderRadius: '9999px', overflow: 'hidden' }}>
              <div style={{
                width: `${Math.min(100, completionRate)}%`,
                height: '100%',
                background: completionRate >= 100 ? '#16a34a' : 'linear-gradient(90deg, #2563eb, #3b82f6)',
                borderRadius: '9999px',
                transition: 'width 0.5s ease',
              }} />
            </div>
          </div>
        </div>
      </div>

      {/* RECENT TICKETS & FOLLOW-UPS */}
      <div className="dashboard-tables-grid">
        <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column', height: '100%' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
            <h3 style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
              <LifeBuoy size={20} style={{ color: '#2563eb' }} /> Recent Support Tickets
            </h3>
            <button
              type="button"
              onClick={() => navigate('/support')}
              style={{ border: 'none', background: 'transparent', color: '#2563eb', fontSize: '0.82rem', fontWeight: '700', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: '4px' }}
            >
              View All <ArrowUpRight size={15} />
            </button>
          </div>

          <div className="table-responsive" style={{ flex: 1 }}>
            <table className="custom-table" style={{ width: '100%', fontSize: '0.82rem' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid #e2e8f0', textAlign: 'left' }}>
                  <th style={{ padding: '8px 10px' }}>#</th>
                  <th style={{ padding: '8px 10px' }}>Customer</th>
                  <th style={{ padding: '8px 10px' }}>Product / Service</th>
                  <th style={{ padding: '8px 10px' }}>Status</th>
                  <th style={{ padding: '8px 10px' }}>Assigned Agent</th>
                  <th style={{ padding: '8px 10px' }}>Created</th>
                  <th style={{ padding: '8px 10px', textAlign: 'right' }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {recentTickets.length === 0 ? (
                  <tr>
                    <td colSpan="7" className="text-center py-4 text-muted">No support tickets found.</td>
                  </tr>
                ) : (
                  recentTickets.map((ticket, index) => (
                    <tr
                      key={ticket.id}
                      style={{ borderBottom: '1px solid #f1f5f9', cursor: 'pointer', transition: 'background-color 0.15s ease' }}
                      onClick={() => setSelectedCustomerTicket(ticket)}
                      onMouseEnter={(event) => { event.currentTarget.style.backgroundColor = '#f8fafc'; }}
                      onMouseLeave={(event) => { event.currentTarget.style.backgroundColor = 'transparent'; }}
                      title={`View customer profile & purchase details for #${ticket.id}`}
                    >
                      <td style={{ padding: '10px' }}>{index + 1}</td>
                      <td style={{ padding: '10px' }}>
                        <div style={{ fontWeight: '700', color: '#1e40af' }}>{ticket.customer_name || 'Customer'}</div>
                        <div style={{ fontSize: '0.72rem', color: '#94a3b8' }}>{ticket.company_name || ticket.phone || '-'}</div>
                      </td>
                      <td style={{ padding: '10px', color: '#475569' }}>{ticket.product_service || '-'}</td>
                      <td style={{ padding: '10px' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                          <span style={{
                            padding: '3px 9px',
                            borderRadius: '10px',
                            fontSize: '0.72rem',
                            fontWeight: '700',
                            ...getStatusStyle(ticket.support_status || ticket.onboarding_status),
                          }}>
                            {ticket.status_label ||
                              ticket.support_status ||
                              ticket.onboarding_status ||
                              'New'}
                          </span>
                          {ticket.is_trial_expired && (
                            <span style={{
                              padding: '2px 7px',
                              borderRadius: '10px',
                              backgroundColor: '#fee2e2',
                              color: '#b91c1c',
                              border: '1px solid #fca5a5',
                              fontWeight: '800',
                              fontSize: '0.68rem',
                              letterSpacing: '0.03em',
                              textTransform: 'uppercase'
                            }}>
                              Expired
                            </span>
                          )}
                        </div>
                      </td>
                      <td style={{ padding: '10px', color: '#475569' }}>{ticket.assigned_agent_name || 'Unassigned'}</td>
                      <td style={{ padding: '10px', color: '#64748b' }}>{formatDateDDMMYYYY(ticket.created_at)}</td>
                      <td style={{ padding: '10px', textAlign: 'right' }}>
                        <button
                          type="button"
                          className="btn btn-outline"
                          style={{ padding: '4px 8px', fontSize: '0.74rem', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                          onClick={(e) => {
                            e.stopPropagation();
                            setSelectedCustomerTicket(ticket);
                          }}
                          title="View customer profile & purchase details"
                        >
                          <Eye size={12} /> Profile
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column', height: '100%' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
            <h3 style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Calendar size={20} style={{ color: '#f59e0b' }} /> Customer Follow-ups
            </h3>
            <button
              type="button"
              onClick={() => navigate('/communication/followups')}
              style={{ border: 'none', background: 'transparent', color: '#2563eb', fontSize: '0.82rem', fontWeight: '700', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: '4px' }}
            >
              View All <ArrowUpRight size={15} />
            </button>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', flex: 1, minHeight: 0 }}>
            <div className="dashboard-followup-summary">
              <div className="dashboard-followup-stat overdue">
                <CalendarClock size={15} />
                <div>
                  <div className="stat-value">{overdueFollowupCount.toLocaleString()}</div>
                  <div className="stat-label">Overdue</div>
                </div>
              </div>
              <div className="dashboard-followup-stat today">
                <Clock size={15} />
                <div>
                  <div className="stat-value">{todayFollowupCount.toLocaleString()}</div>
                  <div className="stat-label">Due Today</div>
                </div>
              </div>
              <div className="dashboard-followup-stat upcoming">
                <Calendar size={15} />
                <div>
                  <div className="stat-value">{laterFollowupCount.toLocaleString()}</div>
                  <div className="stat-label">Upcoming</div>
                </div>
              </div>
            </div>

            {!hasFollowupWork ? (
              <PingoEmptyState
                pose="playful"
                height={85}
                compact={true}
                title="No Pending Follow-ups"
                description="Your support follow-up queue is clear right now."
              />
            ) : (
              <>
                {overdueFollowups.length > 0 && (
                  <>
                    <div className="dashboard-followup-group-title overdue">
                      <span>Overdue</span>
                      <span>{overdueFollowupCount}</span>
                    </div>
                    {overdueFollowups.slice(0, 4).map((item) => (
                      <SupportFollowupItem
                        key={item.id}
                        item={item}
                        overdue
                        busy={followupBusyId === item.id}
                        onOpen={() => openFollowupLead(item)}
                        onComplete={handleCompleteFollowup}
                        onCancel={handleCancelFollowup}
                        onReschedule={setRescheduleFollowup}
                      />
                    ))}
                  </>
                )}

                {todayFollowupItems.length > 0 && (
                  <>
                    <div className="dashboard-followup-group-title">
                      <span>Due Today</span>
                      <span>{todayFollowupCount}</span>
                    </div>
                    {todayFollowupItems.slice(0, 4).map((item) => (
                      <SupportFollowupItem
                        key={item.id}
                        item={item}
                        busy={followupBusyId === item.id}
                        onOpen={() => openFollowupLead(item)}
                        onComplete={handleCompleteFollowup}
                        onCancel={handleCancelFollowup}
                        onReschedule={setRescheduleFollowup}
                      />
                    ))}
                  </>
                )}

                {laterFollowups.length > 0 && (
                  <>
                    <div className="dashboard-followup-group-title">
                      <span>Upcoming</span>
                      <span>{laterFollowupCount}</span>
                    </div>
                    {laterFollowups.slice(0, 5).map((item) => (
                      <SupportFollowupItem
                        key={item.id}
                        item={item}
                        busy={followupBusyId === item.id}
                        onOpen={() => openFollowupLead(item)}
                        onComplete={handleCompleteFollowup}
                        onCancel={handleCancelFollowup}
                        onReschedule={setRescheduleFollowup}
                      />
                    ))}
                  </>
                )}

                {(overdueFollowupCount > overdueFollowups.slice(0, 4).length ||
                  todayFollowupCount > todayFollowupItems.slice(0, 4).length ||
                  laterFollowupCount > laterFollowups.slice(0, 5).length) && (
                  <button
                    type="button"
                    className="ci-link-btn"
                    onClick={() => navigate('/communication/followups')}
                    style={{ alignSelf: 'flex-start', marginTop: '2px' }}
                  >
                    View all follow-ups
                  </button>
                )}
              </>
            )}
          </div>
        </div>
      </div>

      {/* SUPPORT CUSTOMER PROFILE & PURCHASE DETAILS MODAL */}
      {selectedCustomerTicket && (
        <div
          className="modal-backdrop"
          onClick={() => setSelectedCustomerTicket(null)}
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            backgroundColor: 'rgba(15, 23, 42, 0.55)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 1000,
            padding: '20px',
          }}
        >
          <div
            className="modal-content"
            onClick={(e) => e.stopPropagation()}
            style={{
              backgroundColor: '#ffffff',
              borderRadius: '16px',
              width: '100%',
              maxWidth: '840px',
              maxHeight: '90vh',
              padding: '24px',
              overflowY: 'auto',
              boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.1), 0 8px 10px -6px rgba(0, 0, 0, 0.1)',
              border: '1px solid #e2e8f0',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '18px', paddingBottom: '12px', borderBottom: '1px solid #e2e8f0' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                <div style={{
                  width: '38px',
                  height: '38px',
                  borderRadius: '10px',
                  backgroundColor: 'rgba(37, 99, 235, 0.12)',
                  color: '#2563eb',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                }}>
                  <Package size={20} />
                </div>
                <div>
                  <h3 style={{ fontSize: '1.15rem', fontWeight: 800, margin: 0, color: '#0f172a' }}>
                    Support Customer Profile #{selectedCustomerTicket.id}
                  </h3>
                  <div style={{ fontSize: '0.78rem', color: '#64748b', marginTop: '2px' }}>
                    {selectedCustomerTicket.customer_name} {selectedCustomerTicket.company_name ? `• ${selectedCustomerTicket.company_name}` : ''}
                  </div>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSelectedCustomerTicket(null)}
                style={{ background: 'none', border: 'none', cursor: 'pointer', color: '#64748b', padding: '6px' }}
                title="Close Profile"
              >
                <X size={20} />
              </button>
            </div>

            {/* Quick Summary Card */}
            <div style={{ background: '#f8fafc', padding: '14px 16px', borderRadius: '12px', marginBottom: '18px', border: '1px solid #e2e8f0' }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 180px), 1fr))', gap: '12px', fontSize: '0.85rem' }}>
                <div>
                  <span style={{ fontSize: '0.72rem', color: '#64748b', textTransform: 'uppercase', fontWeight: 700, display: 'block' }}>Customer</span>
                  <strong style={{ color: '#0f172a' }}>{selectedCustomerTicket.customer_name || '—'}</strong>
                </div>
                <div>
                  <span style={{ fontSize: '0.72rem', color: '#64748b', textTransform: 'uppercase', fontWeight: 700, display: 'block' }}>Company</span>
                  <strong style={{ color: '#0f172a' }}>{selectedCustomerTicket.company_name || '—'}</strong>
                </div>
                <div>
                  <span style={{ fontSize: '0.72rem', color: '#64748b', textTransform: 'uppercase', fontWeight: 700, display: 'block' }}>Contact Phone</span>
                  <strong style={{ color: '#0f172a' }}>{selectedCustomerTicket.phone || '—'}</strong>
                </div>
                <div>
                  <span style={{ fontSize: '0.72rem', color: '#64748b', textTransform: 'uppercase', fontWeight: 700, display: 'block' }}>Support Status</span>
                  <span style={{
                    display: 'inline-block',
                    padding: '2px 8px',
                    borderRadius: '8px',
                    fontSize: '0.74rem',
                    fontWeight: 700,
                    marginTop: '2px',
                    ...getStatusStyle(selectedCustomerTicket.support_status || selectedCustomerTicket.onboarding_status),
                  }}>
                    {selectedCustomerTicket.status_label || selectedCustomerTicket.support_status || 'New'}
                  </span>
                </div>
                <div>
                  <span style={{ fontSize: '0.72rem', color: '#64748b', textTransform: 'uppercase', fontWeight: 700, display: 'block' }}>Support Agent</span>
                  <strong style={{ color: '#0f172a' }}>{selectedCustomerTicket.assigned_agent_name || 'Unassigned'}</strong>
                </div>
                <div>
                  <span style={{ fontSize: '0.72rem', color: '#64748b', textTransform: 'uppercase', fontWeight: 700, display: 'block' }}>Support Manager</span>
                  <strong style={{ color: '#0f172a' }}>{selectedCustomerTicket.support_manager_name || '—'}</strong>
                </div>
              </div>
            </div>

            {/* Dedicated Customer Purchase Details Component */}
            <CustomerPurchaseDetails
              purchaseDetails={selectedCustomerTicket.purchase_details}
              leadId={selectedCustomerTicket.lead_id}
              customerId={selectedCustomerTicket.customer_id}
            />

            {/* Modal Actions */}
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '20px', paddingTop: '16px', borderTop: '1px solid #e2e8f0' }}>
              <button
                type="button"
                className="btn btn-outline"
                onClick={() => navigate('/support')}
                style={{ fontSize: '0.82rem', padding: '8px 14px' }}
              >
                Open in Support Queue
              </button>
              <button
                type="button"
                className="btn btn-outline"
                onClick={() => navigate('/support/assigned-leads')}
                style={{ fontSize: '0.82rem', padding: '8px 14px' }}
              >
                Open in Assigned Leads
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => setSelectedCustomerTicket(null)}
                style={{ fontSize: '0.82rem', padding: '8px 16px' }}
              >
                Close Profile
              </button>
            </div>
          </div>
        </div>
      )}

      <CallFollowupModal
        open={Boolean(rescheduleFollowup)}
        initialFollowup={rescheduleFollowup}
        lead={
          rescheduleFollowup
            ? {
                id: rescheduleFollowup.lead_id,
                name: rescheduleFollowup.lead_name,
                phone: rescheduleFollowup.lead_phone,
              }
            : null
        }
        onClose={() => setRescheduleFollowup(null)}
        onSaved={() => {
          setRescheduleFollowup(null);
          notifyFollowupChanged();
        }}
      />
    </div>
  );
};

export default SupportDashboard;
