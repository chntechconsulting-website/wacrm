import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  Eye,
  EyeOff,
  HelpCircle,
  ListChecks,
  Power,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldCheck,
  Upload,
} from 'lucide-react';
import API from '../../services/api';
import { useAuth } from '../../context/AuthContext';

const STAGE_ROWS = [
  { key: 'LEAD_CREATED', label: 'Lead created' },
  { key: 'QUALIFIED', label: 'Qualified' },
  { key: 'TRIAL', label: 'Trial' },
  { key: 'WON', label: 'Won / Converted' },
];

const DEFAULT_EVENT_NAMES = {
  native: {
    LEAD_CREATED: 'Lead',
    QUALIFIED: 'QualifiedLead',
    TRIAL: 'SalesOpportunity',
    WON: 'Converted',
  },
  ctwa: {
    LEAD_CREATED: 'LeadSubmitted',
    QUALIFIED: 'QualifiedLead',
    TRIAL: 'QualifiedLead',
    WON: 'Purchase',
  },
};

const EMPTY_FORM = {
  enabled: false,
  dataset_id: '',
  access_token: '',
  test_event_code: '',
  lead_event_source: 'WA CRM',
  api_version: 'v26.0',
  event_names: {
    native: { ...DEFAULT_EVENT_NAMES.native },
    ctwa: { ...DEFAULT_EVENT_NAMES.ctwa },
  },
};

const formatDateTime = (value) => {
  if (!value) return '—';
  const raw = String(value);
  // Outbox timestamps are stored as naive UTC datetimes.
  const normalized = /[zZ]$|[+-]\d\d:?\d\d$/.test(raw) ? raw : `${raw}Z`;
  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) return raw;
  return date.toLocaleString();
};

const MetaCapiCard = ({ showToast }) => {
  const { user } = useAuth();
  const isAdmin = String(user?.role || '').toUpperCase() === 'ADMIN';

  const [status, setStatus] = useState(null);
  const [events, setEvents] = useState([]);
  const [form, setForm] = useState(EMPTY_FORM);
  const [showToken, setShowToken] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [eventsError, setEventsError] = useState('');
  const [saving, setSaving] = useState(false);
  const [action, setAction] = useState('');
  const [logFilter, setLogFilter] = useState('');
  const [testLeadId, setTestLeadId] = useState('');
  const [backfillDays, setBackfillDays] = useState(7);
  const [testResult, setTestResult] = useState(null);
  const [lastRunSummary, setLastRunSummary] = useState('');

  const notify = (type, message) => {
    if (typeof showToast === 'function') {
      showToast(type, message);
    }
  };

  const applyStatus = useCallback((data, { clearToken = false } = {}) => {
    if (!data) return;
    setStatus(data);
    setForm((prev) => ({
      enabled: Boolean(data.enabled),
      dataset_id: data.dataset_id || '',
      access_token: clearToken ? '' : (prev.access_token || ''),
      test_event_code: data.test_event_code || '',
      lead_event_source: data.lead_event_source || 'WA CRM',
      api_version: data.api_version || 'v26.0',
      event_names: {
        native: {
          ...DEFAULT_EVENT_NAMES.native,
          ...(data.default_event_names?.native || {}),
          ...(data.event_names?.native || {}),
        },
        ctwa: {
          ...DEFAULT_EVENT_NAMES.ctwa,
          ...(data.default_event_names?.ctwa || {}),
          ...(data.event_names?.ctwa || {}),
        },
      },
    }));
  }, []);

  const loadEvents = useCallback(async (statusFilter = '') => {
    try {
      const params = { limit: 15 };
      if (statusFilter) params.status = statusFilter;
      const res = await API.get('/integrations/meta/capi/events', { params });
      setEvents(res.data?.events || []);
      setEventsError('');
    } catch (err) {
      setEvents([]);
      setEventsError(err.response?.data?.detail || err.message || 'Failed to load event log.');
    }
  }, []);

  const refreshAll = useCallback(
    async ({ initial = false } = {}) => {
      if (initial) setLoading(true);
      const statusPromise = API.get('/integrations/meta/capi/status')
        .then((res) => {
          applyStatus(res.data);
          setLoadError('');
        })
        .catch((err) => {
          setLoadError(err.response?.data?.detail || err.message || 'Failed to load status.');
        });
      await Promise.all([statusPromise, loadEvents(logFilter)]);
      if (initial) setLoading(false);
    },
    [applyStatus, loadEvents, logFilter]
  );

  useEffect(() => {
    refreshAll({ initial: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleSave = async (e) => {
    e.preventDefault();
    if (!isAdmin) return;
    try {
      setSaving(true);
      const payload = {
        enabled: Boolean(form.enabled),
        dataset_id: form.dataset_id.trim(),
        test_event_code: form.test_event_code.trim(),
        lead_event_source: form.lead_event_source.trim(),
        api_version: form.api_version.trim(),
        event_names: {
          native: { ...form.event_names.native },
          ctwa: { ...form.event_names.ctwa },
        },
      };
      if (form.access_token.trim()) {
        payload.access_token = form.access_token.trim();
      }
      const res = await API.put('/integrations/meta/capi/config', payload);
      applyStatus(res.data, { clearToken: true });
      notify('success', 'Meta Conversions API settings saved.');
      loadEvents(logFilter);
    } catch (err) {
      notify('error', 'Failed to save Conversions API settings: ' + (err.response?.data?.detail || err.message));
    } finally {
      setSaving(false);
    }
  };

  const handleSendTest = async () => {
    if (!isAdmin) return;
    const trimmedLeadId = testLeadId.trim();
    if (trimmedLeadId && !/^\d+$/.test(trimmedLeadId)) {
      notify('error', 'Lead ID must be a number.');
      return;
    }
    try {
      setAction('test');
      setTestResult(null);
      const body = trimmedLeadId ? { lead_id: Number(trimmedLeadId) } : {};
      const res = await API.post('/integrations/meta/capi/test', body);
      const result = res.data || {};
      setTestResult(result);
      if (result.success) {
        notify(
          'success',
          `Test event "${result.event_name}" sent to Meta${result.fbtrace_id ? ` (trace ${result.fbtrace_id})` : ''}. Check Events Manager > Test Events.`
        );
      } else {
        notify('error', 'Meta rejected the test event: ' + (result.error || 'Unknown error'));
      }
      refreshAll();
    } catch (err) {
      const detail = err.response?.data?.detail || err.message;
      setTestResult({ success: false, error: detail });
      notify('error', 'Test event could not be sent: ' + detail);
    } finally {
      setAction('');
    }
  };

  const handleFlush = async () => {
    if (!isAdmin) return;
    try {
      setAction('flush');
      const res = await API.post('/integrations/meta/capi/flush');
      const r = res.data || {};
      if (!r.enabled) {
        notify('error', 'Conversions API is disabled. Enable it before flushing.');
      } else if (!r.configured) {
        notify('error', 'Add the Dataset ID and CAPI Access Token before flushing.');
      } else {
        const summary = `Processed ${r.processed ?? 0} event(s): ${r.sent ?? 0} sent, ${r.retried ?? 0} retrying, ${r.failed ?? 0} failed, ${r.skipped ?? 0} skipped.`;
        setLastRunSummary(summary);
        notify('success', summary);
      }
      refreshAll();
    } catch (err) {
      notify('error', 'Flush failed: ' + (err.response?.data?.detail || err.message));
    } finally {
      setAction('');
    }
  };

  const handleBackfill = async () => {
    if (!isAdmin) return;
    try {
      setAction('backfill');
      const res = await API.post('/integrations/meta/capi/backfill', {
        days: Number(backfillDays),
        limit: 200,
      });
      const r = res.data || {};
      const summary = `Scanned ${r.scanned ?? 0}: queued ${r.enqueued ?? 0} new event(s), ${r.existing ?? 0} already existed, ${r.skipped ?? 0} skipped.`;
      setLastRunSummary(summary);
      notify('success', summary);
      refreshAll();
    } catch (err) {
      notify('error', 'Backfill failed: ' + (err.response?.data?.detail || err.message));
    } finally {
      setAction('');
    }
  };

  const handleRetry = async (eventId) => {
    if (!isAdmin) return;
    try {
      setAction(`retry-${eventId}`);
      await API.post(`/integrations/meta/capi/events/${eventId}/retry`);
      notify('success', `Event #${eventId} queued for retry.`);
      refreshAll();
    } catch (err) {
      notify('error', 'Retry failed: ' + (err.response?.data?.detail || err.message));
    } finally {
      setAction('');
    }
  };

  const handleFilterChange = (value) => {
    setLogFilter(value);
    loadEvents(value);
  };

  const updateForm = (patch) => setForm((prev) => ({ ...prev, ...patch }));
  const updateEventName = (channel, stage, value) => {
    setForm((prev) => ({
      ...prev,
      event_names: {
        ...prev.event_names,
        [channel]: {
          ...prev.event_names[channel],
          [stage]: value,
        },
      },
    }));
  };

  const stats = status?.stats || {};
  const disabled = !isAdmin;
  const busy = Boolean(action);
  const active = Boolean(status?.active);
  const incomplete = Boolean(status?.enabled && !status?.configured);

  return (
    <div className="meta-section-card meta-capi-card">
      <div className="meta-section-header">
        <div className="meta-section-title-wrap meta-capi-title-wrap">
          <Activity size={20} style={{ color: '#1877f2' }} />
          <h2 className="meta-section-title">Conversions API (CRM Events)</h2>
          {active && (
            <span className="meta-capi-badge active"><CheckCircle2 size={13} /> Active</span>
          )}
          {incomplete && (
            <span className="meta-capi-badge warning"><AlertTriangle size={13} /> Incomplete</span>
          )}
          {!status?.enabled && (
            <span className="meta-capi-badge idle"><Power size={13} /> Off</span>
          )}
          {status?.test_mode && (
            <span className="meta-capi-badge test"><AlertTriangle size={13} /> Test mode</span>
          )}
        </div>

        <div className="meta-capi-header-actions">
          <a
            href="https://eventsmanager.facebook.com/"
            target="_blank"
            rel="noreferrer"
            className="meta-capi-link"
          >
            Meta Events Manager <ExternalLink size={13} />
          </a>
          <button
            type="button"
            className="btn-meta-outline"
            onClick={() => refreshAll()}
            disabled={loading}
            style={{ padding: '8px 14px', fontSize: '0.82rem' }}
          >
            <RefreshCw size={14} className={loading ? 'spin' : ''} />
            <span>{loading ? 'Loading...' : 'Refresh'}</span>
          </button>
        </div>
      </div>

      <p className="meta-capi-intro">
        Send CRM lead lifecycle events to Meta so Ads Manager can optimise for qualified leads and
        conversions. Events are queued in a tenant-scoped outbox and delivered in the background with
        hashed customer data (raw phone/email are never sent).
      </p>

      {loadError && (
        <div className="meta-capi-alert warning">
          <AlertTriangle size={16} />
          <span>Could not load Conversions API status: {loadError}</span>
        </div>
      )}

      <div className="meta-capi-stats-grid">
        <div className="meta-capi-stat">
          <span className="meta-capi-stat-label">Connection</span>
          <strong className={`meta-capi-stat-value ${active ? 'ok' : incomplete ? 'warn' : 'muted'}`}>
            {active ? 'Active' : incomplete ? 'Needs credentials' : status?.enabled ? 'Configured' : 'Not enabled'}
          </strong>
          <span className="meta-capi-hint">
            {status?.test_mode
              ? 'Test Event Code is set — events go to Test Events only.'
              : 'Production events (no test code).'}
          </span>
        </div>
        <div className="meta-capi-stat">
          <span className="meta-capi-stat-label">Pending</span>
          <strong className="meta-capi-stat-value">{stats.pending ?? 0}</strong>
          <span className="meta-capi-hint">Auto-flush every {status?.scheduler_interval_seconds || 30}s</span>
        </div>
        <div className="meta-capi-stat">
          <span className="meta-capi-stat-label">Sent</span>
          <strong className="meta-capi-stat-value ok">{stats.sent ?? 0}</strong>
          <span className="meta-capi-hint">Last: {formatDateTime(stats.last_sent_at)}</span>
        </div>
        <div className="meta-capi-stat">
          <span className="meta-capi-stat-label">Failed / Skipped</span>
          <strong className="meta-capi-stat-value danger">
            {stats.failed ?? 0} / {stats.skipped ?? 0}
          </strong>
          <span className="meta-capi-hint">
            {stats.last_error ? `Last error: ${stats.last_error}` : 'No errors recorded.'}
          </span>
        </div>
      </div>

      {!isAdmin && (
        <div className="meta-capi-alert info">
          <ShieldCheck size={16} />
          <span>Only Admins can change Conversions API settings or run test/flush/backfill actions. You can view the configuration and event log.</span>
        </div>
      )}

      <form className="meta-capi-form" onSubmit={handleSave}>
        <div className="meta-capi-form-grid">
          <div className="meta-setup-field">
            <label className="meta-setup-label">Enable CRM Events</label>
            <label className={`meta-capi-toggle ${disabled ? 'disabled' : ''}`}>
              <input
                type="checkbox"
                checked={Boolean(form.enabled)}
                disabled={disabled || saving}
                onChange={(e) => updateForm({ enabled: e.target.checked })}
              />
              <span>Queue and send Meta Lead Ads &amp; Click-to-WhatsApp lifecycle events.</span>
            </label>
          </div>

          <div className="meta-setup-field">
            <label className="meta-setup-label" htmlFor="meta-capi-dataset-id">
              Dataset / Pixel ID <span className="meta-capi-required">*</span>
            </label>
            <input
              id="meta-capi-dataset-id"
              className="meta-capi-input"
              type="text"
              inputMode="numeric"
              value={form.dataset_id}
              disabled={disabled || saving}
              onChange={(e) => updateForm({ dataset_id: e.target.value })}
              placeholder="e.g. 123456789012345"
            />
            <span className="meta-capi-hint">
              Numeric ID from Meta Events Manager &gt; Data sources (Pixel or Dataset).
            </span>
          </div>

          <div className="meta-setup-field">
            <label className="meta-setup-label" htmlFor="meta-capi-access-token">
              CAPI Access Token (write-only)
            </label>
            <div className="secret-input-wrapper">
              <input
                id="meta-capi-access-token"
                type={showToken ? 'text' : 'password'}
                value={form.access_token}
                disabled={disabled || saving}
                onChange={(e) => updateForm({ access_token: e.target.value })}
                autoComplete="new-password"
                placeholder={status?.has_access_token ? 'Leave blank to keep existing token' : 'Paste Conversions API access token'}
              />
              <button
                type="button"
                className="toggle-secret-btn"
                onClick={() => setShowToken((v) => !v)}
                title={showToken ? 'Hide token' : 'Show token'}
              >
                {showToken ? <EyeOff size={16} /> : <Eye size={16} />}
              </button>
            </div>
            <span className="meta-capi-hint">
              {status?.has_access_token ? (
                <>Stored token: <code>{status.masked_access_token}</code>. Paste a new token only to replace it.</>
              ) : (
                <>Generate in Events Manager &gt; Settings &gt; Conversions API &gt; Generate access token.</>
              )}
            </span>
          </div>

          <div className="meta-setup-field">
            <label className="meta-setup-label" htmlFor="meta-capi-test-code">
              Test Event Code
            </label>
            <input
              id="meta-capi-test-code"
              className="meta-capi-input"
              type="text"
              value={form.test_event_code}
              disabled={disabled || saving}
              onChange={(e) => updateForm({ test_event_code: e.target.value })}
              placeholder="TEST12345 (clear for production)"
            />
            <span className="meta-capi-hint">
              While set, all events are also sent to Events Manager &gt; Test Events. Required for Send Test Event.
            </span>
          </div>

          <div className="meta-setup-field">
            <label className="meta-setup-label" htmlFor="meta-capi-source-name">
              CRM Source Name
            </label>
            <input
              id="meta-capi-source-name"
              className="meta-capi-input"
              type="text"
              value={form.lead_event_source}
              disabled={disabled || saving}
              onChange={(e) => updateForm({ lead_event_source: e.target.value })}
              placeholder="WA CRM"
            />
            <span className="meta-capi-hint">
              Sent as <code>custom_data.lead_event_source</code> on Meta Lead Ads events.
            </span>
          </div>

          <div className="meta-setup-field">
            <label className="meta-setup-label" htmlFor="meta-capi-api-version">
              Graph API Version
            </label>
            <input
              id="meta-capi-api-version"
              className="meta-capi-input"
              type="text"
              value={form.api_version}
              disabled={disabled || saving}
              onChange={(e) => updateForm({ api_version: e.target.value })}
              placeholder="v26.0"
            />
            <span className="meta-capi-hint">Leave as default unless Meta requires a newer version.</span>
          </div>
        </div>

        <div className="meta-capi-map-block">
          <h3 className="meta-capi-subtitle">Event Name Mapping</h3>
          <p className="meta-capi-hint">
            Map each CRM stage to the standard Meta event name used for optimisation. Won, Converted and
            Converted to Support share one stage and event ID to avoid duplicate conversions.
          </p>
          <div className="meta-capi-map-grid">
            {[
              { channel: 'native', label: 'Meta Lead Ads (Instant Forms)' },
              { channel: 'ctwa', label: 'Click-to-WhatsApp (CTWA)' },
            ].map(({ channel, label }) => (
              <div key={channel} className="meta-capi-map-card">
                <div className="meta-capi-map-title">{label}</div>
                {STAGE_ROWS.map(({ key, label: stageLabel }) => (
                  <div key={key} className="meta-capi-map-row">
                    <label htmlFor={`meta-capi-map-${channel}-${key}`}>
                      {stageLabel} <span className="meta-capi-stage-key">{key}</span>
                    </label>
                    <input
                      id={`meta-capi-map-${channel}-${key}`}
                      type="text"
                      value={form.event_names?.[channel]?.[key] || ''}
                      disabled={disabled || saving}
                      onChange={(e) => updateEventName(channel, key, e.target.value)}
                      placeholder={DEFAULT_EVENT_NAMES[channel][key]}
                    />
                  </div>
                ))}
              </div>
            ))}
          </div>
        </div>

        <div className="meta-capi-form-actions">
          <button type="submit" className="btn-meta-primary" disabled={disabled || saving}>
            {saving ? <RefreshCw size={15} className="spin" /> : <CheckCircle2 size={15} />}
            <span>{saving ? 'Saving...' : 'Save Conversions API Settings'}</span>
          </button>
          {lastRunSummary && <span className="meta-capi-hint">{lastRunSummary}</span>}
        </div>
      </form>

      <div className="meta-capi-actions-grid">
        <div className="meta-capi-action-card">
          <h4><Send size={15} /> Send Test Event</h4>
          <p>
            Sends one real payload directly to Meta using the stored Test Event Code. Does not add an entry
            to the outbox log.
          </p>
          <div className="meta-capi-inline">
            <input
              type="text"
              inputMode="numeric"
              value={testLeadId}
              disabled={disabled || busy}
              onChange={(e) => setTestLeadId(e.target.value)}
              placeholder="Lead ID (optional)"
              aria-label="Lead ID for test event"
            />
            <button
              type="button"
              className="btn-card-action"
              onClick={handleSendTest}
              disabled={disabled || busy || !status?.configured || !status?.test_event_code}
              title={
                !status?.configured
                  ? 'Save Dataset ID and Access Token first'
                  : !status?.test_event_code
                    ? 'Add a Test Event Code first'
                    : 'Send a test event to Meta'
              }
            >
              {action === 'test' ? <RefreshCw size={13} className="spin" /> : <Send size={13} />}
              <span>{action === 'test' ? 'Sending...' : 'Send test'}</span>
            </button>
          </div>
          {testResult && (
            <div className={`meta-capi-alert ${testResult.success ? 'success' : 'error'}`}>
              {testResult.success ? <CheckCircle2 size={15} /> : <AlertTriangle size={15} />}
              <span>
                {testResult.success ? (
                  <>
                    Sent <strong>{testResult.event_name}</strong>
                    {testResult.events_received != null ? ` (events_received: ${testResult.events_received})` : ''}
                    {testResult.fbtrace_id ? ` · fbtrace_id: ${testResult.fbtrace_id}` : ''}
                  </>
                ) : (
                  <>Test failed: {testResult.error || 'Unknown error'}</>
                )}
              </span>
            </div>
          )}
        </div>

        <div className="meta-capi-action-card">
          <h4><RotateCcw size={15} /> Flush Pending Events</h4>
          <p>
            Immediately attempts delivery of due pending outbox events for this workspace. The background
            sender also runs automatically every {status?.scheduler_interval_seconds || 30} seconds.
          </p>
          <div className="meta-capi-inline">
            <button
              type="button"
              className="btn-card-action"
              onClick={handleFlush}
              disabled={disabled || busy || !status?.configured}
            >
              {action === 'flush' ? <RefreshCw size={13} className="spin" /> : <RotateCcw size={13} />}
              <span>{action === 'flush' ? 'Flushing...' : 'Flush pending'}</span>
            </button>
          </div>
        </div>

        <div className="meta-capi-action-card">
          <h4><Upload size={15} /> Backfill Initial Events</h4>
          <p>
            Queues missing Lead events for recent Meta Instant Form leads and CTWA attributions using their
            real timestamps. Meta's window is 7 days; older events are skipped.
          </p>
          <div className="meta-capi-inline">
            <select
              value={backfillDays}
              disabled={disabled || busy}
              onChange={(e) => setBackfillDays(Number(e.target.value))}
              aria-label="Backfill window in days"
            >
              {[1, 2, 3, 4, 5, 6, 7].map((days) => (
                <option key={days} value={days}>
                  Last {days} day{days > 1 ? 's' : ''}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn-card-action"
              onClick={handleBackfill}
              disabled={disabled || busy || !status?.enabled || !status?.configured}
            >
              {action === 'backfill' ? <RefreshCw size={13} className="spin" /> : <Upload size={13} />}
              <span>{action === 'backfill' ? 'Backfilling...' : 'Backfill'}</span>
            </button>
          </div>
        </div>
      </div>

      <div className="meta-capi-log-block">
        <div className="meta-capi-log-header">
          <h3 className="meta-capi-subtitle"><ListChecks size={16} /> Event Outbox Log</h3>
          <div className="meta-capi-log-filters">
            <select
              value={logFilter}
              onChange={(e) => handleFilterChange(e.target.value)}
              aria-label="Filter events by status"
            >
              <option value="">All statuses</option>
              <option value="PENDING">Pending</option>
              <option value="SENT">Sent</option>
              <option value="FAILED">Failed</option>
              <option value="SKIPPED">Skipped</option>
            </select>
            <button
              type="button"
              className="btn-card-action"
              onClick={() => refreshAll()}
              disabled={loading}
            >
              <RefreshCw size={13} className={loading ? 'spin' : ''} />
              <span>Refresh log</span>
            </button>
          </div>
        </div>

        {eventsError && (
          <div className="meta-capi-alert warning">
            <AlertTriangle size={16} />
            <span>{eventsError}</span>
          </div>
        )}

        {events.length === 0 ? (
          <div className="meta-capi-empty">
            No Conversions API events to show. Events appear after a Meta Instant Form lead, a
            Click-to-WhatsApp ad lead, or a backfill once the integration is enabled.
          </div>
        ) : (
          <div className="meta-capi-table-wrap">
            <table className="meta-capi-table">
              <thead>
                <tr>
                  <th>Event</th>
                  <th>Stage</th>
                  <th>Channel</th>
                  <th>Status</th>
                  <th>Attempts</th>
                  <th>Lead / Attribution</th>
                  <th>Occurred (UTC)</th>
                  <th>Sent</th>
                  <th>Diagnostics</th>
                </tr>
              </thead>
              <tbody>
                {events.map((ev) => (
                  <tr key={ev.id}>
                    <td>
                      <div className="meta-capi-event-name">{ev.event_name}</div>
                      <div className="meta-capi-mono">{ev.event_id}</div>
                    </td>
                    <td>{ev.event_stage}</td>
                    <td>{ev.channel === 'LEAD_ADS' ? 'Lead Ads' : ev.channel === 'CTWA' ? 'CTWA' : ev.channel}</td>
                    <td>
                      <span className={`meta-capi-status ${String(ev.status || '').toLowerCase()}`}>
                        {ev.status}
                      </span>
                    </td>
                    <td>{ev.attempts ?? 0}</td>
                    <td>
                      {ev.lead_id ?? '—'}
                      {ev.attribution_id ? ` / ${ev.attribution_id}` : ''}
                    </td>
                    <td>{formatDateTime(ev.occurred_at)}</td>
                    <td>{ev.sent_at ? formatDateTime(ev.sent_at) : '—'}</td>
                    <td>
                      {ev.last_error && (
                        <div className="meta-capi-error-text" title={ev.last_error}>
                          {ev.last_error}
                        </div>
                      )}
                      {isAdmin && (ev.status === 'FAILED' || ev.status === 'SKIPPED') && (
                        <button
                          type="button"
                          className="btn-card-action"
                          onClick={() => handleRetry(ev.id)}
                          disabled={busy}
                          style={{ marginTop: '6px' }}
                        >
                          {action === `retry-${ev.id}` ? (
                            <RefreshCw size={12} className="spin" />
                          ) : (
                            <RotateCcw size={12} />
                          )}
                          <span>Retry</span>
                        </button>
                      )}
                      {!ev.last_error && !(isAdmin && (ev.status === 'FAILED' || ev.status === 'SKIPPED')) && (
                        <span className="meta-capi-hint">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="meta-capi-guidance">
        <div className="meta-capi-alert warning">
          <AlertTriangle size={16} />
          <span>
            <strong>Before enabling:</strong> if another tool already sends the same leads/conversions to
            this Meta dataset (Zapier, native CRM integration, etc.), disable it or you may double-count
            conversions. Events are deduplicated by <code>event_id</code> per lead/attribution and stage.
          </span>
        </div>
        <div className="meta-capi-alert info">
          <HelpCircle size={16} />
          <span>
            <strong>How to connect:</strong> In Meta Events Manager, choose your Pixel/Dataset &gt;
            Settings &gt; Conversions API, generate an access token, and copy the dataset ID. Add a Test
            Event Code from the Test Events tab, save, and click <em>Send test</em> to verify receipt.
            Configure your Lead Ads campaign to optimise for the CRM conversion event (usually{' '}
            <code>Lead</code>), then clear the Test Event Code for production. Native Lead Ads events
            require the numeric leadgen ID (15–17 digits); CTWA events use the ad's <code>ctwa_clid</code>{' '}
            (falling back to WABA/page IDs + hashed contact data when absent). Events older than 7 days
            are marked <code>SKIPPED</code> rather than sent with a false timestamp.
          </span>
        </div>
      </div>
    </div>
  );
};

export default MetaCapiCard;
