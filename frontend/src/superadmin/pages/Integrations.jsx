import React, { useState } from 'react';
import {
  Cable,
  CheckCircle2,
  Mail,
  MessageSquare,
  PhoneCall,
  RefreshCw,
  Share2,
  Sliders,
  Users2,
  Zap,
} from 'lucide-react';
import { integrationsList } from '../mockData';
import { DemoToast, Modal } from '../components/UI';

const ICON_MAP = {
  'int-whatsapp': MessageSquare,
  'int-meta': Share2,
  'int-web-leads': Globe,
  'int-doocti': PhoneCall,
  'int-partner': Users2,
  'int-email': Mail,
};

const Integrations = () => {
  const [integrations] = useState(integrationsList);
  const [configModal, setConfigModal] = useState(null);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);

  // Toast
  const [toastMessage, setToastMessage] = useState('');
  const [toastVisible, setToastVisible] = useState(false);

  const triggerToast = (msg) => {
    setToastMessage(msg);
    setToastVisible(true);
  };

  const handleTestConnection = async () => {
    setTesting(true);
    setTestResult(null);
    await new Promise((r) => setTimeout(r, 800));
    setTesting(false);
    setTestResult({
      success: true,
      latency: '38 ms',
      message: 'Cryptographic handshake and gateway ping successful.',
    });
  };

  const handleSaveConfig = (e) => {
    e.preventDefault();
    if (!configModal) return;
    triggerToast(`Demo: Configuration saved for ${configModal.name}.`);
    setConfigModal(null);
  };

  return (
    <div className="sa-page">
      {/* Intro */}
      <div className="sa-page-intro">
        <div>
          <h2>Platform Channel Integrations</h2>
          <p>
            Central gateway credentials for Meta WhatsApp Cloud API, Facebook Lead Ads, Asterisk IVR, and email dispatches.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => triggerToast('All platform gateway sockets verified (Demo).')}
          >
            <RefreshCw size={15} /> Ping All Gateways
          </button>
        </div>
      </div>

      {/* 6 Integration Cards Grid */}
      <div className="sa-integrations-grid">
        {integrations.map((item) => {
          const Icon = ICON_MAP[item.id] || Cable;
          return (
            <div key={item.id} className="sa-integration-card">
              <div className="sa-int-card-head">
                <div className="sa-int-icon-box">
                  <Icon size={24} />
                </div>
                <div className="sa-int-status-badge">
                  <span className="sa-badge sa-badge-success">
                    <span className="sa-badge-dot" /> {item.status}
                  </span>
                </div>
              </div>

              <div className="sa-int-card-body">
                <div className="sa-int-title-group">
                  <h4>{item.name}</h4>
                  <span className="sa-int-provider">{item.provider}</span>
                </div>
                <p className="sa-int-desc">{item.description}</p>
              </div>

              {/* Telemetry Metrics */}
              <div className="sa-int-metrics-row">
                <div className="sa-int-metric">
                  <span>Throughput</span>
                  <strong>{item.throughput}</strong>
                </div>
                <div className="sa-int-metric">
                  <span>Delivery SLA</span>
                  <strong>{item.deliveryRate}</strong>
                </div>
                <div className="sa-int-metric">
                  <span>Adoption</span>
                  <strong>{item.activeTenants} Tenants</strong>
                </div>
              </div>

              <div className="sa-int-card-foot">
                <span className="sa-text-muted">
                  Last synced: {item.lastSync}
                </span>
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary sa-btn-sm"
                  onClick={() => {
                    setTestResult(null);
                    setConfigModal(item);
                  }}
                >
                  <Sliders size={14} /> Configure Gateway
                </button>
              </div>
            </div>
          );
        })}
      </div>

      {/* Gateway Configuration & Test Modal */}
      <Modal
        isOpen={Boolean(configModal)}
        onClose={() => setConfigModal(null)}
        title={`Configure Gateway: ${configModal?.name}`}
        subtitle={`${configModal?.provider} · Platform Master Credentials`}
      >
        {configModal ? (
          <form onSubmit={handleSaveConfig} className="sa-form">
            <div className="sa-gateway-fields">
              {configModal.configFields.map((field) => (
                <div key={field} className="sa-field">
                  <label>{field}</label>
                  <input
                    type="password"
                    defaultValue="••••••••••••••••••••••••••••••••••••••••"
                  />
                </div>
              ))}
            </div>

            {/* Test Connection Button & Indicator */}
            <div className="sa-test-connection-panel">
              <div className="sa-test-actions">
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary"
                  onClick={handleTestConnection}
                  disabled={testing}
                >
                  {testing ? (
                    <span>Verifying Handshake…</span>
                  ) : (
                    <>
                      <Zap size={14} /> Test Endpoint Connection
                    </>
                  )}
                </button>
                <small className="sa-text-muted">Sends low-impact diagnostic ping packet</small>
              </div>

              {testResult ? (
                <div className="sa-test-result-box is-success">
                  <CheckCircle2 size={16} />
                  <div>
                    <strong>Connection Verified ({testResult.latency})</strong>
                    <span>{testResult.message}</span>
                  </div>
                </div>
              ) : null}
            </div>

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => setConfigModal(null)}
              >
                Cancel
              </button>
              <button type="submit" className="sa-btn sa-btn-primary">
                Save Gateway Credentials (Demo)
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

export default Integrations;
