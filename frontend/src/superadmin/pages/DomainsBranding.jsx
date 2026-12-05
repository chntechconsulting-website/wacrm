import React, { useCallback, useEffect, useState } from 'react';
import {
  CheckCircle2,
  Copy,
  Edit2,
  Eye,
  Globe,
  Lock,
  RefreshCw,
  Search,
  Sparkles,
  X,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import { formatDateTime, initials } from '../format';
import {
  EmptyState,
  ErrorBanner,
  Modal,
  PageLoader,
  Pagination,
  SectionCard,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';

const PAGE_SIZE = 12;
const DEFAULT_PRIMARY = '#1D4ED8';
const DEFAULT_ACCENT = '#F59E0B';

const toForm = (row) => ({
  domain: row.domain || '',
  subdomain: row.subdomain || '',
  brand_primary_color: row.brand_primary_color || '',
  brand_accent_color: row.brand_accent_color || '',
  login_header: row.login_header || '',
  logo_url: row.logo_url || '',
});

const DomainsBranding = () => {
  const [rows, setRows] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [selectedPreview, setSelectedPreview] = useState(null);

  const [configRow, setConfigRow] = useState(null);
  const [configForm, setConfigForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState('');

  const [checking, setChecking] = useState(false);
  const [dnsResult, setDnsResult] = useState(null);
  const [dnsError, setDnsError] = useState('');

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    setPage(1);
  }, [debouncedSearch]);

  const loadBranding = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = { page, page_size: PAGE_SIZE };
      if (debouncedSearch) params.search = debouncedSearch;
      const response = await platformApi.branding.list(params);
      const items = response.data?.items || [];
      setRows(items);
      setTotal(response.data?.total || 0);
      setSelectedPreview((current) => {
        if (!items.length) return null;
        return items.find((item) => item.company_id === current?.company_id) || items[0];
      });
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load tenant branding.'));
      setRows([]);
      setTotal(0);
      setSelectedPreview(null);
    } finally {
      setLoading(false);
    }
  }, [page, debouncedSearch]);

  useEffect(() => {
    loadBranding();
  }, [loadBranding]);

  const openConfig = (row) => {
    setConfigRow(row);
    setConfigForm(toForm(row));
    setFormError('');
  };

  const handleSave = async (event) => {
    event.preventDefault();
    if (!configRow || !configForm) return;
    setSaving(true);
    setFormError('');
    try {
      const payload = {
        domain: configForm.domain.trim() || null,
        subdomain: configForm.subdomain.trim() || null,
        brand_primary_color: configForm.brand_primary_color.trim() || null,
        brand_accent_color: configForm.brand_accent_color.trim() || null,
        login_header: configForm.login_header.trim() || null,
        logo_url: configForm.logo_url.trim() || null,
      };
      const response = await platformApi.branding.update(
        configRow.company_id,
        payload,
      );
      setRows((current) =>
        current.map((item) =>
          item.company_id === response.data.company_id ? response.data : item,
        ),
      );
      setSelectedPreview((current) =>
        current?.company_id === response.data.company_id
          ? response.data
          : current,
      );
      setConfigRow(null);
      setConfigForm(null);
      setSuccess(`Domain and branding saved for ${response.data.company_name}.`);
      loadBranding();
    } catch (err) {
      setFormError(getErrorMessage(err, 'Could not save the branding changes.'));
    } finally {
      setSaving(false);
    }
  };

  const handleCheckDomain = async (row) => {
    if (!row?.domain) {
      setDnsError('Set a custom domain before checking DNS.');
      return;
    }
    setChecking(true);
    setDnsError('');
    setDnsResult(null);
    try {
      const response = await platformApi.branding.checkDomain(row.company_id);
      setDnsResult(response.data);
      setSuccess(
        `DNS check completed for ${response.data.domain}: ${response.data.status}.`,
      );
      await loadBranding();
    } catch (err) {
      setDnsError(getErrorMessage(err, 'Could not check the domain DNS.'));
    } finally {
      setChecking(false);
    }
  };

  const copyVerification = async () => {
    const value = selectedPreview?.verification?.record_value;
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      setSuccess('TXT verification value copied.');
    } catch {
      setError('The clipboard is unavailable in this browser.');
    }
  };

  const primary = selectedPreview?.brand_primary_color || DEFAULT_PRIMARY;
  const accent = selectedPreview?.brand_accent_color || DEFAULT_ACCENT;
  const previewHost =
    selectedPreview?.domain ||
    selectedPreview?.subdomain ||
    'domain-not-configured';

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Tenant Domains &amp; White-Label Branding</h2>
          <p>
            Configure custom domains, verify DNS ownership, and manage each
            tenant&apos;s login branding.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => handleCheckDomain(selectedPreview)}
            disabled={checking || !selectedPreview?.domain}
          >
            <RefreshCw size={15} className={checking ? 'sa-spin' : ''} />
            {checking ? 'Checking DNS…' : 'Check Selected Domain'}
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={loadBranding} />
      <ErrorBanner message={dnsError} />
      <SuccessBanner message={success} />

      {loading ? (
        <PageLoader label="Loading tenant branding…" />
      ) : rows.length === 0 ? (
        <SectionCard>
          <EmptyState
            icon={Globe}
            title="No tenant branding records"
            description="Create a platform company first, then configure its domain and branding here."
          />
        </SectionCard>
      ) : (
        <div className="sa-domains-layout">
          <div className="sa-domains-list-col">
            <div className="sa-filter-bar">
              <div className="sa-search-wrap">
                <Search size={16} className="sa-search-icon" />
                <input
                  type="text"
                  className="sa-search-input"
                  placeholder="Search tenant names, domains, or subdomains…"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
                {search ? (
                  <button
                    type="button"
                    className="sa-search-clear"
                    onClick={() => setSearch('')}
                  >
                    <X size={14} />
                  </button>
                ) : null}
              </div>
            </div>

            <SectionCard
              title="Registered Tenant Domains"
              subtitle="Select a company to inspect its branded login portal"
              icon={Globe}
              padded={false}
            >
              <div className="sa-table-wrap">
                <table className="sa-table sa-table-clickable">
                  <thead>
                    <tr>
                      <th>Tenant</th>
                      <th>Subdomain</th>
                      <th>Custom Domain</th>
                      <th>Brand Colors</th>
                      <th>Domain Status</th>
                      <th className="sa-text-right">Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((row) => (
                      <tr
                        key={row.company_id}
                        className={
                          selectedPreview?.company_id === row.company_id
                            ? 'is-selected-row'
                            : ''
                        }
                        onClick={() => setSelectedPreview(row)}
                      >
                        <td>
                          <div className="sa-company-cell">
                            <div
                              className="sa-company-avatar"
                              style={{
                                backgroundColor:
                                  row.brand_primary_color || DEFAULT_PRIMARY,
                              }}
                            >
                              {initials(row.company_name, 'CO')}
                            </div>
                            <strong>{row.company_name}</strong>
                          </div>
                        </td>
                        <td>
                          <code>{row.subdomain || '—'}</code>
                        </td>
                        <td>
                          {row.domain ? (
                            <div className="sa-domain-badge-cell">
                              <strong>{row.domain}</strong>
                              <small className="sa-text-muted">
                                {row.domain_last_checked_at
                                  ? `Checked ${formatDateTime(row.domain_last_checked_at)}`
                                  : 'Not checked yet'}
                              </small>
                            </div>
                          ) : (
                            <span className="sa-text-muted">Not configured</span>
                          )}
                        </td>
                        <td>
                          <div className="sa-color-swatches">
                            <span
                              className="sa-swatch"
                              style={{
                                backgroundColor:
                                  row.brand_primary_color || DEFAULT_PRIMARY,
                              }}
                              title={`Primary: ${row.brand_primary_color || DEFAULT_PRIMARY}`}
                            />
                            <span
                              className="sa-swatch"
                              style={{
                                backgroundColor:
                                  row.brand_accent_color || DEFAULT_ACCENT,
                              }}
                              title={`Accent: ${row.brand_accent_color || DEFAULT_ACCENT}`}
                            />
                          </div>
                        </td>
                        <td>
                          <StatusBadge status={row.domain_status} />
                        </td>
                        <td
                          className="sa-text-right"
                          onClick={(event) => event.stopPropagation()}
                        >
                          <div className="sa-row-actions">
                            <button
                              type="button"
                              className="sa-btn sa-btn-ghost sa-btn-icon"
                              onClick={() => openConfig(row)}
                              title="Configure Domain & Colors"
                            >
                              <Edit2 size={16} />
                            </button>
                            <button
                              type="button"
                              className="sa-btn sa-btn-ghost sa-btn-icon"
                              onClick={() => handleCheckDomain(row)}
                              disabled={checking || !row.domain}
                              title="Check DNS"
                            >
                              <RefreshCw size={16} />
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="sa-card-foot">
                <Pagination
                  page={page}
                  pageSize={PAGE_SIZE}
                  total={total}
                  onChange={setPage}
                />
              </div>
            </SectionCard>

            <div className="sa-dns-helper-card">
              <div className="sa-dns-helper-head">
                <Sparkles size={16} />
                <strong>DNS Verification Record</strong>
              </div>
              <p>
                Add the TXT record below at the tenant&apos;s DNS provider. The
                domain is marked VERIFIED only after the live DNS check finds
                this exact value.
              </p>
              <div className="sa-cname-copy-box">
                <code>
                  {selectedPreview?.verification?.record_name || 'Select a company'}
                </code>
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary sa-btn-sm"
                  onClick={copyVerification}
                  disabled={!selectedPreview?.verification?.record_value}
                >
                  <Copy size={13} /> Copy TXT Value
                </button>
              </div>
              {selectedPreview?.verification?.record_value ? (
                <p className="sa-text-muted">
                  Value: <code>{selectedPreview.verification.record_value}</code>
                </p>
              ) : null}
            </div>
          </div>

          <div className="sa-domains-preview-col">
            <SectionCard
              title="Live Branded Login Preview"
              subtitle={`End-user portal experience for ${selectedPreview?.company_name || 'the selected company'}`}
              icon={Eye}
            >
              <div className="sa-browser-frame">
                <div className="sa-browser-bar">
                  <div className="sa-browser-dots">
                    <span />
                    <span />
                    <span />
                  </div>
                  <div className="sa-browser-address">
                    <Lock size={12} className="sa-padlock-icon" />
                    <span>https://{previewHost}/login</span>
                  </div>
                </div>

                <div className="sa-branded-login-canvas">
                  <div className="sa-branded-login-card">
                    <div
                      className="sa-branded-logo"
                      style={{ backgroundColor: primary }}
                    >
                      <span>{initials(selectedPreview?.company_name, 'CO')}</span>
                    </div>

                    <h4>{selectedPreview?.company_name}</h4>
                    <p className="sa-branded-greeting">
                      {selectedPreview?.login_header ||
                        'Sign in to your company workspace'}
                    </p>

                    <div className="sa-branded-form">
                      <div className="sa-mock-field">
                        <label>Work Email</label>
                        <input type="text" readOnly value="agent@company.com" />
                      </div>
                      <div className="sa-mock-field">
                        <label>Password</label>
                        <input
                          type="password"
                          readOnly
                          value="••••••••••••"
                        />
                      </div>

                      <button
                        type="button"
                        className="sa-btn sa-btn-block sa-branded-btn"
                        style={{ backgroundColor: primary }}
                      >
                        Sign in to Workspace
                      </button>
                    </div>

                    <div className="sa-branded-foot">
                      <small>Powered by WA!CRM Enterprise Platform</small>
                    </div>
                  </div>
                </div>
              </div>

              <div className="sa-preview-meta-box">
                <div className="sa-meta-spec">
                  <span>Active Domain:</span>
                  <strong>
                    {selectedPreview?.expected_url ||
                      selectedPreview?.subdomain ||
                      'Not configured'}
                  </strong>
                </div>
                <div className="sa-meta-spec">
                  <span>Primary Color:</span>
                  <code>{primary}</code>
                </div>
                <div className="sa-meta-spec">
                  <span>Domain Status:</span>
                  <StatusBadge status={selectedPreview?.domain_status} />
                </div>
                <div className="sa-meta-spec">
                  <span>Accent Color:</span>
                  <code>{accent}</code>
                </div>
              </div>
            </SectionCard>
          </div>
        </div>
      )}

      <Modal
        isOpen={Boolean(configRow && configForm)}
        onClose={() => {
          setConfigRow(null);
          setConfigForm(null);
        }}
        title={`Domain & Branding: ${configRow?.company_name || ''}`}
        subtitle="Changes are stored on the platform company record."
        maxWidth="620px"
      >
        {configForm ? (
          <form onSubmit={handleSave} className="sa-form">
            <div className="sa-form-row">
              <div className="sa-field">
                <label>Custom Domain</label>
                <input
                  type="text"
                  placeholder="crm.company.com"
                  value={configForm.domain}
                  onChange={(event) =>
                    setConfigForm({
                      ...configForm,
                      domain: event.target.value,
                    })
                  }
                />
                <span className="sa-text-muted">
                  Enter a hostname without http://, a path, or a port.
                </span>
              </div>
              <div className="sa-field">
                <label>Subdomain</label>
                <input
                  type="text"
                  placeholder="company"
                  value={configForm.subdomain}
                  onChange={(event) =>
                    setConfigForm({
                      ...configForm,
                      subdomain: event.target.value,
                    })
                  }
                />
              </div>
            </div>

            <div className="sa-form-row">
              <div className="sa-field">
                <label>Primary Brand Color</label>
                <div className="sa-color-input-wrap">
                  <input
                    type="color"
                    className="sa-color-picker"
                    value={configForm.brand_primary_color || DEFAULT_PRIMARY}
                    onChange={(event) =>
                      setConfigForm({
                        ...configForm,
                        brand_primary_color: event.target.value,
                      })
                    }
                  />
                  <input
                    type="text"
                    value={configForm.brand_primary_color}
                    placeholder={DEFAULT_PRIMARY}
                    onChange={(event) =>
                      setConfigForm({
                        ...configForm,
                        brand_primary_color: event.target.value,
                      })
                    }
                  />
                </div>
              </div>
              <div className="sa-field">
                <label>Accent Brand Color</label>
                <div className="sa-color-input-wrap">
                  <input
                    type="color"
                    className="sa-color-picker"
                    value={configForm.brand_accent_color || DEFAULT_ACCENT}
                    onChange={(event) =>
                      setConfigForm({
                        ...configForm,
                        brand_accent_color: event.target.value,
                      })
                    }
                  />
                  <input
                    type="text"
                    value={configForm.brand_accent_color}
                    placeholder={DEFAULT_ACCENT}
                    onChange={(event) =>
                      setConfigForm({
                        ...configForm,
                        brand_accent_color: event.target.value,
                      })
                    }
                  />
                </div>
              </div>
            </div>

            <div className="sa-field">
              <label>Custom Login Portal Header</label>
              <input
                type="text"
                value={configForm.login_header}
                onChange={(event) =>
                  setConfigForm({
                    ...configForm,
                    login_header: event.target.value,
                  })
                }
                placeholder="Welcome back to your workspace"
              />
            </div>

            <div className="sa-field">
              <label>Logo URL</label>
              <input
                type="url"
                value={configForm.logo_url}
                onChange={(event) =>
                  setConfigForm({
                    ...configForm,
                    logo_url: event.target.value,
                  })
                }
                placeholder="https://cdn.company.com/logo.png"
              />
            </div>

            <ErrorBanner message={formError} />

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => {
                  setConfigRow(null);
                  setConfigForm(null);
                }}
              >
                Cancel
              </button>
              <button type="submit" className="sa-btn sa-btn-primary" disabled={saving}>
                {saving ? 'Saving…' : 'Save Domain & Branding'}
              </button>
            </div>
          </form>
        ) : null}
      </Modal>

      <Modal
        isOpen={Boolean(dnsResult)}
        onClose={() => setDnsResult(null)}
        title={`DNS Check: ${dnsResult?.domain || ''}`}
        subtitle="Live result from the platform DNS verifier"
      >
        {dnsResult ? (
          <div className="sa-form">
            <div className="sa-detail-badges">
              <StatusBadge status={dnsResult.status} />
              {dnsResult.verified ? (
                <span className="sa-badge sa-badge-success">
                  <CheckCircle2 size={13} /> Verified
                </span>
              ) : null}
            </div>

            <div className="sa-info-grid">
              <div className="sa-info-item">
                <span>Resolved Addresses</span>
                <strong>
                  {dnsResult.addresses?.length
                    ? dnsResult.addresses.join(', ')
                    : 'None returned'}
                </strong>
              </div>
              <div className="sa-info-item">
                <span>Expected TXT Record</span>
                <code>{dnsResult.verification_record || '—'}</code>
              </div>
              <div className="sa-info-item">
                <span>Expected Value</span>
                <code>{dnsResult.expected_txt || '—'}</code>
              </div>
              <div className="sa-info-item">
                <span>Observed TXT Records</span>
                <span>
                  {dnsResult.txt_records?.length
                    ? dnsResult.txt_records.join(' · ')
                    : 'None returned'}
                </span>
              </div>
              <div className="sa-info-item">
                <span>Checked At</span>
                <span>{formatDateTime(dnsResult.checked_at)}</span>
              </div>
            </div>

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-primary"
                onClick={() => setDnsResult(null)}
              >
                Close
              </button>
            </div>
          </div>
        ) : null}
      </Modal>
    </div>
  );
};

export default DomainsBranding;
