import React, { useState } from 'react';
import {
  Activity,
  Gauge,
  HardDrive,
  Layers,
  RefreshCw,
  Sliders,
  Users,
  Zap,
} from 'lucide-react';
import { usageGauges, highUsageTenants } from '../mockData';
import { DemoToast, Modal, SectionCard } from '../components/UI';

const UsageMonitoring = () => {
  const [gauges] = useState(usageGauges);
  const [tenants] = useState(highUsageTenants);
  const [alertModalOpen, setAlertModalOpen] = useState(false);
  const [warningThreshold, setWarningThreshold] = useState(85);

  // Toast
  const [toastMessage, setToastMessage] = useState('');
  const [toastVisible, setToastVisible] = useState(false);

  const triggerToast = (msg) => {
    setToastMessage(msg);
    setToastVisible(true);
  };

  const handleSaveThreshold = (e) => {
    e.preventDefault();
    setAlertModalOpen(false);
    triggerToast(`Demo: Platform quota alert threshold updated to ${warningThreshold}%.`);
  };

  return (
    <div className="sa-page">
      {/* Intro */}
      <div className="sa-page-intro">
        <div>
          <h2>Usage &amp; Capacity Monitoring</h2>
          <p>
            Platform-wide consumption telemetry: active seats, lead volume, S3 cloud storage, and API traffic.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => triggerToast('Consumption counters recalculated (Demo).')}
          >
            <RefreshCw size={15} /> Recalculate Quotas
          </button>
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={() => setAlertModalOpen(true)}
          >
            <Sliders size={16} /> Configure Alert Thresholds
          </button>
        </div>
      </div>

      {/* 4 Core Utilization Progress Meters */}
      <div className="sa-usage-grid">
        {/* Metric 1: User Seats */}
        <div className="sa-usage-card">
          <div className="sa-usage-head">
            <div className="sa-usage-icon is-indigo">
              <Users size={20} />
            </div>
            <div>
              <span className="sa-usage-title">User Seats Allocated</span>
              <h4>{gauges.userSeats.allocated.toLocaleString()} / {gauges.userSeats.totalCapacity.toLocaleString()}</h4>
            </div>
            <span className="sa-usage-percent">{gauges.userSeats.percent}%</span>
          </div>
          <div className="sa-progress-bar sa-progress-lg">
            <div
              className="sa-progress-fill is-indigo"
              style={{ width: `${gauges.userSeats.percent}%` }}
            />
          </div>
          <div className="sa-usage-foot">
            <span>{gauges.userSeats.trend}</span>
            <span className="sa-text-muted">1,050 seats available</span>
          </div>
        </div>

        {/* Metric 2: Lead Ingest Storage */}
        <div className="sa-usage-card">
          <div className="sa-usage-head">
            <div className="sa-usage-icon is-blue">
              <Layers size={20} />
            </div>
            <div>
              <span className="sa-usage-title">Lead Storage Volume</span>
              <h4>{gauges.leadStorage.storedFormatted} / {gauges.leadStorage.totalFormatted}</h4>
            </div>
            <span className="sa-usage-percent">{gauges.leadStorage.percent}%</span>
          </div>
          <div className="sa-progress-bar sa-progress-lg">
            <div
              className="sa-progress-fill is-blue"
              style={{ width: `${gauges.leadStorage.percent}%` }}
            />
          </div>
          <div className="sa-usage-foot">
            <span>{gauges.leadStorage.trend}</span>
            <span className="sa-text-muted">680k buffer capacity</span>
          </div>
        </div>

        {/* Metric 3: File & Audio Storage */}
        <div className="sa-usage-card">
          <div className="sa-usage-head">
            <div className="sa-usage-icon is-cyan">
              <HardDrive size={20} />
            </div>
            <div>
              <span className="sa-usage-title">S3 &amp; Media Storage</span>
              <h4>{gauges.fileStorage.usedFormatted} / {gauges.fileStorage.totalFormatted}</h4>
            </div>
            <span className="sa-usage-percent">{gauges.fileStorage.percent}%</span>
          </div>
          <div className="sa-progress-bar sa-progress-lg">
            <div
              className="sa-progress-fill is-cyan"
              style={{ width: `${gauges.fileStorage.percent}%` }}
            />
          </div>
          <div className="sa-usage-foot">
            <span>{gauges.fileStorage.trend}</span>
            <span className="sa-text-muted">1.6 TB remaining</span>
          </div>
        </div>

        {/* Metric 4: API Monthly Requests */}
        <div className="sa-usage-card">
          <div className="sa-usage-head">
            <div className="sa-usage-icon is-emerald">
              <Zap size={20} />
            </div>
            <div>
              <span className="sa-usage-title">Monthly API Calls</span>
              <h4>{gauges.apiRequests.monthlyFormatted} / {gauges.apiRequests.quotaFormatted}</h4>
            </div>
            <span className="sa-usage-percent">{gauges.apiRequests.percent}%</span>
          </div>
          <div className="sa-progress-bar sa-progress-lg">
            <div
              className="sa-progress-fill is-emerald"
              style={{ width: `${gauges.apiRequests.percent}%` }}
            />
          </div>
          <div className="sa-usage-foot">
            <span>{gauges.apiRequests.trend}</span>
            <span className="sa-text-muted">1.2M headroom</span>
          </div>
        </div>
      </div>

      {/* SVG Usage Charts Row */}
      <div className="sa-grid-two">
        {/* Chart 1: API Request Traffic */}
        <SectionCard
          title="Daily API Request Ingestion (Last 14 Days)"
          subtitle="Meta lead webhooks, WhatsApp messages, and agent CRM queries"
          icon={Activity}
          action={<span className="sa-date-chip">Average 160k req/day</span>}
        >
          <div className="sa-chart-container">
            <svg viewBox="0 0 540 180" className="sa-svg-chart">
              {/* Grid lines */}
              <line x1="35" y1="20" x2="520" y2="20" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="70" x2="520" y2="70" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="120" x2="520" y2="120" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="150" x2="520" y2="150" stroke="#e2e8f0" strokeWidth="1" />

              <text x="28" y="24" className="sa-chart-text" textAnchor="end">250k</text>
              <text x="28" y="74" className="sa-chart-text" textAnchor="end">150k</text>
              <text x="28" y="124" className="sa-chart-text" textAnchor="end">50k</text>

              {/* Area graph path */}
              <defs>
                <linearGradient id="apiGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#059669" stopOpacity="0.3" />
                  <stop offset="100%" stopColor="#059669" stopOpacity="0.0" />
                </linearGradient>
              </defs>
              <path
                d="M 45 125 L 80 110 L 115 118 L 150 95 L 185 85 L 220 102 L 255 78 L 290 82 L 325 60 L 360 74 L 395 55 L 430 48 L 465 58 L 505 45 L 505 150 L 45 150 Z"
                fill="url(#apiGrad)"
              />
              <path
                d="M 45 125 L 80 110 L 115 118 L 150 95 L 185 85 L 220 102 L 255 78 L 290 82 L 325 60 L 360 74 L 395 55 L 430 48 L 465 58 L 505 45"
                fill="none"
                stroke="#059669"
                strokeWidth="2.5"
                strokeLinecap="round"
              />
              <circle cx="505" cy="45" r="4.5" fill="#059669" stroke="#fff" strokeWidth="2" />
            </svg>
            <div className="sa-chart-foot-note">
              <span>Peak Day: <strong>218,400 requests</strong></span>
              <span className="sa-chart-highlight">System Latency: 42 ms</span>
            </div>
          </div>
        </SectionCard>

        {/* Chart 2: Storage Growth */}
        <SectionCard
          title="Storage Consumption Growth (Last 6 Months)"
          subtitle="Audio call recordings, attachments, and database snapshots"
          icon={HardDrive}
          action={<span className="sa-date-chip">3.4 TB Total</span>}
        >
          <div className="sa-chart-container">
            <svg viewBox="0 0 540 180" className="sa-svg-chart">
              {/* Grid */}
              <line x1="35" y1="20" x2="520" y2="20" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="70" x2="520" y2="70" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="120" x2="520" y2="120" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="150" x2="520" y2="150" stroke="#e2e8f0" strokeWidth="1" />

              <text x="28" y="24" className="sa-chart-text" textAnchor="end">5 TB</text>
              <text x="28" y="74" className="sa-chart-text" textAnchor="end">3 TB</text>
              <text x="28" y="124" className="sa-chart-text" textAnchor="end">1 TB</text>

              {/* Monthly bars */}
              {[
                { m: 'Jun', tb: 1.8 },
                { m: 'Jul', tb: 2.1 },
                { m: 'Aug', tb: 2.4 },
                { m: 'Sep', tb: 2.7 },
                { m: 'Oct', tb: 3.1 },
                { m: 'Nov', tb: 3.4 },
              ].map((d, i) => {
                const height = (d.tb / 5) * 125;
                const x = 60 + i * 75;
                const y = 150 - height;
                return (
                  <g key={d.m}>
                    <rect
                      x={x}
                      y={y}
                      width="38"
                      height={height}
                      rx="4"
                      fill={i === 5 ? '#0284c7' : '#94a3b8'}
                    />
                    <text x={x + 19} y={y - 6} textAnchor="middle" className="sa-chart-val-text">
                      {d.tb} TB
                    </text>
                    <text x={x + 19} y="166" textAnchor="middle" className="sa-chart-text-x">
                      {d.m}
                    </text>
                  </g>
                );
              })}
            </svg>
            <div className="sa-chart-foot-note">
              <span>Storage growth rate: <strong>+300 GB / month</strong></span>
              <span className="sa-chart-highlight">Capacity buffer: 1.6 TB</span>
            </div>
          </div>
        </SectionCard>
      </div>

      {/* High-Consumption Tenant Rankings Table */}
      <SectionCard
        title="High-Consumption Tenant Ranks"
        subtitle="Companies utilizing highest volume of platform infrastructure"
        icon={Gauge}
        padded={false}
      >
        <div className="sa-table-wrap">
          <table className="sa-table">
            <thead>
              <tr>
                <th>Company Name</th>
                <th>Subscribed Plan</th>
                <th>Users Allocation</th>
                <th>Lead Ingest Volume</th>
                <th>Storage Consumed</th>
                <th>Monthly API Calls</th>
                <th>Threshold State</th>
              </tr>
            </thead>
            <tbody>
              {tenants.map((t) => (
                <tr key={t.name}>
                  <td>
                    <strong>{t.name}</strong>
                  </td>
                  <td>
                    <span className="sa-badge sa-badge-indigo">{t.plan}</span>
                  </td>
                  <td>{t.users}</td>
                  <td>{t.leads}</td>
                  <td>
                    <strong>{t.storage}</strong>
                  </td>
                  <td>{t.apiCalls}</td>
                  <td>
                    <span
                      className={`sa-badge ${t.status.includes('Approaching') ? 'sa-badge-warning' : 'sa-badge-success'}`}
                    >
                      {t.status}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </SectionCard>

      {/* Threshold Configurator Modal */}
      <Modal
        isOpen={alertModalOpen}
        onClose={() => setAlertModalOpen(false)}
        title="Configure Usage Alert Thresholds"
        subtitle="Set automated warnings for tenant resource exhaustion (Visual Demo)"
      >
        <form onSubmit={handleSaveThreshold} className="sa-form">
          <div className="sa-field">
            <label>Warning Alert Threshold ({warningThreshold}%)</label>
            <input
              type="range"
              min="60"
              max="95"
              step="5"
              value={warningThreshold}
              onChange={(e) => setWarningThreshold(Number(e.target.value))}
            />
            <p className="sa-text-muted">
              Super Admins and Tenant Admins will receive proactive notifications when consumption exceeds {warningThreshold}%.
            </p>
          </div>

          <div className="sa-checkbox-row">
            <label className="sa-checkbox-label">
              <input type="checkbox" defaultChecked />
              <span>Send high API spike warning email</span>
            </label>
          </div>
          <div className="sa-checkbox-row">
            <label className="sa-checkbox-label">
              <input type="checkbox" defaultChecked />
              <span>Notify company admin when storage exceeds quota</span>
            </label>
          </div>

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setAlertModalOpen(false)}
            >
              Cancel
            </button>
            <button type="submit" className="sa-btn sa-btn-primary">
              Save Alert Policy (Demo)
            </button>
          </div>
        </form>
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

export default UsageMonitoring;
