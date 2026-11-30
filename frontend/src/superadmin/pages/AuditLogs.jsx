import React, { useMemo, useState } from 'react';
import {
  Copy,
  Eye,
  RefreshCw,
  Search,
  X,
} from 'lucide-react';
import { auditLogsList } from '../mockData';
import {
  DemoToast,
  EmptyState,
  Modal,
  Pagination,
  SectionCard,
} from '../components/UI';

const PAGE_SIZE = 6;

const AuditLogs = () => {
  const [logs, setLogs] = useState(auditLogsList);
  const [search, setSearch] = useState('');
  const [actionFilter, setActionFilter] = useState('ALL');
  const [dateFilter, setDateFilter] = useState('ALL');
  const [page, setPage] = useState(1);
  const [selectedLog, setSelectedLog] = useState(null);

  // Toast
  const [toastMessage, setToastMessage] = useState('');
  const [toastVisible, setToastVisible] = useState(false);

  const triggerToast = (msg) => {
    setToastMessage(msg);
    setToastVisible(true);
  };

  const filteredLogs = useMemo(() => {
    return logs.filter((log) => {
      const matchSearch =
        search === '' ||
        log.actor.toLowerCase().includes(search.toLowerCase()) ||
        log.action.toLowerCase().includes(search.toLowerCase()) ||
        log.target.toLowerCase().includes(search.toLowerCase()) ||
        log.ipAddress.toLowerCase().includes(search.toLowerCase());

      const matchAction =
        actionFilter === 'ALL' || log.actionBadge === actionFilter;

      return matchSearch && matchAction;
    });
  }, [logs, search, actionFilter]);

  const paginatedLogs = useMemo(() => {
    const start = (page - 1) * PAGE_SIZE;
    return filteredLogs.slice(start, start + PAGE_SIZE);
  }, [filteredLogs, page]);

  const handleCopyJson = () => {
    navigator.clipboard?.writeText(JSON.stringify(selectedLog, null, 2));
    triggerToast('Copied audit log event JSON to clipboard.');
  };

  return (
    <div className="sa-page">
      {/* Intro */}
      <div className="sa-page-intro">
        <div>
          <h2>Platform Audit Trail &amp; Accountability</h2>
          <p>
            Immutable cryptographic security event log of Super Admin actions, company provisioning, and credential modifications.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => triggerToast('Audit trail verified against SHA-256 integrity tree (Demo).')}
          >
            <RefreshCw size={15} /> Verify Integrity Tree
          </button>
        </div>
      </div>

      {/* Filter and Search Bar */}
      <div className="sa-filter-bar">
        <div className="sa-search-wrap">
          <Search size={16} className="sa-search-icon" />
          <input
            type="text"
            className="sa-search-input"
            placeholder="Search actor, action type, target company or IP address…"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setPage(1);
            }}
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

        <div className="sa-filter-group">
          {/* Action Filter */}
          <select
            className="sa-select"
            value={actionFilter}
            onChange={(e) => {
              setActionFilter(e.target.value);
              setPage(1);
            }}
          >
            <option value="ALL">All Action Categories</option>
            <option value="PLAN_CHANGE">Plan Upgrades &amp; Downgrades</option>
            <option value="MODULE_MGMT">Module Toggles</option>
            <option value="SECURITY">Support Access Grants</option>
            <option value="PAYMENT">Invoice Payments</option>
            <option value="DOMAIN_DNS">Domain &amp; SSL Verifications</option>
            <option value="SYSTEM_BACKUP">System Snapshots</option>
            <option value="SUSPENSION">Company Suspensions</option>
          </select>

          {/* Date Filter */}
          <select
            className="sa-select"
            value={dateFilter}
            onChange={(e) => setDateFilter(e.target.value)}
          >
            <option value="ALL">All Time</option>
            <option value="TODAY">Today (Last 24 Hours)</option>
            <option value="WEEK">Past 7 Days</option>
            <option value="MONTH">Past 30 Days</option>
          </select>
        </div>
      </div>

      {/* Audit Logs Table & Timeline */}
      <SectionCard padded={false}>
        <div className="sa-table-wrap">
          <table className="sa-table sa-table-clickable">
            <thead>
              <tr>
                <th>Timestamp</th>
                <th>Administrator (Actor)</th>
                <th>Action Category</th>
                <th>Target Resource</th>
                <th>IP Address &amp; Location</th>
                <th>Device / Client</th>
                <th className="sa-text-right">Details</th>
              </tr>
            </thead>
            <tbody>
              {paginatedLogs.length === 0 ? (
                <tr>
                  <td colSpan={7}>
                    <EmptyState
                      title="No audit events found"
                      description="No records match your search filter."
                    />
                  </td>
                </tr>
              ) : (
                paginatedLogs.map((log) => (
                  <tr
                    key={log.id}
                    onClick={() => setSelectedLog(log)}
                    title="Click to view full event JSON"
                  >
                    <td>
                      <span className="sa-text-mono">{log.timestamp}</span>
                    </td>
                    <td>
                      <div className="sa-table-primary">
                        <strong>{log.actor}</strong>
                        <span className="sa-text-muted">{log.actorEmail}</span>
                      </div>
                    </td>
                    <td>
                      <span className={`sa-badge sa-badge-${log.actionTone}`}>
                        {log.actionBadge}
                      </span>
                    </td>
                    <td>
                      <strong>{log.target}</strong>
                    </td>
                    <td>
                      <code>{log.ipAddress}</code>
                    </td>
                    <td>
                      <span className="sa-text-muted">{log.device}</span>
                    </td>
                    <td className="sa-text-right" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        className="sa-btn sa-btn-ghost sa-btn-icon"
                        onClick={() => setSelectedLog(log)}
                        title="View Full Event Details"
                      >
                        <Eye size={16} />
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        <div className="sa-card-foot">
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={filteredLogs.length}
            onChange={(newPage) => setPage(newPage)}
          />
        </div>
      </SectionCard>

      {/* Event Details & JSON Payload Modal */}
      <Modal
        isOpen={Boolean(selectedLog)}
        onClose={() => setSelectedLog(null)}
        title={`Audit Event: ${selectedLog?.actionBadge}`}
        subtitle={`Event ID: ${selectedLog?.id} · Timestamp: ${selectedLog?.timestamp}`}
        maxWidth="640px"
      >
        {selectedLog ? (
          <div className="sa-audit-detail">
            <div className="sa-detail-badges">
              <span className={`sa-badge sa-badge-${selectedLog.actionTone}`}>
                {selectedLog.action}
              </span>
              <span className="sa-badge sa-badge-neutral">{selectedLog.role}</span>
              <span className="sa-badge sa-badge-success">SHA-256 Verified</span>
            </div>

            <div className="sa-info-grid">
              <div className="sa-info-item">
                <span>Actor</span>
                <strong>{selectedLog.actor} ({selectedLog.actorEmail})</strong>
              </div>
              <div className="sa-info-item">
                <span>Target Entity</span>
                <strong>{selectedLog.target}</strong>
              </div>
              <div className="sa-info-item">
                <span>Source IP</span>
                <code>{selectedLog.ipAddress}</code>
              </div>
              <div className="sa-info-item">
                <span>User Agent</span>
                <span>{selectedLog.device}</span>
              </div>
            </div>

            <div className="sa-audit-desc-box">
              <span>Action Summary:</span>
              <p>{selectedLog.details}</p>
            </div>

            {/* JSON Code Box */}
            <div className="sa-json-viewer">
              <div className="sa-json-bar">
                <span>JSON Event Payload</span>
                <button
                  type="button"
                  className="sa-btn sa-btn-ghost sa-btn-sm"
                  onClick={handleCopyJson}
                >
                  <Copy size={13} /> Copy Payload
                </button>
              </div>
              <pre className="sa-code-pre">
                {JSON.stringify(
                  {
                    event_id: selectedLog.id,
                    timestamp: selectedLog.timestamp,
                    actor: {
                      name: selectedLog.actor,
                      email: selectedLog.actorEmail,
                      role: selectedLog.role,
                    },
                    action: selectedLog.action,
                    category: selectedLog.actionBadge,
                    target: selectedLog.target,
                    client: {
                      ip: selectedLog.ipAddress,
                      user_agent: selectedLog.device,
                    },
                    details: selectedLog.details,
                    integrity: {
                      hash: 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
                      verified: true,
                    },
                  },
                  null,
                  2,
                )}
              </pre>
            </div>
          </div>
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

export default AuditLogs;
