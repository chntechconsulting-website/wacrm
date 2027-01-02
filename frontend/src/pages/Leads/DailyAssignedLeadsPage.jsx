import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  AlertCircle,
  CalendarClock,
  CalendarDays,
  ChevronDown,
  ChevronUp,
  Clock,
  Download,
  Filter,
  Layers,
  Phone,
  RefreshCw,
  RotateCcw,
  Search,
  UserCheck,
  Users,
  X,
} from 'lucide-react';

import API from '../../services/api';
import { formatLeadReceived, formatTimeIST } from '../../utils/dateUtils';
import './DailyAssignedLeadsPage.css';

const DAY_PREVIEW_LIMIT = 20;
const IST_TIME_ZONE = 'Asia/Kolkata';
const MONTHS_SHORT = [
  'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
];

const PRESETS = [
  { key: 'today', label: 'Today' },
  { key: 'yesterday', label: 'Yesterday' },
  { key: 'last7', label: 'Last 7 Days' },
  { key: 'last30', label: 'Last 30 Days' },
  { key: 'thisMonth', label: 'This Month' },
];

const SOURCE_OPTIONS = [
  { value: 'ALL', label: 'All Sources' },
  { value: 'META', label: 'Meta Ads' },
  { value: 'WEBSITE', label: 'Website' },
  { value: 'MANUAL', label: 'Manual' },
  { value: 'EXCEL', label: 'Excel Import' },
  { value: 'CHANNEL_PARTNER', label: 'Channel Partner' },
  { value: 'WHATSAPP_ADS', label: 'WhatsApp Ads' },
];

const METHOD_LABELS = {
  MANUAL: 'Manual',
  AUTOMATIC: 'Auto',
  EXCEL_IMPORT: 'Excel Import',
  OUTBOUND_CALL: 'Outbound Call',
  CALL_DISPOSITION: 'Call Disposition',
  MANUAL_SUPPORT: 'Manual (Support)',
  TRIAL_SUPPORT: 'Trial (Support)',
  TRIAL_SUPPORT_EXECUTIVE: 'Trial (Support Exec)',
  ASSIGNED: 'Assigned (Legacy)',
};

const METHOD_OPTIONS = Object.keys(METHOD_LABELS);

const getIstDate = (offsetDays = 0) => {
  const shifted = new Date(Date.now() + offsetDays * 86400000);
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: IST_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(shifted);
  const values = {};
  parts.forEach((part) => {
    if (part.type !== 'literal') values[part.type] = part.value;
  });
  return `${values.year}-${values.month}-${values.day}`;
};

const getPresetRange = (key) => {
  if (key === 'today') {
    const day = getIstDate(0);
    return { from: day, to: day };
  }
  if (key === 'yesterday') {
    const day = getIstDate(-1);
    return { from: day, to: day };
  }
  if (key === 'last7') {
    return { from: getIstDate(-6), to: getIstDate(0) };
  }
  if (key === 'last30') {
    return { from: getIstDate(-29), to: getIstDate(0) };
  }
  if (key === 'thisMonth') {
    const today = getIstDate(0);
    return { from: `${today.slice(0, 8)}01`, to: today };
  }
  return { from: getIstDate(-6), to: getIstDate(0) };
};

const formatDayLabel = (isoDate) => {
  if (!isoDate) return '-';
  const [year, month, day] = String(isoDate).split('-');
  if (!year || !month || !day) return String(isoDate);
  const monthName = MONTHS_SHORT[parseInt(month, 10) - 1] || month;
  return `${day} ${monthName} ${year}`;
};

const formatShortDate = (isoDate) => {
  if (!isoDate) return '';
  const [, month, day] = String(isoDate).split('-');
  return `${day}/${month}`;
};

const statusClass = (status) => {
  const value = (status || '').toUpperCase();
  if (value.includes('CONVERTED') || value.includes('WON')) return 'is-won';
  if (value.includes('LOST') || value.includes('NOT')) return 'is-lost';
  if (value.includes('RE-') || value.includes('REINQUIRY')) return 'is-reinquiry';
  if (value.includes('CONTACTED')) return 'is-contacted';
  if (value.includes('INTERESTED')) return 'is-interested';
  if (value.includes('FOLLOW')) return 'is-followup';
  if (value.includes('ASSIGNED')) return 'is-assigned';
  return 'is-new';
};

const methodClass = (methodValue) => {
  const value = (methodValue || '').toUpperCase();
  if (value.includes('SUPPORT')) return 'is-support';
  if (value === 'AUTOMATIC') return 'is-auto';
  if (value === 'ASSIGNED') return 'is-legacy';
  if (value === 'EXCEL_IMPORT') return 'is-import';
  return 'is-manual';
};

const csvEscape = (value) => {
  if (value === null || value === undefined) return '';
  const text = String(value);
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
};

const DailyAssignedLeadsPage = () => {
  const navigate = useNavigate();

  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');

  const [dateFrom, setDateFrom] = useState(() => getPresetRange('last7').from);
  const [dateTo, setDateTo] = useState(() => getPresetRange('last7').to);
  const [searchInput, setSearchInput] = useState('');
  const [search, setSearch] = useState('');
  const [source, setSource] = useState('ALL');
  const [method, setMethod] = useState('ALL');
  const [employeeId, setEmployeeId] = useState('');
  const [includeSupport, setIncludeSupport] = useState(false);
  const [employees, setEmployees] = useState([]);
  const [expandedDays, setExpandedDays] = useState({});

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearch(searchInput.trim());
    }, 350);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    let active = true;
    API.get('/leads/assignees')
      .then((res) => {
        if (active) setEmployees(Array.isArray(res.data) ? res.data : []);
      })
      .catch(() => {
        if (active) setEmployees([]);
      });
    return () => {
      active = false;
    };
  }, []);

  const queryParams = useMemo(() => {
    const params = {};
    if (dateFrom) params.start_date = dateFrom;
    if (dateTo) params.end_date = dateTo;
    if (employeeId) params.assigned_to = employeeId;
    if (source !== 'ALL') params.source = source;
    if (method !== 'ALL') params.method = method;
    if (search) params.search = search;
    if (includeSupport) params.include_support = true;
    return params;
  }, [dateFrom, dateTo, employeeId, source, method, search, includeSupport]);

  const loadData = useCallback(async (isRefresh = false) => {
    if (isRefresh) {
      setRefreshing(true);
    } else {
      setLoading(true);
      setData(null);
    }
    setError('');
    try {
      const res = await API.get('/leads/assignments/daily', {
        params: queryParams,
        skipCache: isRefresh,
      });
      setData(res.data || null);
      setExpandedDays({});
    } catch (err) {
      console.error('Failed to load daily lead assignments:', err);
      setData(null);
      setError(
        err.response?.data?.detail ||
          'Unable to load daily assigned leads. Please try again.'
      );
    } finally {
      if (isRefresh) setRefreshing(false);
      else setLoading(false);
    }
  }, [queryParams]);

  useEffect(() => {
    loadData(false);
  }, [loadData]);

  const activePreset = useMemo(() => {
    for (const preset of PRESETS) {
      const range = getPresetRange(preset.key);
      if (range.from === dateFrom && range.to === dateTo) return preset.key;
    }
    return '';
  }, [dateFrom, dateTo]);

  const applyPreset = (key) => {
    const range = getPresetRange(key);
    setDateFrom(range.from);
    setDateTo(range.to);
  };

  const resetFilters = () => {
    const range = getPresetRange('last7');
    setDateFrom(range.from);
    setDateTo(range.to);
    setSearchInput('');
    setSearch('');
    setSource('ALL');
    setMethod('ALL');
    setEmployeeId('');
    setIncludeSupport(false);
  };

  const defaultRange = getPresetRange('last7');
  const hasActiveFilters = Boolean(
    search ||
    source !== 'ALL' ||
    method !== 'ALL' ||
    employeeId ||
    includeSupport ||
    dateFrom !== defaultRange.from ||
    dateTo !== defaultRange.to
  );

  const selectDay = (dayDate) => {
    setDateFrom(dayDate);
    setDateTo(dayDate);
  };

  const toggleDay = (dayDate) => {
    setExpandedDays((prev) => ({ ...prev, [dayDate]: !prev[dayDate] }));
  };

  const openLead = (leadId) => {
    if (!leadId) return;
    navigate(`/leads?openLeadId=${leadId}`);
  };

  const handleExport = () => {
    if (!data) return;
    const rows = [[
      'Date (IST)',
      'Time (IST)',
      'Lead',
      'Lead Number',
      'Phone',
      'Email',
      'Company',
      'Source',
      'Status',
      'Assigned To',
      'Assigned By',
      'Method',
      'Notes',
    ]];
    (data.days || []).forEach((day) => {
      (day.assignments || []).forEach((item) => {
        const received = formatLeadReceived(item.assigned_at);
        rows.push([
          day.date,
          received.time,
          item.lead_name,
          item.lead_number ?? '',
          item.phone,
          item.email,
          item.company,
          item.source,
          item.lead_status,
          item.assigned_to_name,
          item.assigned_by_name,
          METHOD_LABELS[item.assignment_method] || item.assignment_method,
          item.notes,
        ]);
      });
    });
    const csv = rows.map((row) => row.map(csvEscape).join(',')).join('\r\n');
    const blob = new Blob(['\ufeff', csv], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `daily_assigned_leads_${data.start_date}_${data.end_date}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const days = data?.days || [];
  const dailyTotals = data?.daily_totals || [];
  const activityMax = Math.max(1, ...dailyTotals.map((entry) => entry.count || 0));
  const averagePerDay = data
    ? (data.total_assignments / Math.max(1, data.days_in_range)).toFixed(1)
    : '0.0';

  return (
    <div className="da-page">
      <div className="page-header">
        <div>
          <h1 className="page-title">
            <span className="da-title-icon"><CalendarClock size={22} /></span>
            Daily Assigned Leads
          </h1>
          <p className="page-subtitle">
            Day-by-day view of leads assigned to the Sales team, grouped by IST calendar day.
          </p>
        </div>
        <div className="header-actions">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => loadData(true)}
            disabled={refreshing || loading}
          >
            <RefreshCw size={16} className={refreshing ? 'da-spin' : ''} />
            {refreshing ? 'Refreshing...' : 'Refresh'}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleExport}
            disabled={!data || days.length === 0}
          >
            <Download size={16} />
            Export CSV
          </button>
        </div>
      </div>

      {error && (
        <div className="da-alert">
          <AlertCircle size={18} />
          <span>{String(error)}</span>
          <button type="button" className="da-alert-retry" onClick={() => loadData(false)}>
            <RefreshCw size={14} /> Retry
          </button>
        </div>
      )}

      <div className="da-filter-card">
        <div className="da-preset-row">
          <span className="da-preset-label"><CalendarDays size={14} /> Quick range</span>
          <div className="da-preset-buttons">
            {PRESETS.map((preset) => (
              <button
                key={preset.key}
                type="button"
                className={`da-preset ${activePreset === preset.key ? 'is-active' : ''}`}
                onClick={() => applyPreset(preset.key)}
              >
                {preset.label}
              </button>
            ))}
          </div>
        </div>

        <div className="da-filters">
          <label className="da-filter">
            <span>From</span>
            <input
              type="date"
              value={dateFrom}
              max={dateTo || undefined}
              onChange={(event) => setDateFrom(event.target.value)}
            />
          </label>
          <label className="da-filter">
            <span>To</span>
            <input
              type="date"
              value={dateTo}
              min={dateFrom || undefined}
              onChange={(event) => setDateTo(event.target.value)}
            />
          </label>
          <label className="da-filter">
            <span><UserCheck size={12} /> Assigned To</span>
            <select value={employeeId} onChange={(event) => setEmployeeId(event.target.value)}>
              <option value="">All Employees</option>
              {employees.map((employee) => (
                <option key={employee.id} value={employee.id}>
                  {employee.name}
                </option>
              ))}
            </select>
          </label>
          <label className="da-filter">
            <span><Filter size={12} /> Source</span>
            <select value={source} onChange={(event) => setSource(event.target.value)}>
              {SOURCE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </label>
          <label className="da-filter">
            <span><Layers size={12} /> Method</span>
            <select value={method} onChange={(event) => setMethod(event.target.value)}>
              <option value="ALL">All Methods</option>
              {METHOD_OPTIONS.map((key) => (
                <option key={key} value={key}>{METHOD_LABELS[key]}</option>
              ))}
            </select>
          </label>
          <label className="da-filter da-filter-search">
            <span><Search size={12} /> Search</span>
            <div className="da-search-wrap">
              <Search size={15} className="da-search-icon" />
              <input
                type="text"
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder="Lead, phone, email, company..."
              />
              {searchInput && (
                <button
                  type="button"
                  className="da-search-clear"
                  onClick={() => setSearchInput('')}
                  aria-label="Clear search"
                >
                  <X size={14} />
                </button>
              )}
            </div>
          </label>
          <label className="da-support-toggle" title="Include MANUAL_SUPPORT and TRIAL_SUPPORT assignment events">
            <input
              type="checkbox"
              checked={includeSupport}
              onChange={(event) => setIncludeSupport(event.target.checked)}
            />
            <span>Include Support</span>
          </label>
          {hasActiveFilters && (
            <button type="button" className="da-reset" onClick={resetFilters}>
              <RotateCcw size={14} /> Reset
            </button>
          )}
        </div>
      </div>

      {data && (
        <div className="da-range-summary">
          <span>
            <CalendarDays size={14} />
            {formatDayLabel(data.start_date)} – {formatDayLabel(data.end_date)}
            <small> ({data.days_in_range} day{data.days_in_range === 1 ? '' : 's'}, IST)</small>
          </span>
          {data.truncated && (
            <span className="da-truncated">
              <AlertCircle size={14} />
              Showing the latest {data.limit} assignments. Narrow the date range for complete results.
            </span>
          )}
        </div>
      )}

      <div className="da-kpis">
        <div className="da-kpi">
          <span className="da-kpi-icon is-blue"><Layers size={20} /></span>
          <div>
            <span className="da-kpi-label">Total Assignments</span>
            <strong className="da-kpi-value">{data?.total_assignments ?? 0}</strong>
            <small>{averagePerDay} / day average</small>
          </div>
        </div>
        <div className="da-kpi">
          <span className="da-kpi-icon is-teal"><UserCheck size={20} /></span>
          <div>
            <span className="da-kpi-label">Unique Leads</span>
            <strong className="da-kpi-value">{data?.total_leads ?? 0}</strong>
            <small>Distinct leads in range</small>
          </div>
        </div>
        <div className="da-kpi">
          <span className="da-kpi-icon is-purple"><Users size={20} /></span>
          <div>
            <span className="da-kpi-label">Employees</span>
            <strong className="da-kpi-value">{data?.total_employees ?? 0}</strong>
            <small>Received assignments</small>
          </div>
        </div>
        <div className="da-kpi">
          <span className="da-kpi-icon is-amber"><CalendarClock size={20} /></span>
          <div>
            <span className="da-kpi-label">Assigned Today</span>
            <strong className="da-kpi-value">{data?.today_count ?? 0}</strong>
            <small>{formatDayLabel(getIstDate(0))}</small>
          </div>
        </div>
      </div>

      {dailyTotals.length > 0 && (
        <div className="da-card da-activity-card">
          <div className="da-card-head">
            <div>
              <h2>Daily Activity</h2>
              <p>Click a bar to focus on a single day.</p>
            </div>
            <div className="da-activity-legend">
              <span><i className="da-legend-dot is-normal" /> Assignments</span>
              <span><i className="da-legend-dot is-today" /> Today</span>
            </div>
          </div>
          <div className="da-activity-scroll">
            <div className={`da-activity-bars ${dailyTotals.length > 31 ? 'is-dense' : ''}`}>
              {dailyTotals.map((entry) => {
                const count = entry.count || 0;
                const height = count > 0
                  ? Math.max(8, Math.round((count / activityMax) * 100))
                  : 3;
                const isSelected = dateFrom === entry.date && dateTo === entry.date;
                return (
                  <button
                    key={entry.date}
                    type="button"
                    className={`da-bar ${entry.is_today ? 'is-today' : ''} ${isSelected ? 'is-selected' : ''}`}
                    onClick={() => selectDay(entry.date)}
                    title={`${formatDayLabel(entry.date)}: ${count} assignment${count === 1 ? '' : 's'}`}
                  >
                    <span className="da-bar-value">{count > 0 ? count : ''}</span>
                    <span className="da-bar-track">
                      <span className="da-bar-fill" style={{ height: `${height}%` }} />
                    </span>
                    <span className="da-bar-label">{formatShortDate(entry.date)}</span>
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      )}

      {loading && !data ? (
        <div className="da-card da-empty">
          <RefreshCw size={24} className="da-spin" />
          <strong>Loading assignments...</strong>
          <span>Fetching day-wise lead assignments.</span>
        </div>
      ) : !error && data && days.length === 0 ? (
        <div className="da-card da-empty">
          <CalendarClock size={26} />
          <strong>No lead assignments in this period</strong>
          <span>
            Try a different date range, clear the filters, or include Support assignments to see more.
          </span>
        </div>
      ) : days.length > 0 ? (
        <div className="da-days">
          {days.map((day) => {
            const assignments = day.assignments || [];
            const isExpanded = Boolean(expandedDays[day.date]);
            const visible = isExpanded
              ? assignments
              : assignments.slice(0, DAY_PREVIEW_LIMIT);
            const hiddenCount = assignments.length - visible.length;
            const employeeCounts = day.employee_counts || [];
            return (
              <section
                key={day.date}
                className={`da-card da-day-card ${day.is_today ? 'is-today' : ''}`}
              >
                <div className="da-day-head">
                  <div className="da-day-title">
                    <span className="da-day-date-icon"><CalendarDays size={18} /></span>
                    <div>
                      <h2>
                        {formatDayLabel(day.date)}
                        <span className="da-day-weekday">{day.weekday}</span>
                        {day.is_today && <span className="da-today-badge">Today</span>}
                      </h2>
                      <p>
                        {day.total} assignment{day.total === 1 ? '' : 's'}
                        {' · '}
                        {day.unique_leads} unique lead{day.unique_leads === 1 ? '' : 's'}
                      </p>
                    </div>
                  </div>
                  {employeeCounts.length > 0 && (
                    <div className="da-day-employees">
                      {employeeCounts.slice(0, 8).map((employee) => (
                        <span key={employee.employee_id} className="da-emp-chip">
                          {employee.name}
                          <b>{employee.count}</b>
                        </span>
                      ))}
                      {employeeCounts.length > 8 && (
                        <span className="da-emp-chip is-more">
                          +{employeeCounts.length - 8} more
                        </span>
                      )}
                    </div>
                  )}
                </div>

                <div className="da-table-wrap">
                  <table className="da-table">
                    <thead>
                      <tr>
                        <th>Lead</th>
                        <th>Contact</th>
                        <th>Source</th>
                        <th>Status</th>
                        <th>Assigned To</th>
                        <th>Assigned By</th>
                        <th>Time (IST)</th>
                        <th>Method</th>
                        <th>Notes</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visible.map((item) => (
                        <tr key={item.id}>
                          <td className="da-lead-cell">
                            <button
                              type="button"
                              className="da-lead-link"
                              onClick={() => openLead(item.lead_id)}
                            >
                              {item.lead_name}
                            </button>
                            <div className="da-sub">
                              {item.lead_number ? `#${item.lead_number}` : `ID ${item.lead_id}`}
                              {item.company ? ` · ${item.company}` : ''}
                            </div>
                          </td>
                          <td>
                            {item.phone && (
                              <div className="da-contact">
                                <Phone size={13} /> {item.phone}
                              </div>
                            )}
                            {item.email && <div className="da-sub">{item.email}</div>}
                          </td>
                          <td>
                            <span className="da-source">{item.source || '—'}</span>
                          </td>
                          <td>
                            <span className={`da-status ${statusClass(item.lead_status)}`}>
                              {item.lead_status || '—'}
                            </span>
                          </td>
                          <td>{item.assigned_to_name || '—'}</td>
                          <td>{item.assigned_by_name || '—'}</td>
                          <td className="da-nowrap">
                            <Clock size={12} /> {formatTimeIST(item.assigned_at, '—')}
                          </td>
                          <td>
                            <span className={`da-method ${methodClass(item.assignment_method)}`}>
                              {METHOD_LABELS[item.assignment_method] || item.assignment_method}
                            </span>
                          </td>
                          <td className="da-notes" title={item.notes || ''}>
                            {item.notes || '—'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {assignments.length > DAY_PREVIEW_LIMIT && (
                  <div className="da-day-foot">
                    <button
                      type="button"
                      className="da-expand-btn"
                      onClick={() => toggleDay(day.date)}
                    >
                      {isExpanded ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
                      {isExpanded ? 'Show less' : `Show all ${assignments.length} assignments`}
                    </button>
                    {!isExpanded && hiddenCount > 0 && (
                      <span className="da-sub">+{hiddenCount} more</span>
                    )}
                  </div>
                )}
              </section>
            );
          })}
        </div>
      ) : null}
    </div>
  );
};

export default DailyAssignedLeadsPage;
