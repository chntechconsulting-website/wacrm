import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertCircle,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Database,
  KeyRound,
  Lock,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Webhook,
} from 'lucide-react';
import API from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import {
  DefinitionList,
  ErrorState,
  JsonBlock,
  LoadingState,
  Modal,
  PageHeader,
  Panel,
  RefreshButton,
  StatusBadge,
  TableShell,
  buildQuery,
  formatDateTime,
  titleCase,
  valueOrDash,
} from './ChannelPartnerShared';

const EVENT_TYPES = [
  'onboarding.created',
  'onboarding.updated',
  'onboarding.stage_changed',
  'onboarding.hold_changed',
  'ping',
];

const STATUS_OPTIONS = [
  { value: '', label: 'All statuses' },
  { value: 'pending', label: 'Pending' },
  { value: 'processed', label: 'Processed' },
  { value: 'ignored', label: 'Ignored' },
  { value: 'failed', label: 'Failed' },
];

const SOURCE_OPTIONS = [
  { value: '', label: 'All sources' },
  { value: 'webhook', label: 'Webhook' },
  { value: 'poll', label: 'Poll' },
];

const copyText = async (text) => {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall through to the legacy path
  }
  try {
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
};

const parseIntegerInRange = (value, min, max) => {
  if (value === '' || value === null || value === undefined) return null;
  const parsed = Number(value);
  if (!Number.isInteger(parsed) || parsed < min || parsed > max) return null;
  return parsed;
};

function formFromSettings(source) {
  const data = source && typeof source === 'object' ? source : {};
  return {
    linkValidityDays: data.linkValidityDays ?? data.link_validity_days ?? '',
    selfServeTrialEnabled: Boolean(
      data.selfServeTrialEnabled ?? data.self_serve_trial_enabled ?? false,
    ),
    trialDays: data.trialDays ?? data.trial_days ?? '',
  };
}

export default function WahrmsOnboardingSettingsPage() {
  const { user } = useAuth();
  const isAdmin = (user?.role || '').toUpperCase() === 'ADMIN';

  const [settings, setSettings] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [noticeTone, setNoticeTone] = useState('info');

  // Connection + secrets form
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [clearApiKey, setClearApiKey] = useState(false);
  const [webhookSecret, setWebhookSecret] = useState('');
  const [clearWebhookSecret, setClearWebhookSecret] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [testing, setTesting] = useState(false);
  const [copied, setCopied] = useState(false);

  // Upstream /settings
  const [upstreamSettings, setUpstreamSettings] = useState(null);
  const [upstreamForm, setUpstreamForm] = useState({
    linkValidityDays: '',
    selfServeTrialEnabled: false,
    trialDays: '',
  });
  const [upstreamLoading, setUpstreamLoading] = useState(false);
  const [upstreamSaving, setUpstreamSaving] = useState(false);
  const [upstreamError, setUpstreamError] = useState('');
  const [upstreamFromCache, setUpstreamFromCache] = useState(false);

  // Event log + polling
  const [events, setEvents] = useState([]);
  const [eventTotal, setEventTotal] = useState(0);
  const [eventsLoading, setEventsLoading] = useState(false);
  const [eventsError, setEventsError] = useState('');
  const [eventFilters, setEventFilters] = useState({
    status: '',
    eventType: '',
    source: '',
    limit: 50,
  });
  const [selectedEvent, setSelectedEvent] = useState(null);
  const [pollingEvents, setPollingEvents] = useState(false);
  const [reprocessingId, setReprocessingId] = useState('');

  const initialisedForm = useRef(false);
  const initialisedUpstream = useRef(false);

  const applyUpstream = useCallback((data, { fromCache = false, resetForm = false } = {}) => {
    if (!data || typeof data !== 'object') return;
    setError('');
    setUpstreamError('');
    setUpstreamFromCache(fromCache);
    setUpstreamSettings(data);
    if (resetForm || !initialisedUpstream.current) {
      setUpstreamForm(formFromSettings(data));
      initialisedUpstream.current = true;
    }
  }, []);

  const loadEvents = useCallback(async (filters) => {
    setEventsLoading(true);
    setEventsError('');
    try {
      const response = await API.get('/wahrms-onboarding/events', {
        params: buildQuery({
          status: filters?.status,
          type: filters?.eventType,
          source: filters?.source,
          limit: filters?.limit || 50,
        }),
        skipCache: true,
      });
      setEvents(Array.isArray(response.data?.items) ? response.data.items : []);
      setEventTotal(Number(response.data?.total || 0));
      if (response.data?.checkpoint) {
        setSettings((prev) => (prev ? { ...prev, ...response.data.checkpoint } : prev));
      }
    } catch (err) {
      setEventsError(err.response?.data?.detail || 'Onboarding events could not be loaded.');
    } finally {
      setEventsLoading(false);
    }
  }, []);

  const loadUpstreamSettings = useCallback(async (integration, { allowCache = true } = {}) => {
    if (!integration?.configured) {
      setUpstreamSettings(null);
      setUpstreamError('');
      setUpstreamFromCache(false);
      return;
    }
    setUpstreamLoading(true);
    setUpstreamError('');
    try {
      const response = await API.get('/wahrms-onboarding/settings', { skipCache: true });
      applyUpstream(response.data, { fromCache: false, resetForm: false });
    } catch (err) {
      const message = err.response?.data?.detail || 'Onboarding settings could not be loaded from WA HRMS.';
      const cached = integration?.onboardingSettings;
      if (allowCache && cached && typeof cached === 'object') {
        applyUpstream(cached, { fromCache: true, resetForm: false });
        setUpstreamError(`${message} Showing the last cached copy.`);
      } else {
        setUpstreamError(message);
      }
    } finally {
      setUpstreamLoading(false);
    }
  }, [applyUpstream]);

  const loadAll = useCallback(async (isRefresh = false) => {
    if (!isAdmin) {
      setLoading(false);
      return;
    }
    if (isRefresh) setRefreshing(true);
    else setLoading(true);
    setError('');
    try {
      const integrationRes = await API.get('/wahrms-onboarding/integration', { skipCache: true });
      const data = integrationRes.data || null;
      setSettings(data);
      if (data && !initialisedForm.current) {
        setBaseUrl(data.baseUrl || '');
        initialisedForm.current = true;
      }
      await loadEvents(eventFilters);
      await loadUpstreamSettings(data, { allowCache: true });
    } catch (err) {
      setError(err.response?.data?.detail || 'Onboarding integration settings could not be loaded.');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [isAdmin, loadEvents, loadUpstreamSettings, eventFilters]);

  useEffect(() => {
    loadAll();
    // The initial load uses the default filters; filter changes call loadEvents directly.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAdmin]);

  const flash = (message, tone = 'info') => {
    setNotice(message);
    setNoticeTone(tone);
  };

  const saveSettings = async (event) => {
    event.preventDefault();
    setSaving(true);
    setNotice('');
    try {
      const payload = {};
      if (baseUrl.trim() !== (settings?.baseUrl || '')) payload.base_url = baseUrl.trim();
      if (clearApiKey) payload.clear_api_key = true;
      else if (apiKey.trim()) {
        if (!apiKey.trim().startsWith('woa_')) {
          flash('The Onboarding API key must start with woa_.... Channel partner keys (wak_...) are refused by WA HRMS.', 'error');
          return;
        }
        payload.api_key = apiKey.trim();
      }
      if (clearWebhookSecret) payload.clear_webhook_secret = true;
      else if (webhookSecret.trim()) payload.webhook_secret = webhookSecret.trim();
      if (!Object.keys(payload).length) {
        flash('Nothing changed. Edit the base URL or enter a new API key / webhook secret first.', 'info');
        return;
      }
      const response = await API.put('/wahrms-onboarding/integration', payload);
      setSettings(response.data || settings);
      setApiKey('');
      setClearApiKey(false);
      setWebhookSecret('');
      setClearWebhookSecret(false);
      initialisedForm.current = false;
      initialisedUpstream.current = false;
      flash('Onboarding integration settings saved. Secrets are encrypted at rest and never returned in full.', 'success');
      await loadAll(true);
    } catch (err) {
      flash(err.response?.data?.detail || 'Onboarding integration settings could not be saved.', 'error');
    } finally {
      setSaving(false);
    }
  };

  const testConnection = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const response = await API.post('/wahrms-onboarding/integration/test-connection');
      setTestResult(response.data || null);
      if (response.data?.ok && response.data?.response && typeof response.data.response === 'object') {
        applyUpstream(response.data.response, { fromCache: false, resetForm: false });
      }
    } catch (err) {
      setTestResult({
        ok: false,
        status_code: err.response?.status || null,
        message: err.response?.data?.detail || 'Connection test failed before reaching WA HRMS.',
      });
    } finally {
      setTesting(false);
    }
  };

  const copyWebhookUrl = async () => {
    const url = settings?.webhookUrl || '';
    if (!url) return;
    const ok = await copyText(url);
    setCopied(ok);
    if (ok) setTimeout(() => setCopied(false), 2000);
  };

  const applyEventFilters = (event) => {
    event.preventDefault();
    loadEvents(eventFilters);
  };

  const clearEventFilters = () => {
    const next = { status: '', eventType: '', source: '', limit: 50 };
    setEventFilters(next);
    loadEvents(next);
  };

  const reloadEvents = () => loadEvents(eventFilters);

  const pollEvents = async () => {
    setPollingEvents(true);
    setNotice('');
    try {
      const response = await API.post('/wahrms-onboarding/integration/poll-events');
      const stats = response.data || {};
      flash(
        `Event poll completed: ${stats.processed ?? 0} processed, ${stats.duplicates ?? 0} duplicate(s), ${stats.ignored ?? 0} ignored, ${stats.failed ?? 0} failed. Checkpoint is now ${stats.after ?? 0}.`,
        'success',
      );
      const integrationRes = await API.get('/wahrms-onboarding/integration', { skipCache: true });
      setSettings(integrationRes.data || settings);
      await reloadEvents();
    } catch (err) {
      flash(err.response?.data?.detail || 'Onboarding events could not be polled.', 'error');
    } finally {
      setPollingEvents(false);
    }
  };

  const reprocessEvent = async (row) => {
    if (!row?.eventId) return;
    setReprocessingId(row.eventId);
    setNotice('');
    try {
      await API.post(`/wahrms-onboarding/events/${encodeURIComponent(row.eventId)}/reprocess`);
      flash(`Event ${row.eventId} queued for reprocessing.`, 'success');
      setSelectedEvent(null);
      await reloadEvents();
    } catch (err) {
      flash(err.response?.data?.detail || 'Event could not be queued for reprocessing.', 'error');
    } finally {
      setReprocessingId('');
    }
  };

  const saveUpstreamSettings = async (event) => {
    event.preventDefault();
    setUpstreamSaving(true);
    setNotice('');
    try {
      const baseline = formFromSettings(upstreamSettings);
      const payload = {};

      const linkValidity = parseIntegerInRange(upstreamForm.linkValidityDays, 1, 90);
      const trialDays = parseIntegerInRange(upstreamForm.trialDays, 0, 365);
      if (linkValidity === null && String(upstreamForm.linkValidityDays).trim() !== '') {
        flash('Payment link validity must be a whole number between 1 and 90 days.', 'error');
        return;
      }
      if (trialDays === null && String(upstreamForm.trialDays).trim() !== '') {
        flash('Trial length must be a whole number between 0 and 365 days (0 disables the trial).', 'error');
        return;
      }

      if (linkValidity !== null && linkValidity !== Number(baseline.linkValidityDays)) {
        payload.linkValidityDays = linkValidity;
      }
      if (Boolean(upstreamForm.selfServeTrialEnabled) !== Boolean(baseline.selfServeTrialEnabled)) {
        payload.selfServeTrialEnabled = Boolean(upstreamForm.selfServeTrialEnabled);
      }
      if (trialDays !== null && trialDays !== Number(baseline.trialDays)) {
        payload.trialDays = trialDays;
      }

      if (!Object.keys(payload).length) {
        flash('No upstream onboarding settings changed.', 'info');
        return;
      }

      const response = await API.put('/wahrms-onboarding/settings', payload);
      const saved = response.data && typeof response.data === 'object' ? response.data : null;
      if (saved) {
        applyUpstream(saved, { fromCache: false, resetForm: true });
      } else {
        await loadUpstreamSettings(settings, { allowCache: false });
      }
      const integrationRes = await API.get('/wahrms-onboarding/integration', { skipCache: true });
      setSettings(integrationRes.data || settings);
      flash('WA HRMS onboarding settings updated.', 'success');
    } catch (err) {
      flash(err.response?.data?.detail || 'Onboarding settings could not be saved.', 'error');
    } finally {
      setUpstreamSaving(false);
    }
  };

  if (!isAdmin) {
    return (
      <div className="cp-page">
        <PageHeader
          eyebrow="Onboarding"
          title="Onboarding Integration Settings"
          description="WA HRMS Onboarding integration settings are restricted to Admins."
        />
        <div className="cp-alert">
          <ShieldCheck size={18} />
          <div>
            <strong>Admin only</strong>
            <p>You do not have permission to view or change the WA HRMS Onboarding configuration.</p>
          </div>
        </div>
      </div>
    );
  }

  if (loading) return <div className="cp-page"><LoadingState label="Loading onboarding integration settings…" /></div>;
  if (error) return <div className="cp-page"><ErrorState message={error} onRetry={() => loadAll()} /></div>;

  const checkpoint = {
    lastProcessedCheckpoint: settings?.lastProcessedCheckpoint,
    lastSuccessfulPollAt: settings?.lastSuccessfulPollAt,
    lastPollAttemptAt: settings?.lastPollAttemptAt,
    lastPollError: settings?.lastPollError,
  };
  const connectionReady = Boolean(settings?.configured);
  const upstreamBaseline = formFromSettings(upstreamSettings);

  return (
    <div className="cp-page">
      <PageHeader
        eyebrow="Onboarding"
        title="WA HRMS Onboarding Integration"
        description="Server-to-server connection to the WA HRMS Onboarding API. The CRM proxies documented onboarding endpoints and keeps the API key and webhook signing secret on the server."
        actions={(
          <>
            <Link to="/onboarding" className="cp-btn cp-btn-secondary cp-btn-small">Back to onboarding</Link>
            <RefreshButton onClick={() => loadAll(true)} refreshing={refreshing} />
          </>
        )}
      />

      {notice ? (
        <div className={`cp-alert ${noticeTone === 'error' ? 'cp-alert-error' : noticeTone === 'success' ? 'cp-alert-info' : ''}`}>
          {noticeTone === 'error' ? <AlertCircle size={18} /> : <CheckCircle2 size={18} />}
          <div><p>{notice}</p></div>
        </div>
      ) : null}

      {settings?.apiKeyIsChannelPartnerKey ? (
        <div className="cp-alert cp-alert-error">
          <AlertCircle size={18} />
          <div>
            <strong>Channel partner key detected</strong>
            <p>
              The configured key starts with <code className="cp-code">wak_</code>. WA HRMS refuses channel partner
              keys on the Onboarding API with HTTP 403. Replace it with a <code className="cp-code">woa_</code> key
              below.
            </p>
          </div>
        </div>
      ) : null}

      <div className="cp-kpi-grid">
        <div className={`cp-kpi cp-kpi-${connectionReady ? 'green' : 'rose'}`}>
          <span className="cp-kpi-icon"><Database size={18} /></span>
          <div className="cp-kpi-copy">
            <span className="cp-kpi-label">API status</span>
            <strong>{connectionReady ? 'Configured' : 'Not configured'}</strong>
            <small>API key source: {titleCase(settings?.apiKeySource || 'none')}</small>
          </div>
        </div>
        <div className={`cp-kpi cp-kpi-${settings?.webhookSecretConfigured ? 'green' : 'amber'}`}>
          <span className="cp-kpi-icon"><Webhook size={18} /></span>
          <div className="cp-kpi-copy">
            <span className="cp-kpi-label">Webhook secret</span>
            <strong>{settings?.webhookSecretConfigured ? 'Configured' : 'Missing'}</strong>
            <small>Source: {titleCase(settings?.webhookSecretSource || 'none')}</small>
          </div>
        </div>
        <div className="cp-kpi cp-kpi-blue">
          <span className="cp-kpi-icon"><Clock size={18} /></span>
          <div className="cp-kpi-copy">
            <span className="cp-kpi-label">Last webhook delivery</span>
            <strong>{settings?.webhookLastReceivedAt ? formatDateTime(settings.webhookLastReceivedAt) : 'Never'}</strong>
            <small>{settings?.webhookLastEventType ? `Type: ${settings.webhookLastEventType}` : 'No webhook received yet'}</small>
          </div>
        </div>
        <div className="cp-kpi cp-kpi-violet">
          <span className="cp-kpi-icon"><RefreshCw size={18} /></span>
          <div className="cp-kpi-copy">
            <span className="cp-kpi-label">Event checkpoint</span>
            <strong>{Number(checkpoint.lastProcessedCheckpoint || 0).toLocaleString('en-IN')}</strong>
            <small>{checkpoint.lastSuccessfulPollAt ? `Polled ${formatDateTime(checkpoint.lastSuccessfulPollAt)}` : 'No successful poll yet'}</small>
          </div>
        </div>
      </div>

      <div className="cp-grid-2">
        <Panel
          title="Connection and secrets"
          description="The base URL, Onboarding API key and webhook signing secret are used only by the CRM backend. Secrets are encrypted at rest and never returned in full."
        >
          <form className="cp-stack" onSubmit={saveSettings}>
            <label className="cp-field">
              <span>API base URL</span>
              <input
                type="url"
                value={baseUrl}
                placeholder="https://api.wahrms.com/api/v1/integrations/onboarding"
                onChange={(event) => setBaseUrl(event.target.value)}
              />
            </label>
            <p className="cp-muted" style={{ margin: 0 }}>
              Effective source: <span className="cp-raw-tag">{titleCase(settings?.baseUrlSource || 'environment')}</span>.
              Leave blank to fall back to <code className="cp-code">WAHRMS_ONBOARDING_BASE_URL</code>.
            </p>

            <label className="cp-field">
              <span>Onboarding API key {settings?.apiKeyConfigured ? `(current: ${settings.apiKeyMasked})` : ''}</span>
              <input
                type="password"
                value={apiKey}
                autoComplete="new-password"
                placeholder={settings?.apiKeyConfigured ? 'Enter a new woa_… key to replace the stored one' : 'Paste the WA HRMS woa_… API key'}
                onChange={(event) => setApiKey(event.target.value)}
              />
            </label>
            <p className="cp-muted" style={{ margin: 0 }}>
              Must start with <code className="cp-code">woa_</code> and have read/write scope. Channel partner keys
              (<code className="cp-code">wak_…</code>) are refused with HTTP 403 by WA HRMS.
            </p>
            <label className="cp-check">
              <input
                type="checkbox"
                checked={clearApiKey}
                onChange={(event) => setClearApiKey(event.target.checked)}
              />
              Clear the stored API key and fall back to the environment value
            </label>

            <label className="cp-field">
              <span>Webhook signing secret {settings?.webhookSecretConfigured ? `(current: ${settings.webhookSecretMasked})` : ''}</span>
              <input
                type="password"
                value={webhookSecret}
                autoComplete="new-password"
                placeholder={settings?.webhookSecretConfigured ? 'Enter a new whsec_… secret to replace the stored one' : 'Paste the whsec_… secret from WA HRMS'}
                onChange={(event) => setWebhookSecret(event.target.value)}
              />
            </label>
            <p className="cp-muted" style={{ margin: 0 }}>
              Effective source: <span className="cp-raw-tag">{titleCase(settings?.webhookSecretSource || 'none')}</span>.
              Leave blank to fall back to <code className="cp-code">WAHRMS_ONBOARDING_WEBHOOK_SECRET</code>.
            </p>
            <label className="cp-check">
              <input
                type="checkbox"
                checked={clearWebhookSecret}
                onChange={(event) => setClearWebhookSecret(event.target.checked)}
              />
              Clear the stored webhook secret and fall back to the environment value
            </label>

            <div className="cp-inline">
              <button type="submit" className="cp-btn cp-btn-primary" disabled={saving}>
                <KeyRound size={15} /> {saving ? 'Saving…' : 'Save settings'}
              </button>
              <button type="button" className="cp-btn cp-btn-secondary" onClick={testConnection} disabled={testing}>
                <Play size={15} /> {testing ? 'Testing…' : 'Test connection'}
              </button>
            </div>
          </form>

          {testResult ? (
            <div className={`cp-alert ${testResult.ok ? 'cp-alert-info' : 'cp-alert-error'}`}>
              {testResult.ok ? <CheckCircle2 size={17} /> : <AlertCircle size={17} />}
              <div>
                <strong>{testResult.ok ? 'Connection succeeded' : 'Connection failed'}</strong>
                <p>{testResult.message || (testResult.ok ? 'WA HRMS accepted the credentials.' : 'No detail was returned.')}</p>
                {testResult.status_code ? <p>HTTP status: {testResult.status_code}</p> : null}
                {testResult.latency_ms !== undefined && testResult.latency_ms !== null ? (
                  <p className="cp-muted">Latency: {testResult.latency_ms} ms · endpoint {testResult.endpoint || '/settings'}</p>
                ) : null}
                {testResult.tested_at ? <p className="cp-muted">Tested {formatDateTime(testResult.tested_at)}</p> : null}
                <JsonBlock value={testResult} label="Full connection result" />
              </div>
            </div>
          ) : null}
        </Panel>

        <Panel
          title="Webhook endpoint"
          description="Configure this URL in WA HRMS. Deliveries are verified with HMAC-SHA256 over the raw request body."
        >
          <div className="cp-copy-row">
            <code className="cp-code">{settings?.webhookUrl || '/webhooks/wahrms-onboarding'}</code>
            <button type="button" className="cp-btn cp-btn-secondary cp-btn-small" onClick={copyWebhookUrl}>
              {copied ? <Check size={14} /> : <Copy size={14} />}
              {copied ? 'Copied' : 'Copy URL'}
            </button>
          </div>
          <DefinitionList items={[
            { label: 'Path', value: settings?.webhookPath || '/webhooks/wahrms-onboarding' },
            { label: 'Signing secret', value: settings?.webhookSecretConfigured ? <StatusBadge status="configured" tone="green" /> : <StatusBadge status="missing" tone="amber" /> },
            { label: 'Secret source', value: titleCase(settings?.webhookSecretSource || 'none') },
            { label: 'Masked secret', value: valueOrDash(settings?.webhookSecretMasked) },
            { label: 'Last delivery', value: formatDateTime(settings?.webhookLastReceivedAt) },
            { label: 'Last event type', value: valueOrDash(settings?.webhookLastEventType) },
            { label: 'Requested scopes', value: (settings?.scopes || ['read', 'write']).join(', ') },
            { label: 'Secret handling', value: valueOrDash(settings?.secretHandling) },
          ]} />
          <div className="cp-alert">
            <Lock size={17} />
            <div>
              <strong>Signature verification</strong>
              <p>
                WA HRMS sends <code className="cp-code">WAHRMS-Signature: t=…,v1=…</code>. The CRM computes
                HMAC-SHA256 with the <code className="cp-code">whsec_…</code> secret over{' '}
                <code className="cp-code">{'{t}.{rawBody}'}</code>, rejects timestamps older than five minutes, and
                deduplicates deliveries with <code className="cp-code">WAHRMS-Event-Id</code>.
              </p>
            </div>
          </div>
          <ul className="cp-callout-list cp-muted">
            <li>Valid events are acknowledged with 2xx quickly and processed in the background.</li>
            <li>Duplicate, out-of-order and stale events are handled safely against updated timestamps.</li>
            <li>Handled event types: onboarding.created, onboarding.updated, onboarding.stage_changed, onboarding.hold_changed and ping.</li>
            <li>Firewalls and reverse proxies must allow the exact <code className="cp-code">/webhooks/wahrms-onboarding</code> path.</li>
          </ul>
        </Panel>
      </div>

      <Panel
        title="Upstream onboarding settings"
        description="Payment link validity, self-serve trial switch and trial length stored in WA HRMS. Changes are sent only when you save them."
        actions={(
          <button
            type="button"
            className="cp-btn cp-btn-secondary cp-btn-small"
            onClick={() => loadUpstreamSettings(settings, { allowCache: true })}
            disabled={!connectionReady || upstreamLoading}
          >
            <RefreshCw size={13} className={upstreamLoading ? 'cp-spin' : undefined} />
            {upstreamLoading ? 'Loading…' : 'Reload from WA HRMS'}
          </button>
        )}
      >
        {!connectionReady ? (
          <div className="cp-alert">
            <AlertCircle size={17} />
            <div>
              <strong>Connection needed</strong>
              <p>Save a valid <code className="cp-code">woa_…</code> API key above to read and update upstream onboarding settings.</p>
            </div>
          </div>
        ) : null}

        {upstreamError ? (
          <div className="cp-alert cp-alert-error">
            <AlertCircle size={17} />
            <div>
              <strong>Upstream settings</strong>
              <p className="cp-error-text">{upstreamError}</p>
            </div>
          </div>
        ) : null}

        {upstreamSettings ? (
          <>
            <DefinitionList items={[
              { label: 'Source', value: upstreamFromCache ? 'Cached from last sync' : 'Live from WA HRMS' },
              { label: 'Settings synced', value: formatDateTime(settings?.settingsSyncedAt) },
              { label: 'Link validity', value: upstreamSettings.linkValidityDays !== undefined ? `${upstreamSettings.linkValidityDays} day(s)` : '—' },
              { label: 'Self-serve trial', value: upstreamSettings.selfServeTrialEnabled ? 'Enabled' : 'Disabled' },
              { label: 'Trial length', value: upstreamSettings.trialDays !== undefined ? `${upstreamSettings.trialDays} day(s)` : '—' },
            ]} />
            <form className="cp-form-grid" onSubmit={saveUpstreamSettings}>
              <label className="cp-field">
                <span>Payment link validity (days, 1–90)</span>
                <input
                  type="number"
                  min="1"
                  max="90"
                  step="1"
                  value={upstreamForm.linkValidityDays}
                  disabled={!connectionReady || upstreamSaving}
                  onChange={(event) => setUpstreamForm((prev) => ({ ...prev, linkValidityDays: event.target.value }))}
                />
              </label>
              <label className="cp-field">
                <span>Trial length (days, 0–365)</span>
                <input
                  type="number"
                  min="0"
                  max="365"
                  step="1"
                  value={upstreamForm.trialDays}
                  disabled={!connectionReady || upstreamSaving}
                  onChange={(event) => setUpstreamForm((prev) => ({ ...prev, trialDays: event.target.value }))}
                />
                <small>0 means no free trial; leave blank to keep WA HRMS default (7 days).</small>
              </label>
              <label className="cp-check cp-span-2">
                <input
                  type="checkbox"
                  checked={Boolean(upstreamForm.selfServeTrialEnabled)}
                  disabled={!connectionReady || upstreamSaving}
                  onChange={(event) => setUpstreamForm((prev) => ({ ...prev, selfServeTrialEnabled: event.target.checked }))}
                />
                Allow self-serve free trials
              </label>
              <div className="cp-inline cp-span-2">
                <button type="submit" className="cp-btn cp-btn-primary" disabled={!connectionReady || upstreamSaving}>
                  <Check size={15} /> {upstreamSaving ? 'Saving…' : 'Save upstream settings'}
                </button>
                <button
                  type="button"
                  className="cp-btn cp-btn-secondary"
                  disabled={!connectionReady || upstreamSaving}
                  onClick={() => setUpstreamForm(formFromSettings(upstreamSettings))}
                >
                  Reset changes
                </button>
                {upstreamBaseline.trialDays !== '' ? (
                  <span className="cp-muted">Current trial: {valueOrDash(upstreamBaseline.trialDays)} day(s)</span>
                ) : null}
              </div>
            </form>
          </>
        ) : connectionReady && upstreamLoading ? (
          <LoadingState label="Loading upstream onboarding settings…" />
        ) : connectionReady && !upstreamError ? (
          <p className="cp-muted">No onboarding settings have been loaded yet. Use “Reload from WA HRMS”.</p>
        ) : null}
      </Panel>

      <Panel
        title="Event polling and delivery log"
        description="Webhooks are the primary delivery mechanism. Scheduled polling with the saved checkpoint recovers missed events. This log lists locally stored webhook and polled events."
        actions={(
          <>
            <button
              type="button"
              className="cp-btn cp-btn-secondary cp-btn-small"
              onClick={reloadEvents}
              disabled={eventsLoading}
            >
              <RefreshCw size={13} className={eventsLoading ? 'cp-spin' : undefined} />
              {eventsLoading ? 'Refreshing…' : 'Refresh log'}
            </button>
            <button
              type="button"
              className="cp-btn cp-btn-primary cp-btn-small"
              onClick={pollEvents}
              disabled={pollingEvents || !connectionReady}
            >
              <Play size={13} /> {pollingEvents ? 'Polling…' : 'Poll events now'}
            </button>
          </>
        )}
      >
        <DefinitionList items={[
          { label: 'Checkpoint (nextAfter)', value: Number(checkpoint.lastProcessedCheckpoint || 0).toLocaleString('en-IN') },
          { label: 'Last attempt', value: formatDateTime(checkpoint.lastPollAttemptAt || settings?.lastEventPollAt) },
          { label: 'Last successful poll', value: formatDateTime(checkpoint.lastSuccessfulPollAt) },
          { label: 'Last poll error', value: checkpoint.lastPollError || settings?.lastEventPollError ? <span className="cp-error-text">{checkpoint.lastPollError || settings?.lastEventPollError}</span> : '—' },
        ]} />

        <form className="cp-filters" onSubmit={applyEventFilters}>
          <label className="cp-field">
            <span>Status</span>
            <select
              value={eventFilters.status}
              onChange={(event) => setEventFilters((prev) => ({ ...prev, status: event.target.value }))}
            >
              {STATUS_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </label>
          <label className="cp-field">
            <span>Event type</span>
            <select
              value={eventFilters.eventType}
              onChange={(event) => setEventFilters((prev) => ({ ...prev, eventType: event.target.value }))}
            >
              <option value="">All event types</option>
              {EVENT_TYPES.map((type) => <option key={type} value={type}>{type}</option>)}
            </select>
          </label>
          <label className="cp-field">
            <span>Source</span>
            <select
              value={eventFilters.source}
              onChange={(event) => setEventFilters((prev) => ({ ...prev, source: event.target.value }))}
            >
              {SOURCE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </label>
          <label className="cp-field">
            <span>Limit</span>
            <select
              value={eventFilters.limit}
              onChange={(event) => setEventFilters((prev) => ({ ...prev, limit: Number(event.target.value) }))}
            >
              {[25, 50, 100, 200].map((value) => (
                <option key={value} value={value}>{value} events</option>
              ))}
            </select>
          </label>
          <div className="cp-filter-actions">
            <button type="submit" className="cp-btn cp-btn-primary cp-btn-small" disabled={eventsLoading}>
              Apply filters
            </button>
            <button type="button" className="cp-btn cp-btn-secondary cp-btn-small" onClick={clearEventFilters} disabled={eventsLoading}>
              Clear
            </button>
          </div>
        </form>

        {eventsError ? (
          <div className="cp-alert cp-alert-error">
            <AlertCircle size={17} />
            <div><strong>Event log not loaded</strong><p className="cp-error-text">{eventsError}</p></div>
          </div>
        ) : null}

        {eventsLoading && !events.length ? <LoadingState label="Loading onboarding events…" /> : null}

        {!eventsLoading && !eventsError && !events.length ? (
          <p className="cp-muted">No onboarding events have been recorded yet.</p>
        ) : null}

        {events.length ? (
          <TableShell>
            <table className="cp-table">
              <thead>
                <tr>
                  <th>Event</th>
                  <th>Type</th>
                  <th>Source</th>
                  <th>Status</th>
                  <th>Onboarding</th>
                  <th>Received</th>
                  <th>Processed</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {events.map((row) => (
                  <tr key={row.id || row.eventId}>
                    <td>
                      <button
                        type="button"
                        className="cp-link cp-mono"
                        onClick={() => setSelectedEvent(row)}
                        title={row.eventId}
                      >
                        {row.eventId}
                      </button>
                      {row.error ? <span className="cp-error-text">{row.error}</span> : null}
                    </td>
                    <td><span className="cp-mono">{valueOrDash(row.eventType)}</span></td>
                    <td>{titleCase(row.source)}</td>
                    <td><StatusBadge status={row.status} /></td>
                    <td><span className="cp-mono">{valueOrDash(row.onboardingId)}</span></td>
                    <td>{formatDateTime(row.receivedAt)}</td>
                    <td>{formatDateTime(row.processedAt)}</td>
                    <td>
                      {row.status === 'failed' || row.status === 'pending' ? (
                        <button
                          type="button"
                          className="cp-btn cp-btn-secondary cp-btn-small"
                          onClick={() => reprocessEvent(row)}
                          disabled={reprocessingId === row.eventId}
                        >
                          <RotateCcw size={12} className={reprocessingId === row.eventId ? 'cp-spin' : undefined} />
                          {reprocessingId === row.eventId ? 'Queueing…' : 'Reprocess'}
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="cp-btn cp-btn-secondary cp-btn-small"
                          onClick={() => setSelectedEvent(row)}
                        >
                          View
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableShell>
        ) : null}

        <p className="cp-muted" style={{ margin: 0 }}>
          Showing {events.length} of {eventTotal.toLocaleString('en-IN')} stored event(s).
        </p>
      </Panel>

      <Modal
        open={Boolean(selectedEvent)}
        title="Onboarding event"
        subtitle={selectedEvent?.eventId}
        onClose={() => setSelectedEvent(null)}
        wide
        footer={selectedEvent && (selectedEvent.status === 'failed' || selectedEvent.status === 'pending') ? (
          <button
            type="button"
            className="cp-btn cp-btn-primary"
            onClick={() => reprocessEvent(selectedEvent)}
            disabled={reprocessingId === selectedEvent.eventId}
          >
            <RotateCcw size={15} className={reprocessingId === selectedEvent.eventId ? 'cp-spin' : undefined} />
            {reprocessingId === selectedEvent.eventId ? 'Queueing…' : 'Reprocess event'}
          </button>
        ) : null}
      >
        {selectedEvent ? (
          <>
            <DefinitionList items={[
              { label: 'Event ID', value: <span className="cp-mono">{selectedEvent.eventId}</span> },
              { label: 'Delivery ID', value: <span className="cp-mono">{valueOrDash(selectedEvent.deliveryId)}</span> },
              { label: 'Event type', value: <span className="cp-mono">{selectedEvent.eventType}</span> },
              { label: 'Status', value: <StatusBadge status={selectedEvent.status} /> },
              { label: 'Source', value: titleCase(selectedEvent.source) },
              { label: 'Onboarding ID', value: <span className="cp-mono">{valueOrDash(selectedEvent.onboardingId)}</span> },
              { label: 'Sequence', value: valueOrDash(selectedEvent.sequence) },
              { label: 'Event created', value: formatDateTime(selectedEvent.eventCreatedAt) },
              { label: 'Received', value: formatDateTime(selectedEvent.receivedAt) },
              { label: 'Processed', value: formatDateTime(selectedEvent.processedAt) },
              { label: 'Error', value: selectedEvent.error ? <span className="cp-error-text">{selectedEvent.error}</span> : null },
            ]} />
            <JsonBlock value={selectedEvent.payload} label="Raw event payload" />
          </>
        ) : null}
      </Modal>
    </div>
  );
}
