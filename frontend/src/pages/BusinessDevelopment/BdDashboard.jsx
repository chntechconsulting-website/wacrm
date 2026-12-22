import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import API from '../../services/api';
import {
  Briefcase,
  Users,
  UserPlus,
  Clock,
  CheckCircle,
  XCircle,
  CalendarDays,
  ArrowUpRight,
  RefreshCw,
  Activity,
  TrendingUp
} from 'lucide-react';
import { formatLocalDateTime } from '../../utils/dateUtils';

const EMPTY_TOTALS = {
  total: 0,
  new: 0,
  follow_up: 0,
  converted: 0,
  lost: 0
};

const SCOPES = {
  company: 'All Business Development records',
  team: 'Your Business Development team',
  own: 'Your Business Development leads'
};

const BdDashboard = ({ data = null }) => {
  const navigate = useNavigate();
  const [payload, setPayload] = useState(data || null);
  const [loading, setLoading] = useState(!data);
  const [error, setError] = useState('');

  const fetchDashboard = async () => {
    setLoading(true);
    setError('');
    try {
      const res = await API.get('/bd/dashboard');
      setPayload(res.data || null);
    } catch (err) {
      console.error('Failed to load BD dashboard:', err);
      setError(
        err.response?.data?.detail
        || 'Unable to load the Business Development dashboard. Please refresh and try again.'
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (data) {
      setPayload(data);
      setLoading(false);
      return;
    }
    fetchDashboard();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  const totals = { ...EMPTY_TOTALS, ...(payload?.totals || {}) };
  const employees = Array.isArray(payload?.employees) ? payload.employees : [];
  const recentActivities = Array.isArray(payload?.recent_activities)
    ? payload.recent_activities
    : [];
  const scopeLabel = SCOPES[payload?.scope] || 'Your Business Development records';

  const kpis = [
    {
      key: 'total',
      label: 'Total BD Leads',
      value: totals.total,
      subtext: scopeLabel,
      icon: Briefcase,
      color: '#2563eb',
      bg: 'rgba(37, 99, 235, 0.12)'
    },
    {
      key: 'new',
      label: 'New Leads',
      value: totals.new,
      subtext: 'Fresh opportunities',
      icon: UserPlus,
      color: '#0ea5e9',
      bg: 'rgba(14, 165, 233, 0.12)'
    },
    {
      key: 'follow_up',
      label: 'Follow-up',
      value: totals.follow_up,
      subtext: 'In active discussion',
      icon: Clock,
      color: '#d97706',
      bg: 'rgba(245, 158, 11, 0.14)'
    },
    {
      key: 'converted',
      label: 'Converted',
      value: totals.converted,
      subtext: 'Won or converted',
      icon: CheckCircle,
      color: '#16a34a',
      bg: 'rgba(22, 163, 74, 0.12)'
    },
    {
      key: 'lost',
      label: 'Lost',
      value: totals.lost,
      subtext: 'Closed as lost',
      icon: XCircle,
      color: '#dc2626',
      bg: 'rgba(220, 38, 38, 0.12)'
    }
  ];

  if (loading) {
    return (
      <div className="content-card" style={{ borderRadius: '18px', padding: '40px 24px', textAlign: 'center', color: '#64748b', fontWeight: 600 }}>
        Loading the Business Development dashboard...
      </div>
    );
  }

  if (error) {
    return (
      <div className="content-card" style={{ borderRadius: '18px', padding: '32px 24px', textAlign: 'center', backgroundColor: '#fef2f2', border: '1px solid #fecaca' }}>
        <div style={{ color: '#991b1b', fontSize: '0.92rem', fontWeight: 700 }}>{error}</div>
        <button
          type="button"
          onClick={fetchDashboard}
          style={{ marginTop: '12px', border: '1px solid #fca5a5', backgroundColor: '#ffffff', color: '#b91c1c', borderRadius: '9px', padding: '7px 14px', fontSize: '0.8rem', fontWeight: 700, cursor: 'pointer' }}
        >
          Retry
        </button>
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <div className="content-card" style={{ borderRadius: '18px', padding: '20px 24px', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '16px', flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <div style={{ width: '44px', height: '44px', borderRadius: '12px', backgroundColor: 'rgba(37, 99, 235, 0.12)', color: '#2563eb', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
            <Briefcase size={22} />
          </div>
          <div>
            <h2 style={{ margin: 0, fontSize: '1.15rem', fontWeight: 800, color: '#0f172a' }}>
              Business Development
            </h2>
            <p style={{ margin: '3px 0 0', fontSize: '0.82rem', color: '#64748b' }}>
              {scopeLabel} · {payload?.employee_count ?? employees.length} employee{(payload?.employee_count ?? employees.length) === 1 ? '' : 's'}
            </p>
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <button
            type="button"
            onClick={fetchDashboard}
            className="btn btn-secondary"
            style={{ display: 'inline-flex', alignItems: 'center', gap: '7px' }}
          >
            <RefreshCw size={15} /> Refresh
          </button>
          <button
            type="button"
            onClick={() => navigate('/business-development/leads')}
            className="btn btn-primary"
            style={{ display: 'inline-flex', alignItems: 'center', gap: '7px' }}
          >
            Open BD Leads <ArrowUpRight size={16} />
          </button>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 180px), 1fr))', gap: '14px' }}>
        {kpis.map((kpi) => {
          const Icon = kpi.icon;
          return (
            <div
              key={kpi.key}
              className="content-card"
              style={{ borderRadius: '16px', padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: '10px' }}
            >
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
                <span style={{ fontSize: '0.78rem', fontWeight: 700, color: '#64748b', textTransform: 'uppercase', letterSpacing: '0.03em' }}>
                  {kpi.label}
                </span>
                <span style={{ width: '34px', height: '34px', borderRadius: '10px', backgroundColor: kpi.bg, color: kpi.color, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>
                  <Icon size={18} />
                </span>
              </div>
              <div style={{ fontSize: '1.85rem', fontWeight: 800, color: '#0f172a', lineHeight: 1 }}>
                {kpi.value}
              </div>
              <div style={{ fontSize: '0.75rem', color: '#94a3b8' }}>{kpi.subtext}</div>
            </div>
          );
        })}
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 320px), 1fr))', gap: '20px' }}>
        <div className="content-card" style={{ borderRadius: '18px', padding: '22px' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px', marginBottom: '16px' }}>
            <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 800, color: '#0f172a', display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Users size={18} /> Employee Performance
            </h3>
            <span style={{ fontSize: '0.75rem', fontWeight: 700, color: '#475569', backgroundColor: '#f1f5f9', borderRadius: '999px', padding: '4px 10px' }}>
              {employees.length} employee{employees.length === 1 ? '' : 's'}
            </span>
          </div>

          {employees.length === 0 ? (
            <p style={{ margin: 0, fontSize: '0.86rem', color: '#64748b' }}>
              No Business Development employees are in your scope yet.
            </p>
          ) : (
            <div className="table-responsive">
              <table className="custom-table">
                <thead>
                  <tr>
                    <th>Employee</th>
                    <th>Total</th>
                    <th>New</th>
                    <th>Follow-up</th>
                    <th>Converted</th>
                    <th>Lost</th>
                  </tr>
                </thead>
                <tbody>
                  {employees.map((employee) => (
                    <tr key={employee.employee_id}>
                      <td>
                        <div style={{ fontWeight: 700, color: '#0f172a' }}>{employee.employee_name || '—'}</div>
                        <div style={{ fontSize: '0.74rem', color: '#94a3b8' }}>
                          {employee.role || 'BD'} · {employee.department || 'BUSINESS_DEVELOPMENT'}
                        </div>
                      </td>
                      <td style={{ fontWeight: 700 }}>{employee.total ?? 0}</td>
                      <td>{employee.new ?? 0}</td>
                      <td>{employee.follow_up ?? 0}</td>
                      <td style={{ color: '#15803d', fontWeight: 700 }}>{employee.converted ?? 0}</td>
                      <td style={{ color: '#b91c1c', fontWeight: 700 }}>{employee.lost ?? 0}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="content-card" style={{ borderRadius: '18px', padding: '22px' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px', marginBottom: '16px' }}>
            <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 800, color: '#0f172a', display: 'flex', alignItems: 'center', gap: '8px' }}>
              <CalendarDays size={18} /> Pending Follow-ups
            </h3>
            <span style={{ fontSize: '1.2rem', fontWeight: 800, color: '#b45309' }}>
              {payload?.pending_followups ?? 0}
            </span>
          </div>
          <p style={{ margin: '0 0 12px', fontSize: '0.84rem', color: '#64748b' }}>
            Pending BD follow-ups in your scope. Open the BD leads list or the Follow-ups module to work them.
          </p>
          <button
            type="button"
            onClick={() => navigate('/communication/followups')}
            className="btn btn-secondary"
            style={{ display: 'inline-flex', alignItems: 'center', gap: '7px' }}
          >
            <TrendingUp size={15} /> View Follow-ups
          </button>
        </div>
      </div>

      <div className="content-card" style={{ borderRadius: '18px', padding: '22px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '12px', marginBottom: '16px' }}>
          <h3 style={{ margin: 0, fontSize: '1rem', fontWeight: 800, color: '#0f172a', display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Activity size={18} /> Recent BD Activity History
          </h3>
          <span style={{ fontSize: '0.75rem', fontWeight: 700, color: '#475569', backgroundColor: '#f1f5f9', borderRadius: '999px', padding: '4px 10px' }}>
            Latest {recentActivities.length}
          </span>
        </div>

        {recentActivities.length === 0 ? (
          <p style={{ margin: 0, fontSize: '0.86rem', color: '#64748b' }}>
            No Business Development activity has been recorded yet.
          </p>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            {recentActivities.map((activity) => (
              <div
                key={activity.id}
                style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: '14px', padding: '12px 14px', borderRadius: '12px', border: '1px solid #e2e8f0', backgroundColor: '#f8fafc' }}
              >
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: '0.86rem', fontWeight: 700, color: '#0f172a' }}>
                    {activity.activity_type || 'Activity'}
                    {activity.lead_name ? ` · ${activity.lead_name}` : ''}
                  </div>
                  <div style={{ fontSize: '0.8rem', color: '#475569', marginTop: '2px', wordBreak: 'break-word' }}>
                    {activity.description || 'No description'}
                  </div>
                  <div style={{ fontSize: '0.72rem', color: '#94a3b8', marginTop: '4px' }}>
                    By {activity.performed_by_name || 'System'}
                  </div>
                </div>
                <div style={{ fontSize: '0.72rem', color: '#64748b', whiteSpace: 'nowrap' }}>
                  {formatLocalDateTime(activity.created_at)}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};

export default BdDashboard;
