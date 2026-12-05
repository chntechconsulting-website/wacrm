import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  Eye,
  Headphones,
  KeyRound,
  Plus,
  RefreshCw,
  Search,
  Send,
  ShieldCheck,
  X,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import { formatDateTime, statusTone } from '../format';
import {
  EmptyState,
  ErrorBanner,
  Modal,
  PageLoader,
  Pagination,
  SectionCard,
  StatCard,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';

const PAGE_SIZE = 8;
const STATUSES = ['OPEN', 'IN_PROGRESS', 'WAITING_CUSTOMER', 'RESOLVED', 'CLOSED'];
const PRIORITIES = ['LOW', 'MEDIUM', 'HIGH', 'URGENT'];
const ACCESS_SCOPES = ['READ_ONLY', 'READ_WRITE'];

const EMPTY_TICKET = {
  company_id: '',
  subject: '',
  description: '',
  requester_name: '',
  requester_email: '',
  category: '',
  priority: 'MEDIUM',
  assigned_to: '',
};

const EMPTY_ACCESS = {
  reason: '',
  hours: 1,
  scope: 'READ_ONLY',
};

const SupportManagement = () => {
  const [tickets, setTickets] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [priorityFilter, setPriorityFilter] = useState('ALL');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const [metrics, setMetrics] = useState(null);
  const [companies, setCompanies] = useState([]);

  const [selected, setSelected] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');
  const [replyText, setReplyText] = useState('');
  const [statusForm, setStatusForm] = useState('OPEN');
  const [actionBusy, setActionBusy] = useState('');

  const [accessForm, setAccessForm] = useState(EMPTY_ACCESS);
  const [accessError, setAccessError] = useState('');
  const [diagnostics, setDiagnostics] = useState(null);
  const [diagnosticsError, setDiagnosticsError] = useState('');
  const [diagnosticsLoading, setDiagnosticsLoading] = useState(false);

  const [createOpen, setCreateOpen] = useState(false);
  const [createForm, setCreateForm] = useState(EMPTY_TICKET);
  const [createError, setCreateError] = useState('');
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    setPage(1);
  }, [debouncedSearch, statusFilter, priorityFilter]);

  const loadMetrics = useCallback(async () => {
    try {
      const response = await platformApi.support.metrics();
      setMetrics(response.data || null);
    } catch {
      setMetrics(null);
    }
  }, []);

  const loadCompanies = useCallback(async () => {
    try {
      const response = await platformApi.companies.list({ page_size: 100 });
      setCompanies(response.data?.items || []);
    } catch {
      setCompanies([]);
    }
  }, []);

  const loadTickets = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = { page, page_size: PAGE_SIZE };
      if (debouncedSearch) params.search = debouncedSearch;
      if (statusFilter !== 'ALL') params.status = statusFilter;
      if (priorityFilter !== 'ALL') params.priority = priorityFilter;
      const response = await platformApi.support.requests.list(params);
      setTickets(response.data?.items || []);
      setTotal(response.data?.total || 0);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load support tickets.'));
      setTickets([]);
      setTotal(0);
    } finally {
      setLoading(false);
    }
  }, [page, debouncedSearch, statusFilter, priorityFilter]);

  useEffect(() => {
    loadTickets();
  }, [loadTickets]);

  useEffect(() => {
    loadMetrics();
    loadCompanies();
  }, [loadMetrics, loadCompanies]);

  const refreshSelected = useCallback(async (requestId) => {
    const response = await platformApi.support.requests.get(requestId);
    setSelected(response.data);
    return response.data;
  }, []);

  const openTicket = async (ticket) => {
    setSelected(ticket);
    setDetailError('');
    setReplyText('');
    setStatusForm(ticket.status || 'OPEN');
    setAccessForm(EMPTY_ACCESS);
    setAccessError('');
    setDiagnostics(null);
    setDiagnosticsError('');
    setDetailLoading(true);
    try {
      const response = await platformApi.support.requests.get(ticket.id);
      setSelected(response.data);
      setStatusForm(response.data?.status || 'OPEN');
    } catch (err) {
      setDetailError(getErrorMessage(err, 'Could not load the ticket.'));
    } finally {
      setDetailLoading(false);
    }
  };

  const closeTicket = () => {
    setSelected(null);
    setReplyText('');
    setAccessForm(EMPTY_ACCESS);
    setAccessError('');
    setDiagnostics(null);
    setDiagnosticsError('');
    setDetailError('');
  };

  const handleSendReply = async (event) => {
    event.preventDefault();
    if (!selected || !replyText.trim()) return;
    setActionBusy('reply');
    setDetailError('');
    try {
      const response = await platformApi.support.requests.message(selected.id, {
        body: replyText.trim(),
        author_type: 'SUPERADMIN',
      });
      setSelected(response.data);
      setReplyText('');
      setSuccess(`Reply added to ${response.data.ticket_number}.`);
      loadTickets();
      loadMetrics();
    } catch (err) {
      setDetailError(getErrorMessage(err, 'Could not send the reply.'));
    } finally {
      setActionBusy('');
    }
  };

  const handleUpdateStatus = async (nextStatus) => {
    if (!selected || !nextStatus || nextStatus === selected.status) return;
    setActionBusy('status');
    setDetailError('');
    try {
      const response = await platformApi.support.requests.update(selected.id, {
        status: nextStatus,
      });
      setSelected(response.data);
      setStatusForm(response.data.status);
      setSuccess(
        `${response.data.ticket_number} is now ${response.data.status.replace(/_/g, ' ')}.`,
      );
      loadTickets();
      loadMetrics();
    } catch (err) {
      setDetailError(getErrorMessage(err, 'Could not update the ticket status.'));
    } finally {
      setActionBusy('');
    }
  };

  const handleGrantAccess = async (event) => {
    event.preventDefault();
    if (!selected) return;
    if (!accessForm.reason.trim()) {
      setAccessError('A reason is required before granting diagnostic access.');
      return;
    }
    setActionBusy('access');
    setAccessError('');
    try {
      await platformApi.support.requests.grantAccess(selected.id, {
        reason: accessForm.reason.trim(),
        hours: Number(accessForm.hours) || 1,
        scope: accessForm.scope,
      });
      await refreshSelected(selected.id);
      setAccessForm(EMPTY_ACCESS);
      setSuccess(
        `Diagnostic access granted for ${selected.company_name || 'the company'}.`,
      );
      loadMetrics();
    } catch (err) {
      setAccessError(getErrorMessage(err, 'Could not grant diagnostic access.'));
    } finally {
      setActionBusy('');
    }
  };

  const handleRevokeAccess = async (grant) => {
    const reason = window.prompt(
      `Revoke diagnostic access for ${grant.company_name || 'this company'}? Optional reason:`,
    );
    if (reason === null) return;
    setActionBusy(`revoke-${grant.id}`);
    try {
      await platformApi.support.access.revoke(grant.id, reason.trim() || null);
      await refreshSelected(selected.id);
      setDiagnostics(null);
      setSuccess('Diagnostic access revoked.');
      loadMetrics();
    } catch (err) {
      setAccessError(getErrorMessage(err, 'Could not revoke diagnostic access.'));
    } finally {
      setActionBusy('');
    }
  };

  const handleLoadDiagnostics = async () => {
    if (!selected) return;
    setDiagnosticsLoading(true);
    setDiagnosticsError('');
    try {
      const response = await platformApi.support.diagnostics(selected.company_id);
      setDiagnostics(response.data);
    } catch (err) {
      setDiagnosticsError(
        getErrorMessage(err, 'Could not load company diagnostics.'),
      );
    } finally {
      setDiagnosticsLoading(false);
    }
  };

  const openCreate = () => {
    setCreateForm({
      ...EMPTY_TICKET,
      company_id: companies[0] ? String(companies[0].id) : '',
    });
    setCreateError('');
    setCreateOpen(true);
  };

  const handleCreate = async (event) => {
    event.preventDefault();
    setCreating(true);
    setCreateError('');
    try {
      const response = await platformApi.support.requests.create({
        company_id: Number(createForm.company_id),
        subject: createForm.subject.trim(),
        description: createForm.description.trim(),
        requester_name: createForm.requester_name.trim() || null,
        requester_email: createForm.requester_email.trim() || null,
        category: createForm.category.trim() || null,
        priority: createForm.priority,
        assigned_to: createForm.assigned_to.trim() || null,
      });
      setCreateOpen(false);
      setSuccess(`Ticket ${response.data.ticket_number} created.`);
      loadTickets();
      loadMetrics();
    } catch (err) {
      setCreateError(getErrorMessage(err, 'Could not create the ticket.'));
    } finally {
      setCreating(false);
    }
  };

  const usage = diagnostics?.usage;
  const activeGrants = (selected?.access_grants || []).filter(
    (grant) => grant.status === 'ACTIVE',
  );

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Support &amp; Customer Incident Queue</h2>
          <p>
            Handle platform escalation tickets, conversations, and time-limited
            diagnostic access across all tenant companies.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => {
              loadTickets();
              loadMetrics();
            }}
            disabled={loading}
          >
            <RefreshCw size={15} className={loading ? 'sa-spin' : ''} /> Refresh
            Queue
          </button>
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={openCreate}
            disabled={companies.length === 0}
          >
            <Plus size={16} /> New Ticket
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={loadTickets} />
      <SuccessBanner message={success} />

      <div className="sa-stats-grid">
        <StatCard
          label="Open Tickets"
          value={metrics?.by_status?.OPEN || 0}
          hint={`${metrics?.total || 0} total tickets in the queue`}
          icon={Headphones}
          tone="indigo"
        />
        <StatCard
          label="In Progress"
          value={metrics?.by_status?.IN_PROGRESS || 0}
          hint={`${metrics?.by_status?.WAITING_CUSTOMER || 0} waiting on the customer`}
          icon={Activity}
          tone="emerald"
        />
        <StatCard
          label="Urgent Priority"
          value={metrics?.by_priority?.URGENT || 0}
          hint={`${metrics?.by_priority?.HIGH || 0} high-priority tickets`}
          icon={AlertCircle}
          tone="rose"
        />
        <StatCard
          label="Active Support Access"
          value={metrics?.active_support_access || 0}
          hint="Time-limited diagnostic grants in force"
          icon={KeyRound}
          tone="amber"
        />
      </div>

      <div className="sa-filter-bar">
        <div className="sa-search-wrap">
          <Search size={16} className="sa-search-icon" />
          <input
            type="text"
            className="sa-search-input"
            placeholder="Search ticket #, subject, requester, or description…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
          {search ? (
            <button
              type="button"
              className="sa-search-clear"
              onClick={() => setSearch('')}
              aria-label="Clear search"
            >
              <X size={14} />
            </button>
          ) : null}
        </div>

        <div className="sa-filter-group">
          <div className="sa-tab-pills">
            {['ALL', ...STATUSES].map((status) => (
              <button
                key={status}
                type="button"
                className={`sa-tab-pill ${statusFilter === status ? 'is-active' : ''}`}
                onClick={() => setStatusFilter(status)}
              >
                {status === 'ALL'
                  ? 'All Tickets'
                  : status.replace(/_/g, ' ')}
              </button>
            ))}
          </div>

          <select
            className="sa-select"
            value={priorityFilter}
            onChange={(event) => setPriorityFilter(event.target.value)}
          >
            <option value="ALL">All Priorities</option>
            {PRIORITIES.map((priority) => (
              <option key={priority} value={priority}>
                {priority}
              </option>
            ))}
          </select>
        </div>
      </div>

      <SectionCard padded={false}>
        {loading ? (
          <PageLoader label="Loading support tickets…" />
        ) : (
          <>
            <div className="sa-table-wrap">
              <table className="sa-table sa-table-clickable">
                <thead>
                  <tr>
                    <th>Ticket ID</th>
                    <th>Company</th>
                    <th>Subject &amp; Requester</th>
                    <th>Category</th>
                    <th>Priority</th>
                    <th>Messages</th>
                    <th>Status</th>
                    <th className="sa-text-right">Action</th>
                  </tr>
                </thead>
                <tbody>
                  {tickets.length === 0 ? (
                    <tr>
                      <td colSpan={8}>
                        <EmptyState
                          title="No support tickets found"
                          description="Create a ticket or clear the current filters."
                          action={
                            <button
                              type="button"
                              className="sa-btn sa-btn-secondary sa-btn-sm"
                              onClick={openCreate}
                              disabled={companies.length === 0}
                            >
                              New Ticket
                            </button>
                          }
                        />
                      </td>
                    </tr>
                  ) : (
                    tickets.map((ticket) => (
                      <tr
                        key={ticket.id}
                        onClick={() => openTicket(ticket)}
                        title="Click to open the ticket conversation"
                      >
                        <td>
                          <strong>{ticket.ticket_number}</strong>
                        </td>
                        <td>
                          <span className="sa-table-primary">
                            <strong>{ticket.company_name || '—'}</strong>
                            <span className="sa-text-muted">
                              {ticket.company_tenant_id || ''}
                            </span>
                          </span>
                        </td>
                        <td>
                          <div className="sa-tkt-subject-cell">
                            <strong>{ticket.subject}</strong>
                            <small className="sa-text-muted">
                              By {ticket.requester_name || 'Unknown'}
                              {ticket.requester_email
                                ? ` (${ticket.requester_email})`
                                : ''}
                            </small>
                          </div>
                        </td>
                        <td>
                          <span className="sa-badge sa-badge-neutral">
                            {ticket.category || 'Uncategorised'}
                          </span>
                        </td>
                        <td>
                          <span
                            className={`sa-badge sa-badge-${statusTone(ticket.priority)}`}
                          >
                            {ticket.priority}
                          </span>
                        </td>
                        <td>{ticket.message_count || 0}</td>
                        <td>
                          <StatusBadge status={ticket.status} />
                        </td>
                        <td
                          className="sa-text-right"
                          onClick={(event) => event.stopPropagation()}
                        >
                          <button
                            type="button"
                            className="sa-btn sa-btn-secondary sa-btn-sm"
                            onClick={() => openTicket(ticket)}
                          >
                            <Eye size={14} /> Open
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
                total={total}
                onChange={setPage}
              />
            </div>
          </>
        )}
      </SectionCard>

      <Modal
        isOpen={Boolean(selected)}
        onClose={closeTicket}
        title={
          selected
            ? `${selected.ticket_number}: ${selected.company_name || 'Support ticket'}`
            : 'Support Ticket'
        }
        subtitle={
          selected
            ? `Requester: ${selected.requester_name || 'Unknown'}${
                selected.requester_email ? ` (${selected.requester_email})` : ''
              }`
            : undefined
        }
        maxWidth="760px"
      >
        {selected ? (
          <div className="sa-tkt-detail-wrap">
            <div className="sa-tkt-meta-strip">
              <div className="sa-tkt-badges">
                <StatusBadge status={selected.status} />
                <span
                  className={`sa-badge sa-badge-${statusTone(selected.priority)}`}
                >
                  {selected.priority} Priority
                </span>
                <span className="sa-badge sa-badge-neutral">
                  {selected.category || 'Uncategorised'}
                </span>
                <span className="sa-badge sa-badge-indigo">
                  {selected.message_count || 0} messages
                </span>
              </div>
              <div className="sa-filter-group">
                <select
                  className="sa-select"
                  value={statusForm}
                  onChange={(event) => setStatusForm(event.target.value)}
                >
                  {STATUSES.map((status) => (
                    <option key={status} value={status}>
                      {status.replace(/_/g, ' ')}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary sa-btn-sm"
                  onClick={() => handleUpdateStatus(statusForm)}
                  disabled={
                    actionBusy === 'status' || statusForm === selected.status
                  }
                >
                  Update Status
                </button>
              </div>
            </div>

            <ErrorBanner message={detailError} />

            <div className="sa-audit-desc-box">
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: '12px',
                }}
              >
                <span>
                  <KeyRound size={13} /> Diagnostic Access
                </span>
                {selected.active_access ? (
                  <span className="sa-badge sa-badge-success">
                    <ShieldCheck size={13} /> Active
                  </span>
                ) : (
                  <span className="sa-badge sa-badge-neutral">Not granted</span>
                )}
              </div>

              <form onSubmit={handleGrantAccess} className="sa-form">
                <div className="sa-form-row">
                  <div className="sa-field">
                    <label>Reason *</label>
                    <input
                      type="text"
                      value={accessForm.reason}
                      onChange={(event) =>
                        setAccessForm({
                          ...accessForm,
                          reason: event.target.value,
                        })
                      }
                      placeholder="Why is platform diagnostic access required?"
                    />
                  </div>
                  <div className="sa-field">
                    <label>Hours</label>
                    <input
                      type="number"
                      min="1"
                      max="168"
                      value={accessForm.hours}
                      onChange={(event) =>
                        setAccessForm({
                          ...accessForm,
                          hours: event.target.value,
                        })
                      }
                    />
                  </div>
                  <div className="sa-field">
                    <label>Scope</label>
                    <select
                      value={accessForm.scope}
                      onChange={(event) =>
                        setAccessForm({
                          ...accessForm,
                          scope: event.target.value,
                        })
                      }
                    >
                      {ACCESS_SCOPES.map((scope) => (
                        <option key={scope} value={scope}>
                          {scope.replace(/_/g, ' ')}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                <ErrorBanner message={accessError} />

                <div className="sa-reply-actions">
                  <button
                    type="submit"
                    className="sa-btn sa-btn-secondary sa-btn-sm"
                    disabled={actionBusy === 'access'}
                  >
                    <KeyRound size={14} />
                    {actionBusy === 'access' ? 'Granting…' : 'Grant Access'}
                  </button>
                  {selected.active_access ? (
                    <button
                      type="button"
                      className="sa-btn sa-btn-secondary sa-btn-sm"
                      onClick={handleLoadDiagnostics}
                      disabled={diagnosticsLoading}
                    >
                      <Activity size={14} />
                      {diagnosticsLoading
                        ? 'Loading Diagnostics…'
                        : 'Load Company Diagnostics'}
                    </button>
                  ) : (
                    <small className="sa-text-muted">
                      Diagnostics require an active access grant.
                    </small>
                  )}
                </div>
              </form>

              <ErrorBanner message={diagnosticsError} />

              {usage ? (
                <div className="sa-info-grid">
                  <div className="sa-info-item">
                    <span>Company Status</span>
                    <StatusBadge status={diagnostics?.status} />
                  </div>
                  <div className="sa-info-item">
                    <span>Plan</span>
                    <strong>{usage.plan_name || 'No plan'}</strong>
                  </div>
                  <div className="sa-info-item">
                    <span>Users</span>
                    <strong>
                      {usage.users?.used ?? 0}
                      {usage.users?.limit != null
                        ? ` / ${usage.users.limit}`
                        : ' (unlimited)'}
                    </strong>
                  </div>
                  <div className="sa-info-item">
                    <span>Leads</span>
                    <strong>
                      {usage.leads?.used ?? 0}
                      {usage.leads?.limit != null
                        ? ` / ${usage.leads.limit}`
                        : ' (unlimited)'}
                    </strong>
                  </div>
                  <div className="sa-info-item">
                    <span>Storage</span>
                    <strong>{usage.storage?.used_human || '0 B'}</strong>
                  </div>
                  <div className="sa-info-item">
                    <span>Storage Files</span>
                    <strong>{usage.storage?.files ?? 0}</strong>
                  </div>
                </div>
              ) : null}

              {selected.access_grants?.length ? (
                <div className="sa-table-wrap">
                  <table className="sa-table">
                    <thead>
                      <tr>
                        <th>Granted To</th>
                        <th>Scope</th>
                        <th>Status</th>
                        <th>Expires</th>
                        <th className="sa-text-right">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selected.access_grants.map((grant) => (
                        <tr key={grant.id}>
                          <td>
                            <strong>{grant.superadmin_username || '—'}</strong>
                            <span className="sa-text-muted">{grant.reason}</span>
                          </td>
                          <td>{grant.scope?.replace(/_/g, ' ')}</td>
                          <td>
                            <StatusBadge status={grant.status} />
                          </td>
                          <td>{formatDateTime(grant.expires_at)}</td>
                          <td className="sa-text-right">
                            {grant.status === 'ACTIVE' ? (
                              <button
                                type="button"
                                className="sa-btn sa-btn-danger-soft sa-btn-sm"
                                onClick={() => handleRevokeAccess(grant)}
                                disabled={actionBusy === `revoke-${grant.id}`}
                              >
                                Revoke
                              </button>
                            ) : null}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}
            </div>

            <div className="sa-tkt-thread">
              <div className="sa-msg-bubble is-customer">
                <div className="sa-msg-head">
                  <strong>{selected.requester_name || 'Requester'}</strong>
                  <span className="sa-msg-time">
                    {formatDateTime(selected.created_at)}
                  </span>
                </div>
                <p>
                  <strong>Subject: {selected.subject}</strong>
                </p>
                <p>{selected.description}</p>
              </div>

              {(selected.messages || []).map((message) => (
                <div
                  key={message.id}
                  className={`sa-msg-bubble ${
                    message.author_type === 'COMPANY' ? 'is-customer' : 'is-agent'
                  }`}
                >
                  <div className="sa-msg-head">
                    <strong>{message.author_name || message.author_type}</strong>
                    <span className="sa-msg-time">
                      {formatDateTime(message.created_at)}
                    </span>
                  </div>
                  <p>{message.body}</p>
                </div>
              ))}
            </div>

            {selected.status === 'CLOSED' ? (
              <p className="sa-text-muted">
                This ticket is closed and cannot receive new messages. Change its
                status to reply.
              </p>
            ) : (
              <form onSubmit={handleSendReply} className="sa-tkt-reply-form">
                <textarea
                  rows={3}
                  placeholder="Type your official support reply or diagnostic findings…"
                  value={replyText}
                  onChange={(event) => setReplyText(event.target.value)}
                />
                <div className="sa-reply-actions">
                  <button
                    type="button"
                    className="sa-btn sa-btn-secondary sa-btn-sm"
                    onClick={() => handleUpdateStatus('RESOLVED')}
                    disabled={
                      actionBusy === 'status' || selected.status === 'RESOLVED'
                    }
                  >
                    <CheckCircle2 size={14} /> Mark as Resolved
                  </button>
                  <button
                    type="submit"
                    className="sa-btn sa-btn-primary sa-btn-sm"
                    disabled={actionBusy === 'reply' || !replyText.trim()}
                  >
                    <Send size={14} />
                    {actionBusy === 'reply' ? 'Sending…' : 'Send Reply'}
                  </button>
                </div>
              </form>
            )}

            {detailLoading ? (
              <p className="sa-text-muted">Refreshing ticket details…</p>
            ) : null}
          </div>
        ) : null}
      </Modal>

      <Modal
        isOpen={createOpen}
        onClose={() => setCreateOpen(false)}
        title="Create Support Ticket"
        subtitle="Tickets are linked to a platform company and recorded in the audit trail."
        maxWidth="680px"
      >
        <form onSubmit={handleCreate} className="sa-form">
          <div className="sa-field">
            <label>Company *</label>
            <select
              required
              value={createForm.company_id}
              onChange={(event) =>
                setCreateForm({
                  ...createForm,
                  company_id: event.target.value,
                })
              }
            >
              <option value="">Select a company</option>
              {companies.map((company) => (
                <option key={company.id} value={company.id}>
                  {company.name}
                </option>
              ))}
            </select>
          </div>

          <div className="sa-field">
            <label>Subject *</label>
            <input
              type="text"
              required
              value={createForm.subject}
              onChange={(event) =>
                setCreateForm({ ...createForm, subject: event.target.value })
              }
              placeholder="Short summary of the issue"
            />
          </div>

          <div className="sa-field">
            <label>Description *</label>
            <textarea
              rows={4}
              required
              value={createForm.description}
              onChange={(event) =>
                setCreateForm({
                  ...createForm,
                  description: event.target.value,
                })
              }
              placeholder="Describe the reported issue and its impact."
            />
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Requester Name</label>
              <input
                type="text"
                value={createForm.requester_name}
                onChange={(event) =>
                  setCreateForm({
                    ...createForm,
                    requester_name: event.target.value,
                  })
                }
              />
            </div>
            <div className="sa-field">
              <label>Requester Email</label>
              <input
                type="email"
                value={createForm.requester_email}
                onChange={(event) =>
                  setCreateForm({
                    ...createForm,
                    requester_email: event.target.value,
                  })
                }
              />
            </div>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Category</label>
              <input
                type="text"
                maxLength={50}
                value={createForm.category}
                onChange={(event) =>
                  setCreateForm({ ...createForm, category: event.target.value })
                }
                placeholder="e.g. Integration, Billing, Account"
              />
            </div>
            <div className="sa-field">
              <label>Priority</label>
              <select
                value={createForm.priority}
                onChange={(event) =>
                  setCreateForm({ ...createForm, priority: event.target.value })
                }
              >
                {PRIORITIES.map((priority) => (
                  <option key={priority} value={priority}>
                    {priority}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="sa-field">
            <label>Assigned To</label>
            <input
              type="text"
              maxLength={100}
              value={createForm.assigned_to}
              onChange={(event) =>
                setCreateForm({ ...createForm, assigned_to: event.target.value })
              }
              placeholder="Super Admin username (optional)"
            />
          </div>

          <ErrorBanner message={createError} />

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setCreateOpen(false)}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="sa-btn sa-btn-primary"
              disabled={creating}
            >
              {creating ? 'Creating…' : 'Create Ticket'}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
};

export default SupportManagement;
