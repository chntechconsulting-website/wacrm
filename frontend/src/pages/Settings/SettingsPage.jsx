import React, { useState, useEffect } from 'react';
import { Link } from 'react-router-dom';
import API from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import { 
  Sliders, 
  Key, 
  Globe, 
  Check, 
  Save,
  MessageCircle,
  Database,
  Share2,
  ExternalLink,
  PhoneCall,
  ShieldCheck,
  AlertCircle,
  Clock
} from 'lucide-react';
import IntegrationsPage from './IntegrationsPage';
import MetaIntegrationPage from './MetaIntegrationPage';

// The first Settings UI stored EMPLOYEE/MANAGER, but Employee.role uses the
// real Sales roles. Normalise old saved values so the checkboxes and scheduler
// always agree on the same roles.
const LEGACY_AUTO_ASSIGN_ROLE_ALIASES = {
  EMPLOYEE: 'SALES_EXECUTIVE',
  SALES: 'SALES_EXECUTIVE',
  MANAGER: 'SALES_MANAGER',
};

const normalizeEligibleRoles = (value) => {
  const roles = String(value || '')
    .split(',')
    .map((role) => role.trim().toUpperCase())
    .filter(Boolean)
    .map((role) => LEGACY_AUTO_ASSIGN_ROLE_ALIASES[role] || role);
  return [...new Set(roles)].join(',') || 'SALES_EXECUTIVE,SALES_MANAGER';
};

const SettingsPage = () => {
  const { user: currentUser } = useAuth();
  const [activeTab, setActiveTab] = useState('meta');
  const [saved, setSaved] = useState(false);
  const [generalLoading, setGeneralLoading] = useState(false);
  const [generalSaving, setGeneralSaving] = useState(false);
  const [generalError, setGeneralError] = useState('');

  // Auto-Assignment Configuration State
  const [autoAssignConfig, setAutoAssignConfig] = useState({
    enabled: true,
    waiting_time_minutes: 60,
    assignment_method: 'LEAST_ASSIGNED',
    eligible_roles: 'SALES_EXECUTIVE,SALES_MANAGER',
    whatsapp_assignee_id: null,
    whatsapp_ads_assignee_id: null,
    working_hours_enabled: false,
    working_hours_start: '09:00',
    working_hours_end: '18:00'
  });
  const [loadingAutoConfig, setLoadingAutoConfig] = useState(false);
  const [savingAutoConfig, setSavingAutoConfig] = useState(false);
  const [autoConfigSuccess, setAutoConfigSuccess] = useState('');
  const [autoConfigError, setAutoConfigError] = useState('');
  const [assignableEmployees, setAssignableEmployees] = useState([]);
  const managerEmployees = assignableEmployees.filter((emp) => {
    const role = String(emp.role || '').trim().toUpperCase();
    return role === 'SALES_MANAGER' || role === 'MANAGER';
  });

  const [generalSettings, setGeneralSettings] = useState({
    companyName: 'WaCRM Solutions Ltd',
    currency: 'INR',
    timezone: 'Asia/Kolkata',
    dateFormat: 'DD/MM/YYYY',
    emailSender: 'support@wacrm.com'
  });

  const fetchGeneralSettings = async () => {
    try {
      setGeneralLoading(true);
      setGeneralError('');
      const res = await API.get('/crm-settings/general');
      if (res.data) {
        setGeneralSettings({
          companyName: res.data.company_name ?? '',
          currency: res.data.currency ?? 'INR',
          timezone: res.data.timezone ?? 'Asia/Kolkata',
          dateFormat: res.data.date_format ?? 'DD/MM/YYYY',
          emailSender: res.data.email_sender ?? '',
        });
      }
    } catch (e) {
      console.error('Failed to load organisation settings:', e);
      setGeneralError('Could not load saved organisation settings. Showing defaults.');
    } finally {
      setGeneralLoading(false);
    }
  };

  const fetchAutoAssignConfig = async () => {
    try {
      setLoadingAutoConfig(true);
      const res = await API.get('/leads/auto-assign/config');
      if (res.data) {
        setAutoAssignConfig({
          ...res.data,
          eligible_roles: normalizeEligibleRoles(res.data.eligible_roles),
        });
      }
    } catch (e) {
      console.error("Failed to load auto assign config:", e);
    } finally {
      setLoadingAutoConfig(false);
    }
  };

  const fetchAssignableEmployees = async () => {
    try {
      const res = await API.get('/employees?status_filter=ACTIVE');
      setAssignableEmployees(Array.isArray(res.data) ? res.data : []);
    } catch (e) {
      console.error('Failed to load employees for WhatsApp lead ownership:', e);
    }
  };

  const handleSaveAutoAssignConfig = async (e) => {
    e.preventDefault();
    if (currentUser?.role !== 'ADMIN') {
      setAutoConfigError('Only System Administrators can modify Auto Lead Assignment settings.');
      return;
    }
    try {
      setSavingAutoConfig(true);
      setAutoConfigError('');
      setAutoConfigSuccess('');
      const res = await API.put('/leads/auto-assign/config', autoAssignConfig);
      if (res.data) {
        setAutoAssignConfig({
          ...res.data,
          eligible_roles: normalizeEligibleRoles(res.data.eligible_roles),
        });
        setAutoConfigSuccess('Auto-assignment settings saved and applied to backend scheduler successfully!');
        setTimeout(() => setAutoConfigSuccess(''), 4000);
      }
    } catch (err) {
      console.error(err);
      setAutoConfigError(err.response?.data?.detail || 'Failed to update auto-assignment settings.');
    } finally {
      setSavingAutoConfig(false);
    }
  };

  useEffect(() => {
    fetchGeneralSettings();
    fetchAutoAssignConfig();
    fetchAssignableEmployees();
  }, []);

  const handleSave = async (e) => {
    e.preventDefault();
    if (currentUser?.role !== 'ADMIN') {
      setGeneralError('Only System Administrators can change organisation settings.');
      return;
    }
    try {
      setGeneralSaving(true);
      setGeneralError('');
      const res = await API.put('/crm-settings/general', {
        company_name: generalSettings.companyName,
        currency: generalSettings.currency,
        timezone: generalSettings.timezone,
        date_format: generalSettings.dateFormat,
        email_sender: generalSettings.emailSender,
      });
      if (res.data) {
        setGeneralSettings({
          companyName: res.data.company_name ?? '',
          currency: res.data.currency ?? 'INR',
          timezone: res.data.timezone ?? 'Asia/Kolkata',
          dateFormat: res.data.date_format ?? 'DD/MM/YYYY',
          emailSender: res.data.email_sender ?? '',
        });
      }
      setSaved(true);
      setTimeout(() => setSaved(false), 3000);
    } catch (err) {
      console.error(err);
      setGeneralError(err.response?.data?.detail || 'Failed to save organisation settings.');
    } finally {
      setGeneralSaving(false);
    }
  };

  return (
    <div className="page-container" style={{ maxWidth: '1000px', margin: '0 auto', paddingBottom: '40px' }}>
      {/* Page Header */}
      <div className="page-header" style={{ marginBottom: '24px' }}>
        <div>
          <div style={{ fontSize: '0.82rem', color: 'var(--text-muted)', marginBottom: '6px' }}>
            <Link to="/dashboard" style={{ color: 'var(--accent)', textDecoration: 'none' }}>Dashboard</Link> / {' '}
            <span style={{ color: 'var(--text-main)', fontWeight: 600 }}>Settings</span>
          </div>
          <h1 className="page-title" style={{ fontSize: '1.65rem', fontWeight: '800', margin: 0 }}>CRM System Settings</h1>
          <p className="page-subtitle" style={{ color: 'var(--text-muted)', marginTop: '4px' }}>
            Manage organization preferences, Meta Lead Ads webhook integration, lead distribution rules, and API keys.
          </p>
        </div>
      </div>

      {saved && (
        <div className="alert alert-success" style={{ backgroundColor: 'var(--success-light)', color: 'var(--success)', border: '1px solid rgba(16,185,129,0.3)', padding: '12px 16px', borderRadius: '10px', marginBottom: '20px', display: 'flex', alignItems: 'center', gap: '10px' }}>
          <Check size={18} />
          <span style={{ fontWeight: '600' }}>System settings updated successfully!</span>
        </div>
      )}

      {/* Segmented Tab Pill Navigation Bar */}
      <div style={{
        display: 'flex',
        alignItems: 'center',
        gap: '6px',
        backgroundColor: '#ffffff',
        padding: '6px',
        borderRadius: '16px',
        border: '1px solid #e2e8f0',
        marginBottom: '24px',
        boxShadow: '0 2px 8px rgba(15, 23, 42, 0.04)',
        overflowX: 'auto',
        scrollbarWidth: 'thin'
      }}>
        <button 
          type="button"
          onClick={() => setActiveTab('integrations')}
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
            padding: '10px 18px',
            borderRadius: '12px',
            border: 'none',
            backgroundColor: activeTab === 'integrations' ? '#2563eb' : 'transparent',
            color: activeTab === 'integrations' ? '#ffffff' : '#64748b',
            fontWeight: '700',
            fontSize: '0.86rem',
            cursor: 'pointer',
            whiteSpace: 'nowrap',
            boxShadow: activeTab === 'integrations' ? '0 4px 12px rgba(37, 99, 235, 0.25)' : 'none',
            transition: 'all 0.2s ease'
          }}
        >
          <Sliders size={17} /> Integration Hub
        </button>

        <button 
          type="button"
          onClick={() => setActiveTab('meta')}
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
            padding: '10px 18px',
            borderRadius: '12px',
            border: 'none',
            backgroundColor: activeTab === 'meta' ? '#2563eb' : 'transparent',
            color: activeTab === 'meta' ? '#ffffff' : '#64748b',
            fontWeight: '700',
            fontSize: '0.86rem',
            cursor: 'pointer',
            whiteSpace: 'nowrap',
            boxShadow: activeTab === 'meta' ? '0 4px 12px rgba(37, 99, 235, 0.25)' : 'none',
            transition: 'all 0.2s ease'
          }}
        >
          <Share2 size={17} /> Meta Lead Ads
        </button>

        <button 
          type="button"
          onClick={() => setActiveTab('general')}
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
            padding: '10px 18px',
            borderRadius: '12px',
            border: 'none',
            backgroundColor: activeTab === 'general' ? '#2563eb' : 'transparent',
            color: activeTab === 'general' ? '#ffffff' : '#64748b',
            fontWeight: '700',
            fontSize: '0.86rem',
            cursor: 'pointer',
            whiteSpace: 'nowrap',
            boxShadow: activeTab === 'general' ? '0 4px 12px rgba(37, 99, 235, 0.25)' : 'none',
            transition: 'all 0.2s ease'
          }}
        >
          <Globe size={17} /> General Preferences
        </button>

        <button 
          type="button"
          onClick={() => setActiveTab('leads')}
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
            padding: '10px 18px',
            borderRadius: '12px',
            border: 'none',
            backgroundColor: activeTab === 'leads' ? '#2563eb' : 'transparent',
            color: activeTab === 'leads' ? '#ffffff' : '#64748b',
            fontWeight: '700',
            fontSize: '0.86rem',
            cursor: 'pointer',
            whiteSpace: 'nowrap',
            boxShadow: activeTab === 'leads' ? '0 4px 12px rgba(37, 99, 235, 0.25)' : 'none',
            transition: 'all 0.2s ease'
          }}
        >
          <Sliders size={17} /> Lead & Assignment Rules
        </button>

        <button 
          type="button"
          onClick={() => setActiveTab('api')}
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '8px',
            padding: '10px 18px',
            borderRadius: '12px',
            border: 'none',
            backgroundColor: activeTab === 'api' ? '#2563eb' : 'transparent',
            color: activeTab === 'api' ? '#ffffff' : '#64748b',
            fontWeight: '700',
            fontSize: '0.86rem',
            cursor: 'pointer',
            whiteSpace: 'nowrap',
            boxShadow: activeTab === 'api' ? '0 4px 12px rgba(37, 99, 235, 0.25)' : 'none',
            transition: 'all 0.2s ease'
          }}
        >
          <Key size={17} /> API Credentials
        </button>
      </div>

      {/* TAB: INTEGRATION HUB */}
      {activeTab === 'integrations' && (
        <div style={{ width: '100%' }}>
          <IntegrationsPage />
        </div>
      )}

      {/* TAB 1: META LEAD ADS INTEGRATION */}
      {activeTab === 'meta' && (
        <div style={{ width: '100%' }}>
          <MetaIntegrationPage />
        </div>
      )}
      {/* TAB 2: GENERAL PREFERENCES */}
      {activeTab === 'general' && (
        <div className="content-card" style={{ borderRadius: '18px', padding: '28px', width: '100%' }}>
          <form onSubmit={handleSave}>
            <h3 style={{ fontSize: '1.1rem', fontWeight: 800, color: '#0f172a', marginBottom: '20px', display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Globe size={20} style={{ color: '#2563eb' }} /> Organization Preferences & Regional Settings
            </h3>

            {generalLoading && (
              <div style={{ marginBottom: '18px', color: '#64748b', fontSize: '0.88rem', fontWeight: 600 }}>
                Loading saved organisation settings...
              </div>
            )}

            {generalError && (
              <div className="alert alert-danger" style={{ backgroundColor: '#fee2e2', color: '#991b1b', padding: '12px 16px', borderRadius: '10px', marginBottom: '20px', fontSize: '0.88rem', fontWeight: 600, display: 'flex', alignItems: 'center', gap: '8px' }}>
                <AlertCircle size={18} />
                <span>{generalError}</span>
              </div>
            )}

            {currentUser?.role !== 'ADMIN' && (
              <div style={{ backgroundColor: '#f1f5f9', color: '#475569', padding: '10px 14px', borderRadius: '10px', marginBottom: '18px', fontSize: '0.84rem', fontWeight: 600 }}>
                View only. Only System Administrators can save organisation settings.
              </div>
            )}

            <div style={{ display: 'flex', flexDirection: 'column', gap: '18px' }}>
              <div className="form-group" style={{ margin: 0 }}>
                <label style={{ fontSize: '0.85rem', fontWeight: '700', color: '#475569', marginBottom: '6px' }}>Organization / Company Title</label>
                <input 
                  type="text" 
                  value={generalSettings.companyName}
                  onChange={(e) => setGeneralSettings({ ...generalSettings, companyName: e.target.value })}
                />
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 260px), 1fr))', gap: '16px' }}>
                <div className="form-group" style={{ margin: 0 }}>
                  <label style={{ fontSize: '0.85rem', fontWeight: '700', color: '#475569', marginBottom: '6px' }}>Default Currency</label>
                  <select 
                    value={generalSettings.currency}
                    onChange={(e) => setGeneralSettings({ ...generalSettings, currency: e.target.value })}
                  >
                    <option value="INR">INR (₹) - Indian Rupee</option>
                    <option value="USD">USD ($) - US Dollar</option>
                    <option value="EUR">EUR (€) - Euro</option>
                  </select>
                </div>

                <div className="form-group" style={{ margin: 0 }}>
                  <label style={{ fontSize: '0.85rem', fontWeight: '700', color: '#475569', marginBottom: '6px' }}>System Timezone</label>
                  <input 
                    type="text" 
                    value={generalSettings.timezone}
                    onChange={(e) => setGeneralSettings({ ...generalSettings, timezone: e.target.value })}
                  />
                </div>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 260px), 1fr))', gap: '16px' }}>
                <div className="form-group" style={{ margin: 0 }}>
                  <label style={{ fontSize: '0.85rem', fontWeight: '700', color: '#475569', marginBottom: '6px' }}>Date Format</label>
                  <select 
                    value={generalSettings.dateFormat}
                    onChange={(e) => setGeneralSettings({ ...generalSettings, dateFormat: e.target.value })}
                  >
                    <option value="DD/MM/YYYY">DD/MM/YYYY (e.g. 25/09/2026)</option>
                    <option value="MM/DD/YYYY">MM/DD/YYYY (e.g. 09/25/2026)</option>
                    <option value="YYYY-MM-DD">YYYY-MM-DD (e.g. 2026-09-25)</option>
                  </select>
                </div>

                <div className="form-group" style={{ margin: 0 }}>
                  <label style={{ fontSize: '0.85rem', fontWeight: '700', color: '#475569', marginBottom: '6px' }}>Default Email Sender Address</label>
                  <input 
                    type="email" 
                    value={generalSettings.emailSender}
                    onChange={(e) => setGeneralSettings({ ...generalSettings, emailSender: e.target.value })}
                  />
                </div>
              </div>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: '28px', paddingTop: '18px', borderTop: '1px solid #e2e8f0' }}>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={currentUser?.role !== 'ADMIN' || generalSaving || generalLoading}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '8px',
                  backgroundColor: currentUser?.role === 'ADMIN' ? '#2563eb' : '#94a3b8',
                  cursor: currentUser?.role === 'ADMIN' && !generalSaving ? 'pointer' : 'not-allowed'
                }}
              >
                <Save size={18} />
                <span>{generalSaving ? 'Saving Settings...' : 'Save General Settings'}</span>
              </button>
            </div>
          </form>
        </div>
      )}

      {/* TAB 3: LEAD & ASSIGNMENT RULES */}
      {activeTab === 'leads' && (
        <div className="content-card" style={{ borderRadius: '18px', padding: '28px', width: '100%' }}>
          <form onSubmit={handleSaveAutoAssignConfig}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
              <h3 style={{ fontSize: '1.2rem', fontWeight: 800, color: '#0f172a', margin: 0, display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Clock size={22} style={{ color: '#2563eb' }} /> Auto Lead Assignment Settings
              </h3>
              <span style={{ 
                fontSize: '0.78rem', 
                padding: '4px 12px', 
                borderRadius: '12px', 
                backgroundColor: currentUser?.role === 'ADMIN' ? '#dcfce7' : '#f1f5f9', 
                color: currentUser?.role === 'ADMIN' ? '#15803d' : '#64748b', 
                fontWeight: '700' 
              }}>
                {currentUser?.role === 'ADMIN' ? 'ADMIN CONFIGURATION' : 'VIEW ONLY (ADMIN ROLE REQUIRED)'}
              </span>
            </div>

            <p style={{ fontSize: '0.85rem', color: '#64748b', marginBottom: '24px' }}>
              Configure automatic lead assignment timing, distribution strategy, team eligibility, and working hours constraints. Settings are stored in the database and applied dynamically to the background engine.
            </p>

            {autoConfigSuccess && (
              <div className="alert alert-success" style={{ backgroundColor: '#dcfce7', color: '#15803d', padding: '12px 16px', borderRadius: '10px', marginBottom: '20px', fontSize: '0.88rem', fontWeight: 600, display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Check size={18} />
                <span>{autoConfigSuccess}</span>
              </div>
            )}

            {autoConfigError && (
              <div className="alert alert-danger" style={{ backgroundColor: '#fee2e2', color: '#991b1b', padding: '12px 16px', borderRadius: '10px', marginBottom: '20px', fontSize: '0.88rem', fontWeight: 600, display: 'flex', alignItems: 'center', gap: '8px' }}>
                <AlertCircle size={18} />
                <span>{autoConfigError}</span>
              </div>
            )}

            <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
              {/* 1. ENABLE / DISABLE TOGGLE */}
              <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0', display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <div>
                  <strong style={{ fontSize: '0.95rem', color: '#0f172a' }}>Auto Assignment Status</strong>
                  <p style={{ fontSize: '0.82rem', color: '#64748b', margin: '3px 0 0 0' }}>Enable or disable background automatic lead distribution for unassigned leads.</p>
                </div>
                <label style={{ display: 'inline-flex', alignItems: 'center', cursor: currentUser?.role === 'ADMIN' ? 'pointer' : 'not-allowed', gap: '8px' }}>
                  <input 
                    type="checkbox" 
                    disabled={currentUser?.role !== 'ADMIN'}
                    checked={autoAssignConfig.enabled}
                    onChange={(e) => setAutoAssignConfig({ ...autoAssignConfig, enabled: e.target.checked })}
                    style={{ width: '22px', height: '22px', accentColor: '#2563eb' }}
                  />
                  <span style={{ fontWeight: '700', fontSize: '0.9rem', color: autoAssignConfig.enabled ? '#16a34a' : '#dc2626' }}>
                    {autoAssignConfig.enabled ? 'ENABLED' : 'DISABLED'}
                  </span>
                </label>
              </div>

              {/* 2. WAITING TIME CONFIGURATION */}
              <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0' }}>
                <label style={{ fontSize: '0.92rem', fontWeight: '700', color: '#0f172a', marginBottom: '4px', display: 'block' }}>
                  Unassigned Lead Waiting Time (Timeout before Auto-Assignment)
                </label>
                <p style={{ fontSize: '0.82rem', color: '#64748b', margin: '0 0 14px 0' }}>
                  Duration a lead remains unassigned for Managers/Admins before the background scheduler automatically assigns it.
                </p>

                {/* Preset Duration Selector Buttons */}
                <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', marginBottom: '14px' }}>
                  {[
                    { label: '15 Mins', value: 15 },
                    { label: '30 Mins', value: 30 },
                    { label: '45 Mins', value: 45 },
                    { label: '1 Hour (60m)', value: 60 },
                    { label: '2 Hours (120m)', value: 120 },
                    { label: '4 Hours (240m)', value: 240 },
                  ].map(opt => (
                    <button
                      key={opt.value}
                      type="button"
                      disabled={currentUser?.role !== 'ADMIN'}
                      onClick={() => setAutoAssignConfig({ ...autoAssignConfig, waiting_time_minutes: opt.value })}
                      style={{
                        padding: '7px 16px',
                        borderRadius: '8px',
                        border: '1px solid',
                        borderColor: autoAssignConfig.waiting_time_minutes === opt.value ? '#2563eb' : '#cbd5e1',
                        backgroundColor: autoAssignConfig.waiting_time_minutes === opt.value ? '#2563eb' : '#ffffff',
                        color: autoAssignConfig.waiting_time_minutes === opt.value ? '#ffffff' : '#334155',
                        fontWeight: '700',
                        fontSize: '0.82rem',
                        cursor: currentUser?.role === 'ADMIN' ? 'pointer' : 'not-allowed',
                        transition: 'all 0.15s'
                      }}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>

                {/* Custom Input */}
                <div style={{ display: 'flex', alignItems: 'center', gap: '10px', maxWidth: '320px' }}>
                  <span style={{ fontSize: '0.85rem', color: '#475569', fontWeight: 600 }}>Custom Waiting Time:</span>
                  <input 
                    type="number" 
                    min="1"
                    max="10080"
                    disabled={currentUser?.role !== 'ADMIN'}
                    value={autoAssignConfig.waiting_time_minutes}
                    onChange={(e) => setAutoAssignConfig({ ...autoAssignConfig, waiting_time_minutes: parseInt(e.target.value) || 1 })}
                    style={{ width: '100px', fontWeight: '700', textAlign: 'center' }}
                  />
                  <span style={{ fontSize: '0.85rem', color: '#64748b' }}>Minutes</span>
                </div>
              </div>

              {/* 3. ASSIGNMENT METHOD */}
              <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0' }}>
                <label style={{ fontSize: '0.92rem', fontWeight: '700', color: '#0f172a', marginBottom: '4px', display: 'block' }}>
                  Auto-Assignment Strategy / Method
                </label>
                <p style={{ fontSize: '0.82rem', color: '#64748b', margin: '0 0 14px 0' }}>
                  Select the algorithm used by the background scheduler to choose the target employee.
                </p>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 220px), 1fr))', gap: '12px' }}>
                  {[
                    { id: 'LEAST_ASSIGNED', title: 'Least Assigned (Workload Balancing)', desc: 'Assigns to the eligible employee with fewest active leads.' },
                    { id: 'ROUND_ROBIN', title: 'Round Robin (Sequential)', desc: 'Assigns strictly in turn based on least recent assignment.' },
                    { id: 'HIERARCHICAL', title: 'Hierarchical (Role Rank Priority)', desc: 'Prioritizes Sales Representatives first, then Managers.' },
                  ].map(m => (
                    <div 
                      key={m.id}
                      onClick={() => currentUser?.role === 'ADMIN' && setAutoAssignConfig({ ...autoAssignConfig, assignment_method: m.id })}
                      style={{
                        border: `2px solid ${autoAssignConfig.assignment_method === m.id ? '#2563eb' : '#e2e8f0'}`,
                        backgroundColor: autoAssignConfig.assignment_method === m.id ? '#eff6ff' : '#ffffff',
                        borderRadius: '10px',
                        padding: '14px',
                        cursor: currentUser?.role === 'ADMIN' ? 'pointer' : 'not-allowed',
                        transition: 'all 0.15s'
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '6px' }}>
                        <input 
                          type="radio" 
                          name="assignment_method"
                          disabled={currentUser?.role !== 'ADMIN'}
                          checked={autoAssignConfig.assignment_method === m.id}
                          onChange={() => setAutoAssignConfig({ ...autoAssignConfig, assignment_method: m.id })}
                          style={{ accentColor: '#2563eb' }}
                        />
                        <strong style={{ fontSize: '0.88rem', color: '#0f172a' }}>{m.title}</strong>
                      </div>
                      <p style={{ fontSize: '0.78rem', color: '#64748b', margin: 0, paddingLeft: '24px' }}>{m.desc}</p>
                    </div>
                  ))}
                </div>
              </div>

              {/* 4. ELIGIBLE ROLES / TEAMS */}
              <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0' }}>
                <label style={{ fontSize: '0.92rem', fontWeight: '700', color: '#0f172a', marginBottom: '4px', display: 'block' }}>
                  Eligible Employee Roles & Teams
                </label>
                <p style={{ fontSize: '0.82rem', color: '#64748b', margin: '0 0 14px 0' }}>
                  Select which active team roles are eligible to receive auto-assigned leads.
                </p>

                <div style={{ display: 'flex', gap: '24px', flexWrap: 'wrap' }}>
                  {[
                    { role: 'SALES_EXECUTIVE', label: 'Sales Executives (SALES_EXECUTIVE)' },
                    { role: 'SALES_MANAGER', label: 'Sales Managers (SALES_MANAGER)' },
                  ].map(({ role, label }) => (
                    <label key={role} style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: currentUser?.role === 'ADMIN' ? 'pointer' : 'not-allowed', fontSize: '0.88rem', fontWeight: 600 }}>
                      <input
                        type="checkbox"
                        disabled={currentUser?.role !== 'ADMIN'}
                        checked={autoAssignConfig.eligible_roles.split(',').map(r => r.trim()).includes(role)}
                        onChange={(e) => {
                          let roles = autoAssignConfig.eligible_roles.split(',').map(r => r.trim()).filter(Boolean);
                          if (e.target.checked) {
                            if (!roles.includes(role)) roles.push(role);
                          } else {
                            roles = roles.filter(r => r !== role);
                          }
                          setAutoAssignConfig({ ...autoAssignConfig, eligible_roles: roles.join(',') });
                        }}
                        style={{ width: '18px', height: '18px', accentColor: '#2563eb' }}
                      />
                      {label}
                    </label>
                  ))}
                </div>
              </div>

              {/* 5. DEDICATED WHATSAPP LEAD OWNER */}
              <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0' }}>
                <label style={{ fontSize: '0.92rem', fontWeight: '700', color: '#0f172a', marginBottom: '4px', display: 'block' }}>
                  WhatsApp Lead Owner (Dedicated)
                </label>
                <p style={{ fontSize: '0.82rem', color: '#64748b', margin: '0 0 14px 0' }}>
                  Route every new WhatsApp chat directly to one employee. If that employee is a Sales Manager,
                  they also receive WhatsApp Ads leads. Ad leads are never assigned to sales executives.
                </p>

                <select
                  disabled={currentUser?.role !== 'ADMIN'}
                  value={autoAssignConfig.whatsapp_assignee_id ?? ''}
                  onChange={(e) => setAutoAssignConfig({
                    ...autoAssignConfig,
                    whatsapp_assignee_id: e.target.value ? parseInt(e.target.value, 10) : null,
                  })}
                  style={{
                    width: '100%',
                    maxWidth: '440px',
                    cursor: currentUser?.role === 'ADMIN' ? 'pointer' : 'not-allowed',
                  }}
                >
                  <option value="">No dedicated owner — use the strategy above</option>
                  {assignableEmployees.map((emp) => (
                    <option key={emp.id} value={emp.id}>
                      {emp.name} ({emp.role})
                    </option>
                  ))}
                </select>

                {autoAssignConfig.whatsapp_assignee_id && (
                  <p style={{ fontSize: '0.78rem', color: '#15803d', margin: '10px 0 0 0', fontWeight: 600 }}>
                    New WhatsApp leads will be assigned to this employee immediately, even when auto-assignment is disabled.
                  </p>
                )}
              </div>

              {/* 6. DEDICATED WHATSAPP ADS LEAD OWNER (MANAGER ONLY) */}
              <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0' }}>
                <label style={{ fontSize: '0.92rem', fontWeight: '700', color: '#0f172a', marginBottom: '4px', display: 'block' }}>
                  WhatsApp Ads Lead Owner (Manager Only)
                </label>
                <p style={{ fontSize: '0.82rem', color: '#64748b', margin: '0 0 14px 0' }}>
                  Click-to-WhatsApp ad leads are never auto-distributed to sales executives. Select the manager who
                  should receive them, or leave this empty so ad leads stay unassigned for a manager to assign manually.
                </p>

                <select
                  disabled={currentUser?.role !== 'ADMIN'}
                  value={autoAssignConfig.whatsapp_ads_assignee_id ?? ''}
                  onChange={(e) => setAutoAssignConfig({
                    ...autoAssignConfig,
                    whatsapp_ads_assignee_id: e.target.value ? parseInt(e.target.value, 10) : null,
                  })}
                  style={{
                    width: '100%',
                    maxWidth: '440px',
                    cursor: currentUser?.role === 'ADMIN' ? 'pointer' : 'not-allowed',
                  }}
                >
                  <option value="">No Ads manager — leave ad leads unassigned</option>
                  {managerEmployees.map((emp) => (
                    <option key={emp.id} value={emp.id}>
                      {emp.name} ({emp.role})
                    </option>
                  ))}
                </select>

                {autoAssignConfig.whatsapp_ads_assignee_id ? (
                  <p style={{ fontSize: '0.78rem', color: '#15803d', margin: '10px 0 0 0', fontWeight: 600 }}>
                    New WhatsApp Ads leads will be assigned only to this manager, even when auto-assignment is disabled.
                  </p>
                ) : (
                  <p style={{ fontSize: '0.78rem', color: '#b45309', margin: '10px 0 0 0', fontWeight: 600 }}>
                    With no Ads manager selected, new WhatsApp Ads leads will not be auto-assigned to anyone.
                  </p>
                )}
              </div>

              {/* 7. WORKING HOURS CONSTRAINT */}
              <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0' }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '12px' }}>
                  <div>
                    <strong style={{ fontSize: '0.92rem', color: '#0f172a' }}>Working Hours Constraint (Optional)</strong>
                    <p style={{ fontSize: '0.82rem', color: '#64748b', margin: '2px 0 0 0' }}>Limit auto-assignment execution strictly during company office hours.</p>
                  </div>
                  <input 
                    type="checkbox" 
                    disabled={currentUser?.role !== 'ADMIN'}
                    checked={autoAssignConfig.working_hours_enabled}
                    onChange={(e) => setAutoAssignConfig({ ...autoAssignConfig, working_hours_enabled: e.target.checked })}
                    style={{ width: '20px', height: '20px', accentColor: '#2563eb', cursor: currentUser?.role === 'ADMIN' ? 'pointer' : 'not-allowed' }}
                  />
                </div>

                {autoAssignConfig.working_hours_enabled && (
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '16px', marginTop: '14px', paddingTop: '14px', borderTop: '1px dashed #cbd5e1' }}>
                    <div>
                      <label style={{ fontSize: '0.82rem', fontWeight: '700', color: '#475569', marginBottom: '4px', display: 'block' }}>Working Hours Start Time</label>
                      <input 
                        type="time" 
                        disabled={currentUser?.role !== 'ADMIN'}
                        value={autoAssignConfig.working_hours_start}
                        onChange={(e) => setAutoAssignConfig({ ...autoAssignConfig, working_hours_start: e.target.value })}
                        style={{ width: '100%' }}
                      />
                    </div>
                    <div>
                      <label style={{ fontSize: '0.82rem', fontWeight: '700', color: '#475569', marginBottom: '4px', display: 'block' }}>Working Hours End Time</label>
                      <input 
                        type="time" 
                        disabled={currentUser?.role !== 'ADMIN'}
                        value={autoAssignConfig.working_hours_end}
                        onChange={(e) => setAutoAssignConfig({ ...autoAssignConfig, working_hours_end: e.target.value })}
                        style={{ width: '100%' }}
                      />
                    </div>
                  </div>
                )}
              </div>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: '28px', paddingTop: '18px', borderTop: '1px solid #e2e8f0' }}>
              <button 
                type="submit" 
                className="btn btn-primary" 
                disabled={currentUser?.role !== 'ADMIN' || savingAutoConfig}
                style={{ 
                  display: 'flex', 
                  alignItems: 'center', 
                  gap: '8px', 
                  backgroundColor: currentUser?.role === 'ADMIN' ? '#2563eb' : '#94a3b8', 
                  cursor: currentUser?.role === 'ADMIN' ? 'pointer' : 'not-allowed' 
                }}
              >
                <Save size={18} />
                <span>{savingAutoConfig ? 'Saving Settings...' : 'Save Auto-Assign Settings'}</span>
              </button>
            </div>
          </form>
        </div>
      )}

      {/* TAB 4: API & INTEGRATIONS */}
      {activeTab === 'api' && (
        <div className="content-card" style={{ borderRadius: '18px', padding: '28px', width: '100%' }}>
          <h3 style={{ fontSize: '1.1rem', fontWeight: 800, color: '#0f172a', marginBottom: '20px', display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Key size={20} style={{ color: '#2563eb' }} /> API Credentials & Integration Endpoints
          </h3>

          <div style={{ display: 'flex', gap: '14px', alignItems: 'flex-start', background: '#eff6ff', border: '1px solid #bfdbfe', padding: '18px', borderRadius: '14px', marginBottom: '22px' }}>
            <ShieldCheck size={24} style={{ color: '#2563eb', flexShrink: 0 }} />
            <div>
              <strong style={{ display: 'block', color: '#0f172a', fontSize: '0.95rem', marginBottom: '4px' }}>
                Credentials are managed in the Integration Hub
              </strong>
              <p style={{ margin: 0, fontSize: '0.86rem', color: '#475569', lineHeight: 1.55 }}>
                Access tokens, API keys, SMTP passwords and webhook secrets are never shown or stored on this
                Settings page. Use the Integration Hub so every provider credential stays in one protected place
                with save, test and audit history.
              </p>
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 260px), 1fr))', gap: '16px' }}>
            <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0' }}>
              <h4 style={{ fontSize: '0.95rem', fontWeight: '700', color: '#0f172a', margin: '0 0 8px 0', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <MessageCircle size={18} style={{ color: '#25d366' }} /> WhatsApp Business Cloud API
              </h4>
              <p style={{ fontSize: '0.84rem', color: '#64748b', margin: '0 0 14px 0', lineHeight: 1.5 }}>
                Access token, phone number ID and webhook verification live in Integration Hub &rarr; WhatsApp.
              </p>
              <button type="button" className="btn btn-outline" onClick={() => setActiveTab('integrations')} style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.82rem', fontWeight: 700 }}>
                Open Integration Hub <ExternalLink size={14} />
              </button>
            </div>

            <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0' }}>
              <h4 style={{ fontSize: '0.95rem', fontWeight: '700', color: '#0f172a', margin: '0 0 8px 0', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Share2 size={18} style={{ color: '#2563eb' }} /> Meta Lead Ads
              </h4>
              <p style={{ fontSize: '0.84rem', color: '#64748b', margin: '0 0 14px 0', lineHeight: 1.5 }}>
                App ID, app secret, page ID and verify token are configured from the Meta Lead Ads tab.
              </p>
              <button type="button" className="btn btn-outline" onClick={() => setActiveTab('meta')} style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.82rem', fontWeight: 700 }}>
                Open Meta Settings <ExternalLink size={14} />
              </button>
            </div>

            <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0' }}>
              <h4 style={{ fontSize: '0.95rem', fontWeight: '700', color: '#0f172a', margin: '0 0 8px 0', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <PhoneCall size={18} style={{ color: '#2563eb' }} /> IVR & Click-to-Call
              </h4>
              <p style={{ fontSize: '0.84rem', color: '#64748b', margin: '0 0 14px 0', lineHeight: 1.5 }}>
                Telephony provider credentials and callback endpoints are managed in the Integration Hub.
              </p>
              <button type="button" className="btn btn-outline" onClick={() => setActiveTab('integrations')} style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.82rem', fontWeight: 700 }}>
                Open Integration Hub <ExternalLink size={14} />
              </button>
            </div>

            <div style={{ background: '#f8fafc', padding: '18px', borderRadius: '14px', border: '1px solid #e2e8f0' }}>
              <h4 style={{ fontSize: '0.95rem', fontWeight: '700', color: '#0f172a', margin: '0 0 8px 0', display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Database size={18} style={{ color: '#f59e0b' }} /> SMTP & Other Services
              </h4>
              <p style={{ fontSize: '0.84rem', color: '#64748b', margin: '0 0 14px 0', lineHeight: 1.5 }}>
                Email delivery and remaining provider credentials are configured centrally, not in this form.
              </p>
              <button type="button" className="btn btn-outline" onClick={() => setActiveTab('integrations')} style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.82rem', fontWeight: 700 }}>
                Open Integration Hub <ExternalLink size={14} />
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default SettingsPage;
