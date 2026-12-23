import React, { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertCircle,
  Award,
  Briefcase,
  CalendarClock,
  ChevronDown,
  ChevronRight,
  Clock,
  Layers,
  PhoneCall,
  RefreshCw,
  Target,
  TrendingUp,
  UserCheck,
  UserPlus,
  Users,
  X
} from 'lucide-react';
import API from '../../services/api';
import {
  ACTIVITY_TYPE_OPTIONS,
  ActivityList,
  EmptyState,
  EmployeeDetailView,
  ErrorState,
  LEAD_STATUS_OPTIONS,
  LeadsTable,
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
  formatDateLabel,
  formatDateTime,
  formatNumber,
  formatPercent,
  initialsFor,
  roleLabel
} from './salesLeadUtils';

const EMPTY_FILTERS = {
  sales_lead_id: '',
  employee_id: '',
  lead_status: '',
  activity_type: '',
  search: '',
  start_date: '',
  end_date: ''
};

const roleTone = (role) => {
  const token = String(role || '').toUpperCase();
  if (token === 'SALES_MANAGER' || token === 'MANAGER' || token === 'ADMIN') return 'blue';
  if (token === 'SALES_LEAD') return 'violet';
  return 'green';
};

const HierarchyNode = ({ node, depth, collapsed, onToggle, onView, onFilterBranch }) => {
  const hasChildren = Array.isArray(node.children) && node.children.length > 0;
  const isCollapsed = collapsed.has(node.employee_id);
  const metrics = node.metrics || {};
  const totals = node.totals || metrics;

  return (
    <div className="sl-tree-node-wrap">
      <div
        className="sl-tree-node sl-card"
        style={{ marginLeft: `${Math.min(depth, 6) * 24}px` }}
      >
        <div className="sl-tree-node-main">
          {hasChildren ? (
            <button
              type="button"
              className="sl-tree-toggle"
              onClick={() => onToggle(node.employee_id)}
              aria-label={isCollapsed ? 'Expand branch' : 'Collapse branch'}
            >
              {isCollapsed ? <ChevronRight size={16} /> : <ChevronDown size={16} />}
            </button>
          ) : (
            <span className="sl-tree-toggle-spacer" />
          )}
          <span className={`sl-avatar sl-tone-bg-${roleTone(node.role)}`}>
            {initialsFor(node.name)}
          </span>
          <div className="sl-tree-node-info">
            <div className="sl-tree-node-title">
              <strong>{node.name}</strong>
              <span className={`sl-role-pill sl-role-${roleTone(node.role)}`}>
                {roleLabel(node.role)}
              </span>
              {node.status && node.status !== 'ACTIVE' && (
                <span className="sl-pill sl-pill-red">{node.status}</span>
              )}
            </div>
            <div className="sl-tree-node-sub">
              {node.employee_code || `#${node.employee_id}`}
              {node.designation ? ` \u00B7 ${node.designation}` : ''}
              {node.manager_name ? ` \u00B7 Reports to ${node.manager_name}` : ''}
              {hasChildren ? ` \u00B7 ${formatNumber(node.team_size)} in branch` : ''}
            </div>
          </div>
          <div className="sl-tree-node-actions">
            {hasChildren && node.role === 'SALES_LEAD' && onFilterBranch && (
              <button
                type="button"
                className="sl-btn sl-btn-ghost sl-btn-sm"
                onClick={() => onFilterBranch(node)}
              >
                Filter team
              </button>
            )}
            <button
              type="button"
              className="sl-btn sl-btn-outline sl-btn-sm"
              onClick={() => onView(node)}
            >
              View Details
            </button>
          </div>
        </div>

        <div className="sl-tree-metrics">
          <div className="sl-tree-metric">
            <span>Leads</span>
            <strong>{formatNumber(metrics.total_leads ?? metrics.assigned_leads)}</strong>
          </div>
          <div className="sl-tree-metric">
            <span>Connected Calls</span>
            <strong>{formatNumber(metrics.connected_calls ?? metrics.completed_calls)}</strong>
          </div>
          <div className="sl-tree-metric">
            <span>Pending Follow-ups</span>
            <strong>{formatNumber(metrics.pending_followups)}</strong>
          </div>
          <div className="sl-tree-metric">
            <span>Won / Lost</span>
            <strong>
              {formatNumber(metrics.won_leads)} / {formatNumber(metrics.lost_leads)}
            </strong>
          </div>
          <div className="sl-tree-metric">
            <span>Revenue</span>
            <strong>{formatCurrency(metrics.revenue)}</strong>
          </div>
          <div className="sl-tree-metric">
            <span>Achievement</span>
            <strong>{formatPercent(metrics.achievement_percentage)}</strong>
          </div>
          {hasChildren && (
            <>
              <div className="sl-tree-metric sl-tree-metric-branch">
                <span>Branch Leads</span>
                <strong>{formatNumber(totals.total_leads)}</strong>
              </div>
              <div className="sl-tree-metric sl-tree-metric-branch">
                <span>Branch Revenue</span>
                <strong>{formatCurrency(totals.revenue)}</strong>
              </div>
              <div className="sl-tree-metric sl-tree-metric-branch">
                <span>Branch Target</span>
                <strong>{formatCurrency(totals.target_amount)}</strong>
              </div>
            </>
          )}
        </div>
      </div>

      {hasChildren && !isCollapsed && (
        <div className="sl-tree-children">
          {node.children.map((child) => (
            <HierarchyNode
              key={child.employee_id}
              node={child}
              depth={depth + 1}
              collapsed={collapsed}
              onToggle={onToggle}
              onView={onView}
              onFilterBranch={onFilterBranch}
            />
          ))}
        </div>
      )}
    </div>
  );
};

const SalesHierarchyPage = () => {
  const [period, setPeriod] = useState(() => createDefaultPeriod('monthly'));
  const [overview, setOverview] = useState(null);
  const [options, setOptions] = useState(null);
  const [overviewLoading, setOverviewLoading] = useState(true);
  const [overviewRefreshing, setOverviewRefreshing] = useState(false);
  const [overviewError, setOverviewError] = useState('');

  const [activeTab, setActiveTab] = useState('overview');
  const [collapsed, setCollapsed] = useState(() => new Set());

  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [appliedFilters, setAppliedFilters] = useState(EMPTY_FILTERS);

  const [leadsData, setLeadsData] = useState(null);
  const [leadsLoading, setLeadsLoading] = useState(false);
  const [leadsError, setLeadsError] = useState('');
  const [leadPage, setLeadPage] = useState(1);
  const [leadRefreshKey, setLeadRefreshKey] = useState(0);

  const [activitiesData, setActivitiesData] = useState(null);
  const [activitiesLoading, setActivitiesLoading] = useState(false);
  const [activitiesError, setActivitiesError] = useState('');
  const [activityPage, setActivityPage] = useState(1);
  const [activityRefreshKey, setActivityRefreshKey] = useState(0);

  const [selectedEmployee, setSelectedEmployee] = useState(null);
  const [employeeDetail, setEmployeeDetail] = useState(null);
  const [employeeLoading, setEmployeeLoading] = useState(false);
  const [employeeError, setEmployeeError] = useState('');

  const [timelineState, setTimelineState] = useState({
    open: false,
    lead: null,
    loading: false,
    error: '',
    data: null
  });

  const [showAssign, setShowAssign] = useState(false);
  const [assignForm, setAssignForm] = useState({ employee_id: '', manager_employee_id: '' });
  const [assigning, setAssigning] = useState(false);
  const [assignError, setAssignError] = useState('');
  const [assignSuccess, setAssignSuccess] = useState('');

  const fetchOverview = async (silent = false) => {
    if (silent) setOverviewRefreshing(true);
    else setOverviewLoading(true);
    try {
      const res = await API.get('/sales-lead/hierarchy/overview', {
        params: buildPeriodParams(period),
        skipCache: true
      });
      setOverview(res.data);
      setOverviewError('');
    } catch (err) {
      console.error('Failed to load hierarchy overview:', err);
      setOverviewError(apiErrorMessage(err, 'Unable to load the sales hierarchy.'));
    } finally {
      setOverviewLoading(false);
      setOverviewRefreshing(false);
    }
  };

  const fetchOptions = async () => {
    try {
      const res = await API.get('/sales-lead/hierarchy/options', { skipCache: true });
      setOptions(res.data);
    } catch (err) {
      console.error('Failed to load hierarchy options:', err);
      setOptions(null);
    }
  };

  const refreshHierarchy = async () => {
    await Promise.all([fetchOverview(true), fetchOptions()]);
  };

  useEffect(() => {
    fetchOverview();
  }, [
    period.period_type,
    period.period_year,
    period.period_month,
    period.start_date,
    period.end_date
  ]);

  useEffect(() => {
    fetchOptions();
  }, []);

  useEffect(() => {
    if (activeTab !== 'leads') return;
    let cancelled = false;
    const load = async () => {
      setLeadsLoading(true);
      try {
        const params = {
          ...buildPeriodParams(period),
          page: leadPage,
          page_size: 25,
          ...(appliedFilters.sales_lead_id
            ? { sales_lead_id: appliedFilters.sales_lead_id }
            : {}),
          ...(appliedFilters.employee_id ? { employee_id: appliedFilters.employee_id } : {}),
          ...(appliedFilters.lead_status ? { lead_status: appliedFilters.lead_status } : {}),
          ...(appliedFilters.search.trim() ? { search: appliedFilters.search.trim() } : {}),
          ...(appliedFilters.start_date ? { start_date: appliedFilters.start_date } : {}),
          ...(appliedFilters.end_date ? { end_date: appliedFilters.end_date } : {})
        };
        const res = await API.get('/sales-lead/hierarchy/leads', {
          params,
          skipCache: true
        });
        if (!cancelled) {
          setLeadsData(res.data);
          setLeadsError('');
        }
      } catch (err) {
        console.error('Failed to load hierarchy leads:', err);
        if (!cancelled) setLeadsError(apiErrorMessage(err, 'Unable to load hierarchy leads.'));
      } finally {
        if (!cancelled) setLeadsLoading(false);
      }
    };
    load();
    return () => {
      cancelled = true;
    };
  }, [
    activeTab,
    leadPage,
    leadRefreshKey,
    appliedFilters,
    period.period_type,
    period.period_year,
    period.period_month,
    period.start_date,
    period.end_date
  ]);

  useEffect(() => {
    if (activeTab !== 'activities') return;
    let cancelled = false;
    const load = async () => {
      setActivitiesLoading(true);
      try {
        const params = {
          page: activityPage,
          page_size: 25,
          ...(appliedFilters.sales_lead_id
            ? { sales_lead_id: appliedFilters.sales_lead_id }
            : {}),
          ...(appliedFilters.employee_id ? { employee_id: appliedFilters.employee_id } : {}),
          ...(appliedFilters.activity_type
            ? { activity_type: appliedFilters.activity_type }
            : {}),
          ...(appliedFilters.lead_status
            ? { lead_status: appliedFilters.lead_status }
            : {}),
          ...(appliedFilters.search.trim() ? { search: appliedFilters.search.trim() } : {}),
          ...(appliedFilters.start_date ? { start_date: appliedFilters.start_date } : {}),
          ...(appliedFilters.end_date ? { end_date: appliedFilters.end_date } : {})
        };
        const res = await API.get('/sales-lead/hierarchy/activities', {
          params,
          skipCache: true
        });
        if (!cancelled) {
          setActivitiesData(res.data);
          setActivitiesError('');
        }
      } catch (err) {
        console.error('Failed to load hierarchy activities:', err);
        if (!cancelled) {
          setActivitiesError(apiErrorMessage(err, 'Unable to load hierarchy activities.'));
        }
      } finally {
        if (!cancelled) setActivitiesLoading(false);
      }
    };
    load();
    return () => {
      cancelled = true;
    };
  }, [activeTab, activityPage, activityRefreshKey, appliedFilters]);

  const openEmployeeDetail = async (node) => {
    const employeeId = node.employee_id || node.id;
    if (!employeeId) return;
    setSelectedEmployee(node);
    setActiveTab('employee');
    setEmployeeLoading(true);
    setEmployeeDetail(null);
    setEmployeeError('');
    try {
      const res = await API.get(`/sales-lead/hierarchy/employees/${employeeId}`, {
        params: { ...buildPeriodParams(period), limit: 100 },
        skipCache: true
      });
      setEmployeeDetail(res.data);
    } catch (err) {
      console.error('Failed to load hierarchy employee detail:', err);
      setEmployeeError(apiErrorMessage(err, 'Unable to load employee details.'));
    } finally {
      setEmployeeLoading(false);
    }
  };

  const applyFilters = (e) => {
    if (e) e.preventDefault();
    setLeadPage(1);
    setActivityPage(1);
    setAppliedFilters({ ...filters });
  };

  const resetFilters = () => {
    setFilters(EMPTY_FILTERS);
    setAppliedFilters(EMPTY_FILTERS);
    setLeadPage(1);
    setActivityPage(1);
  };

  const filterBranch = (node) => {
    const next = {
      ...EMPTY_FILTERS,
      sales_lead_id: String(node.employee_id || node.id || '')
    };
    setFilters(next);
    setAppliedFilters(next);
    setLeadPage(1);
    setActivityPage(1);
    setActiveTab('leads');
  };

  const openLeadTimeline = async (lead) => {
    const leadId = lead.id || lead.lead_id;
    setTimelineState({ open: true, lead, loading: true, error: '', data: null });
    try {
      const res = await API.get(`/sales-lead/hierarchy/leads/${leadId}/timeline`, {
        skipCache: true
      });
      setTimelineState({ open: true, lead, loading: false, error: '', data: res.data });
    } catch (err) {
      console.error('Failed to load lead timeline:', err);
      setTimelineState({
        open: true,
        lead,
        loading: false,
        error: apiErrorMessage(err, 'Unable to load the lead timeline.'),
        data: null
      });
    }
  };

  const toggleCollapsed = (employeeId) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(employeeId)) next.delete(employeeId);
      else next.add(employeeId);
      return next;
    });
  };

  const assignableEmployees = options?.assignable_employees || [];
  const selectedTarget = assignableEmployees.find(
    (emp) => String(emp.employee_id || emp.id) === String(assignForm.employee_id)
  );

  const managerOptions = useMemo(() => {
    if (!options) return [];
    if (!selectedTarget) return options.managers || [];
    const byRole = options.manager_options_by_employee_role || {};
    const role = (selectedTarget.role || '').toUpperCase();
    return byRole[role] || options.managers || [];
  }, [options, selectedTarget]);

  const handleAssignSubmit = async (e) => {
    e.preventDefault();
    setAssignError('');
    setAssignSuccess('');
    if (!assignForm.employee_id || !assignForm.manager_employee_id) {
      setAssignError('Select both an employee and a reporting manager.');
      return;
    }
    setAssigning(true);
    try {
      const res = await API.post('/sales-lead/hierarchy/assign', {
        employee_id: Number(assignForm.employee_id),
        manager_employee_id: Number(assignForm.manager_employee_id)
      });
      setAssignSuccess(res.data?.message || 'Reporting hierarchy updated.');
      setAssignForm({ employee_id: '', manager_employee_id: '' });
      await refreshHierarchy();
    } catch (err) {
      console.error('Failed to update hierarchy:', err);
      setAssignError(apiErrorMessage(err, 'Could not update the reporting hierarchy.'));
    } finally {
      setAssigning(false);
    }
  };

  useEffect(() => {
    if (!timelineState.open) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        setTimelineState({ open: false, lead: null, loading: false, error: '', data: null });
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [timelineState.open]);

  const summary = overview?.summary || overview?.totals || overview?.metrics || {};
  const roots = overview?.roots || overview?.tree || [];
  const salesLeadOptions = (options?.sales_leads || []).map((emp) => ({
    value: emp.employee_id || emp.id,
    label: `${emp.name} (${emp.employee_code || `#${emp.employee_id || emp.id}`})`
  }));
  const employeeOptions = (options?.employees || []).map((emp) => ({
    value: emp.employee_id || emp.id,
    label: `${emp.name} \u00B7 ${roleLabel(emp.role)}`
  }));

  const tabs = [
    { key: 'overview', label: 'Hierarchy Overview' },
    { key: 'leads', label: 'Customer Leads' },
    { key: 'activities', label: 'Activity Log' },
    ...(selectedEmployee ? [{ key: 'employee', label: 'Employee Details' }] : [])
  ];

  return (
    <div className="sl-page">
      <div className="sl-page-header">
        <div className="sl-page-header-left">
          <div className="sl-header-icon">
            <Layers size={24} />
          </div>
          <div>
            <h1>Sales Hierarchy</h1>
            <p>
              Drill down from Sales Manager to Sales Lead, employee and customer leads
              {overview?.period?.label ? ` \u00B7 ${overview.period.label}` : ''}
            </p>
          </div>
        </div>
        <div className="sl-page-header-actions">
          {options?.can_assign && (
            <button
              type="button"
              className="sl-btn sl-btn-primary"
              onClick={() => {
                setShowAssign((prev) => !prev);
                setAssignError('');
                setAssignSuccess('');
              }}
            >
              <UserPlus size={15} /> {showAssign ? 'Close Assignment' : 'Manage Hierarchy'}
            </button>
          )}
          <button
            type="button"
            className="sl-btn sl-btn-outline"
            onClick={refreshHierarchy}
            disabled={overviewRefreshing}
          >
            <RefreshCw size={15} className={overviewRefreshing ? 'sl-spin' : ''} />
            {overviewRefreshing ? 'Refreshing...' : 'Refresh'}
          </button>
        </div>
      </div>

      <PeriodFilter
        period={period}
        onChange={setPeriod}
        onRefresh={() => fetchOverview(true)}
        refreshing={overviewRefreshing}
      />

      {showAssign && options && (
        <div className="sl-card sl-assign-card">
          <div className="sl-card-head">
            <div>
              <h3>Assign Reporting Manager</h3>
              <span className="sl-muted">
                {options.role === 'ADMIN'
                  ? 'Assign Sales Leads under a Sales Manager and Sales Executives under a Sales Lead or Sales Manager.'
                  : 'Reassign Sales Executives within your authorized Sales branch.'}
              </span>
            </div>
          </div>
          <form className="sl-assign-form" onSubmit={handleAssignSubmit}>
            <div className="sl-filter-field">
              <label>Employee</label>
              <select
                value={assignForm.employee_id}
                onChange={(e) => {
                  const value = e.target.value;
                  setAssignForm({ employee_id: value, manager_employee_id: '' });
                  setAssignError('');
                  setAssignSuccess('');
                }}
              >
                <option value="">Select employee</option>
                {assignableEmployees.map((emp) => (
                  <option key={emp.employee_id || emp.id} value={emp.employee_id || emp.id}>
                    {emp.name} ({roleLabel(emp.role)}
                    {emp.manager_name ? ` \u00B7 currently ${emp.manager_name}` : ''})
                  </option>
                ))}
              </select>
            </div>
            <div className="sl-filter-field">
              <label>Reporting Manager</label>
              <select
                value={assignForm.manager_employee_id}
                onChange={(e) =>
                  setAssignForm((prev) => ({ ...prev, manager_employee_id: e.target.value }))
                }
                disabled={!selectedTarget}
              >
                <option value="">Select reporting manager</option>
                {managerOptions.map((mgr) => (
                  <option key={mgr.employee_id || mgr.id} value={mgr.employee_id || mgr.id}>
                    {mgr.name} ({roleLabel(mgr.role)})
                  </option>
                ))}
              </select>
            </div>
            <div className="sl-assign-actions">
              <button
                type="submit"
                className="sl-btn sl-btn-primary"
                disabled={assigning || !selectedTarget}
              >
                {assigning ? 'Saving...' : 'Save Assignment'}
              </button>
            </div>
          </form>
          {selectedTarget && managerOptions.length === 0 && (
            <div className="sl-inline-warning">
              No eligible active managers found in your branch for this role.
            </div>
          )}
          {assignError && (
            <div className="sl-inline-error" role="alert">
              {assignError}
            </div>
          )}
          {assignSuccess && (
            <div className="sl-inline-success" role="status">
              {assignSuccess}
            </div>
          )}
        </div>
      )}

      {overviewLoading && !overview ? (
        <LoadingState label="Loading sales hierarchy..." />
      ) : overviewError && !overview ? (
        <ErrorState message={overviewError} onRetry={() => fetchOverview()} />
      ) : (
        <>
          {overviewError && (
            <div className="sl-inline-error" role="alert">
              {overviewError}
            </div>
          )}

          <div className="sl-tabs" role="tablist" aria-label="Sales hierarchy sections">
            {tabs.map((tab) => (
              <button
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={activeTab === tab.key}
                className={`sl-tab ${activeTab === tab.key ? 'active' : ''}`}
                onClick={() => setActiveTab(tab.key)}
              >
                {tab.label}
              </button>
            ))}
          </div>

          {activeTab !== 'employee' && (
            <form className="sl-card sl-filters-card" onSubmit={applyFilters}>
              <div className="sl-filters-grid">
                <div className="sl-filter-field">
                  <label>Sales Lead</label>
                  <select
                    value={filters.sales_lead_id}
                    onChange={(e) =>
                      setFilters((prev) => ({ ...prev, sales_lead_id: e.target.value }))
                    }
                  >
                    <option value="">All Sales Leads</option>
                    {salesLeadOptions.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="sl-filter-field">
                  <label>Employee</label>
                  <select
                    value={filters.employee_id}
                    onChange={(e) =>
                      setFilters((prev) => ({ ...prev, employee_id: e.target.value }))
                    }
                  >
                    <option value="">All employees</option>
                    {employeeOptions.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="sl-filter-field">
                  <label>Lead Status</label>
                  <select
                    value={filters.lead_status}
                    onChange={(e) =>
                      setFilters((prev) => ({ ...prev, lead_status: e.target.value }))
                    }
                  >
                    <option value="">All statuses</option>
                    {LEAD_STATUS_OPTIONS.map((status) => (
                      <option key={status} value={status}>
                        {status}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="sl-filter-field">
                  <label>Activity Type</label>
                  <select
                    value={filters.activity_type}
                    onChange={(e) =>
                      setFilters((prev) => ({ ...prev, activity_type: e.target.value }))
                    }
                  >
                    {ACTIVITY_TYPE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="sl-filter-field">
                  <label>From date</label>
                  <input
                    type="date"
                    value={filters.start_date}
                    max={filters.end_date || undefined}
                    onChange={(e) =>
                      setFilters((prev) => ({ ...prev, start_date: e.target.value }))
                    }
                  />
                </div>
                <div className="sl-filter-field">
                  <label>To date</label>
                  <input
                    type="date"
                    value={filters.end_date}
                    min={filters.start_date || undefined}
                    onChange={(e) =>
                      setFilters((prev) => ({ ...prev, end_date: e.target.value }))
                    }
                  />
                </div>
                <div className="sl-filter-field sl-filter-search">
                  <label>Search</label>
                  <SearchInput
                    value={filters.search}
                    onChange={(value) => setFilters((prev) => ({ ...prev, search: value }))}
                    placeholder="Lead, employee, phone..."
                  />
                </div>
                <div className="sl-filter-actions">
                  <button type="submit" className="sl-btn sl-btn-primary">
                    Apply Filters
                  </button>
                  <button type="button" className="sl-btn sl-btn-ghost" onClick={resetFilters}>
                    Reset
                  </button>
                </div>
              </div>
            </form>
          )}

          {activeTab === 'overview' && (
            <>
              <section className="sl-section">
                <div className="sl-metric-grid sl-metric-grid-4">
                  <MetricCard
                    label="Team Employees"
                    value={formatNumber(summary.total_employees ?? overview?.employee_count)}
                    sub={`${formatNumber(summary.active_employees)} active`}
                    icon={Users}
                    tone="blue"
                  />
                  <MetricCard
                    label="Total Leads"
                    value={formatNumber(summary.total_leads)}
                    sub={`Contacted ${formatNumber(summary.contacted_leads)} \u00B7 Interested ${formatNumber(summary.interested_leads)}`}
                    icon={UserCheck}
                    tone="indigo"
                  />
                  <MetricCard
                    label="Total Calls"
                    value={formatNumber(summary.total_calls)}
                    sub={`Connected ${formatNumber(summary.connected_calls ?? summary.completed_calls)} \u00B7 Missed ${formatNumber(summary.missed_calls)}`}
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
                    label="Revenue"
                    value={formatCurrency(summary.revenue)}
                    sub={`Collected ${formatCurrency(summary.collected_revenue)}`}
                    icon={TrendingUp}
                    tone="green"
                  />
                  <MetricCard
                    label="Target"
                    value={formatCurrency(summary.target_amount)}
                    sub={`Remaining ${formatCurrency(summary.remaining_target)}`}
                    icon={Target}
                    tone="blue"
                  />
                  <MetricCard
                    label="Achievement"
                    value={formatPercent(summary.achievement_percentage ?? summary.sales_achievement)}
                    sub="Revenue against assigned target"
                    icon={Award}
                    tone="cyan"
                  />
                </div>
              </section>

              <section className="sl-section">
                <div className="sl-card">
                  <div className="sl-card-head">
                    <div>
                      <h3>Reporting Hierarchy</h3>
                      <span className="sl-muted">
                        Manager {'\u2192'} Sales Lead {'\u2192'} Sales Executive
                        {overview?.role_counts
                          ? ` \u00B7 ${formatNumber(overview.role_counts.SALES_MANAGER || 0)} managers, ${formatNumber(overview.role_counts.SALES_LEAD || 0)} leads, ${formatNumber(overview.role_counts.SALES_EXECUTIVE || 0)} executives`
                          : ''}
                      </span>
                    </div>
                  </div>
                  {roots.length === 0 ? (
                    <EmptyState
                      icon={Layers}
                      title="No hierarchy found"
                      hint="Sales employees in your scope will appear here."
                    />
                  ) : (
                    <div className="sl-tree">
                      {roots.map((root) => (
                        <HierarchyNode
                          key={root.employee_id}
                          node={root}
                          depth={0}
                          collapsed={collapsed}
                          onToggle={toggleCollapsed}
                          onView={openEmployeeDetail}
                          onFilterBranch={filterBranch}
                        />
                      ))}
                    </div>
                  )}
                </div>
              </section>
            </>
          )}

          {activeTab === 'leads' && (
            <section className="sl-section">
              <div className="sl-card">
                <div className="sl-card-head">
                  <div>
                    <h3>Customer Leads</h3>
                    <span className="sl-muted">
                      {leadsData ? `${formatNumber(leadsData.total)} leads found` : 'Lead records in your hierarchy'}
                    </span>
                  </div>
                </div>
                {leadsLoading && !leadsData ? (
                  <LoadingState label="Loading leads..." />
                ) : leadsError && !leadsData ? (
                  <ErrorState message={leadsError} onRetry={() => setLeadRefreshKey((k) => k + 1)} />
                ) : (
                  <>
                    {leadsError && <div className="sl-inline-error">{leadsError}</div>}
                    <LeadsTable
                      leads={leadsData?.leads || leadsData?.items || []}
                      showAssigned
                      onViewTimeline={openLeadTimeline}
                      emptyTitle="No leads match the selected filters"
                    />
                    {leadsData && Number(leadsData.pages) > 1 && (
                      <div className="sl-pagination">
                        <button
                          type="button"
                          className="sl-btn sl-btn-outline sl-btn-sm"
                          disabled={leadPage <= 1}
                          onClick={() => setLeadPage((p) => Math.max(1, p - 1))}
                        >
                          Previous
                        </button>
                        <span>
                          Page {leadsData.page} of {leadsData.pages}
                        </span>
                        <button
                          type="button"
                          className="sl-btn sl-btn-outline sl-btn-sm"
                          disabled={leadPage >= leadsData.pages}
                          onClick={() => setLeadPage((p) => p + 1)}
                        >
                          Next
                        </button>
                      </div>
                    )}
                  </>
                )}
              </div>
            </section>
          )}

          {activeTab === 'activities' && (
            <section className="sl-section">
              <div className="sl-card">
                <div className="sl-card-head">
                  <div>
                    <h3>Unified Activity Log</h3>
                    <span className="sl-muted">
                      {activitiesData
                        ? `${formatNumber(activitiesData.total)} activities across leads, calls, notes, follow-ups and status changes`
                        : 'Team activity in your hierarchy'}
                    </span>
                  </div>
                </div>
                {activitiesData?.summary?.by_type && (
                  <div className="sl-summary-chips">
                    {Object.entries(activitiesData.summary.by_type)
                      .sort((a, b) => b[1] - a[1])
                      .slice(0, 8)
                      .map(([type, count]) => (
                        <span className="sl-summary-chip" key={type}>
                          {type.replace(/_/g, ' ')}: {formatNumber(count)}
                        </span>
                      ))}
                  </div>
                )}
                {activitiesLoading && !activitiesData ? (
                  <LoadingState label="Loading activities..." />
                ) : activitiesError && !activitiesData ? (
                  <ErrorState message={activitiesError} onRetry={() => setActivityRefreshKey((k) => k + 1)} />
                ) : (
                  <>
                    {activitiesError && <div className="sl-inline-error">{activitiesError}</div>}
                    <ActivityList
                      activities={activitiesData?.activities || activitiesData?.events || []}
                      emptyTitle="No activities match the selected filters"
                    />
                    {activitiesData && Number(activitiesData.pages) > 1 && (
                      <div className="sl-pagination">
                        <button
                          type="button"
                          className="sl-btn sl-btn-outline sl-btn-sm"
                          disabled={activityPage <= 1}
                          onClick={() => setActivityPage((p) => Math.max(1, p - 1))}
                        >
                          Previous
                        </button>
                        <span>
                          Page {activitiesData.page} of {activitiesData.pages}
                        </span>
                        <button
                          type="button"
                          className="sl-btn sl-btn-outline sl-btn-sm"
                          disabled={activityPage >= activitiesData.pages}
                          onClick={() => setActivityPage((p) => p + 1)}
                        >
                          Next
                        </button>
                      </div>
                    )}
                  </>
                )}
              </div>
            </section>
          )}

          {activeTab === 'employee' && selectedEmployee && (
            <section className="sl-section">
              <button
                type="button"
                className="sl-btn sl-btn-ghost sl-btn-sm sl-back-btn"
                onClick={() => setActiveTab('overview')}
              >
                Back to Hierarchy
              </button>
              {employeeLoading ? (
                <LoadingState label="Loading employee details..." />
              ) : employeeError ? (
                <ErrorState
                  message={employeeError}
                  onRetry={() => openEmployeeDetail(selectedEmployee)}
                />
              ) : employeeDetail ? (
                <EmployeeDetailView data={employeeDetail} />
              ) : null}
            </section>
          )}
        </>
      )}

      {timelineState.open && (
        <div
          className="sl-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Lead activity timeline"
          onClick={(e) => {
            if (e.target === e.currentTarget) {
              setTimelineState({ open: false, lead: null, loading: false, error: '', data: null });
            }
          }}
        >
          <div className="sl-modal">
            <div className="sl-modal-head">
              <div>
                <h3>Lead Timeline</h3>
                <span className="sl-muted">
                  {(timelineState.data?.lead || timelineState.lead)?.name || 'Lead'}
                  {(timelineState.data?.lead || timelineState.lead)?.phone
                    ? ` \u00B7 ${(timelineState.data?.lead || timelineState.lead).phone}`
                    : ''}
                </span>
              </div>
              <button
                type="button"
                className="sl-icon-btn"
                aria-label="Close timeline"
                onClick={() =>
                  setTimelineState({ open: false, lead: null, loading: false, error: '', data: null })
                }
              >
                <X size={18} />
              </button>
            </div>
            <div className="sl-modal-body">
              {timelineState.loading ? (
                <LoadingState label="Loading lead timeline..." />
              ) : timelineState.error ? (
                <ErrorState
                  message={timelineState.error}
                  onRetry={() => openLeadTimeline(timelineState.lead)}
                />
              ) : (
                <>
                  {timelineState.data?.lead && (
                    <div className="sl-lead-summary">
                      <div>
                        <strong>{timelineState.data.lead.name}</strong>
                        <span>{timelineState.data.lead.phone || '-'}</span>
                      </div>
                      <div>
                        <span className="sl-pill sl-pill-blue">
                          {timelineState.data.lead.status || '-'}
                        </span>
                        <span className="sl-muted">
                          {timelineState.data.lead.assigned_employee_name
                            ? `Assigned to ${timelineState.data.lead.assigned_employee_name}`
                            : 'Unassigned'}
                        </span>
                      </div>
                    </div>
                  )}
                  <ActivityList
                    activities={timelineState.data?.timeline || timelineState.data?.activities || []}
                    emptyTitle="No activity recorded for this lead"
                  />
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default SalesHierarchyPage;
