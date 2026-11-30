import React, { useState } from 'react';
import {
  Activity,
  Database,
  HardDrive,
  RefreshCw,
  Server,
  ShieldCheck,
  Zap,
} from 'lucide-react';
import { systemHealthMetrics } from '../mockData';
import { DemoToast, SectionCard } from '../components/UI';

const SystemHealth = () => {
  const [metrics] = useState(systemHealthMetrics);
  const [runningTest, setRunningTest] = useState(false);

  // Toast
  const [toastMessage, setToastMessage] = useState('');
  const [toastVisible, setToastVisible] = useState(false);

  const triggerToast = (msg) => {
    setToastMessage(msg);
    setToastVisible(true);
  };

  const handleRunHealthCheck = async () => {
    setRunningTest(true);
    await new Promise((r) => setTimeout(r, 900));
    setRunningTest(false);
    triggerToast('All 5 subsystem diagnostics passed with 100% operational score.');
  };

  return (
    <div className="sa-page">
      {/* Intro */}
      <div className="sa-page-intro">
        <div>
          <div className="sa-intro-badge-row">
            <span className="sa-badge sa-badge-success">
              <span className="sa-badge-dot" /> All Subsystems Operational
            </span>
            <span className="sa-demo-text">30-Day SLA Uptime: 99.98%</span>
          </div>
          <h2>System Infrastructure &amp; Health Telemetry</h2>
          <p>
            Real-time status of backend API gateways, PostgreSQL clusters, application nodes, and automated snapshots.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={handleRunHealthCheck}
            disabled={runningTest}
          >
            <RefreshCw size={15} className={runningTest ? 'sa-spin' : ''} />
            {runningTest ? 'Executing Checks…' : 'Run Full Diagnostics'}
          </button>
        </div>
      </div>

      {/* 5 Infrastructure Health Cards Grid */}
      <div className="sa-health-cards-grid">
        {/* Card 1: API Health Card */}
        <div className="sa-health-card">
          <div className="sa-health-head">
            <div className="sa-health-icon is-emerald">
              <Zap size={22} />
            </div>
            <div>
              <h4>REST &amp; WebSocket API</h4>
              <span className="sa-text-muted">FastAPI Gateway</span>
            </div>
            <span className="sa-badge sa-badge-success">
              <span className="sa-badge-dot" /> {metrics.api.status}
            </span>
          </div>
          <div className="sa-health-body">
            <div className="sa-health-metric-row">
              <span>Average Latency</span>
              <strong>{metrics.api.avgLatency}</strong>
            </div>
            <div className="sa-health-metric-row">
              <span>P99 Peak Latency</span>
              <span>{metrics.api.p99Latency}</span>
            </div>
            <div className="sa-health-metric-row">
              <span>Error Rate</span>
              <strong className="sa-text-success">{metrics.api.errorRate}</strong>
            </div>
            <div className="sa-health-metric-row">
              <span>Active Endpoints</span>
              <span>{metrics.api.activeEndpoints} Routes</span>
            </div>
            <div className="sa-health-metric-row">
              <span>Request Throughput</span>
              <strong>{metrics.api.requestsPerSecond}</strong>
            </div>
          </div>
        </div>

        {/* Card 2: Database Health Card */}
        <div className="sa-health-card">
          <div className="sa-health-head">
            <div className="sa-health-icon is-indigo">
              <Database size={22} />
            </div>
            <div>
              <h4>Database Cluster</h4>
              <span className="sa-text-muted">{metrics.database.cluster}</span>
            </div>
            <span className="sa-badge sa-badge-success">
              <span className="sa-badge-dot" /> {metrics.database.status}
            </span>
          </div>
          <div className="sa-health-body">
            <div className="sa-health-metric-row">
              <span>Connection Pool</span>
              <strong>{metrics.database.activeConnections} / {metrics.database.poolLimit} ({metrics.database.poolUsagePercent}%)</strong>
            </div>
            <div className="sa-health-metric-row">
              <span>Cache Hit Ratio</span>
              <strong className="sa-text-success">{metrics.database.cacheHitRatio}</strong>
            </div>
            <div className="sa-health-metric-row">
              <span>Replication Lag</span>
              <span>{metrics.database.replicationLag}</span>
            </div>
            <div className="sa-health-metric-row">
              <span>Tenant DBs Online</span>
              <strong>{metrics.database.tenantDatabases} / 128</strong>
            </div>
          </div>
        </div>

        {/* Card 3: Server Nodes Card */}
        <div className="sa-health-card">
          <div className="sa-health-head">
            <div className="sa-health-icon is-blue">
              <Server size={22} />
            </div>
            <div>
              <h4>App Cluster Nodes</h4>
              <span className="sa-text-muted">{metrics.servers.clusterNodes} Load-Balanced Instances</span>
            </div>
            <span className="sa-badge sa-badge-success">
              <span className="sa-badge-dot" /> {metrics.servers.status}
            </span>
          </div>
          <div className="sa-health-body">
            <div className="sa-health-metric-row">
              <span>CPU Load</span>
              <strong>{metrics.servers.cpuLoad}</strong>
            </div>
            <div className="sa-health-metric-row">
              <span>RAM Consumed</span>
              <strong>{metrics.servers.memoryUsedGb} GB / {metrics.servers.memoryTotalGb} GB ({metrics.servers.memoryPercent}%)</strong>
            </div>
            <div className="sa-health-metric-row">
              <span>Region</span>
              <span>{metrics.servers.nodeLocations}</span>
            </div>
            <div className="sa-health-metric-row">
              <span>Network I/O</span>
              <span>{metrics.servers.networkThroughput}</span>
            </div>
          </div>
        </div>

        {/* Card 4: Storage Status */}
        <div className="sa-health-card">
          <div className="sa-health-head">
            <div className="sa-health-icon is-cyan">
              <HardDrive size={22} />
            </div>
            <div>
              <h4>Storage Status</h4>
              <span className="sa-text-muted">AWS S3 + Local Fast NVMe</span>
            </div>
            <span className="sa-badge sa-badge-success">
              <span className="sa-badge-dot" /> {metrics.storage.status}
            </span>
          </div>
          <div className="sa-health-body">
            <div className="sa-health-metric-row">
              <span>Capacity Utilized</span>
              <strong>{metrics.storage.usedTb} TB / {metrics.storage.totalTb} TB ({metrics.storage.percentUsed}%)</strong>
            </div>
            <div className="sa-health-metric-row">
              <span>Read I/O</span>
              <span>{metrics.storage.readIops}</span>
            </div>
            <div className="sa-health-metric-row">
              <span>Write I/O</span>
              <span>{metrics.storage.writeIops}</span>
            </div>
            <div className="sa-health-metric-row">
              <span>Throughput</span>
              <span>{metrics.storage.diskIoThroughput}</span>
            </div>
          </div>
        </div>

        {/* Card 5: Automated Backup Status */}
        <div className="sa-health-card">
          <div className="sa-health-head">
            <div className="sa-health-icon is-violet">
              <ShieldCheck size={22} />
            </div>
            <div>
              <h4>Automated Backups</h4>
              <span className="sa-text-muted">Encrypted Snapshots</span>
            </div>
            <span className="sa-badge sa-badge-success">
              <span className="sa-badge-dot" /> {metrics.backup.status}
            </span>
          </div>
          <div className="sa-health-body">
            <div className="sa-health-metric-row">
              <span>Last Snapshot</span>
              <strong>{metrics.backup.lastBackupTime}</strong>
            </div>
            <div className="sa-health-metric-row">
              <span>Schedule Frequency</span>
              <span>{metrics.backup.backupFrequency}</span>
            </div>
            <div className="sa-health-metric-row">
              <span>Retention Policy</span>
              <span>{metrics.backup.retentionDays} Days</span>
            </div>
            <div className="sa-health-metric-row">
              <span>Integrity Check</span>
              <strong className="sa-text-success">{metrics.backup.shaVerification}</strong>
            </div>
          </div>
        </div>
      </div>

      {/* Realtime Telemetry Charts */}
      <div className="sa-grid-two">
        {/* Latency Chart */}
        <SectionCard
          title="24-Hour API Latency Telemetry"
          subtitle="Sub-50ms average response time across 142 endpoints"
          icon={Activity}
          action={<span className="sa-date-chip">Average 42 ms</span>}
        >
          <div className="sa-chart-container">
            <svg viewBox="0 0 540 180" className="sa-svg-chart">
              {/* Grid Lines */}
              <line x1="35" y1="20" x2="520" y2="20" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="70" x2="520" y2="70" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="120" x2="520" y2="120" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="150" x2="520" y2="150" stroke="#e2e8f0" strokeWidth="1" />

              <text x="28" y="24" className="sa-chart-text" textAnchor="end">120ms</text>
              <text x="28" y="74" className="sa-chart-text" textAnchor="end">80ms</text>
              <text x="28" y="124" className="sa-chart-text" textAnchor="end">40ms</text>

              <path
                d="M 45 118 L 80 122 L 115 115 L 150 110 L 185 105 L 220 120 L 255 112 L 290 85 L 325 108 L 360 115 L 395 118 L 430 112 L 465 116 L 505 118"
                fill="none"
                stroke="#4f46e5"
                strokeWidth="2.5"
                strokeLinecap="round"
              />
              <circle cx="290" cy="85" r="4" fill="#f59e0b" stroke="#fff" strokeWidth="1.5" />
              <text x="290" y="75" textAnchor="middle" className="sa-chart-val-text">85ms Spike</text>
            </svg>
            <div className="sa-chart-foot-note">
              <span>Normal Operating Band: <strong>38ms – 52ms</strong></span>
              <span className="sa-chart-highlight">No SLA breach recorded</span>
            </div>
          </div>
        </SectionCard>

        {/* Throughput Chart */}
        <SectionCard
          title="Cluster Requests / Second Profile"
          subtitle="Real-time application node ingress traffic load"
          icon={Server}
          action={<span className="sa-date-chip">Peak 420 req/s</span>}
        >
          <div className="sa-chart-container">
            <svg viewBox="0 0 540 180" className="sa-svg-chart">
              {/* Grid Lines */}
              <line x1="35" y1="20" x2="520" y2="20" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="70" x2="520" y2="70" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="120" x2="520" y2="120" stroke="#f1f5f9" strokeWidth="1" />
              <line x1="35" y1="150" x2="520" y2="150" stroke="#e2e8f0" strokeWidth="1" />

              <text x="28" y="24" className="sa-chart-text" textAnchor="end">500</text>
              <text x="28" y="74" className="sa-chart-text" textAnchor="end">300</text>
              <text x="28" y="124" className="sa-chart-text" textAnchor="end">100</text>

              <path
                d="M 45 135 L 80 140 L 115 130 L 150 110 L 185 85 L 220 65 L 255 55 L 290 60 L 325 70 L 360 85 L 395 100 L 430 115 L 465 125 L 505 130"
                fill="none"
                stroke="#059669"
                strokeWidth="2.5"
                strokeLinecap="round"
              />
              <circle cx="255" cy="55" r="4.5" fill="#059669" stroke="#fff" strokeWidth="2" />
            </svg>
            <div className="sa-chart-foot-note">
              <span>Traffic peak: <strong>11:30 AM – 03:00 PM IST</strong></span>
              <span className="sa-chart-highlight">Node Auto-Scaling Ready</span>
            </div>
          </div>
        </SectionCard>
      </div>

      {/* Demo Toast Notification */}
      <DemoToast
        visible={toastVisible}
        message={toastMessage}
        onClose={() => setToastVisible(false)}
      />
    </div>
  );
};

export default SystemHealth;
