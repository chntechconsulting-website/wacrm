import React, { useState, useEffect } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import API from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import { 
  Users, 
  TrendingUp, 
  Clock, 
  UserCheck, 
  XCircle, 
  Plus, 
  PhoneCall, 
  Calendar, 
  Layers, 
  ArrowUpRight, 
  MessageCircle, 
  CheckCircle,
  FileText,
  Filter,
  Check,
  Award,
  ChevronDown,
  Target,
  DollarSign,
  CalendarClock,
  RotateCcw,
  FlaskConical
} from 'lucide-react';
import { formatDateDDMMYYYY, formatTime12Hour, formatLocalDateTime } from '../../utils/dateUtils';
import PingoMascot from '../../components/Common/PingoMascot';
import PingoEmptyState from '../../components/Common/PingoEmptyState';
import SupportDashboard from './SupportDashboard';
import FinanceDashboard from './FinanceDashboard';
import BdDashboard from '../BusinessDevelopment/BdDashboard';
import ConvertToSupportDialog from '../../components/Sales/ConvertToSupportDialog';
import PingoPopupService from '../../services/pingoPopupService';
import CallFollowupModal from '../../components/Followups/CallFollowupModal';

const DashboardFollowupItem = ({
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
          <div className="dashboard-followup-item-title">{item.lead_name || item.name || 'Lead'}</div>
          <div className="dashboard-followup-item-notes">
            {item.notes || `${type.charAt(0)}${type.slice(1).toLowerCase()} follow-up`}
          </div>
        </div>
      </div>
      <div className="dashboard-followup-item-side">
        <span className="dashboard-followup-item-when">
          {item.followup_date
            ? `${formatDateDDMMYYYY(item.followup_date)} ${formatTime12Hour(item.followup_time)}`
            : item.time || '-'}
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


const Dashboard = () => {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [stats, setStats] = useState(null);
  const [recentLeads, setRecentLeads] = useState([]);
  const [allLeadsTotal, setAllLeadsTotal] = useState(null);
  const [loading, setLoading] = useState(true);
  const [dashboardType, setDashboardType] = useState(null);
  const [activeDashboard, setActiveDashboard] = useState('sales');
  const [dashboardError, setDashboardError] = useState(null);
  const [targetRefreshKey, setTargetRefreshKey] = useState(0);
  const [pendingConversions, setPendingConversions] = useState([]);
  const [pendingConversionsLoading, setPendingConversionsLoading] = useState(false);
  const [convertToSupportTarget, setConvertToSupportTarget] = useState(null);
  const [followupBusyId, setFollowupBusyId] = useState(null);
  const [rescheduleFollowup, setRescheduleFollowup] = useState(null);

  // Time filters
  const [overviewFilter, setOverviewFilter] = useState('This Month');
  const [sourceFilter, setSourceFilter] = useState('This Month');
  const [funnelFilter, setFunnelFilter] = useState('All Leads');
  const [teamFilter, setTeamFilter] = useState('This Month');

  // Employee Target State
  const now = new Date();
  const [targetYear, setTargetYear] = useState(now.getFullYear());
  const [targetMonth, setTargetMonth] = useState(now.getMonth() + 1);
  const [employeeTarget, setEmployeeTarget] = useState(null);
  const [loadingTarget, setLoadingTarget] = useState(true);
  const [targetError, setTargetError] = useState(null);

  const fetchEmployeeTarget = async () => {
    try {
      setLoadingTarget(true);
      setTargetError(null);
      const res = await API.get('/sales-targets/my-target', {
        params: {
          period_year: targetYear,
          period_month: targetMonth,
          period_type: 'monthly'
        }
      });
      if (res.data) {
        setEmployeeTarget(res.data);
      }
    } catch (err) {
      console.error('Failed to load employee target', err);
      setTargetError('Unable to load assigned sales target.');
    } finally {
      setLoadingTarget(false);
    }
  };

  const fetchDashboardData = async (silent = false) => {
    try {
      if (!silent) setLoading(true);
      setDashboardError(null);

      const statsRes = await API.get('/reports/dashboard');
      const dashboardData = statsRes.data;
      if (!dashboardData) {
        throw new Error('Dashboard API returned no data');
      }

      setStats(dashboardData);

      // The backend is the single source of truth for which dashboard this
      // employee may see. Frontend role labels are never used for this decision.
      const backendType = ['sales', 'support', 'finance', 'bd', 'both'].includes(dashboardData.dashboard_type)
        ? dashboardData.dashboard_type
        : 'sales';
      setDashboardType(backendType);
      setActiveDashboard((previous) => {
        if (backendType === 'both') {
          return previous === 'support' || previous === 'finance' ? previous : 'sales';
        }
        return backendType;
      });

      // Non-Sales dashboards (Support, Finance, BD) must not trigger
      // Sales-only data requests (recent leads / company-wide lead counts).
      if (backendType === 'sales' || backendType === 'both') {
        const employeeView = String(user?.role || '').toUpperCase() === 'EMPLOYEE';
        // The Sales dashboard is Sales-owned plus unassigned. Employees only
        // see their own assigned leads, so their recent list uses /leads/my.
        // The company-wide total stays a separate, lightweight count used for
        // the explanatory subtext on the Sales Leads card.
        const [leadsRes, allLeadsRes] = await Promise.all([
          (employeeView
            ? API.get('/leads/my', { params: { limit: 5 } })
            : API.get('/leads/', { params: { limit: 5, sales_only: true } })
          ).catch(() => ({ data: { items: [] } })),
          employeeView
            ? Promise.resolve(null)
            : API.get('/leads/', { params: { limit: 1 } }).catch(() => null)
        ]);
        if (leadsRes.data?.items) {
          setRecentLeads(leadsRes.data.items);
        }
        setAllLeadsTotal(
          typeof allLeadsRes?.data?.total === 'number' ? allLeadsRes.data.total : null
        );
      } else {
        setRecentLeads([]);
        setAllLeadsTotal(null);
      }
    } catch (err) {
      console.error("Dashboard data fetch error:", err);
      // A background refresh failure must not blank an already rendered
      // dashboard. Keep the last known values until a real load succeeds.
      if (!silent) {
        setStats(null);
        setDashboardType(null);
        setDashboardError('Unable to load your dashboard. Please refresh and try again.');
      }
    } finally {
      if (!silent) setLoading(false);
    }
  };

  const refreshFollowupQueues = () => {
    window.dispatchEvent(new Event('followupReminderRefresh'));
    window.dispatchEvent(new Event('leadStatsUpdated'));
  };

  const handleCompleteFollowup = async (item) => {
    if (!window.confirm(`Mark this ${item.followup_type || 'call'} follow-up as completed?`)) return;
    setFollowupBusyId(item.id);
    try {
      await API.post(`/followups/${item.id}/complete`);
      refreshFollowupQueues();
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
      refreshFollowupQueues();
    } catch (err) {
      window.alert(err.response?.data?.detail || 'Could not cancel the follow-up.');
    } finally {
      setFollowupBusyId(null);
    }
  };

  const normalizedRole = String(user?.role || '').toUpperCase();
  const canViewPendingConversions = [
    'ADMIN',
    'SALES_MANAGER',
    'MANAGER',
    'SALES_LEAD',
    'SALES_EXECUTIVE',
    'SALES',
    'EMPLOYEE'
  ].includes(normalizedRole);

  const fetchPendingConversions = async () => {
    if (!canViewPendingConversions) {
      setPendingConversions([]);
      return;
    }
    setPendingConversionsLoading(true);
    try {
      const res = await API.get('/workflow/sales/pending-support-conversions');
      setPendingConversions(res.data || []);
    } catch (err) {
      if (err.response?.status !== 403) {
        console.error('Failed to load pending Support conversions:', err);
      }
      setPendingConversions([]);
    } finally {
      setPendingConversionsLoading(false);
    }
  };

  const handleConvertPending = async (row) => {
    const leadId = Number(row.lead_id || row.id);
    await API.post(`/leads/${leadId}/convert-to-support`, {});

    PingoPopupService.triggerStatusUpdate({
      module: 'Lead',
      status: 'CONVERTED TO SUPPORT',
      reference: `Lead #${leadId}`
    });

    setPendingConversions((previous) =>
      previous.filter((item) => Number(item.lead_id) !== leadId)
    );
    setConvertToSupportTarget(null);

    window.dispatchEvent(
      new CustomEvent('revenueUpdated', {
        detail: { lead_id: leadId, status: 'CONVERTED_TO_SUPPORT' }
      })
    );
    window.dispatchEvent(new Event('leadStatsUpdated'));
    window.dispatchEvent(new Event('notificationUpdated'));
  };

  useEffect(() => {
    fetchDashboardData();
    fetchPendingConversions();

    let refreshTimer = null;
    const handleUpdates = () => {
      // Each lead action dispatches both events; debounce them into one
      // silent refresh so counters update without a loading state.
      if (refreshTimer) clearTimeout(refreshTimer);
      refreshTimer = setTimeout(() => {
        fetchDashboardData(true);
        fetchPendingConversions();
        setTargetRefreshKey((key) => key + 1);
      }, 500);
    };

    window.addEventListener('revenueUpdated', handleUpdates);
    window.addEventListener('leadStatsUpdated', handleUpdates);
    window.addEventListener('followupReminderRefresh', handleUpdates);

    return () => {
      if (refreshTimer) clearTimeout(refreshTimer);
      window.removeEventListener('revenueUpdated', handleUpdates);
      window.removeEventListener('leadStatsUpdated', handleUpdates);
      window.removeEventListener('followupReminderRefresh', handleUpdates);
    };
  }, []);

  const isSalesDashboard = dashboardType === 'sales' || (dashboardType === 'both' && activeDashboard === 'sales');
  const isSupportDashboard = dashboardType === 'support' || (dashboardType === 'both' && activeDashboard === 'support');
  const isFinanceDashboard = dashboardType === 'finance' || (dashboardType === 'both' && activeDashboard === 'finance');
  const isBdDashboard = dashboardType === 'bd';

  useEffect(() => {
    if (isSalesDashboard) {
      fetchEmployeeTarget();
    }
  }, [targetYear, targetMonth, isSalesDashboard, targetRefreshKey]);

  const userName = user?.employee_name || user?.name || user?.username || 'Chandra Mohan';

  // Dynamic time-of-day greeting (Good Morning, Good Afternoon, Good Evening)
  const greeting = (() => {
    const hour = new Date().getHours();
    if (hour < 12) return 'Good Morning';
    if (hour < 17) return 'Good Afternoon';
    return 'Good Evening';
  })();

  const isEmployeeRole = user?.role?.toUpperCase() === 'EMPLOYEE';

  // Calculated KPI numbers - strictly live from backend database
  const totalLeadsCount = stats?.total_leads ?? 0;
  const newLeadsCount = stats?.new_leads ?? 0;
  const contactedCount = stats?.contacted_leads !== undefined 
    ? stats.contacted_leads 
    : (stats?.connected_calls ? Math.min(stats.connected_calls, totalLeadsCount) : 0);
  const connectedCallsCount = stats?.connected_calls ?? 0;
  const followupsCount = stats?.followup_leads ?? 0;
  const trialLeadsCount = stats?.trial_leads !== undefined
    ? stats.trial_leads
    : (stats?.status_lead_counts || [])
        .filter(item => ['TRIAL', 'TRIAL LEAD', 'TRIAL_LEAD'].includes(String(item.status || '').toUpperCase()))
        .reduce((acc, curr) => acc + (curr.count || 0), 0);
  const convertedCount = stats?.converted_leads ?? 0;
  const lostCount = stats?.lost_leads ?? 0;
  const upsellSummary = stats?.upsell_revenue || {};
  const upsellRevenueAmount = Number(upsellSummary.total_revenue || 0);
  const upsellCollectedAmount = Number(upsellSummary.collected_revenue || 0);
  const upsellDealsCount = Number(
    upsellSummary.deals_count ?? upsellSummary.transactions_count ?? 0
  );
  const formatUpsellCurrency = (amount) =>
    `₹${Math.round(Number(amount) || 0).toLocaleString('en-IN')}`;

  // Source breakdown calculation directly from database counts
  const sourceLeadCounts = stats?.source_lead_counts || [];
  const getSourceCount = (srcKey) => {
    return sourceLeadCounts
      .filter(item => (item.source || '').toUpperCase().includes(srcKey.toUpperCase()))
      .reduce((acc, curr) => acc + (curr.count || 0), 0);
  };

  const metaCount = getSourceCount('META');
  const excelCount = getSourceCount('EXCEL');
  const websiteCount = getSourceCount('WEB');
  const manualCount = getSourceCount('MANUAL');
  const knownTotal = metaCount + excelCount + websiteCount + manualCount;
  const othersCount = Math.max(0, totalLeadsCount - knownTotal);

  const sourceBreakdown = [
    { name: 'Meta Ads', count: metaCount, percentage: totalLeadsCount > 0 ? Math.round((metaCount / totalLeadsCount) * 100) : 0, color: '#2563eb' },
    { name: 'Excel Import', count: excelCount, percentage: totalLeadsCount > 0 ? Math.round((excelCount / totalLeadsCount) * 100) : 0, color: '#10b981' },
    { name: 'Website', count: websiteCount, percentage: totalLeadsCount > 0 ? Math.round((websiteCount / totalLeadsCount) * 100) : 0, color: '#8b5cf6' },
    { name: 'Manual', count: manualCount, percentage: totalLeadsCount > 0 ? Math.round((manualCount / totalLeadsCount) * 100) : 0, color: '#f59e0b' },
    { name: 'Others', count: othersCount, percentage: totalLeadsCount > 0 ? Math.round((othersCount / totalLeadsCount) * 100) : 0, color: '#94a3b8' }
  ];

  // Helper to extract stage counts dynamically based on funnel filter (All Leads vs Meta Leads)
  const activeStatusCounts = funnelFilter === 'Meta Leads' 
    ? (stats?.meta_status_lead_counts || []) 
    : (stats?.status_lead_counts || []);

  const getStatusSum = (filterFn) => {
    return activeStatusCounts
      .filter(item => filterFn((item.status || '').toUpperCase()))
      .reduce((acc, curr) => acc + (curr.count || 0), 0);
  };

  const funnelNewCount = funnelFilter === 'Meta Leads'
    ? getStatusSum(s => s === 'NEW' || s === 'NEW LEAD' || s.startsWith('NEW'))
    : newLeadsCount;

  const funnelContactedCount = funnelFilter === 'Meta Leads'
    ? (stats?.meta_contacted_leads ?? 0)
    : contactedCount;

  const funnelInterestedCount = funnelFilter === 'Meta Leads'
    ? getStatusSum(s => s === 'INTERESTED' || s === 'QUALIFIED')
    : (stats?.qualified_leads ?? 0);

  const funnelProposalCount = funnelFilter === 'Meta Leads'
    ? getStatusSum(s => s === 'PROPOSAL SENT' || s.includes('PROPOSAL'))
    : (stats?.proposal_leads ?? 0);

  const funnelFollowupCount = funnelFilter === 'Meta Leads'
    ? getStatusSum(s => s === 'FOLLOW_UP' || s === 'FOLLOW-UP' || s.includes('FOLLOW'))
    : followupsCount;

  const funnelConvertedCount = funnelFilter === 'Meta Leads'
    ? getStatusSum(s => s === 'CONVERTED' || s === 'WON' || s === 'CONVERTED_TO_SUPPORT' || s === 'CONVERTED TO SUPPORT')
    : convertedCount;

  const funnelTotalDenominator = funnelFilter === 'Meta Leads'
    ? activeStatusCounts.reduce((acc, curr) => acc + (curr.count || 0), 0)
    : totalLeadsCount;

  const calcPercentage = (count) => {
    if (!funnelTotalDenominator || funnelTotalDenominator <= 0) return 0;
    return Math.min(100, Math.round((count / funnelTotalDenominator) * 100));
  };

  // Lead status funnel levels formatted cleanly
  const funnelStages = isEmployeeRole ? [
    { label: 'Assigned Leads', count: funnelTotalDenominator, percentage: funnelTotalDenominator > 0 ? 100 : 0, color: '#2563eb' },
    { label: 'Contacted', count: funnelContactedCount, percentage: calcPercentage(funnelContactedCount), color: '#7c3aed' },
    { label: 'Proposal Sent', count: funnelProposalCount, percentage: calcPercentage(funnelProposalCount), color: '#3b82f6' },
    { label: 'Follow-up', count: funnelFollowupCount, percentage: calcPercentage(funnelFollowupCount), color: '#f59e0b' },
    { label: 'Converted', count: funnelConvertedCount, percentage: calcPercentage(funnelConvertedCount), color: '#10b981' }
  ] : [
    { label: 'New Leads', count: funnelNewCount, percentage: calcPercentage(funnelNewCount), color: '#2563eb' },
    { label: 'Contacted', count: funnelContactedCount, percentage: calcPercentage(funnelContactedCount), color: '#7c3aed' },
    { label: 'Interested', count: funnelInterestedCount, percentage: calcPercentage(funnelInterestedCount), color: '#10b981' },
    { label: 'Proposal Sent', count: funnelProposalCount, percentage: calcPercentage(funnelProposalCount), color: '#3b82f6' },
    { label: 'Follow-up', count: funnelFollowupCount, percentage: calcPercentage(funnelFollowupCount), color: '#f59e0b' },
    { label: 'Converted', count: funnelConvertedCount, percentage: calcPercentage(funnelConvertedCount), color: '#ef4444' }
  ];

  // Real Follow-up reminders from database, split into overdue / today / later.
  // The reminder panel is creator-only; the team-scoped monitoring lists stay
  // available to the Follow-up Management module.
  const followupSummary = stats?.reminder_followup_summary || stats?.followup_summary || {};
  const todayIso = new Date(
    new Date().getTime() - new Date().getTimezoneOffset() * 60000
  )
    .toISOString()
    .slice(0, 10);
  const followupReminders = Array.isArray(stats?.reminder_upcoming_followups)
    ? stats.reminder_upcoming_followups
    : Array.isArray(stats?.upcoming_followups)
    ? stats.upcoming_followups
    : [];
  const overdueFollowups = Array.isArray(stats?.reminder_overdue_followups)
    ? stats.reminder_overdue_followups
    : Array.isArray(stats?.overdue_followups)
    ? stats.overdue_followups
    : [];
  const reminderTodayItems = Array.isArray(stats?.reminder_today_followup_items)
    ? stats.reminder_today_followup_items
    : null;
  const todayFollowupItems = reminderTodayItems && reminderTodayItems.length > 0
    ? reminderTodayItems
    : followupReminders.filter((item) => String(item.followup_date || '').slice(0, 10) === todayIso);
  const todayFollowupCount = Number(
    followupSummary.today ?? stats?.today_followups ?? todayFollowupItems.length
  ) || 0;
  const overdueFollowupCount = Number(
    followupSummary.overdue ?? stats?.overdue_follow_ups ?? overdueFollowups.length
  ) || 0;
  const upcomingFollowupCount = Number(
    followupSummary.upcoming ?? followupReminders.length
  ) || 0;
  const laterFollowupCount = Math.max(upcomingFollowupCount - todayFollowupCount, 0);
  const laterFollowups = followupReminders.filter(
    (item) => String(item.followup_date || '').slice(0, 10) > todayIso
  );
  const hasFollowupWork =
    overdueFollowups.length > 0 || todayFollowupItems.length > 0 || laterFollowups.length > 0;

  // Real Top Performing Team members from database
  const teamMembers = stats?.team_performance?.length ? stats.team_performance : [];

  const getSourceBadgeColor = (src) => {
    const s = (src || '').toUpperCase();
    if (s.includes('META')) return { bg: '#eff6ff', color: '#2563eb' };
    if (s.includes('WEB')) return { bg: '#f0fdf4', color: '#16a34a' };
    if (s.includes('EXCEL')) return { bg: '#fefce8', color: '#ca8a04' };
    return { bg: '#f8fafc', color: '#475569' };
  };

  const getStatusBadgeColor = (st) => {
    const s = (st || '').toUpperCase();
    if (s.includes('CONVERTED') && s.includes('SUPPORT')) return { bg: '#ccfbf1', color: '#0f766e' };
    if (s === 'TRIAL' || s.includes('TRIAL')) return { bg: '#e0f2fe', color: '#0369a1' };
    if (s.includes('NEW')) return { bg: '#eff6ff', color: '#2563eb' };
    if (s.includes('FOLLOW')) return { bg: '#fef3c7', color: '#d97706' };
    if (s.includes('INTERESTED')) return { bg: '#ecfdf5', color: '#059669' };
    if (s.includes('CONVERTED') || s.includes('WON')) return { bg: '#d1fae5', color: '#047857' };
    return { bg: '#f1f5f9', color: '#64748b' };
  };

  return (
    <div className="page-container" style={{ paddingBottom: '40px' }}>
      
      {/* 1. GREETING BANNER */}
      <div className="dashboard-greeting-banner">
        <div style={{ display: 'flex', alignItems: 'center', gap: '20px', flexWrap: 'wrap' }}>
          <img 
            src="/wa-crm-logo-transparent.png" 
            alt="WA! CRM Logo" 
            style={{
              height: '48px',
              width: 'auto',
              maxWidth: '190px',
              objectFit: 'contain',
              borderRadius: '10px',
              filter: 'drop-shadow(0 3px 8px rgba(0, 0, 0, 0.08))',
              display: 'block'
            }}
          />
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '4px' }}>
              <h1 style={{ fontSize: '1.75rem', fontWeight: '800', color: '#0f172a', margin: 0 }}>
                {greeting}, <span style={{ color: '#1e40af' }}>{userName}</span>
              </h1>
              <span style={{ fontSize: '1.75rem' }}>👋</span>
            </div>
            <p style={{ color: '#475569', fontSize: '0.95rem', margin: 0, fontWeight: '500' }}>
              {isFinanceDashboard
                ? "Here's what's happening with your finance and revenue overview today."
                : isSupportDashboard
                ? "Here's what's happening with your support queue today."
                : isBdDashboard
                ? "Here's what's happening with your Business Development pipeline today."
                : "Here's what's happening with your CRM today."}
            </p>
          </div>
        </div>

        {/* Right Graphic Badge with Pingo */}
        <div style={{
          display: 'flex',
          alignItems: 'center',
          gap: '14px',
          background: 'rgba(255, 255, 255, 0.85)',
          backdropFilter: 'blur(8px)',
          padding: '10px 18px',
          borderRadius: '16px',
          border: '1px solid rgba(255, 255, 255, 0.9)',
          boxShadow: '0 4px 12px rgba(0, 0, 0, 0.04)',
          flexWrap: 'wrap'
        }}>
          <PingoMascot pose="salute" height={68} withShadow={false} />
          <div>
            <div style={{ fontSize: '0.86rem', fontWeight: '700', color: '#1e293b' }}>
              “ More conversations, More opportunities,
            </div>
            <div style={{ fontSize: '0.86rem', fontWeight: '800', color: '#2563eb' }}>
              Better business. ”
            </div>
          </div>
        </div>
      </div>

      {/* Admin can switch between both department dashboards. */}
      {dashboardType === 'both' && (
        <div
          className="content-card"
          style={{
            borderRadius: '16px',
            padding: '14px 20px',
            marginBottom: '24px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: '12px'
          }}
        >
          <div>
            <div style={{ fontSize: '0.86rem', fontWeight: '800', color: '#0f172a' }}>Dashboard View</div>
            <div style={{ fontSize: '0.76rem', color: '#64748b', marginTop: '2px' }}>
              Admin access: switch between Sales, Support, and Finance dashboards.
            </div>
          </div>
          <div
            role="tablist"
            aria-label="Select dashboard"
            style={{ display: 'flex', gap: '4px', backgroundColor: '#f1f5f9', padding: '4px', borderRadius: '12px', flexWrap: 'wrap' }}
          >
            <button
              type="button"
              role="tab"
              aria-selected={activeDashboard === 'sales'}
              onClick={() => setActiveDashboard('sales')}
              style={{
                border: 'none',
                borderRadius: '9px',
                padding: '8px 14px',
                fontSize: '0.8rem',
                fontWeight: '700',
                cursor: 'pointer',
                backgroundColor: activeDashboard === 'sales' ? '#ffffff' : 'transparent',
                color: activeDashboard === 'sales' ? '#1d4ed8' : '#64748b',
                boxShadow: activeDashboard === 'sales' ? '0 1px 4px rgba(15, 23, 42, 0.12)' : 'none',
                transition: 'all 0.15s ease'
              }}
            >
              Sales Dashboard
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeDashboard === 'support'}
              onClick={() => setActiveDashboard('support')}
              style={{
                border: 'none',
                borderRadius: '9px',
                padding: '8px 14px',
                fontSize: '0.8rem',
                fontWeight: '700',
                cursor: 'pointer',
                backgroundColor: activeDashboard === 'support' ? '#ffffff' : 'transparent',
                color: activeDashboard === 'support' ? '#6d28d9' : '#64748b',
                boxShadow: activeDashboard === 'support' ? '0 1px 4px rgba(15, 23, 42, 0.12)' : 'none',
                transition: 'all 0.15s ease'
              }}
            >
              Support Dashboard
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeDashboard === 'finance'}
              onClick={() => setActiveDashboard('finance')}
              style={{
                border: 'none',
                borderRadius: '9px',
                padding: '8px 14px',
                fontSize: '0.8rem',
                fontWeight: '700',
                cursor: 'pointer',
                backgroundColor: activeDashboard === 'finance' ? '#ffffff' : 'transparent',
                color: activeDashboard === 'finance' ? '#059669' : '#64748b',
                boxShadow: activeDashboard === 'finance' ? '0 1px 4px rgba(15, 23, 42, 0.12)' : 'none',
                transition: 'all 0.15s ease'
              }}
            >
              Finance Dashboard
            </button>
          </div>
        </div>
      )}

      {loading && !dashboardType ? (
        <div className="content-card" style={{ borderRadius: '18px', padding: '40px 24px', marginBottom: '24px', textAlign: 'center', color: '#64748b', fontSize: '0.9rem', fontWeight: '600' }}>
          Loading your dashboard...
        </div>
      ) : dashboardError ? (
        <div className="content-card" style={{ borderRadius: '18px', padding: '32px 24px', marginBottom: '24px', textAlign: 'center', backgroundColor: '#fef2f2', border: '1px solid #fecaca' }}>
          <div style={{ color: '#991b1b', fontSize: '0.92rem', fontWeight: '700' }}>{dashboardError}</div>
          <button
            type="button"
            onClick={fetchDashboardData}
            style={{ marginTop: '12px', border: '1px solid #fca5a5', backgroundColor: '#ffffff', color: '#b91c1c', borderRadius: '9px', padding: '7px 14px', fontSize: '0.8rem', fontWeight: '700', cursor: 'pointer' }}
          >
            Retry
          </button>
        </div>
      ) : isBdDashboard ? (
        <BdDashboard data={stats?.bd} />
      ) : isSupportDashboard ? (
        <SupportDashboard data={stats?.support} onFollowupChanged={refreshFollowupQueues} />
      ) : isFinanceDashboard ? (
        <FinanceDashboard data={stats?.finance} onRefresh={fetchDashboardData} />
      ) : (
        <>
      {/* 1.5. EMPLOYEE SALES TARGET MANAGEMENT SECTION */}
      <div className="content-card" style={{ borderRadius: '18px', padding: '20px 24px', marginBottom: '24px', background: 'linear-gradient(135deg, #ffffff 0%, #f8fafc 100%)', border: '1px solid #e2e8f0', boxShadow: '0 2px 10px rgba(0,0,0,0.03)' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '14px', marginBottom: '18px', borderBottom: '1px solid #f1f5f9', paddingBottom: '14px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <div style={{ width: '40px', height: '40px', borderRadius: '12px', background: '#eff6ff', color: '#2563eb', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
              <Target size={22} />
            </div>
            <div>
              <h2 style={{ fontSize: '1.15rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
                <span>Sales Target & Achievement</span>
                {employeeTarget?.has_target && (
                  <span style={{ fontSize: '0.72rem', padding: '2px 8px', borderRadius: '9999px', background: '#dcfce7', color: '#15803d', fontWeight: '700' }}>
                    Active Target
                  </span>
                )}
              </h2>
              <p style={{ margin: '3px 0 0', fontSize: '0.8rem', color: '#64748b' }}>
                Assigned monthly sales quota and actual confirmed billing revenue.
              </p>
            </div>
          </div>

          {/* Month & Year Selectors */}
          <div className="dashboard-target-selectors" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <select
              value={targetMonth}
              onChange={(e) => setTargetMonth(Number(e.target.value))}
              style={{ padding: '6px 12px', borderRadius: '8px', border: '1px solid #cbd5e1', fontSize: '0.82rem', fontWeight: '600', backgroundColor: '#ffffff', color: '#0f172a', cursor: 'pointer' }}
            >
              {[
                'January', 'February', 'March', 'April', 'May', 'June',
                'July', 'August', 'September', 'October', 'November', 'December'
              ].map((mName, idx) => (
                <option key={idx + 1} value={idx + 1}>{mName}</option>
              ))}
            </select>

            <select
              value={targetYear}
              onChange={(e) => setTargetYear(Number(e.target.value))}
              style={{ padding: '6px 12px', borderRadius: '8px', border: '1px solid #cbd5e1', fontSize: '0.82rem', fontWeight: '600', backgroundColor: '#ffffff', color: '#0f172a', cursor: 'pointer' }}
            >
              {[2024, 2025, 2026, 2027].map(yr => (
                <option key={yr} value={yr}>{yr}</option>
              ))}
            </select>
          </div>
        </div>

        {/* Target States: Loading, Error, No-Target, or Active Cards */}
        {loadingTarget ? (
          <div style={{ textAlign: 'center', padding: '24px', color: '#64748b', fontSize: '0.85rem' }}>
            Loading your assigned sales target...
          </div>
        ) : targetError ? (
          <div style={{ textAlign: 'center', padding: '20px', background: '#fef2f2', color: '#991b1b', borderRadius: '10px', fontSize: '0.84rem' }}>
            {targetError}
          </div>
        ) : !employeeTarget?.has_target ? (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '16px', padding: '16px 20px', background: '#f8fafc', borderRadius: '12px', border: '1px dashed #cbd5e1' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
              <div style={{ width: '38px', height: '38px', borderRadius: '50%', background: '#e2e8f0', display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#64748b' }}>
                <Clock size={18} />
              </div>
              <div>
                <div style={{ fontSize: '0.88rem', fontWeight: '700', color: '#334155' }}>
                  No target assigned for this period
                </div>
                <div style={{ fontSize: '0.78rem', color: '#94a3b8' }}>
                  Your manager or administrator has not set a monthly target for {targetMonth}/{targetYear} yet.
                </div>
              </div>
            </div>
            <Link
              to="/reports?tab=revenue"
              style={{ fontSize: '0.8rem', fontWeight: '700', color: '#2563eb', textDecoration: 'none', display: 'flex', alignItems: 'center', gap: '4px' }}
            >
              <span>View Revenue Report</span>
              <ArrowUpRight size={14} />
            </Link>
          </div>
        ) : (
          <div>
            {/* 4 Cards Grid */}
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))', gap: '14px', marginBottom: '18px' }}>
              {/* Monthly Target */}
              <div style={{ padding: '14px 18px', background: '#ffffff', borderRadius: '12px', border: '1px solid #e2e8f0', boxShadow: '0 1px 3px rgba(0,0,0,0.02)' }}>
                <div style={{ fontSize: '0.75rem', fontWeight: '700', color: '#64748b', textTransform: 'uppercase' }}>Monthly Target</div>
                <div style={{ fontSize: '1.45rem', fontWeight: '800', color: '#2563eb', marginTop: '4px' }}>
                  ₹{Math.round(employeeTarget.assigned_target || 0).toLocaleString('en-IN')}
                </div>
                <div style={{ fontSize: '0.72rem', color: '#94a3b8', marginTop: '2px' }}>Target assigned by Admin</div>
              </div>

              {/* Achieved Revenue */}
              <div style={{ padding: '14px 18px', background: '#ffffff', borderRadius: '12px', border: '1px solid #e2e8f0', boxShadow: '0 1px 3px rgba(0,0,0,0.02)' }}>
                <div style={{ fontSize: '0.75rem', fontWeight: '700', color: '#64748b', textTransform: 'uppercase' }}>Achieved Revenue</div>
                <div style={{ fontSize: '1.45rem', fontWeight: '800', color: '#16a34a', marginTop: '4px' }}>
                  ₹{Math.round(employeeTarget.actual_revenue || 0).toLocaleString('en-IN')}
                </div>
                <div style={{ fontSize: '0.72rem', color: '#16a34a', fontWeight: '600', marginTop: '2px' }}>
                  {employeeTarget.confirmed_invoices_count} confirmed invoices
                </div>
              </div>

              {/* Remaining Target */}
              <div style={{ padding: '14px 18px', background: '#ffffff', borderRadius: '12px', border: '1px solid #e2e8f0', boxShadow: '0 1px 3px rgba(0,0,0,0.02)' }}>
                <div style={{ fontSize: '0.75rem', fontWeight: '700', color: '#64748b', textTransform: 'uppercase' }}>Remaining Target</div>
                <div style={{ fontSize: '1.45rem', fontWeight: '800', color: employeeTarget.remaining_target > 0 ? '#ea580c' : '#16a34a', marginTop: '4px' }}>
                  ₹{Math.round(employeeTarget.remaining_target || 0).toLocaleString('en-IN')}
                </div>
                <div style={{ fontSize: '0.72rem', color: '#94a3b8', marginTop: '2px' }}>
                  {employeeTarget.remaining_target === 0 ? 'Target Achieved! 🎉' : 'Remaining to reach quota'}
                </div>
              </div>

              {/* Achievement Percentage */}
              <div style={{ padding: '14px 18px', background: '#ffffff', borderRadius: '12px', border: '1px solid #e2e8f0', boxShadow: '0 1px 3px rgba(0,0,0,0.02)' }}>
                <div style={{ fontSize: '0.75rem', fontWeight: '700', color: '#64748b', textTransform: 'uppercase' }}>Achievement %</div>
                <div style={{ fontSize: '1.45rem', fontWeight: '800', color: employeeTarget.achievement_percentage >= 100 ? '#16a34a' : (employeeTarget.achievement_percentage >= 50 ? '#2563eb' : '#ea580c'), marginTop: '4px' }}>
                  {employeeTarget.achievement_percentage}%
                </div>
                <div style={{ fontSize: '0.72rem', color: '#94a3b8', marginTop: '2px' }}>
                  Quota completion rate
                </div>
              </div>
            </div>

            {/* Monthly Progress Bar */}
            <div style={{ background: '#ffffff', padding: '12px 16px', borderRadius: '10px', border: '1px solid #e2e8f0' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px', fontSize: '0.76rem', fontWeight: '700' }}>
                <span style={{ color: '#475569' }}>Monthly Target Progress</span>
                <span style={{ color: employeeTarget.achievement_percentage >= 100 ? '#16a34a' : '#2563eb' }}>
                  {employeeTarget.achievement_percentage}% ({Math.round(employeeTarget.actual_revenue).toLocaleString('en-IN')} / {Math.round(employeeTarget.assigned_target).toLocaleString('en-IN')})
                </span>
              </div>
              <div style={{ width: '100%', height: '8px', background: '#e2e8f0', borderRadius: '9999px', overflow: 'hidden' }}>
                <div
                  style={{
                    height: '100%',
                    width: `${Math.min(100, employeeTarget.achievement_percentage)}%`,
                    background: employeeTarget.achievement_percentage >= 100 ? '#16a34a' : (employeeTarget.achievement_percentage >= 50 ? 'linear-gradient(90deg, #2563eb, #3b82f6)' : '#ea580c'),
                    borderRadius: '9999px',
                    transition: 'width 0.5s ease'
                  }}
                />
              </div>
            </div>
          </div>
        )}
      </div>

      {/* 2. TOP METRIC CARDS GRID (6 KPI CARDS) */}
      <div className="dashboard-kpi-grid">
        {/* Sales Leads */}
        <div 
          className="stat-card" 
          onClick={() => navigate(isEmployeeRole ? '/leads/my' : '/leads?sales_only=1')}
          style={{ padding: '18px 20px', borderRadius: '16px', cursor: 'pointer', transition: 'all 0.2s ease' }}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); navigate(isEmployeeRole ? '/leads/my' : '/leads?sales_only=1'); } }}
          title={isEmployeeRole ? 'View all assigned leads' : 'View Sales leads (Sales-owned and unassigned)'}
        >
          <div style={{
            width: '46px', height: '46px', borderRadius: '14px',
            backgroundColor: 'rgba(59, 130, 246, 0.12)', color: '#2563eb',
            display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0
          }}>
            <Users size={22} />
          </div>
          <div>
            <div style={{ fontSize: '0.78rem', color: '#64748b', fontWeight: '600' }}>
              {user?.role?.toUpperCase() === 'EMPLOYEE' ? 'Assigned Leads' : 'Sales Leads'}
            </div>
            <div style={{ fontSize: '1.5rem', fontWeight: '800', color: '#0f172a', lineHeight: '1.2' }}>
              {totalLeadsCount.toLocaleString()}
            </div>
            {!isEmployeeRole && allLeadsTotal != null && allLeadsTotal !== totalLeadsCount && (
              <div style={{ fontSize: '0.64rem', color: '#94a3b8', fontWeight: '600', marginTop: '2px' }}>
                {allLeadsTotal.toLocaleString()} in All Leads
              </div>
            )}
          </div>
        </div>

        {/* New Leads */}
        <div 
          className="stat-card" 
          onClick={() => navigate(isEmployeeRole ? '/leads/my?status=NEW' : '/leads?status=NEW&sales_only=1')}
          style={{ padding: '18px 20px', borderRadius: '16px', cursor: 'pointer', transition: 'all 0.2s ease' }}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); navigate(isEmployeeRole ? '/leads/my?status=NEW' : '/leads?status=NEW&sales_only=1'); } }}
          title="View new Sales leads"
        >
          <div style={{
            width: '46px', height: '46px', borderRadius: '14px',
            backgroundColor: 'rgba(16, 185, 129, 0.12)', color: '#10b981',
            display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0
          }}>
            <Plus size={24} />
          </div>
          <div>
            <div style={{ fontSize: '0.78rem', color: '#64748b', fontWeight: '600' }}>
              {user?.role?.toUpperCase() === 'EMPLOYEE' ? 'My New Leads' : 'New Leads'}
            </div>
            <div style={{ fontSize: '1.5rem', fontWeight: '800', color: '#0f172a', lineHeight: '1.2' }}>
              {newLeadsCount.toLocaleString()}
            </div>
          </div>
        </div>

        {/* Trial Clients */}
        <div 
          className="stat-card" 
          onClick={() => navigate(isEmployeeRole ? '/leads/my?status=TRIAL' : '/leads?status=TRIAL&sales_only=1')}
          style={{ padding: '18px 20px', borderRadius: '16px', cursor: 'pointer', transition: 'all 0.2s ease' }}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); navigate(isEmployeeRole ? '/leads/my?status=TRIAL' : '/leads?status=TRIAL&sales_only=1'); } }}
          title="View clients currently on trial"
        >
          <div style={{
            width: '46px', height: '46px', borderRadius: '14px',
            backgroundColor: 'rgba(14, 165, 233, 0.12)', color: '#0284c7',
            display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0
          }}>
            <FlaskConical size={22} />
          </div>
          <div>
            <div style={{ fontSize: '0.78rem', color: '#64748b', fontWeight: '600' }}>
              {isEmployeeRole ? 'My Trial Clients' : 'Trial Clients'}
            </div>
            <div style={{ fontSize: '1.5rem', fontWeight: '800', color: '#0f172a', lineHeight: '1.2' }}>
              {trialLeadsCount.toLocaleString()}
            </div>
          </div>
        </div>

        {/* Connected Calls */}
        <div 
          className="stat-card" 
          onClick={() => navigate('/communication/calls?status=Completed')}
          style={{ padding: '18px 20px', borderRadius: '16px', cursor: 'pointer', transition: 'all 0.2s ease' }}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); navigate('/communication/calls?status=Completed'); } }}
          title="View connected call logs"
        >
          <div style={{
            width: '46px', height: '46px', borderRadius: '14px',
            backgroundColor: 'rgba(139, 92, 246, 0.12)', color: '#8b5cf6',
            display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0
          }}>
            <PhoneCall size={22} />
          </div>
          <div>
            <div style={{ fontSize: '0.78rem', color: '#64748b', fontWeight: '600' }}>
              {user?.role?.toUpperCase() === 'EMPLOYEE' ? 'My Calls' : 'Connected Calls'}
            </div>
            <div style={{ fontSize: '1.5rem', fontWeight: '800', color: '#0f172a', lineHeight: '1.2' }}>
              {connectedCallsCount.toLocaleString()}
            </div>
          </div>
        </div>

        {/* Follow-ups */}
        <div 
          className="stat-card" 
          onClick={() => navigate('/communication/followups')}
          style={{ padding: '18px 20px', borderRadius: '16px', cursor: 'pointer', transition: 'all 0.2s ease' }}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); navigate('/communication/followups'); } }}
          title="View follow-ups list"
        >
          <div style={{
            width: '46px', height: '46px', borderRadius: '14px',
            backgroundColor: 'rgba(245, 158, 11, 0.12)', color: '#f59e0b',
            display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0
          }}>
            <Clock size={22} />
          </div>
          <div>
            <div style={{ fontSize: '0.78rem', color: '#64748b', fontWeight: '600' }}>
              {user?.role?.toUpperCase() === 'EMPLOYEE' ? 'My Follow-ups' : 'Follow-ups'}
            </div>
            <div style={{ fontSize: '1.5rem', fontWeight: '800', color: '#0f172a', lineHeight: '1.2' }}>
              {followupsCount.toLocaleString()}
            </div>
          </div>
        </div>

        {/* Converted Leads */}
        <div 
          className="stat-card" 
          onClick={() => navigate(isEmployeeRole ? '/leads/my?status=WON' : '/leads?status=WON&sales_only=1')}
          style={{ padding: '18px 20px', borderRadius: '16px', cursor: 'pointer', transition: 'all 0.2s ease' }}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); navigate(isEmployeeRole ? '/leads/my?status=WON' : '/leads?status=WON&sales_only=1'); } }}
          title="View converted Sales leads"
        >
          <div style={{
            width: '46px', height: '46px', borderRadius: '14px',
            backgroundColor: 'rgba(16, 185, 129, 0.15)', color: '#059669',
            display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0
          }}>
            <CheckCircle size={22} />
          </div>
          <div>
            <div style={{ fontSize: '0.78rem', color: '#64748b', fontWeight: '600' }}>{isEmployeeRole ? 'My Converted' : 'Converted Leads'}</div>
            <div style={{ fontSize: '1.5rem', fontWeight: '800', color: '#0f172a', lineHeight: '1.2' }}>
              {convertedCount.toLocaleString()}
            </div>
          </div>
        </div>

        {/* Lost Leads */}
        <div 
          className="stat-card" 
          onClick={() => navigate(isEmployeeRole ? '/leads/my?status=LOST' : '/leads?status=LOST&sales_only=1')}
          style={{ padding: '18px 20px', borderRadius: '16px', cursor: 'pointer', transition: 'all 0.2s ease' }}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); navigate(isEmployeeRole ? '/leads/my?status=LOST' : '/leads?status=LOST&sales_only=1'); } }}
          title="View lost Sales leads"
        >
          <div style={{
            width: '46px', height: '46px', borderRadius: '14px',
            backgroundColor: 'rgba(239, 68, 68, 0.12)', color: '#ef4444',
            display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0
          }}>
            <XCircle size={22} />
          </div>
          <div>
            <div style={{ fontSize: '0.78rem', color: '#64748b', fontWeight: '600' }}>{isEmployeeRole ? 'My Lost' : 'Lost Leads'}</div>
            <div style={{ fontSize: '1.5rem', fontWeight: '800', color: '#0f172a', lineHeight: '1.2' }}>
              {lostCount.toLocaleString()}
            </div>
          </div>
        </div>

        {/* Upsell Revenue (Additional Purchases by Existing Customers) */}
        <div
          className="stat-card"
          style={{ padding: '18px 20px', borderRadius: '16px', transition: 'all 0.2s ease' }}
          title="Revenue from additional purchases by existing customers"
        >
          <div style={{
            width: '46px', height: '46px', borderRadius: '14px',
            backgroundColor: 'rgba(20, 184, 166, 0.12)', color: '#0d9488',
            display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0
          }}>
            <TrendingUp size={22} />
          </div>
          <div style={{ minWidth: 0 }}>
            <div style={{ fontSize: '0.78rem', color: '#64748b', fontWeight: '600' }}>
              Upsell Revenue
            </div>
            <div style={{ fontSize: '1.5rem', fontWeight: '800', color: '#0d9488', lineHeight: '1.2' }}>
              {formatUpsellCurrency(upsellRevenueAmount)}
            </div>
            <div style={{ fontSize: '0.64rem', color: '#64748b', fontWeight: '600', marginTop: '2px' }}>
              {upsellDealsCount.toLocaleString()} additional purchase{upsellDealsCount === 1 ? '' : 's'}
              {upsellCollectedAmount > 0 ? ` · ${formatUpsellCurrency(upsellCollectedAmount)} collected` : ''}
            </div>
          </div>
        </div>
      </div>

      {/* 3. ROW 2: CHARTS & FUNNEL (3 COLUMNS GRID) */}
      <div className="dashboard-charts-grid">
        {/* CARD 1: LEADS OVERVIEW CHART */}
        <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column', height: '100%', boxSizing: 'border-box', overflow: 'hidden' }}>
          <div className="dashboard-card-header" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', gap: '8px' }}>
            <h3 className="dashboard-card-title" style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px', whiteSpace: 'nowrap', flexShrink: 0 }}>
              <TrendingUp size={20} style={{ color: '#2563eb', flexShrink: 0 }} />
              <span>Leads Overview</span>
            </h3>
            <select 
              className="dashboard-card-select"
              value={overviewFilter} 
              onChange={(e) => setOverviewFilter(e.target.value)}
              style={{
                fontSize: '0.78rem', fontWeight: '600', padding: '4px 10px',
                borderRadius: '8px', border: '1px solid #cbd5e1', backgroundColor: '#ffffff', cursor: 'pointer',
                width: 'auto', maxWidth: '125px', flexShrink: 0
              }}
            >
              <option value="This Month">This Month</option>
              <option value="Last Month">Last Month</option>
              <option value="This Quarter">This Quarter</option>
            </select>
          </div>

          {/* Chart Legend */}
          <div style={{ display: 'flex', gap: '12px', flexWrap: 'wrap', marginBottom: '14px', fontSize: '0.75rem', fontWeight: '600' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <span style={{ width: '10px', height: '10px', borderRadius: '50%', backgroundColor: '#2563eb', flexShrink: 0 }} />
              <span style={{ color: '#475569' }}>New Leads</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <span style={{ width: '10px', height: '10px', borderRadius: '50%', backgroundColor: '#8b5cf6', flexShrink: 0 }} />
              <span style={{ color: '#475569' }}>Follow-ups</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <span style={{ width: '10px', height: '10px', borderRadius: '50%', backgroundColor: '#10b981', flexShrink: 0 }} />
              <span style={{ color: '#475569' }}>Converted</span>
            </div>
          </div>

          {/* Curved Interactive SVG Chart & Axis */}
          <div style={{ width: '100%', flex: 1, display: 'flex', flexDirection: 'column', justifyContent: 'center', alignItems: 'center', minHeight: '190px' }}>
            {totalLeadsCount === 0 ? (
              <div style={{ textAlign: 'center', color: '#94a3b8', fontSize: '0.85rem', padding: '24px 0' }}>
                <TrendingUp size={36} style={{ color: '#cbd5e1', margin: '0 auto 8px auto', display: 'block' }} />
                <div style={{ fontWeight: '600' }}>No lead trend activity recorded yet.</div>
                <div style={{ fontSize: '0.75rem', color: '#94a3b8', marginTop: '4px' }}>Trends will populate automatically as leads are added.</div>
              </div>
            ) : (
              <>
                <div style={{ width: '100%', height: '160px', position: 'relative' }}>
                  <svg viewBox="0 0 500 170" style={{ width: '100%', height: '100%' }}>
                    <defs>
                      <linearGradient id="blueGrad" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0%" stopColor="#2563eb" stopOpacity="0.25" />
                        <stop offset="100%" stopColor="#2563eb" stopOpacity="0.0" />
                      </linearGradient>
                      <linearGradient id="greenGrad" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0%" stopColor="#10b981" stopOpacity="0.25" />
                        <stop offset="100%" stopColor="#10b981" stopOpacity="0.0" />
                      </linearGradient>
                    </defs>

                    {/* Grid Lines */}
                    <line x1="0" y1="35" x2="500" y2="35" stroke="#f1f5f9" strokeDasharray="4 4" />
                    <line x1="0" y1="70" x2="500" y2="70" stroke="#f1f5f9" strokeDasharray="4 4" />
                    <line x1="0" y1="105" x2="500" y2="105" stroke="#f1f5f9" strokeDasharray="4 4" />
                    <line x1="0" y1="140" x2="500" y2="140" stroke="#f1f5f9" strokeDasharray="4 4" />

                    {/* Converted Green Line & Area */}
                    <path d="M 0 130 Q 80 110 160 120 T 320 100 T 500 70 L 500 160 L 0 160 Z" fill="url(#greenGrad)" />
                    <path d="M 0 130 Q 80 110 160 120 T 320 100 T 500 70" fill="none" stroke="#10b981" strokeWidth="3" />

                    {/* Follow-ups Purple Line */}
                    <path d="M 0 100 Q 80 70 160 85 T 320 65 T 500 35" fill="none" stroke="#8b5cf6" strokeWidth="3" />

                    {/* New Leads Blue Line & Area */}
                    <path d="M 0 140 Q 80 90 160 110 T 320 80 T 500 45 L 500 160 L 0 160 Z" fill="url(#blueGrad)" />
                    <path d="M 0 140 Q 80 90 160 110 T 320 80 T 500 45" fill="none" stroke="#2563eb" strokeWidth="3" />

                    {/* Data points */}
                    <circle cx="160" cy="110" r="4" fill="#2563eb" />
                    <circle cx="320" cy="80" r="4" fill="#2563eb" />
                    <circle cx="500" cy="45" r="4" fill="#2563eb" />
                  </svg>
                </div>

                {/* X-Axis Dates */}
                <div style={{ display: 'flex', justifyContent: 'space-between', color: '#94a3b8', fontSize: '0.72rem', marginTop: '6px', padding: '0 4px', width: '100%' }}>
                  <span>Day 1</span>
                  <span>Day 5</span>
                  <span>Day 10</span>
                  <span>Day 15</span>
                  <span>Day 20</span>
                  <span>Day 30</span>
                </div>
              </>
            )}
          </div>
        </div>

        {/* CARD 2: LEAD SOURCE DONUT CHART */}
        <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column', height: '100%', justifyContent: 'space-between', boxSizing: 'border-box', overflow: 'hidden' }}>
          <div className="dashboard-card-header" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', gap: '8px' }}>
            <h3 className="dashboard-card-title" style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px', whiteSpace: 'nowrap', flexShrink: 0 }}>
              <Layers size={20} style={{ color: '#10b981', flexShrink: 0 }} />
              <span>Lead Source</span>
            </h3>
            <select 
              className="dashboard-card-select"
              value={sourceFilter} 
              onChange={(e) => setSourceFilter(e.target.value)}
              style={{
                fontSize: '0.78rem', fontWeight: '600', padding: '4px 10px',
                borderRadius: '8px', border: '1px solid #cbd5e1', backgroundColor: '#ffffff', cursor: 'pointer',
                width: 'auto', maxWidth: '125px', flexShrink: 0
              }}
            >
              <option value="This Month">This Month</option>
              <option value="All Time">All Time</option>
            </select>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '16px', flex: 1 }}>
            {/* Donut Chart graphic */}
            <div 
              style={{ position: 'relative', width: '120px', height: '120px', flexShrink: 0, cursor: 'pointer' }}
              title={isEmployeeRole ? 'Click to view your assigned leads' : 'Click to view Sales leads'}
              onClick={() => navigate(isEmployeeRole ? '/leads/my' : '/leads?sales_only=1')}
            >
              <svg viewBox="0 0 36 36" style={{ width: '100%', height: '100%', transform: 'rotate(-90deg)' }}>
                {/* Background Ring */}
                <circle cx="18" cy="18" r="15.915" fill="none" stroke="#f1f5f9" strokeWidth="4.5" />
                
                {/* Dynamic Segments based on sourceBreakdown */}
                {(() => {
                  let accumulatedOffset = 0;
                  return sourceBreakdown.map((item) => {
                    const dashVal = item.percentage;
                    const offsetVal = -accumulatedOffset;
                    accumulatedOffset += item.percentage;
                    const querySource = item.name === 'Others' ? '' : item.name.replace(' Ads', '').replace(' Import', '').toUpperCase();
                    const targetUrl = isEmployeeRole 
                      ? (querySource ? `/leads/my?source=${querySource}` : '/leads/my') 
                      : (querySource ? `/leads?source=${querySource}&sales_only=1` : '/leads?sales_only=1');
                    return (
                      <circle
                        key={item.name}
                        cx="18"
                        cy="18"
                        r="15.915"
                        fill="none"
                        stroke={item.color}
                        strokeWidth="4.5"
                        strokeDasharray={`${dashVal} ${100 - dashVal}`}
                        strokeDashoffset={offsetVal}
                        style={{ cursor: 'pointer', transition: 'stroke-width 0.2s' }}
                        onClick={(e) => {
                          e.stopPropagation();
                          navigate(targetUrl);
                        }}
                      >
                        <title>{`${item.name}: ${item.count} leads (${item.percentage}%) - Click to filter`}</title>
                      </circle>
                    );
                  });
                })()}
              </svg>
              {/* Inner Hole text */}
              <div style={{
                position: 'absolute', top: 0, left: 0, right: 0, bottom: 0,
                display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center',
                textAlign: 'center', pointerEvents: 'none'
              }}>
                <span style={{ fontSize: '1.1rem', fontWeight: '800', color: '#0f172a', lineHeight: '1' }}>
                  {totalLeadsCount.toLocaleString()}
                </span>
                <span style={{ fontSize: '0.65rem', color: '#64748b', fontWeight: '600', marginTop: '2px' }}>
                  {isEmployeeRole ? 'Assigned Leads' : 'Sales Leads'}
                </span>
              </div>
            </div>

            {/* Legend List */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', flex: 1, overflow: 'hidden' }}>
              {sourceBreakdown.map((item) => {
                const querySource = item.name === 'Others' ? '' : item.name.replace(' Ads', '').replace(' Import', '').toUpperCase();
                const targetUrl = isEmployeeRole 
                  ? (querySource ? `/leads/my?source=${querySource}` : '/leads/my') 
                  : (querySource ? `/leads?source=${querySource}&sales_only=1` : '/leads?sales_only=1');
                return (
                  <div 
                    key={item.name} 
                    onClick={() => navigate(targetUrl)}
                    style={{ 
                      display: 'flex', justifyContent: 'space-between', alignItems: 'center', 
                      fontSize: '0.78rem', cursor: 'pointer', padding: '3px 6px', borderRadius: '6px',
                      transition: 'background-color 0.15s ease'
                    }}
                    onMouseEnter={(e) => e.currentTarget.style.backgroundColor = '#f1f5f9'}
                    onMouseLeave={(e) => e.currentTarget.style.backgroundColor = 'transparent'}
                    title={`Filter by ${item.name}`}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px', minWidth: 0 }}>
                      <span style={{ width: '8px', height: '8px', borderRadius: '50%', backgroundColor: item.color, flexShrink: 0 }} />
                      <span style={{ color: '#475569', fontWeight: '600', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{item.name}</span>
                    </div>
                    <span style={{ color: '#0f172a', fontWeight: '700', whiteSpace: 'nowrap', marginLeft: '6px', flexShrink: 0 }}>
                      {item.count}&nbsp;<span style={{ color: '#94a3b8', fontWeight: '500' }}>({item.percentage}%)</span>
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
        </div>

        {/* CARD 3: LEAD STATUS FUNNEL */}
        <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column', height: '100%', justifyContent: 'space-between', boxSizing: 'border-box', overflow: 'hidden' }}>
          <div className="dashboard-card-header" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', gap: '8px' }}>
            <h3 className="dashboard-card-title" style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px', whiteSpace: 'nowrap', flexShrink: 0 }}>
              <Filter size={20} style={{ color: '#7c3aed', flexShrink: 0 }} />
              <span>Lead Status Funnel</span>
            </h3>
            <select 
              className="dashboard-card-select"
              value={funnelFilter} 
              onChange={(e) => setFunnelFilter(e.target.value)}
              style={{
                fontSize: '0.78rem', fontWeight: '600', padding: '4px 10px',
                borderRadius: '8px', border: '1px solid #cbd5e1', backgroundColor: '#ffffff', cursor: 'pointer',
                width: 'auto', maxWidth: '125px', flexShrink: 0
              }}
            >
              <option value="All Leads">All Leads</option>
              <option value="Meta Leads">Meta Leads</option>
            </select>
          </div>

          {/* Lead Status Funnel Visualization */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: '9px', width: '100%', flex: 1, justifyContent: 'center' }}>
            {funnelStages.map((stage) => {
              const stageStatusMap = {
                'New Leads': 'NEW LEAD',
                'Assigned Leads': '',
                'Contacted': 'CONTACTED',
                'Interested': 'INTERESTED',
                'Proposal Sent': 'PROPOSAL SENT',
                'Follow-up': 'FOLLOW_UP',
                'Converted': 'WON'
              };
              const mappedStatus = stageStatusMap[stage.label] || '';
              const params = new URLSearchParams();
              if (mappedStatus) params.append('status', mappedStatus);
              if (funnelFilter === 'Meta Leads') params.append('source', 'META');
              if (!isEmployeeRole) params.append('sales_only', '1');
              const qs = params.toString();
              const targetUrl = `${isEmployeeRole ? '/leads/my' : '/leads'}${qs ? `?${qs}` : ''}`;

              return (
                <div 
                  key={stage.label}
                  onClick={() => navigate(targetUrl)}
                  style={{
                    width: '100%',
                    backgroundColor: stage.color,
                    borderRadius: '10px',
                    padding: '8px 14px',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '5px',
                    color: '#ffffff',
                    boxShadow: '0 2px 6px rgba(0,0,0,0.06)',
                    boxSizing: 'border-box',
                    transition: 'all 0.2s ease',
                    cursor: 'pointer'
                  }}
                  onMouseEnter={(e) => {
                    e.currentTarget.style.transform = 'translateY(-1px)';
                    e.currentTarget.style.boxShadow = '0 4px 10px rgba(0,0,0,0.12)';
                  }}
                  onMouseLeave={(e) => {
                    e.currentTarget.style.transform = 'translateY(0)';
                    e.currentTarget.style.boxShadow = '0 2px 6px rgba(0,0,0,0.06)';
                  }}
                  title={`Filter by ${stage.label} (${stage.count} leads)`}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px', minWidth: 0 }}>
                      <span style={{ width: '7px', height: '7px', borderRadius: '50%', backgroundColor: '#ffffff', flexShrink: 0 }} />
                      <span style={{ fontSize: '0.78rem', fontWeight: '700', whiteSpace: 'nowrap' }}>{stage.label}</span>
                    </div>
                    <span style={{ fontSize: '0.78rem', fontWeight: '800', whiteSpace: 'nowrap', marginLeft: '10px', flexShrink: 0 }}>
                      {stage.count.toLocaleString()}&nbsp;<span style={{ opacity: 0.9, fontWeight: '500' }}>({stage.percentage}%)</span>
                    </span>
                  </div>
                  {/* Visual Progress Bar inside the pill */}
                  <div style={{ width: '100%', height: '3.5px', backgroundColor: 'rgba(255, 255, 255, 0.28)', borderRadius: '2px', overflow: 'hidden' }}>
                    <div 
                      style={{ 
                        width: `${Math.min(100, Math.max(0, stage.percentage))}%`, 
                        height: '100%', 
                        backgroundColor: '#ffffff', 
                        borderRadius: '2px',
                        transition: 'width 0.4s ease'
                      }} 
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* 3.5. WON – AWAITING SUPPORT CONVERSION (SALES ACTION QUEUE) */}
      {isSalesDashboard && canViewPendingConversions && (
        <div
          className="content-card"
          style={{
            borderRadius: '18px',
            padding: '22px 24px',
            marginBottom: '20px',
            border: '1px solid #fde68a',
            background: 'linear-gradient(135deg, #fffbeb 0%, #ffffff 48%)'
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '12px', flexWrap: 'wrap', marginBottom: '14px' }}>
            <div>
              <h3 style={{ fontSize: '1.05rem', fontWeight: 800, color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                <Award size={20} style={{ color: '#d97706' }} />
                WON – Awaiting Support Conversion
                <span style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  minWidth: '24px',
                  height: '24px',
                  padding: '0 8px',
                  borderRadius: '9999px',
                  backgroundColor: pendingConversions.length > 0 ? '#fef3c7' : '#f1f5f9',
                  color: pendingConversions.length > 0 ? '#92400e' : '#475569',
                  fontSize: '0.76rem',
                  fontWeight: 800
                }}>
                  {pendingConversions.length}
                </span>
              </h3>
              <p style={{ margin: '5px 0 0', fontSize: '0.8rem', color: '#64748b' }}>
                Finance-confirmed WON deals stay under Sales until the responsible Sales user converts them to Support.
              </p>
            </div>
            <Link
              to="/leads?status=WON&sales_only=1"
              style={{ fontSize: '0.8rem', color: '#b45309', fontWeight: 700, textDecoration: 'none', display: 'flex', alignItems: 'center', gap: '4px' }}
            >
              View WON Leads <ArrowUpRight size={15} />
            </Link>
          </div>

          {pendingConversionsLoading && pendingConversions.length === 0 ? (
            <div style={{ fontSize: '0.82rem', color: '#94a3b8', padding: '8px 0' }}>
              Loading pending conversions…
            </div>
          ) : pendingConversions.length === 0 ? (
            <div style={{ display: 'flex', alignItems: 'center', gap: '10px', padding: '10px 12px', background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: '11px' }}>
              <CheckCircle size={19} style={{ color: '#059669', flexShrink: 0 }} />
              <div>
                <div style={{ fontSize: '0.84rem', fontWeight: 700, color: '#0f172a' }}>No WON deals awaiting conversion</div>
                <div style={{ fontSize: '0.76rem', color: '#64748b' }}>Every Finance-confirmed WON deal has already been handed to Support.</div>
              </div>
            </div>
          ) : (
            <div className="table-responsive">
              <table className="custom-table" style={{ width: '100%', fontSize: '0.82rem' }}>
                <thead>
                  <tr style={{ borderBottom: '1px solid #e2e8f0', textAlign: 'left' }}>
                    <th style={{ padding: '8px 10px' }}>Customer</th>
                    <th style={{ padding: '8px 10px' }}>Company</th>
                    <th style={{ padding: '8px 10px' }}>Payment Confirmed</th>
                    <th style={{ padding: '8px 10px' }}>Amount</th>
                    <th style={{ padding: '8px 10px' }}>Sales Owner</th>
                    <th style={{ padding: '8px 10px' }}>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {pendingConversions.map((row) => (
                    <tr
                      key={row.lead_id}
                      style={{ borderBottom: '1px solid #f1f5f9' }}
                    >
                      <td style={{ padding: '10px' }}>
                        <button
                          type="button"
                          onClick={() => navigate(row.lead_url || `/leads?openLeadId=${row.lead_id}`)}
                          style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: '#1e40af', fontWeight: 700, textAlign: 'left' }}
                        >
                          {row.customer_name || `Lead #${row.lead_id}`}
                        </button>
                      </td>
                      <td style={{ padding: '10px' }}>{row.company_name || '—'}</td>
                      <td style={{ padding: '10px', color: '#475569' }}>{formatLocalDateTime(row.payment_confirmed_at)}</td>
                      <td style={{ padding: '10px', fontWeight: 800, color: '#047857' }}>
                        ₹{Number(row.amount || 0).toLocaleString('en-IN', { maximumFractionDigits: 2 })}
                      </td>
                      <td style={{ padding: '10px' }}>{row.sales_employee_name || '—'}</td>
                      <td style={{ padding: '10px' }}>
                        <div style={{ display: 'flex', gap: '7px', flexWrap: 'wrap' }}>
                          <button
                            type="button"
                            className="btn btn-outline"
                            onClick={() => navigate(row.lead_url || `/leads?openLeadId=${row.lead_id}`)}
                            style={{ fontSize: '0.75rem', fontWeight: 700, padding: '5px 9px' }}
                          >
                            View Lead
                          </button>
                          <button
                            type="button"
                            className="btn btn-primary"
                            onClick={() => setConvertToSupportTarget(row)}
                            style={{
                              fontSize: '0.75rem',
                              fontWeight: 800,
                              padding: '5px 10px',
                              backgroundColor: '#6d28d9',
                              borderColor: '#6d28d9',
                              display: 'inline-flex',
                              alignItems: 'center',
                              gap: '5px'
                            }}
                          >
                            Convert <ArrowUpRight size={13} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* 4. ROW 3: RECENT LEADS & FOLLOW-UP REMINDERS (2 COLUMNS GRID) */}
      <div className="dashboard-tables-grid">
        {/* CARD 1: RECENT LEADS TABLE */}
        <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column', height: '100%' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
            <h3 style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Users size={20} style={{ color: '#2563eb' }} /> {isEmployeeRole ? 'My Recent Assigned Leads' : 'Recent Sales Leads'}
            </h3>
            <Link to={isEmployeeRole ? '/leads/my' : '/leads?sales_only=1'} style={{ fontSize: '0.82rem', color: '#2563eb', fontWeight: '700', textDecoration: 'none', display: 'flex', alignItems: 'center', gap: '4px' }}>
              View All <ArrowUpRight size={15} />
            </Link>
          </div>

          <div className="table-responsive" style={{ flex: 1 }}>
            <table className="custom-table" style={{ width: '100%', fontSize: '0.82rem' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid #e2e8f0', textAlign: 'left' }}>
                  <th style={{ padding: '8px 10px' }}>#</th>
                  <th style={{ padding: '8px 10px' }}>Name</th>
                  <th style={{ padding: '8px 10px' }}>Phone</th>
                  <th style={{ padding: '8px 10px' }}>Source</th>
                  <th style={{ padding: '8px 10px' }}>Status</th>
                  <th style={{ padding: '8px 10px' }}>Assigned To</th>
                  <th style={{ padding: '8px 10px' }}>Date</th>
                </tr>
              </thead>
              <tbody>
                {recentLeads.length === 0 ? (
                  <tr>
                    <td colSpan="7" className="text-center py-4 text-muted">No recent leads found.</td>
                  </tr>
                ) : (
                  recentLeads.map((ld, idx) => {
                    const srcStyle = getSourceBadgeColor(ld.source);
                    const stStyle = getStatusBadgeColor(ld.status);
                    return (
                      <tr 
                        key={ld.id} 
                        style={{ borderBottom: '1px solid #f1f5f9', cursor: 'pointer', transition: 'background-color 0.15s ease' }}
                        onClick={() => navigate(`/leads?openLeadId=${ld.id}`)}
                        onMouseEnter={(e) => e.currentTarget.style.backgroundColor = '#f8fafc'}
                        onMouseLeave={(e) => e.currentTarget.style.backgroundColor = 'transparent'}
                        title={`Click to view details for ${ld.name || 'Lead'}`}
                      >
                        <td style={{ padding: '10px' }}>{idx + 1}</td>
                        <td style={{ padding: '10px' }}>
                          <strong style={{ color: '#1e40af' }}>{ld.name}</strong>
                        </td>
                        <td style={{ padding: '10px' }}>{ld.phone}</td>
                        <td style={{ padding: '10px' }}>
                          <span style={{ padding: '3px 8px', borderRadius: '6px', backgroundColor: srcStyle.bg, color: srcStyle.color, fontWeight: '700', fontSize: '0.72rem' }}>
                            {ld.source || 'Manual'}
                          </span>
                        </td>
                        <td style={{ padding: '10px' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                            <span style={{ padding: '3px 8px', borderRadius: '12px', backgroundColor: stStyle.bg, color: stStyle.color, fontWeight: '700', fontSize: '0.72rem' }}>
                              {ld.status || 'NEW LEAD'}
                            </span>
                            {ld.is_trial_expired && (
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
                        <td style={{ padding: '10px' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                            <div style={{ width: '22px', height: '22px', borderRadius: '50%', backgroundColor: '#e2e8f0', color: '#475569', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '0.7rem', fontWeight: '700' }}>
                              {(ld.assigned_employee_name || 'U')[0]}
                            </div>
                            <span>{ld.assigned_employee_name || 'Unassigned'}</span>
                          </div>
                        </td>
                        <td style={{ padding: '10px', color: '#64748b' }}>
                          {formatDateDDMMYYYY(ld.created_at)}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>

        {/* CARD 2: FOLLOW-UP REMINDERS */}
        <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column', height: '100%' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
            <h3 style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Clock size={20} style={{ color: '#f59e0b' }} /> Follow-up Reminders
            </h3>
            <Link to="/communication/followups" style={{ fontSize: '0.82rem', color: '#2563eb', fontWeight: '700', textDecoration: 'none', display: 'flex', alignItems: 'center', gap: '4px' }}>
              View All <ArrowUpRight size={15} />
            </Link>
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
                title="All Caught Up!"
                description="No overdue, today, or upcoming follow-up reminders right now."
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
                      <DashboardFollowupItem
                        key={item.id}
                        item={item}
                        overdue
                        busy={followupBusyId === item.id}
                        onOpen={() => navigate(item.lead_id ? `/leads?openLeadId=${item.lead_id}` : '/communication/followups')}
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
                      <DashboardFollowupItem
                        key={item.id}
                        item={item}
                        busy={followupBusyId === item.id}
                        onOpen={() => navigate(item.lead_id ? `/leads?openLeadId=${item.lead_id}` : '/communication/followups')}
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
                      <DashboardFollowupItem
                        key={item.id}
                        item={item}
                        busy={followupBusyId === item.id}
                        onOpen={() => navigate(item.lead_id ? `/leads?openLeadId=${item.lead_id}` : '/communication/followups')}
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

      {/* 5. ROW 4: TOP PERFORMING TEAM (Only for ADMIN & MANAGER) */}
      {user?.role?.toUpperCase() !== 'EMPLOYEE' && (
        <div className="dashboard-bottom-grid">
          <div className="content-card" style={{ borderRadius: '18px', padding: '24px', display: 'flex', flexDirection: 'column', height: '100%' }}>
            <div className="dashboard-card-header" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
              <h3 className="dashboard-card-title" style={{ fontSize: '1.05rem', fontWeight: '800', color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Award size={20} style={{ color: '#f59e0b' }} /> Top Performing Team
              </h3>
              <select 
                className="dashboard-card-select"
                value={teamFilter} 
                onChange={(e) => setTeamFilter(e.target.value)}
                style={{
                  fontSize: '0.78rem', fontWeight: '600', padding: '4px 8px',
                  borderRadius: '8px', border: '1px solid #e2e8f0', backgroundColor: '#ffffff', cursor: 'pointer',
                  width: 'auto', maxWidth: '115px', flexShrink: 0
                }}
              >
                <option value="This Month">This Month</option>
              </select>
            </div>

            <div className="table-responsive" style={{ flex: 1 }}>
              <table className="custom-table" style={{ width: '100%', fontSize: '0.8rem' }}>
                <thead>
                  <tr style={{ borderBottom: '1px solid #e2e8f0', textAlign: 'left' }}>
                    <th style={{ padding: '6px 8px' }}>#</th>
                    <th style={{ padding: '6px 8px' }}>Name</th>
                    <th style={{ padding: '6px 8px' }}>Total Leads</th>
                    <th style={{ padding: '6px 8px' }}>Calls</th>
                    <th style={{ padding: '6px 8px' }}>Follow-ups</th>
                    <th style={{ padding: '6px 8px' }}>Converted</th>
                  </tr>
                </thead>
                <tbody>
                  {teamMembers.length === 0 ? (
                    <tr>
                      <td colSpan="6" className="text-center py-4 text-muted">No team performance records available.</td>
                    </tr>
                  ) : (
                    teamMembers.map((tm, idx) => (
                      <tr 
                        key={tm.id} 
                        style={{ borderBottom: '1px solid #f1f5f9', cursor: 'pointer', transition: 'background-color 0.15s ease' }}
                        onClick={() => navigate(
                          isEmployeeRole
                            ? `/leads?assigned_to=${tm.id}`
                            : `/leads?assigned_to=${tm.id}&sales_only=1`
                        )}
                        onMouseEnter={(e) => e.currentTarget.style.backgroundColor = '#f8fafc'}
                        onMouseLeave={(e) => e.currentTarget.style.backgroundColor = 'transparent'}
                        title={`Filter leads assigned to ${tm.name}`}
                      >
                        <td style={{ padding: '8px' }}>{idx + 1}</td>
                        <td style={{ padding: '8px' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                            <div style={{ width: '24px', height: '24px', borderRadius: '50%', backgroundColor: '#3b82f6', color: '#ffffff', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '0.72rem', fontWeight: '700' }}>
                              {tm.avatar}
                            </div>
                            <strong style={{ color: '#1e40af' }}>{tm.name}</strong>
                          </div>
                        </td>
                        <td style={{ padding: '8px' }}>{tm.leads}</td>
                        <td style={{ padding: '8px' }}>{tm.calls}</td>
                        <td style={{ padding: '8px' }}>{tm.followups}</td>
                        <td style={{ padding: '8px', fontWeight: '700', color: '#059669' }}>{tm.converted}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
        </>
      )}

      <ConvertToSupportDialog
        isOpen={Boolean(convertToSupportTarget)}
        lead={convertToSupportTarget}
        onClose={() => setConvertToSupportTarget(null)}
        onConfirm={handleConvertPending}
      />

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
          refreshFollowupQueues();
        }}
      />

    </div>
  );
};

export default Dashboard;
