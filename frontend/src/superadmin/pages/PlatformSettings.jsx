import React, { useState } from 'react';
import {
  AlertTriangle,
  Bell,
  Coins,
  Palette,
  Power,
  Save,
  Settings,
} from 'lucide-react';
import { platformSettingsData } from '../mockData';
import { DemoToast, SectionCard } from '../components/UI';

const PlatformSettings = () => {
  const [activeTab, setActiveTab] = useState('general'); // 'general' | 'branding' | 'localization' | 'notifications' | 'maintenance'

  // Settings state
  const [settings, setSettings] = useState(platformSettingsData);

  // Toast
  const [toastMessage, setToastMessage] = useState('');
  const [toastVisible, setToastVisible] = useState(false);

  const triggerToast = (msg) => {
    setToastMessage(msg);
    setToastVisible(true);
  };

  const handleSave = (e) => {
    e.preventDefault();
    triggerToast('Demo: Platform settings saved successfully.');
  };

  const handleToggleMaintenance = () => {
    const nextState = !settings.maintenanceMode.enabled;
    setSettings({
      ...settings,
      maintenanceMode: {
        ...settings.maintenanceMode,
        enabled: nextState,
      },
    });
    triggerToast(
      `Demo: Maintenance Mode ${nextState ? 'ACTIVATED' : 'DEACTIVATED'}.`,
    );
  };

  return (
    <div className="sa-page">
      {/* Intro */}
      <div className="sa-page-intro">
        <div>
          <h2>Global Platform Settings</h2>
          <p>
            Configure platform branding, security policies, regional currency/timezone, and maintenance windows.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={handleSave}
          >
            <Save size={15} /> Save All Changes (Demo)
          </button>
        </div>
      </div>

      {/* Settings Navigation Tabs */}
      <div className="sa-subnav-tabs">
        <button
          type="button"
          className={`sa-subnav-btn ${activeTab === 'general' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('general')}
        >
          <Settings size={15} /> General Settings
        </button>
        <button
          type="button"
          className={`sa-subnav-btn ${activeTab === 'branding' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('branding')}
        >
          <Palette size={15} /> Branding &amp; Accents
        </button>
        <button
          type="button"
          className={`sa-subnav-btn ${activeTab === 'localization' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('localization')}
        >
          <Coins size={15} /> Currency &amp; Regional
        </button>
        <button
          type="button"
          className={`sa-subnav-btn ${activeTab === 'notifications' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('notifications')}
        >
          <Bell size={15} /> Notification Policies
        </button>
        <button
          type="button"
          className={`sa-subnav-btn ${activeTab === 'maintenance' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('maintenance')}
        >
          <Power size={15} /> Maintenance Mode UI
        </button>
      </div>

      {/* Tab 1: General Settings */}
      {activeTab === 'general' ? (
        <form onSubmit={handleSave} className="sa-settings-pane">
          <SectionCard
            title="Core Platform Identity &amp; Sessions"
            subtitle="Platform name, console domain, and administrator session policies"
            icon={Settings}
          >
            <div className="sa-form-grid">
              <div className="sa-field">
                <label>Platform Name</label>
                <input
                  type="text"
                  value={settings.general.platformName}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      general: {
                        ...settings.general,
                        platformName: e.target.value,
                      },
                    })
                  }
                />
              </div>

              <div className="sa-field">
                <label>Target Super Admin Domain</label>
                <input
                  type="text"
                  readOnly
                  value={settings.general.targetDomain}
                  className="sa-input-readonly"
                />
                <span className="sa-text-muted">Target domain: admin.wapluscrm.in</span>
              </div>

              <div className="sa-field">
                <label>Support Escalation Email</label>
                <input
                  type="email"
                  value={settings.general.supportEmail}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      general: {
                        ...settings.general,
                        supportEmail: e.target.value,
                      },
                    })
                  }
                />
              </div>

              <div className="sa-field">
                <label>Session Inactivity Timeout</label>
                <select
                  value={settings.general.sessionTimeoutMinutes}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      general: {
                        ...settings.general,
                        sessionTimeoutMinutes: Number(e.target.value),
                      },
                    })
                  }
                >
                  <option value={30}>30 Minutes</option>
                  <option value={60}>60 Minutes (Recommended)</option>
                  <option value={120}>2 Hours</option>
                  <option value={480}>8 Hours (Full Shift)</option>
                </select>
              </div>

              <div className="sa-field">
                <label>Max Consecutive Login Failures Before Lockout</label>
                <select
                  value={settings.general.maxLoginAttempts}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      general: {
                        ...settings.general,
                        maxLoginAttempts: Number(e.target.value),
                      },
                    })
                  }
                >
                  <option value={3}>3 Attempts</option>
                  <option value={5}>5 Attempts (Default)</option>
                  <option value={10}>10 Attempts</option>
                </select>
              </div>
            </div>

            <div className="sa-checkbox-row" style={{ marginTop: '16px' }}>
              <label className="sa-checkbox-label">
                <input
                  type="checkbox"
                  checked={settings.general.enforce2FA}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      general: {
                        ...settings.general,
                        enforce2FA: e.target.checked,
                      },
                    })
                  }
                />
                <span>Enforce mandatory Two-Factor Authentication (TOTP) for all Super Admins</span>
              </label>
            </div>
          </SectionCard>
        </form>
      ) : null}

      {/* Tab 2: Branding Settings */}
      {activeTab === 'branding' ? (
        <form onSubmit={handleSave} className="sa-settings-pane">
          <SectionCard
            title="Super Admin Console Branding"
            subtitle="Logo mark, subtle brand red accent, and navigation styling"
            icon={Palette}
          >
            <div className="sa-form-grid">
              <div className="sa-field">
                <label>Portal Header Title</label>
                <input
                  type="text"
                  value={settings.branding.portalTitle}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      branding: {
                        ...settings.branding,
                        portalTitle: e.target.value,
                      },
                    })
                  }
                />
              </div>

              <div className="sa-field">
                <label>WA!CRM Brand Red Accent (Hex)</label>
                <div className="sa-color-input-wrap">
                  <input
                    type="color"
                    className="sa-color-picker"
                    value={settings.branding.brandAccentColor}
                    onChange={(e) =>
                      setSettings({
                        ...settings,
                        branding: {
                          ...settings.branding,
                          brandAccentColor: e.target.value,
                        },
                      })
                    }
                  />
                  <input
                    type="text"
                    value={settings.branding.brandAccentColor}
                    onChange={(e) =>
                      setSettings({
                        ...settings,
                        branding: {
                          ...settings.branding,
                          brandAccentColor: e.target.value,
                        },
                      })
                    }
                  />
                </div>
                <span className="sa-text-muted">Subtle signature red exclamation mark &amp; accent bar</span>
              </div>
            </div>

            <div className="sa-branding-preview-card">
              <span className="sa-field-label">Console Logo Mark Preview:</span>
              <div className="sa-brand sa-brand-preview-box">
                <div className="sa-brand-mark sa-brand-mark-lg">
                  <span>WA</span>
                  <i
                    className="sa-brand-bang"
                    style={{ color: settings.branding.brandAccentColor }}
                  >
                    !
                  </i>
                </div>
                <div className="sa-brand-text">
                  <strong>WA!CRM</strong>
                  <span className="sa-brand-sub">Platform Console</span>
                </div>
              </div>
            </div>
          </SectionCard>
        </form>
      ) : null}

      {/* Tab 3: Currency & Regional */}
      {activeTab === 'localization' ? (
        <form onSubmit={handleSave} className="sa-settings-pane">
          <SectionCard
            title="Default Currency &amp; Regional Localization"
            subtitle="Financial denomination, timezones, and calendar formats"
            icon={Coins}
          >
            <div className="sa-form-grid">
              <div className="sa-field">
                <label>Default Billing Currency</label>
                <select
                  value={settings.localization.defaultCurrency}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      localization: {
                        ...settings.localization,
                        defaultCurrency: e.target.value,
                      },
                    })
                  }
                >
                  <option value="INR (₹)">Indian Rupee — INR (₹)</option>
                  <option value="USD ($)">US Dollar — USD ($)</option>
                  <option value="AED (د.إ)">UAE Dirham — AED (د.إ)</option>
                  <option value="EUR (€)">Euro — EUR (€)</option>
                </select>
              </div>

              <div className="sa-field">
                <label>Platform Timezone</label>
                <select
                  value={settings.localization.timezone}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      localization: {
                        ...settings.localization,
                        timezone: e.target.value,
                      },
                    })
                  }
                >
                  <option value="Asia/Kolkata (IST +05:30)">
                    Asia/Kolkata (IST +05:30) — Primary
                  </option>
                  <option value="Asia/Dubai (GST +04:00)">
                    Asia/Dubai (GST +04:00)
                  </option>
                  <option value="Europe/London (GMT +00:00)">
                    Europe/London (GMT +00:00)
                  </option>
                  <option value="America/New_York (EST -05:00)">
                    America/New_York (EST -05:00)
                  </option>
                </select>
              </div>

              <div className="sa-field">
                <label>Default Date Format</label>
                <select
                  value={settings.localization.dateFormat}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      localization: {
                        ...settings.localization,
                        dateFormat: e.target.value,
                      },
                    })
                  }
                >
                  <option value="DD/MM/YYYY">DD/MM/YYYY (e.g. 26/11/2026)</option>
                  <option value="YYYY-MM-DD">YYYY-MM-DD (ISO)</option>
                  <option value="MM/DD/YYYY">MM/DD/YYYY</option>
                </select>
              </div>

              <div className="sa-field">
                <label>Time Format</label>
                <select
                  value={settings.localization.timeFormat}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      localization: {
                        ...settings.localization,
                        timeFormat: e.target.value,
                      },
                    })
                  }
                >
                  <option value="12-Hour (AM/PM)">12-Hour (e.g. 02:45 PM)</option>
                  <option value="24-Hour">24-Hour (e.g. 14:45)</option>
                </select>
              </div>
            </div>
          </SectionCard>
        </form>
      ) : null}

      {/* Tab 4: Notification Policies */}
      {activeTab === 'notifications' ? (
        <form onSubmit={handleSave} className="sa-settings-pane">
          <SectionCard
            title="Automated Platform Alert Policies"
            subtitle="Email and webhook dispatches for operational alerts"
            icon={Bell}
          >
            <div className="sa-field" style={{ maxWidth: '420px', marginBottom: '20px' }}>
              <label>Administrator Alert Recipient Email</label>
              <input
                type="email"
                value={settings.notifications.alertRecipientEmail}
                onChange={(e) =>
                  setSettings({
                    ...settings,
                    notifications: {
                      ...settings.notifications,
                      alertRecipientEmail: e.target.value,
                    },
                  })
                }
              />
            </div>

            <div className="sa-policy-checkboxes">
              <label className="sa-checkbox-label">
                <input
                  type="checkbox"
                  checked={settings.notifications.alertOnFailedPayments}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      notifications: {
                        ...settings.notifications,
                        alertOnFailedPayments: e.target.checked,
                      },
                    })
                  }
                />
                <div>
                  <strong>Payment Failure Alarm</strong>
                  <p className="sa-text-muted">Instant alert when subscription payment transaction fails</p>
                </div>
              </label>

              <label className="sa-checkbox-label">
                <input
                  type="checkbox"
                  checked={settings.notifications.alertOnSlaBreach}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      notifications: {
                        ...settings.notifications,
                        alertOnSlaBreach: e.target.checked,
                      },
                    })
                  }
                />
                <div>
                  <strong>Support SLA Breach Warning</strong>
                  <p className="sa-text-muted">Notify when customer ticket has under 30 minutes SLA remaining</p>
                </div>
              </label>

              <label className="sa-checkbox-label">
                <input
                  type="checkbox"
                  checked={settings.notifications.alertOnCpuSpike}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      notifications: {
                        ...settings.notifications,
                        alertOnCpuSpike: e.target.checked,
                      },
                    })
                  }
                />
                <div>
                  <strong>High Server Cluster Load Alert (&gt;{settings.notifications.cpuThresholdPercent}%)</strong>
                  <p className="sa-text-muted">Trigger urgent notice if CPU/RAM load exceeds threshold for 5+ mins</p>
                </div>
              </label>

              <label className="sa-checkbox-label">
                <input
                  type="checkbox"
                  checked={settings.notifications.dailyDigestEnabled}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      notifications: {
                        ...settings.notifications,
                        dailyDigestEnabled: e.target.checked,
                      },
                    })
                  }
                />
                <div>
                  <strong>Daily Morning Executive Digest (08:00 AM IST)</strong>
                  <p className="sa-text-muted">Summary of new registrations, renewals, and revenue</p>
                </div>
              </label>
            </div>
          </SectionCard>
        </form>
      ) : null}

      {/* Tab 5: Maintenance Mode UI */}
      {activeTab === 'maintenance' ? (
        <form onSubmit={handleSave} className="sa-settings-pane">
          <SectionCard
            title="Platform Maintenance Mode"
            subtitle="Temporarily restrict tenant CRM access during major infrastructure updates"
            icon={Power}
          >
            {/* Toggle Switch */}
            <div className="sa-maintenance-toggle-box">
              <div className="sa-toggle-desc">
                <label className="sa-switch">
                  <input
                    type="checkbox"
                    checked={settings.maintenanceMode.enabled}
                    onChange={handleToggleMaintenance}
                  />
                  <span className="sa-switch-slider" />
                </label>
                <div>
                  <strong>
                    Maintenance Mode is currently{' '}
                    <span className={settings.maintenanceMode.enabled ? 'sa-text-danger' : 'sa-text-success'}>
                      {settings.maintenanceMode.enabled ? 'ACTIVE (Tenants Blocked)' : 'DISABLED (Platform Live)'}
                    </span>
                  </strong>
                  <p className="sa-text-muted">
                    When active, tenant company users will see the maintenance banner. Super Admins bypass restriction.
                  </p>
                </div>
              </div>
            </div>

            {/* Banner Content Editor */}
            <div className="sa-form" style={{ marginTop: '20px' }}>
              <div className="sa-field">
                <label>Maintenance Banner Title</label>
                <input
                  type="text"
                  value={settings.maintenanceMode.bannerTitle}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      maintenanceMode: {
                        ...settings.maintenanceMode,
                        bannerTitle: e.target.value,
                      },
                    })
                  }
                />
              </div>

              <div className="sa-field">
                <label>Maintenance Message for Tenant Users</label>
                <textarea
                  rows={3}
                  value={settings.maintenanceMode.bannerMessage}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      maintenanceMode: {
                        ...settings.maintenanceMode,
                        bannerMessage: e.target.value,
                      },
                    })
                  }
                />
              </div>

              <div className="sa-field">
                <label>Whitelisted IP Addresses (Comma-separated)</label>
                <input
                  type="text"
                  value={settings.maintenanceMode.whitelistedIps}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      maintenanceMode: {
                        ...settings.maintenanceMode,
                        whitelistedIps: e.target.value,
                      },
                    })
                  }
                />
                <span className="sa-text-muted">
                  These network IP addresses can bypass maintenance mode and access tenant CRMs.
                </span>
              </div>
            </div>

            {/* Live Banner Preview */}
            <div className="sa-maintenance-preview">
              <span className="sa-field-label">Tenant Maintenance Screen Live Preview:</span>
              <div className="sa-maintenance-banner-box">
                <AlertTriangle size={24} className="sa-maint-icon" />
                <div>
                  <h4>{settings.maintenanceMode.bannerTitle}</h4>
                  <p>{settings.maintenanceMode.bannerMessage}</p>
                  <small>WA!CRM Status: https://status.wapluscrm.in</small>
                </div>
              </div>
            </div>
          </SectionCard>
        </form>
      ) : null}

      {/* Demo Toast Notification */}
      <DemoToast
        visible={toastVisible}
        message={toastMessage}
        onClose={() => setToastVisible(false)}
      />
    </div>
  );
};

export default PlatformSettings;
