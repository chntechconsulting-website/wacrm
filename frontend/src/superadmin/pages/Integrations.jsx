import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Cable,
  CheckCircle2,
  Globe,
  MessageSquare,
  PhoneCall,
  RefreshCw,
  Share2,
  Sliders,
  Zap,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import { formatDateTime } from '../format';
import {
  EmptyState,
  ErrorBanner,
  Modal,
  PageLoader,
  SectionCard,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';

const INTEGRATION_META = {
  META: {
    name: 'Meta Lead Ads',
    provider: 'Facebook / Instagram',
    description:
      'Tenant-owned Meta app credentials used to receive Lead Ads webhooks.',
    icon: Share2,
    fields: ['app_id', 'app_secret', 'access_token', 'verify_token'],
  },
  WHATSAPP: {
    name: 'WhatsApp Cloud API',
    provider: 'Meta WhatsApp Business',
    description:
      'Phone number ID, access token, and webhook verification token for messaging.',
    icon: MessageSquare,
    fields: ['phone_number_id', 'access_token', 'verify_token'],
  },
  IVR: {
    name: 'IVR / DooCTI',
    provider: 'Telephony gateway',
    description:
      'API credentials used by the tenant call-tracking and recording integration.',
    icon: PhoneCall,
    fields: ['api_key', 'api_secret'],
  },
  WEBSITE: {
    name: 'Website Lead Capture',
    provider: 'Tenant website',
    description:
      'API key used by the tenant website form to create leads in their CRM.',
    icon: Globe,
    fields: ['api_key'],
  },
};

const INTEGRATION_TYPES = Object.keys(INTEGRATION_META);
const STATUSES = [
  'NOT_CONNECTED',
  'CONNECTED',
  'ERROR',
  'DISCONNECTED',
  'TESTING',
];

const isSecretField = (field) =>
  /secret|token|key|password/i.test(String(field));

const Integrations = () => {
  const [companies, setCompanies] = useState([]);
  const [companyId, setCompanyId] = useState('');
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const [configItem, setConfigItem] = useState(null);
  const [configStatus, setConfigStatus] = useState('NOT_CONNECTED');
  const [configFields, setConfigFields] = useState({});
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState('');

  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [testError, setTestError] = useState('');
  const [testingAll, setTestingAll] = useState(false);

  const loadCompanies = useCallback(async () => {
    try {
      const response = await platformApi.companies.list({ page_size: 100 });
      const rows = response.data?.items || [];
      setCompanies(rows);
      setCompanyId((current) =>
        current && rows.some((row) => String(row.id) === current)
          ? current
          : rows[0]
            ? String(rows[0].id)
            : '',
      );
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load companies.'));
    }
  }, []);

  const loadIntegrations = useCallback(async () => {
    if (!companyId) {
      setItems([]);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError('');
    try {
      const response = await platformApi.integrations.company(Number(companyId));
      setItems(response.data?.items || []);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load integration settings.'));
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, [companyId]);

  useEffect(() => {
    loadCompanies();
  }, [loadCompanies]);

  useEffect(() => {
    loadIntegrations();
  }, [loadIntegrations]);

  const selectedCompany = useMemo(
    () => companies.find((row) => String(row.id) === companyId) || null,
    [companies, companyId],
  );

  const openConfig = (item) => {
    const meta = INTEGRATION_META[item.integration_type];
    const fields = Array.from(
      new Set([...(meta?.fields || []), ...Object.keys(item.masked_config || {})]),
    );
    const values = {};
    fields.forEach((field) => {
      values[field] = item.masked_config?.[field] ?? '';
    });
    setConfigItem(item);
    setConfigStatus(item.status || 'NOT_CONNECTED');
    setConfigFields(values);
    setFormError('');
    setTestResult(null);
    setTestError('');
  };

  const closeConfig = () => {
    setConfigItem(null);
    setConfigFields({});
    setTestResult(null);
    setTestError('');
  };

  const handleSave = async (event) => {
    event.preventDefault();
    if (!configItem) return;
    setSaving(true);
    setFormError('');
    try {
      await platformApi.integrations.update(
        Number(companyId),
        configItem.integration_type,
        {
          status: configStatus,
          config_data: configFields,
        },
      );
      setSuccess(
        `${INTEGRATION_META[configItem.integration_type]?.name || configItem.integration_type} credentials saved.`,
      );
      closeConfig();
      loadIntegrations();
    } catch (err) {
      setFormError(
        getErrorMessage(err, 'Could not save the integration credentials.'),
      );
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async () => {
    if (!configItem) return;
    setTesting(true);
    setTestError('');
    setTestResult(null);
    try {
      const response = await platformApi.integrations.test(
        Number(companyId),
        configItem.integration_type,
      );
      setTestResult(response.data);
      setConfigStatus(response.data.status || 'NOT_CONNECTED');
      loadIntegrations();
    } catch (err) {
      setTestError(getErrorMessage(err, 'Could not test the integration.'));
    } finally {
      setTesting(false);
    }
  };

  const handleTestAll = async () => {
    if (!companyId) return;
    setTestingAll(true);
    setSuccess('');
    setError('');
    const results = [];
    for (const type of INTEGRATION_TYPES) {
      try {
        const response = await platformApi.integrations.test(
          Number(companyId),
          type,
        );
        results.push({
          type,
          configured: Boolean(response.data?.configured),
          missing: response.data?.missing_fields || [],
        });
      } catch (err) {
        results.push({
          type,
          configured: false,
          error: getErrorMessage(err, 'Test failed.'),
        });
      }
    }
    const configured = results.filter((row) => row.configured).length;
    setSuccess(
      `${configured} of ${results.length} integration configurations are complete for ${selectedCompany?.name || 'this company'}.`,
    );
    setTestingAll(false);
    loadIntegrations();
  };

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Tenant Integration Credentials</h2>
          <p>
            Every integration is configured per company. Secrets are masked and
            never returned in full by the platform API.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={handleTestAll}
            disabled={!companyId || testingAll || loading}
          >
            <RefreshCw size={15} className={testingAll ? 'sa-spin' : ''} />
            {testingAll ? 'Checking All…' : 'Check All Integrations'}
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={loadIntegrations} />
      <SuccessBanner message={success} />

      <div className="sa-filter-bar">
        <div className="sa-field" style={{ minWidth: 'min(100%, 320px)' }}>
          <label>Company</label>
          <select
            className="sa-select"
            value={companyId}
            onChange={(event) => setCompanyId(event.target.value)}
          >
            {companies.length === 0 ? (
              <option value="">No companies available</option>
            ) : (
              companies.map((company) => (
                <option key={company.id} value={company.id}>
                  {company.name}
                </option>
              ))
            )}
          </select>
        </div>
        {selectedCompany ? (
          <span className="sa-badge sa-badge-neutral">
            Tenant: {selectedCompany.tenant_id || '—'}
          </span>
        ) : null}
      </div>

      {loading ? (
        <PageLoader label="Loading integration configuration…" />
      ) : items.length === 0 ? (
        <SectionCard>
          <EmptyState
            icon={Cable}
            title="No integration records"
            description="Select a company to inspect its integration credentials."
          />
        </SectionCard>
      ) : (
        <div className="sa-integrations-grid">
          {items.map((item) => {
            const meta = INTEGRATION_META[item.integration_type] || {
              name: item.integration_type,
              provider: 'Integration',
              description: 'Tenant integration configuration.',
              icon: Cable,
            };
            const Icon = meta.icon || Cable;
            const fields = Array.from(
              new Set([
                ...(meta.fields || []),
                ...Object.keys(item.masked_config || {}),
              ]),
            );
            return (
              <div key={item.integration_type} className="sa-integration-card">
                <div className="sa-int-card-head">
                  <div className="sa-int-icon-box">
                    <Icon size={24} />
                  </div>
                  <div className="sa-int-status-badge">
                    <StatusBadge status={item.status} />
                  </div>
                </div>

                <div className="sa-int-card-body">
                  <div className="sa-int-title-group">
                    <h4>{meta.name}</h4>
                    <span className="sa-int-provider">{meta.provider}</span>
                  </div>
                  <p className="sa-int-desc">{meta.description}</p>
                </div>

                <div className="sa-int-metrics-row">
                  <div className="sa-int-metric">
                    <span>Configuration</span>
                    <strong>{item.configured ? 'Complete' : 'Incomplete'}</strong>
                  </div>
                  <div className="sa-int-metric">
                    <span>Stored Fields</span>
                    <strong>{Object.keys(item.masked_config || {}).length}</strong>
                  </div>
                  <div className="sa-int-metric">
                    <span>Required Fields</span>
                    <strong>{fields.length}</strong>
                  </div>
                </div>

                <div className="sa-int-card-foot">
                  <span className="sa-text-muted">
                    Last tested: {formatDateTime(item.last_tested_at)}
                  </span>
                  <button
                    type="button"
                    className="sa-btn sa-btn-secondary sa-btn-sm"
                    onClick={() => openConfig(item)}
                  >
                    <Sliders size={14} /> Configure
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <Modal
        isOpen={Boolean(configItem)}
        onClose={closeConfig}
        title={`Configure: ${INTEGRATION_META[configItem?.integration_type]?.name || configItem?.integration_type || ''}`}
        subtitle={`${selectedCompany?.name || 'Company'} · Tenant-owned credentials`}
        maxWidth="620px"
      >
        {configItem ? (
          <form onSubmit={handleSave} className="sa-form">
            <div className="sa-gateway-fields">
              {Object.keys(configFields).length === 0 ? (
                <p className="sa-text-muted">
                  No credential fields have been stored for this integration yet.
                </p>
              ) : (
                Object.keys(configFields).map((field) => (
                  <div key={field} className="sa-field">
                    <label>{field.replace(/_/g, ' ')}</label>
                    <input
                      type={isSecretField(field) ? 'password' : 'text'}
                      value={configFields[field] ?? ''}
                      onChange={(event) =>
                        setConfigFields((current) => ({
                          ...current,
                          [field]: event.target.value,
                        }))
                      }
                      autoComplete="new-password"
                    />
                  </div>
                ))
              )}
            </div>

            <div className="sa-field">
              <label>Integration Status</label>
              <select
                value={configStatus}
                onChange={(event) => setConfigStatus(event.target.value)}
              >
                {STATUSES.map((status) => (
                  <option key={status} value={status}>
                    {status}
                  </option>
                ))}
              </select>
              <span className="sa-text-muted">
                Marking an integration CONNECTED requires every required field.
                Masked values are kept unchanged when submitted back.
              </span>
            </div>

            <div className="sa-test-connection-panel">
              <div className="sa-test-actions">
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary"
                  onClick={handleTest}
                  disabled={testing}
                >
                  {testing ? (
                    <span>Checking Configuration…</span>
                  ) : (
                    <>
                      <Zap size={14} /> Test Configuration
                    </>
                  )}
                </button>
                <small className="sa-text-muted">
                  Checks the stored tenant credentials. No secret is sent to a
                  provider.
                </small>
              </div>

              <ErrorBanner message={testError} />
              {testResult ? (
                <div
                  className={`sa-test-result-box ${testResult.configured ? 'is-success' : 'is-error'}`}
                >
                  {testResult.configured ? (
                    <CheckCircle2 size={16} />
                  ) : (
                    <Zap size={16} />
                  )}
                  <div>
                    <strong>
                      {testResult.configured
                        ? 'Configuration Complete'
                        : 'Configuration Incomplete'}
                    </strong>
                    <span>
                      {testResult.configured
                        ? 'All required credential fields are present.'
                        : `Missing fields: ${testResult.missing_fields?.join(', ') || 'unknown'}`}
                    </span>
                  </div>
                </div>
              ) : null}
            </div>

            <ErrorBanner message={formError} />

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={closeConfig}
              >
                Cancel
              </button>
              <button type="submit" className="sa-btn sa-btn-primary" disabled={saving}>
                {saving ? 'Saving…' : 'Save Credentials'}
              </button>
            </div>
          </form>
        ) : null}
      </Modal>
    </div>
  );
};

export default Integrations;

