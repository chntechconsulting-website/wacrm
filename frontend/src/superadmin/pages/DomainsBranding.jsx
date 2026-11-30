import React, { useState } from 'react';
import {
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
import { domainsBrandingList } from '../mockData';
import { DemoToast, Modal, SectionCard } from '../components/UI';

const DomainsBranding = () => {
  const [domains, setDomains] = useState(domainsBrandingList);
  const [selectedPreview, setSelectedPreview] = useState(domainsBrandingList[0]);
  const [search, setSearch] = useState('');
  const [configModalDomain, setConfigModalDomain] = useState(null);

  // Toast
  const [toastMessage, setToastMessage] = useState('');
  const [toastVisible, setToastVisible] = useState(false);

  const triggerToast = (msg) => {
    setToastMessage(msg);
    setToastVisible(true);
  };

  const filteredDomains = domains.filter(
    (d) =>
      search === '' ||
      d.companyName.toLowerCase().includes(search.toLowerCase()) ||
      d.subdomain.toLowerCase().includes(search.toLowerCase()) ||
      (d.customDomain && d.customDomain.toLowerCase().includes(search.toLowerCase())),
  );

  const handleCopyTarget = () => {
    navigator.clipboard?.writeText('cname.wapluscrm.in');
    triggerToast('Copied CNAME target: cname.wapluscrm.in');
  };

  const handleSaveDomain = (e) => {
    e.preventDefault();
    if (!configModalDomain) return;
    setDomains(
      domains.map((d) => (d.id === configModalDomain.id ? configModalDomain : d)),
    );
    if (selectedPreview.id === configModalDomain.id) {
      setSelectedPreview(configModalDomain);
    }
    setConfigModalDomain(null);
    triggerToast(`Demo: Domain settings updated for ${configModalDomain.companyName}.`);
  };

  return (
    <div className="sa-page">
      {/* Intro */}
      <div className="sa-page-intro">
        <div>
          <h2>Tenant Domains &amp; White-Label Branding</h2>
          <p>
            Configure custom CNAME domains, automated SSL certificates, tenant brand color themes, and custom login portals.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => triggerToast('DNS records rechecked (Demo).')}
          >
            <RefreshCw size={15} /> Check DNS Resolution
          </button>
        </div>
      </div>

      {/* Grid: Domain Listing + Live Login Branding Preview */}
      <div className="sa-domains-layout">
        {/* Left Column: Domain Listing Table */}
        <div className="sa-domains-list-col">
          <div className="sa-filter-bar">
            <div className="sa-search-wrap">
              <Search size={16} className="sa-search-icon" />
              <input
                type="text"
                className="sa-search-input"
                placeholder="Search tenant domains or subdomains…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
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
            subtitle="Click a company to inspect their branded login portal"
            icon={Globe}
            padded={false}
          >
            <div className="sa-table-wrap">
              <table className="sa-table sa-table-clickable">
                <thead>
                  <tr>
                    <th>Tenant &amp; Logo</th>
                    <th>Subdomain</th>
                    <th>Custom CNAME</th>
                    <th>Brand Colors</th>
                    <th>SSL Status</th>
                    <th className="sa-text-right">Action</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredDomains.map((item) => (
                    <tr
                      key={item.id}
                      className={selectedPreview.id === item.id ? 'is-selected-row' : ''}
                      onClick={() => setSelectedPreview(item)}
                    >
                      <td>
                        <div className="sa-company-cell">
                          <div
                            className="sa-company-avatar"
                            style={{ backgroundColor: item.brandPrimary }}
                          >
                            {item.logoInitials}
                          </div>
                          <strong>{item.companyName}</strong>
                        </div>
                      </td>
                      <td>
                        <code>{item.subdomain}</code>
                      </td>
                      <td>
                        {item.customDomain ? (
                          <div className="sa-domain-badge-cell">
                            <strong>{item.customDomain}</strong>
                            <small className="sa-text-muted">{item.dnsStatus}</small>
                          </div>
                        ) : (
                          <span className="sa-text-muted">—</span>
                        )}
                      </td>
                      <td>
                        <div className="sa-color-swatches">
                          <span
                            className="sa-swatch"
                            style={{ backgroundColor: item.brandPrimary }}
                            title={`Primary: ${item.brandPrimary}`}
                          />
                          <span
                            className="sa-swatch"
                            style={{ backgroundColor: item.brandAccent }}
                            title={`Accent: ${item.brandAccent}`}
                          />
                        </div>
                      </td>
                      <td>
                        <span
                          className={`sa-badge ${item.sslStatus.includes('Active') ? 'sa-badge-success' : 'sa-badge-warning'}`}
                        >
                          <Lock size={12} /> {item.sslStatus.split(' ')[0]}
                        </span>
                      </td>
                      <td className="sa-text-right" onClick={(e) => e.stopPropagation()}>
                        <button
                          type="button"
                          className="sa-btn sa-btn-ghost sa-btn-icon"
                          onClick={() => setConfigModalDomain({ ...item })}
                          title="Configure Domain & Colors"
                        >
                          <Edit2 size={16} />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </SectionCard>

          {/* DNS Configuration Instructions Helper */}
          <div className="sa-dns-helper-card">
            <div className="sa-dns-helper-head">
              <Sparkles size={16} />
              <strong>Tenant DNS CNAME Instructions</strong>
            </div>
            <p>
              To map a custom domain (e.g. <code>crm.yourcompany.com</code>), instruct the company's network administrator to point their DNS CNAME record to:
            </p>
            <div className="sa-cname-copy-box">
              <code>cname.wapluscrm.in</code>
              <button
                type="button"
                className="sa-btn sa-btn-secondary sa-btn-sm"
                onClick={handleCopyTarget}
              >
                <Copy size={13} /> Copy CNAME Target
              </button>
            </div>
          </div>
        </div>

        {/* Right Column: Live Login Page Branding Preview */}
        <div className="sa-domains-preview-col">
          <SectionCard
            title="Live Branded Login Preview"
            subtitle={`End-user portal experience for ${selectedPreview.companyName}`}
            icon={Eye}
          >
            {/* Mock Browser Frame */}
            <div className="sa-browser-frame">
              <div className="sa-browser-bar">
                <div className="sa-browser-dots">
                  <span />
                  <span />
                  <span />
                </div>
                <div className="sa-browser-address">
                  <Lock size={12} className="sa-padlock-icon" />
                  <span>https://{selectedPreview.customDomain || selectedPreview.subdomain}/login</span>
                </div>
              </div>

              {/* Branded Login Card inside Frame */}
              <div className="sa-branded-login-canvas">
                <div className="sa-branded-login-card">
                  {/* Tenant Custom Logo */}
                  <div
                    className="sa-branded-logo"
                    style={{ backgroundColor: selectedPreview.brandPrimary }}
                  >
                    <span>{selectedPreview.logoInitials}</span>
                  </div>

                  <h4>{selectedPreview.companyName}</h4>
                  <p className="sa-branded-greeting">{selectedPreview.loginHeader}</p>

                  <div className="sa-branded-form">
                    <div className="sa-mock-field">
                      <label>Work Email</label>
                      <input type="text" readOnly value="agent@company.com" />
                    </div>
                    <div className="sa-mock-field">
                      <label>Password</label>
                      <input type="password" readOnly value="••••••••••••" />
                    </div>

                    <button
                      type="button"
                      className="sa-btn sa-btn-block sa-branded-btn"
                      style={{ backgroundColor: selectedPreview.brandPrimary }}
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
                <strong>{selectedPreview.customDomain || selectedPreview.subdomain}</strong>
              </div>
              <div className="sa-meta-spec">
                <span>Primary Color:</span>
                <code>{selectedPreview.brandPrimary}</code>
              </div>
              <div className="sa-meta-spec">
                <span>SSL Expiry:</span>
                <span>{selectedPreview.sslExpires}</span>
              </div>
            </div>
          </SectionCard>
        </div>
      </div>

      {/* Configure Custom Domain Modal */}
      <Modal
        isOpen={Boolean(configModalDomain)}
        onClose={() => setConfigModalDomain(null)}
        title={`Domain & Branding: ${configModalDomain?.companyName}`}
        subtitle="Configure tenant white-label identity and CNAME routing (Visual Demo)"
      >
        {configModalDomain ? (
          <form onSubmit={handleSaveDomain} className="sa-form">
            <div className="sa-field">
              <label>Custom CNAME Domain</label>
              <input
                type="text"
                placeholder="crm.company.com"
                value={configModalDomain.customDomain || ''}
                onChange={(e) =>
                  setConfigModalDomain({
                    ...configModalDomain,
                    customDomain: e.target.value || null,
                  })
                }
              />
              <span className="sa-text-muted">
                Point this domain to <code>cname.wapluscrm.in</code> in DNS.
              </span>
            </div>

            <div className="sa-form-row">
              <div className="sa-field">
                <label>Primary Brand Color (Hex)</label>
                <div className="sa-color-input-wrap">
                  <input
                    type="color"
                    className="sa-color-picker"
                    value={configModalDomain.brandPrimary}
                    onChange={(e) =>
                      setConfigModalDomain({
                        ...configModalDomain,
                        brandPrimary: e.target.value,
                      })
                    }
                  />
                  <input
                    type="text"
                    value={configModalDomain.brandPrimary}
                    onChange={(e) =>
                      setConfigModalDomain({
                        ...configModalDomain,
                        brandPrimary: e.target.value,
                      })
                    }
                  />
                </div>
              </div>
              <div className="sa-field">
                <label>Accent Brand Color (Hex)</label>
                <div className="sa-color-input-wrap">
                  <input
                    type="color"
                    className="sa-color-picker"
                    value={configModalDomain.brandAccent}
                    onChange={(e) =>
                      setConfigModalDomain({
                        ...configModalDomain,
                        brandAccent: e.target.value,
                      })
                    }
                  />
                  <input
                    type="text"
                    value={configModalDomain.brandAccent}
                    onChange={(e) =>
                      setConfigModalDomain({
                        ...configModalDomain,
                        brandAccent: e.target.value,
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
                value={configModalDomain.loginHeader}
                onChange={(e) =>
                  setConfigModalDomain({
                    ...configModalDomain,
                    loginHeader: e.target.value,
                  })
                }
              />
            </div>

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => setConfigModalDomain(null)}
              >
                Cancel
              </button>
              <button type="submit" className="sa-btn sa-btn-primary">
                Save Domain &amp; Branding (Demo)
              </button>
            </div>
          </form>
        ) : null}
      </Modal>

      {/* Demo Toast Notification */}
      <DemoToast
        visible={toastVisible}
        message={toastMessage}
        onClose={() => setToastVisible(false)}
      />
    </div>
  );
};

export default DomainsBranding;
