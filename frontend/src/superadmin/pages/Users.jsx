import React, { useCallback, useEffect, useState } from 'react';
import {
  Copy,
  Eye,
  KeyRound,
  Lock,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Unlock,
  X,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import { formatDateTime, initials } from '../format';
import {
  EmptyState,
  ErrorBanner,
  InlineLoader,
  Modal,
  PageLoader,
  Pagination,
  SectionCard,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';

const PAGE_SIZE = 10;

const EMPTY_FORM = {
  username: '',
  email: '',
  full_name: '',
  password: '',
  must_change_password: true,
};

const userStatus = (user) => {
  if (user.is_locked) return 'LOCKED';
  return user.is_active ? 'ACTIVE' : 'INACTIVE';
};

const Users = () => {
  const [users, setUsers] = useState([]);
  const [total, setTotal] = useState(0);
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [activeOnly, setActiveOnly] = useState(false);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const [selectedUser, setSelectedUser] = useState(null);
  const [sessions, setSessions] = useState([]);
  const [sessionsLoading, setSessionsLoading] = useState(false);
  const [sessionsError, setSessionsError] = useState('');

  const [createOpen, setCreateOpen] = useState(false);
  const [createForm, setCreateForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState('');
  const [credential, setCredential] = useState(null);
  const [actionBusy, setActionBusy] = useState('');

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    setPage(1);
  }, [debouncedSearch, activeOnly]);

  const loadUsers = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = { page, page_size: PAGE_SIZE };
      if (debouncedSearch) params.search = debouncedSearch;
      if (activeOnly) params.active_only = true;
      const response = await platformApi.users.list(params);
      const data = response.data || {};
      setUsers(data.items || []);
      setTotal(data.total || 0);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load platform users.'));
      setUsers([]);
      setTotal(0);
    } finally {
      setLoading(false);
    }
  }, [page, debouncedSearch, activeOnly]);

  useEffect(() => {
    loadUsers();
  }, [loadUsers]);

  const loadSessions = useCallback(async (userId) => {
    setSessionsLoading(true);
    setSessionsError('');
    try {
      const response = await platformApi.users.sessions(userId);
      setSessions(response.data?.items || []);
    } catch (err) {
      setSessionsError(getErrorMessage(err, 'Could not load sessions.'));
      setSessions([]);
    } finally {
      setSessionsLoading(false);
    }
  }, []);

  const openUser = async (user) => {
    setSelectedUser(user);
    setSessions([]);
    await loadSessions(user.id);
  };

  const refreshSelected = (updated) => {
    setUsers((current) =>
      current.map((row) => (row.id === updated.id ? updated : row)),
    );
    setSelectedUser(updated);
  };

  const handleCreate = async (event) => {
    event.preventDefault();
    setSaving(true);
    setFormError('');
    try {
      const payload = {
        username: createForm.username.trim(),
        email: createForm.email.trim(),
        full_name: createForm.full_name.trim() || null,
        must_change_password: createForm.must_change_password,
      };
      if (createForm.password.trim()) {
        payload.password = createForm.password;
      }
      const response = await platformApi.users.create(payload);
      const created = response.data;
      setCreateOpen(false);
      setCreateForm(EMPTY_FORM);
      setSuccess(`Platform user "${created.username}" was created.`);
      if (created.initial_password) {
        setCredential({
          username: created.username,
          password: created.initial_password,
        });
      }
      loadUsers();
    } catch (err) {
      setFormError(getErrorMessage(err, 'Could not create the platform user.'));
    } finally {
      setSaving(false);
    }
  };

  const handleResetPassword = async (user) => {
    if (
      !window.confirm(
        `Reset the password for "${user.username}"? All of their sessions will be revoked.`,
      )
    ) {
      return;
    }
    setActionBusy(`reset-${user.id}`);
    setSuccess('');
    try {
      const response = await platformApi.users.resetPassword(user.id, {
        must_change_password: true,
      });
      setSuccess(`Password reset for "${user.username}".`);
      if (response.data?.initial_password) {
        setCredential({
          username: user.username,
          password: response.data.initial_password,
        });
      }
      await loadUsers();
    } catch (err) {
      setError(getErrorMessage(err, 'Could not reset the password.'));
    } finally {
      setActionBusy('');
    }
  };

  const handleUnlock = async (user) => {
    setActionBusy(`unlock-${user.id}`);
    try {
      const response = await platformApi.users.unlock(user.id);
      refreshSelected(response.data);
      setSuccess(`"${user.username}" is unlocked.`);
      loadUsers();
    } catch (err) {
      setError(getErrorMessage(err, 'Could not unlock the account.'));
    } finally {
      setActionBusy('');
    }
  };

  const handleToggleActive = async (user) => {
    const nextActive = !user.is_active;
    if (
      !window.confirm(
        `${nextActive ? 'Activate' : 'Deactivate'} "${user.username}"?`,
      )
    ) {
      return;
    }
    setActionBusy(`active-${user.id}`);
    try {
      const response = await platformApi.users.update(user.id, {
        is_active: nextActive,
      });
      refreshSelected(response.data);
      setSuccess(
        `"${user.username}" is now ${nextActive ? 'active' : 'inactive'}.`,
      );
      loadUsers();
    } catch (err) {
      setError(getErrorMessage(err, 'Could not update the account.'));
    } finally {
      setActionBusy('');
    }
  };

  const handleRevokeSessions = async (user) => {
    if (!window.confirm(`Revoke every active session for "${user.username}"?`)) {
      return;
    }
    setActionBusy(`sessions-${user.id}`);
    try {
      const response = await platformApi.users.revokeSessions(user.id);
      setSuccess(
        `Revoked ${response.data?.revoked_sessions ?? 0} session(s) for "${user.username}".`,
      );
      await loadSessions(user.id);
    } catch (err) {
      setSessionsError(getErrorMessage(err, 'Could not revoke sessions.'));
    } finally {
      setActionBusy('');
    }
  };

  const copyCredential = async () => {
    if (!credential) return;
    try {
      await navigator.clipboard.writeText(
        `Username: ${credential.username}\nPassword: ${credential.password}`,
      );
      setSuccess('Credential copied to the clipboard.');
    } catch {
      setError('The clipboard is unavailable in this browser.');
    }
  };

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Platform Users &amp; Console Access</h2>
          <p>
            Manage Super Admin identities, password resets, account locks, and
            active console sessions.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={loadUsers}
            disabled={loading}
          >
            <RefreshCw size={15} className={loading ? 'sa-spin' : ''} /> Refresh
            Directory
          </button>
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={() => {
              setCreateForm(EMPTY_FORM);
              setFormError('');
              setCreateOpen(true);
            }}
          >
            <Plus size={16} /> Add Platform User
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onRetry={loadUsers} />
      <SuccessBanner message={success} />

      <div className="sa-filter-bar">
        <div className="sa-search-wrap">
          <Search size={16} className="sa-search-icon" />
          <input
            type="text"
            className="sa-search-input"
            placeholder="Search by username, email, or full name…"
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
          <select
            className="sa-select"
            value={activeOnly ? 'ACTIVE' : 'ALL'}
            onChange={(event) => setActiveOnly(event.target.value === 'ACTIVE')}
          >
            <option value="ALL">All Accounts</option>
            <option value="ACTIVE">Active Only</option>
          </select>
        </div>
      </div>

      <SectionCard padded={false}>
        {loading ? (
          <PageLoader label="Loading platform users…" />
        ) : (
          <>
            <div className="sa-table-wrap">
              <table className="sa-table sa-table-clickable">
                <thead>
                  <tr>
                    <th>User &amp; Email</th>
                    <th>Username</th>
                    <th>2FA Security</th>
                    <th>Last Login</th>
                    <th>Created</th>
                    <th>Status</th>
                    <th className="sa-text-right">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {users.length === 0 ? (
                    <tr>
                      <td colSpan={7}>
                        <EmptyState
                          title="No platform users found"
                          description="No Super Admin account matches your filters."
                          action={
                            <button
                              type="button"
                              className="sa-btn sa-btn-secondary sa-btn-sm"
                              onClick={() => {
                                setSearch('');
                                setActiveOnly(false);
                              }}
                            >
                              Reset Filters
                            </button>
                          }
                        />
                      </td>
                    </tr>
                  ) : (
                    users.map((user) => (
                      <tr
                        key={user.id}
                        onClick={() => openUser(user)}
                        title="Click to view user details"
                      >
                        <td>
                          <div className="sa-user-cell">
                            <div className="sa-avatar sa-avatar-sm">
                              {initials(user.full_name || user.username)}
                            </div>
                            <div className="sa-table-primary">
                              <strong>{user.full_name || user.username}</strong>
                              <span className="sa-text-muted">{user.email}</span>
                            </div>
                          </div>
                        </td>
                        <td>
                          <code>{user.username}</code>
                        </td>
                        <td>
                          {user.totp_enabled ? (
                            <span className="sa-2fa-badge is-enabled">
                              <ShieldCheck size={13} /> Enabled
                            </span>
                          ) : (
                            <span className="sa-2fa-badge is-disabled">
                              <ShieldAlert size={13} /> Disabled
                            </span>
                          )}
                        </td>
                        <td>
                          <span className="sa-text-regular">
                            {user.last_login ? formatDateTime(user.last_login) : 'Never'}
                          </span>
                        </td>
                        <td>
                          <span className="sa-text-muted">
                            {formatDateTime(user.created_at)}
                          </span>
                        </td>
                        <td>
                          <StatusBadge status={userStatus(user)} />
                        </td>
                        <td
                          className="sa-text-right"
                          onClick={(event) => event.stopPropagation()}
                        >
                          <div className="sa-row-actions">
                            <button
                              type="button"
                              className="sa-btn sa-btn-ghost sa-btn-icon"
                              onClick={() => openUser(user)}
                              title="View User Details"
                            >
                              <Eye size={16} />
                            </button>
                            <button
                              type="button"
                              className="sa-btn sa-btn-ghost sa-btn-icon"
                              onClick={() => handleResetPassword(user)}
                              disabled={actionBusy === `reset-${user.id}`}
                              title="Reset Password"
                            >
                              <KeyRound size={16} />
                            </button>
                          </div>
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
        isOpen={Boolean(selectedUser)}
        onClose={() => setSelectedUser(null)}
        title={selectedUser?.full_name || selectedUser?.username || 'User Profile'}
        subtitle={
          selectedUser
            ? `User ID: ${selectedUser.id} · Platform Directory Record`
            : undefined
        }
        maxWidth="640px"
      >
        {selectedUser ? (
          <div className="sa-user-detail">
            <div className="sa-detail-badges">
              <StatusBadge status={userStatus(selectedUser)} />
              <span className="sa-badge sa-badge-indigo">
                {selectedUser.totp_enabled ? 'TOTP 2FA Active' : '2FA Not Configured'}
              </span>
              {selectedUser.must_change_password ? (
                <span className="sa-badge sa-badge-warning">
                  Password change required
                </span>
              ) : null}
            </div>

            <div className="sa-info-grid">
              <div className="sa-info-item">
                <span>Username</span>
                <strong>{selectedUser.username}</strong>
              </div>
              <div className="sa-info-item">
                <span>Email Address</span>
                <span>{selectedUser.email}</span>
              </div>
              <div className="sa-info-item">
                <span>Last Login</span>
                <span>
                  {selectedUser.last_login
                    ? formatDateTime(selectedUser.last_login)
                    : 'Never'}
                </span>
              </div>
              <div className="sa-info-item">
                <span>Account Created</span>
                <span>{formatDateTime(selectedUser.created_at)}</span>
              </div>
              <div className="sa-info-item">
                <span>Last Updated</span>
                <span>{formatDateTime(selectedUser.updated_at)}</span>
              </div>
              <div className="sa-info-item">
                <span>Account State</span>
                <strong>
                  {selectedUser.is_locked
                    ? 'Locked'
                    : selectedUser.is_active
                      ? 'Active'
                      : 'Inactive'}
                </strong>
              </div>
            </div>

            <div className="sa-audit-desc-box">
              <span>Active Sessions</span>
              {sessionsLoading ? (
                <InlineLoader label="Loading sessions…" />
              ) : sessionsError ? (
                <ErrorBanner
                  message={sessionsError}
                  onRetry={() => loadSessions(selectedUser.id)}
                />
              ) : sessions.length === 0 ? (
                <p>No console sessions have been recorded for this account.</p>
              ) : (
                <div className="sa-table-wrap">
                  <table className="sa-table">
                    <thead>
                      <tr>
                        <th>IP Address</th>
                        <th>Last Seen</th>
                        <th>Expires</th>
                        <th>State</th>
                      </tr>
                    </thead>
                    <tbody>
                      {sessions.map((session) => (
                        <tr key={session.id}>
                          <td>
                            <code>{session.ip_address || '—'}</code>
                          </td>
                          <td>{formatDateTime(session.last_seen_at)}</td>
                          <td>{formatDateTime(session.expires_at)}</td>
                          <td>
                            {session.revoked_at ? (
                              <StatusBadge status="REVOKED" label="Revoked" />
                            ) : (
                              <StatusBadge status="ACTIVE" label="Active" />
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => handleResetPassword(selectedUser)}
                disabled={actionBusy === `reset-${selectedUser.id}`}
              >
                <KeyRound size={15} /> Reset Password
              </button>
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => handleRevokeSessions(selectedUser)}
                disabled={actionBusy === `sessions-${selectedUser.id}`}
              >
                <Lock size={15} /> Revoke Sessions
              </button>
              {selectedUser.is_locked ? (
                <button
                  type="button"
                  className="sa-btn sa-btn-primary"
                  onClick={() => handleUnlock(selectedUser)}
                  disabled={actionBusy === `unlock-${selectedUser.id}`}
                >
                  <Unlock size={15} /> Unlock Account
                </button>
              ) : (
                <button
                  type="button"
                  className={`sa-btn ${selectedUser.is_active ? 'sa-btn-danger-soft' : 'sa-btn-primary'}`}
                  onClick={() => handleToggleActive(selectedUser)}
                  disabled={actionBusy === `active-${selectedUser.id}`}
                >
                  {selectedUser.is_active ? 'Deactivate Account' : 'Activate Account'}
                </button>
              )}
            </div>
          </div>
        ) : null}
      </Modal>

      <Modal
        isOpen={createOpen}
        onClose={() => setCreateOpen(false)}
        title="Add Platform User"
        subtitle="Create a Super Admin identity for the platform console"
      >
        <form onSubmit={handleCreate} className="sa-form">
          <div className="sa-field">
            <label>Full Name</label>
            <input
              type="text"
              value={createForm.full_name}
              onChange={(event) =>
                setCreateForm({ ...createForm, full_name: event.target.value })
              }
              placeholder="e.g. Rahul Sen"
            />
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Username *</label>
              <input
                type="text"
                required
                minLength={3}
                value={createForm.username}
                onChange={(event) =>
                  setCreateForm({ ...createForm, username: event.target.value })
                }
                placeholder="e.g. rahul.sen"
              />
            </div>
            <div className="sa-field">
              <label>Email Address *</label>
              <input
                type="email"
                required
                value={createForm.email}
                onChange={(event) =>
                  setCreateForm({ ...createForm, email: event.target.value })
                }
                placeholder="e.g. rahul.sen@wapluscrm.in"
              />
            </div>
          </div>

          <div className="sa-field">
            <label>Initial Password</label>
            <input
              type="password"
              minLength={8}
              value={createForm.password}
              onChange={(event) =>
                setCreateForm({ ...createForm, password: event.target.value })
              }
              placeholder="Leave blank to generate a secure password"
            />
            <span className="sa-text-muted">
              A generated password is shown once after the account is created.
            </span>
          </div>

          <div className="sa-checkbox-row">
            <label className="sa-checkbox-label">
              <input
                type="checkbox"
                checked={createForm.must_change_password}
                onChange={(event) =>
                  setCreateForm({
                    ...createForm,
                    must_change_password: event.target.checked,
                  })
                }
              />
              <span>Require a password change at first login</span>
            </label>
          </div>

          <ErrorBanner message={formError} />

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setCreateOpen(false)}
            >
              Cancel
            </button>
            <button type="submit" className="sa-btn sa-btn-primary" disabled={saving}>
              {saving ? 'Creating…' : 'Create Platform User'}
            </button>
          </div>
        </form>
      </Modal>

      <Modal
        isOpen={Boolean(credential)}
        onClose={() => setCredential(null)}
        title="One-Time Credential"
        subtitle="Copy this password now. It is never shown again."
      >
        {credential ? (
          <div className="sa-form">
            <div className="sa-info-grid">
              <div className="sa-info-item">
                <span>Username</span>
                <strong>{credential.username}</strong>
              </div>
              <div className="sa-info-item">
                <span>Password</span>
                <code>{credential.password}</code>
              </div>
            </div>
            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={copyCredential}
              >
                <Copy size={15} /> Copy Credential
              </button>
              <button
                type="button"
                className="sa-btn sa-btn-primary"
                onClick={() => setCredential(null)}
              >
                I Have Stored It
              </button>
            </div>
          </div>
        ) : null}
      </Modal>
    </div>
  );
};

export default Users;
