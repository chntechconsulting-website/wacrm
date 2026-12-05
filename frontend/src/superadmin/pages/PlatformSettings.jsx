import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Bell,
  Coins,
  Headphones,
  Power,
  RefreshCw,
  RotateCcw,
  Save,
  Settings,
  ShieldCheck,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import { formatDateTime } from '../format';
import {
  ErrorBanner,
  PageLoader,
  SectionCard,
  SuccessBanner,
} from '../components/UI';

const CATEGORY_ORDER = [
  'general',
  'billing',
  'support',
  'security',
  'notifications',
  'maintenance',
];

const CATEGORY_META = {
  general: {
    label: 'General',
    icon: Settings,
    title: 'Core Platform Identity',
    subtitle:
      'Platform name, signup policy, and the health dashboard polling interval.',
  },
  billing: {
    label: 'Billing',
    icon: Coins,
    title: 'Billing Defaults',
    subtitle:
      'Currency label and invoice due period used by the platform ledger.',
  },
  support: {
    label: 'Support',
    icon: Headphones,
    title: 'Support Policies',
    subtitle:
      'Reply-to address and the maximum lifetime of a diagnostic access grant.',
  },
  security: {
    label: 'Security',
    icon: ShieldCheck,
    title: 'Security & Retention',
    subtitle: 'Audit-log retention target. Purging remains an explicit job.',
  },
  notifications: {
    label: 'Notifications',
    icon: Bell,
    title: 'Notification Retention',
    subtitle: 'How long published platform announcements remain available.',
  },
  maintenance: {
    label: 'Maintenance',
    icon: Power,
    title: 'Platform Maintenance Notice',
    subtitle:
      'Shows a maintenance notice to tenant users. It never disables authentication.',
  },
};

const EMPTY_DRAFTS = {};

const PlatformSettings = () => {
  const [items, setItems] = useState([]);
  const [drafts, setDrafts] = useState(EMPTY_DRAFTS);
  const [activeTab, setActiveTab] = useState('general');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [resetBusy, setResetBusy] = useState('');

  const loadSettings = useCallback(async (showLoader = true) => {
    if (showLoader) setLoading(true);
    setError('');
    try {
      const response = await platformApi.settings.list();
      const rows = response.data?.items || [];
      setItems(rows);
      const next = {};
      rows.forEach((row) => {
        next[row.key] = row.value;
      });
      setDrafts(next);
      setActiveTab((current) =>
        rows.some((row) => row.category === current)
          ? current
          : rows[0]?.category || 'general',
      );
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load platform settings.'));
    } finally {
      if (showLoader) setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadSettings();
  }, [loadSettings]);

  const itemByKey = useMemo(() => {
    const map = new Map();
    items.forEach((item) => map.set(item.key, item));
    return map;
  }, [items]);

  const dirtyKeys = useMemo(
    () =>
      items
        .filter((item) => drafts[item.key] !== item.value)
        .map((item) => item.key),
    [items, drafts],
  );

  const categories = useMemo(
    () =>
      CATEGORY_ORDER.filter((category) =>
        items.some((item) => item.category === category),
      ),
    [items],
  );

  const categoryItems = useMemo(
    () => items.filter((item) => item.category === activeTab),
    [items, activeTab],
  );

  const setDraft = (key, value) => {
    setDrafts((current) => ({ ...current, [key]: value }));
    setSuccess('');
  };

  const handleSave = async () => {
    if (dirtyKeys.length === 0) return;
    for (const key of dirtyKeys) {
      const item = itemByKey.get(key);
      if (!item) continue;
      if (
        item.type === 'integer' &&
        (drafts[key] === '' || !Number.isFinite(Number(drafts[key])))
      ) {
        setError(`"${item.description || key}" needs a whole number.`);
        return;
      }
    }
    setSaving(true);
    setError('');
    setSuccess('');
    try {
      for (const key of dirtyKeys) {
        await platformApi.settings.update(key, drafts[key]);
      }
      setSuccess(
        `Saved ${dirtyKeys.length} platform setting${dirtyKeys.length === 1 ? '' : 's'}.`,
      );
      await loadSettings(false);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not save the platform settings.'));
    } finally {
      setSaving(false);
    }
  };

  const handleReset = async (item) => {
    if (
      !window.confirm(
        `Reset "${item.description || item.key}" to its default value?`,
      )
    ) {
      return;
    }
    setResetBusy(item.key);
    setError('');
    setSuccess('');
    try {
      await platformApi.settings.reset(item.key);
      setSuccess('Setting restored to its default value.');
      await loadSettings(false);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not reset the setting.'));
    } finally {
      setResetBusy('');
    }
  };

  const renderField = (item) => {
    const value = drafts[item.key];
    const dirty = value !== item.value;
    return (
      <div className="sa-field" key={item.key}>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '12px',
          }}
        >
          <label style={{ marginBottom: 0 }}>{item.key}</label>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            {dirty ? (
              <span className="sa-badge sa-badge-warning">Unsaved</span>
            ) : null}
            <span
              className={`sa-badge ${item.is_default ? 'sa-badge-neutral' : 'sa-badge-indigo'}`}
            >
              {item.is_default ? 'Default' : 'Custom'}
            </span>
            {!item.is_default ? (
              <button
                type="button"
                className="sa-btn sa-btn-ghost sa-btn-sm"
                onClick={() => handleReset(item)}
                disabled={resetBusy === item.key}
              >
                <RotateCcw size={13} />
                {resetBusy === item.key ? 'Resetting…' : 'Reset'}
              </button>
            ) : null}
          </div>
        </div>

        {item.type === 'boolean' ? (
          <label className="sa-checkbox-label" style={{ marginTop: '8px' }}>
            <input
              type="checkbox"
              checked={Boolean(value)}
              onChange={(event) => setDraft(item.key, event.target.checked)}
            />
            <span>{item.description || item.key}</span>
          </label>
        ) : (
          <>
            <input
              type={
                item.type === 'integer'
                  ? 'number'
                  : item.key === 'platform.support_email'
                    ? 'email'
                    : 'text'
              }
              min={item.minimum ?? undefined}
              max={item.maximum ?? undefined}
              value={value ?? ''}
              onChange={(event) =>
                setDraft(
                  item.key,
                  item.type === 'integer'
                    ? event.target.value === ''
                      ? ''
                      : Number(event.target.value)
                    : event.target.value,
                )
              }
            />
            <span className="sa-text-muted">{item.description}</span>
          </>
        )}

        <span className="sa-text-muted">
          {item.is_default
            ? 'Using the platform default.'
            : `Last updated by ${item.updated_by || '—'} on ${formatDateTime(item.updated_at)}.`}
          {item.minimum !== null && item.minimum !== undefined
            ? ` Allowed range: ${item.minimum}–${item.maximum}.`
            : ''}
        </span>
      </div>
    );
  };

  const maintenanceEnabled = Boolean(drafts['platform.maintenance_mode']);
  const maintenanceMessage =
    drafts['platform.maintenance_message'] ||
    'The platform is undergoing scheduled maintenance. Please try again shortly.';

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Global Platform Settings</h2>
          <p>
            Every value below is stored by the platform settings service. Changes
            are written per key and recorded in the Super Admin audit trail.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => loadSettings()}
            disabled={loading || saving}
          >
            <RefreshCw size={15} className={loading ? 'sa-spin' : ''} /> Refresh
            Settings
          </button>
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={handleSave}
            disabled={saving || dirtyKeys.length === 0}
          >
            <Save size={15} />
            {saving
              ? 'Saving…'
              : dirtyKeys.length
                ? `Save Changes (${dirtyKeys.length})`
                : 'Save Changes'}
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={() => loadSettings()} />
      <SuccessBanner message={success} />

      <div className="sa-subnav-tabs">
        {categories.map((category) => {
          const meta = CATEGORY_META[category];
          const Icon = meta?.icon || Settings;
          const dirtyInCategory = items.filter(
            (item) =>
              item.category === category && drafts[item.key] !== item.value,
          ).length;
          return (
            <button
              key={category}
              type="button"
              className={`sa-subnav-btn ${activeTab === category ? 'is-active' : ''}`}
              onClick={() => setActiveTab(category)}
            >
              <Icon size={15} /> {meta?.label || category}
              {dirtyInCategory ? (
                <span className="sa-badge sa-badge-warning">
                  {dirtyInCategory}
                </span>
              ) : null}
            </button>
          );
        })}
      </div>

      {loading ? (
        <PageLoader label="Loading platform settings…" />
      ) : categoryItems.length === 0 ? (
        <SectionCard>
          <p className="sa-text-muted">No settings are defined in this category.</p>
        </SectionCard>
      ) : (
        <div className="sa-settings-pane">
          <SectionCard
            title={CATEGORY_META[activeTab]?.title || 'Platform Settings'}
            subtitle={CATEGORY_META[activeTab]?.subtitle}
            icon={CATEGORY_META[activeTab]?.icon || Settings}
          >
            <div className="sa-form-grid">{categoryItems.map(renderField)}</div>

            {activeTab === 'maintenance' ? (
              <div className="sa-maintenance-preview">
                <span className="sa-field-label">
                  Tenant Maintenance Notice Preview:
                </span>
                <div className="sa-maintenance-banner-box">
                  <AlertTriangle size={24} className="sa-maint-icon" />
                  <div>
                    <h4>
                      {maintenanceEnabled
                        ? 'Maintenance mode is active'
                        : 'Maintenance mode is disabled'}
                    </h4>
                    <p>{maintenanceMessage}</p>
                    <small>
                      {maintenanceEnabled
                        ? 'Tenant users will see this notice. Super Admin authentication remains available.'
                        : 'Tenant users are not shown a maintenance notice.'}
                    </small>
                  </div>
                </div>
              </div>
            ) : null}
          </SectionCard>
        </div>
      )}
    </div>
  );
};

export default PlatformSettings;
