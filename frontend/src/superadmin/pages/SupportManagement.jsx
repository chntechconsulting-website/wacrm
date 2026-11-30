import React, { useMemo, useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Clock,
  Headphones,
  KeyRound,
  Lock,
  Mail,
  MessageSquare,
  Plus,
  RefreshCw,
  Search,
  Send,
  ShieldCheck,
  UserCheck,
  X,
  Zap,
} from 'lucide-react';
import { supportTicketsList } from '../mockData';
import {
  DemoToast,
  EmptyState,
  Modal,
  Pagination,
  SectionCard,
  StatCard,
  StatusBadge,
} from '../components/UI';

const PAGE_SIZE = 5;

const SupportManagement = () => {
  const [tickets, setTickets] = useState(supportTicketsList);
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [priorityFilter, setPriorityFilter] = useState('ALL');
  const [page, setPage] = useState(1);

  // Detail Modal
  const [selectedTicket, setSelectedTicket] = useState(null);
  const [replyText, setReplyText] = useState('');
  const [supportAccessGranted, setSupportAccessGranted] = useState(false);

  // Toast
  const [toastMessage, setToastMessage] = useState('');
  const [toastVisible, setToastVisible] = useState(false);

  const triggerToast = (msg) => {
    setToastMessage(msg);
    setToastVisible(true);
  };

  // Filter tickets
  const filteredTickets = useMemo(() => {
    return tickets.filter((t) => {
      const matchSearch =
        search === '' ||
        t.ticketNumber.toLowerCase().includes(search.toLowerCase()) ||
        t.companyName.toLowerCase().includes(search.toLowerCase()) ||
        t.subject.toLowerCase().includes(search.toLowerCase()) ||
        t.requesterName.toLowerCase().includes(search.toLowerCase());

      const matchStatus =
        statusFilter === 'ALL' || t.status.toLowerCase() === statusFilter.toLowerCase();

      const matchPriority =
        priorityFilter === 'ALL' || t.priority.toLowerCase() === priorityFilter.toLowerCase();

      return matchSearch && matchStatus && matchPriority;
    });
  }, [tickets, search, statusFilter, priorityFilter]);

  const totalPages = Math.ceil(filteredTickets.length / PAGE_SIZE);
  const paginatedTickets = useMemo(() => {
    const start = (page - 1) * PAGE_SIZE;
    return filteredTickets.slice(start, start + PAGE_SIZE);
  }, [filteredTickets, page]);

  const handleSendReply = (e) => {
    e.preventDefault();
    if (!replyText.trim()) return;
    triggerToast(`Demo: Official reply sent to ${selectedTicket.requesterEmail}.`);
    setReplyText('');
  };

  const handleToggleSupportAccess = () => {
    const nextState = !supportAccessGranted;
    setSupportAccessGranted(nextState);
    triggerToast(
      `Demo: 24-hour diagnostic support access ${nextState ? 'GRANTED' : 'REVOKED'} for ${selectedTicket.companyName}.`,
    );
  };

  return (
    <div className="sa-page">
      {/* Intro */}
      <div className="sa-page-intro">
        <div>
          <h2>Support &amp; Customer Incident Queue</h2>
          <p>
            Handle platform escalation tickets, diagnostic workspace access, and technical SLAs across all tenants.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => triggerToast('Ticket queue updated (Demo).')}
          >
            <RefreshCw size={15} /> Refresh Queue
          </button>
        </div>
      </div>

      {/* KPI Overview Cards */}
      <div className="sa-stats-grid">
        <StatCard
          label="Open Escalation Tickets"
          value="8"
          hint="Requires platform team action"
          icon={Headphones}
          tone="indigo"
        />
        <StatCard
          label="Critical Priority"
          value="1"
          hint="Within 1-hour SLA target"
          icon={AlertCircle}
          tone="rose"
        />
        <StatCard
          label="Average Resolution Time"
          value="18 mins"
          hint="First response time"
          icon={Clock}
          tone="emerald"
        />
        <StatCard
          label="Tenant CSAT Rating"
          value="4.9 / 5.0"
          hint="Past 90 days customer reviews"
          icon={CheckCircle2}
          tone="blue"
        />
      </div>

      {/* Filter and Search Bar */}
      <div className="sa-filter-bar">
        <div className="sa-search-wrap">
          <Search size={16} className="sa-search-icon" />
          <input
            type="text"
            className="sa-search-input"
            placeholder="Search ticket #, tenant, subject, or submitter…"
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
          {/* Status Tabs */}
          <div className="sa-tab-pills">
            {['ALL', 'Open', 'In Progress', 'Waiting on Customer', 'Resolved'].map((st) => (
              <button
                key={st}
                type="button"
                className={`sa-tab-pill ${statusFilter === st ? 'is-active' : ''}`}
                onClick={() => {
                  setStatusFilter(st);
                  setPage(1);
                }}
              >
                {st === 'ALL' ? 'All Tickets' : st}
              </button>
            ))}
          </div>

          {/* Priority Filter */}
          <select
            className="sa-select"
            value={priorityFilter}
            onChange={(e) => {
              setPriorityFilter(e.target.value);
              setPage(1);
            }}
          >
            <option value="ALL">All Priorities</option>
            <option value="Urgent">Urgent</option>
            <option value="High">High</option>
            <option value="Medium">Medium</option>
            <option value="Low">Low</option>
          </select>
        </div>
      </div>

      {/* Ticket Table */}
      <SectionCard padded={false}>
        <div className="sa-table-wrap">
          <table className="sa-table sa-table-clickable">
            <thead>
              <tr>
                <th>Ticket ID</th>
                <th>Company</th>
                <th>Subject &amp; Requester</th>
                <th>Category</th>
                <th>Priority</th>
                <th>SLA Timer</th>
                <th>Status</th>
                <th className="sa-text-right">Action</th>
              </tr>
            </thead>
            <tbody>
              {paginatedTickets.length === 0 ? (
                <tr>
                  <td colSpan={8}>
                    <EmptyState
                      title="No support tickets match filters"
                      description="Clear search or reset status filter."
                    />
                  </td>
                </tr>
              ) : (
                paginatedTickets.map((tkt) => (
                  <tr
                    key={tkt.id}
                    onClick={() => {
                      setSelectedTicket(tkt);
                      setSupportAccessGranted(false);
                    }}
                    title="Click to view ticket conversation"
                  >
                    <td>
                      <strong>{tkt.ticketNumber}</strong>
                    </td>
                    <td>
                      <span className="sa-table-primary">
                        <strong>{tkt.companyName}</strong>
                      </span>
                    </td>
                    <td>
                      <div className="sa-tkt-subject-cell">
                        <strong>{tkt.subject}</strong>
                        <small className="sa-text-muted">
                          By {tkt.requesterName} ({tkt.requesterEmail})
                        </small>
                      </div>
                    </td>
                    <td>
                      <span className="sa-badge sa-badge-neutral">{tkt.category}</span>
                    </td>
                    <td>
                      <span className={`sa-badge sa-badge-${tkt.priorityTone}`}>
                        {tkt.priority}
                      </span>
                    </td>
                    <td>
                      <span className="sa-sla-tag">
                        <Clock size={12} /> {tkt.slaRemaining}
                      </span>
                    </td>
                    <td>
                      <StatusBadge status={tkt.status} />
                    </td>
                    <td className="sa-text-right" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        className="sa-btn sa-btn-secondary sa-btn-sm"
                        onClick={() => {
                          setSelectedTicket(tkt);
                          setSupportAccessGranted(false);
                        }}
                      >
                        Open Ticket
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
            total={filteredTickets.length}
            onChange={(newPage) => setPage(newPage)}
          />
        </div>
      </SectionCard>

      {/* Ticket Conversation Detail Modal */}
      <Modal
        isOpen={Boolean(selectedTicket)}
        onClose={() => setSelectedTicket(null)}
        title={`${selectedTicket?.ticketNumber}: ${selectedTicket?.companyName}`}
        subtitle={`Requester: ${selectedTicket?.requesterName} (${selectedTicket?.requesterEmail})`}
        maxWidth="680px"
      >
        {selectedTicket ? (
          <div className="sa-tkt-detail-wrap">
            {/* Header Status & Access Grant Bar */}
            <div className="sa-tkt-meta-strip">
              <div className="sa-tkt-badges">
                <StatusBadge status={selectedTicket.status} />
                <span className={`sa-badge sa-badge-${selectedTicket.priorityTone}`}>
                  {selectedTicket.priority} Priority
                </span>
                <span className="sa-badge sa-badge-neutral">{selectedTicket.category}</span>
              </div>
              <div className="sa-support-access-toggle-row">
                <label className="sa-switch">
                  <input
                    type="checkbox"
                    checked={supportAccessGranted}
                    onChange={handleToggleSupportAccess}
                  />
                  <span className="sa-switch-slider" />
                </label>
                <span className="sa-access-label">
                  <KeyRound size={13} /> Grant 24h Diagnostic Access
                </span>
              </div>
            </div>

            {supportAccessGranted ? (
              <div className="sa-support-access-active-alert">
                <ShieldCheck size={16} />
                <div>
                  <strong>Temporary Super Admin Access Active</strong>
                  <p>
                    Session token valid for 24 hours. All read/write actions are recorded in immutable platform audit logs.
                  </p>
                </div>
              </div>
            ) : null}

            {/* Conversation Thread */}
            <div className="sa-tkt-thread">
              {/* Customer Initial Query */}
              <div className="sa-msg-bubble is-customer">
                <div className="sa-msg-head">
                  <strong>{selectedTicket.requesterName}</strong>
                  <span className="sa-msg-time">{selectedTicket.createdDate}</span>
                </div>
                <p>
                  <strong>Subject: {selectedTicket.subject}</strong>
                </p>
                <p>
                  Hello WA!CRM Support Team, we are currently experiencing issues with our setup. Please assist us in resolving this as it is impacting our sales operations.
                </p>
              </div>

              {/* Platform Super Admin Previous Response */}
              <div className="sa-msg-bubble is-agent">
                <div className="sa-msg-head">
                  <strong>Alex Morgan (Super Admin Support)</strong>
                  <span className="sa-msg-time">{selectedTicket.lastUpdate}</span>
                </div>
                <p>
                  Hello {selectedTicket.requesterName}, we have received your escalation and are reviewing the gateway telemetry and DNS configurations. We will update you shortly.
                </p>
              </div>
            </div>

            {/* Reply Box */}
            <form onSubmit={handleSendReply} className="sa-tkt-reply-form">
              <textarea
                rows={3}
                placeholder="Type your official support reply or diagnostic findings…"
                value={replyText}
                onChange={(e) => setReplyText(e.target.value)}
              />
              <div className="sa-reply-actions">
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary sa-btn-sm"
                  onClick={() => triggerToast(`Demo: Ticket ${selectedTicket.ticketNumber} marked as Resolved.`)}
                >
                  <CheckCircle2 size={14} /> Mark as Resolved
                </button>
                <button type="submit" className="sa-btn sa-btn-primary sa-btn-sm">
                  <Send size={14} /> Send Reply (Demo)
                </button>
              </div>
            </form>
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

export default SupportManagement;
