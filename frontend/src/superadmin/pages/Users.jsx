import React, { useMemo, useState } from 'react';
import {
  Eye,
  KeyRound,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  X,
} from 'lucide-react';
import { platformUsersList, allCompaniesList } from '../mockData';
import {
  DemoToast,
  EmptyState,
  Modal,
  Pagination,
  SectionCard,
  StatusBadge,
} from '../components/UI';
import { initials } from '../format';

const PAGE_SIZE = 7;

const Users = () => {
  const [users, setUsers] = useState(platformUsersList);
  const [search, setSearch] = useState('');
  const [companyFilter, setCompanyFilter] = useState('ALL');
  const [roleFilter, setRoleFilter] = useState('ALL');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [page, setPage] = useState(1);

  // Modals
  const [selectedUser, setSelectedUser] = useState(null);
  const [inviteModalOpen, setInviteModalOpen] = useState(false);

  // Toast
  const [toastMessage, setToastMessage] = useState('');
  const [toastVisible, setToastVisible] = useState(false);

  const triggerToast = (msg) => {
    setToastMessage(msg);
    setToastVisible(true);
  };

  // Filter users
  const filteredUsers = useMemo(() => {
    return users.filter((u) => {
      const matchSearch =
        search === '' ||
        u.name.toLowerCase().includes(search.toLowerCase()) ||
        u.email.toLowerCase().includes(search.toLowerCase()) ||
        u.company.toLowerCase().includes(search.toLowerCase());

      const matchCompany =
        companyFilter === 'ALL' || u.companyId === companyFilter;

      const matchRole =
        roleFilter === 'ALL' || u.roleKey.includes(roleFilter.toLowerCase());

      const matchStatus =
        statusFilter === 'ALL' || u.status === statusFilter;

      return matchSearch && matchCompany && matchRole && matchStatus;
    });
  }, [users, search, companyFilter, roleFilter, statusFilter]);

  const paginatedUsers = useMemo(() => {
    const start = (page - 1) * PAGE_SIZE;
    return filteredUsers.slice(start, start + PAGE_SIZE);
  }, [filteredUsers, page]);

  // Demo Handlers
  const handleToggleUserStatus = (user) => {
    const nextStatus = user.status === 'SUSPENDED' ? 'ACTIVE' : 'SUSPENDED';
    const updated = { ...user, status: nextStatus };
    setUsers(users.map((u) => (u.id === user.id ? updated : u)));
    if (selectedUser?.id === user.id) setSelectedUser(updated);
    triggerToast(`Demo: User "${user.name}" status changed to ${nextStatus}.`);
  };

  const handleResetPassword = (user) => {
    triggerToast(`Demo: Cryptographic password reset email dispatched to ${user.email}.`);
  };

  const handleInviteSubmit = (e) => {
    e.preventDefault();
    const formData = new FormData(e.target);
    const newName = formData.get('name') || 'New Operator';
    const newUser = {
      id: `USR-${users.length + 101}`,
      name: newName,
      email: formData.get('email') || 'operator@wapluscrm.in',
      company: formData.get('company') || 'Platform Operations',
      companyId: formData.get('companyId') || 'PLATFORM',
      role: formData.get('role') || 'Super Admin',
      roleKey: 'super_admin',
      status: 'ACTIVE',
      twoFactor: false,
      lastActive: 'Invited just now',
      createdAt: 'Today',
    };
    setUsers([newUser, ...users]);
    setInviteModalOpen(false);
    triggerToast(`Demo: Invitation dispatched to ${newUser.email}.`);
  };

  return (
    <div className="sa-page">
      {/* Intro */}
      <div className="sa-page-intro">
        <div>
          <h2>User Accounts &amp; Permissions</h2>
          <p>
            Cross-tenant user directory, platform administrators, and role-based access status.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => triggerToast('User sessions refreshed (Demo).')}
          >
            <RefreshCw size={15} /> Refresh Directory
          </button>
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={() => setInviteModalOpen(true)}
          >
            <Plus size={16} /> Add Platform User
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
            placeholder="Search by user name, email, or company…"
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
              aria-label="Clear search"
            >
              <X size={14} />
            </button>
          ) : null}
        </div>

        <div className="sa-filter-group">
          {/* Company Filter Dropdown */}
          <select
            className="sa-select"
            value={companyFilter}
            onChange={(e) => {
              setCompanyFilter(e.target.value);
              setPage(1);
            }}
          >
            <option value="ALL">All Companies (128)</option>
            <option value="PLATFORM">WA!CRM Platform Operations</option>
            {allCompaniesList.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>

          {/* Role Filter */}
          <select
            className="sa-select"
            value={roleFilter}
            onChange={(e) => {
              setRoleFilter(e.target.value);
              setPage(1);
            }}
          >
            <option value="ALL">All Roles</option>
            <option value="super">Super Admin</option>
            <option value="company_admin">Company Admin</option>
            <option value="sales">Sales Head / Agent</option>
            <option value="support">Support Lead</option>
          </select>

          {/* Status Filter */}
          <select
            className="sa-select"
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(1);
            }}
          >
            <option value="ALL">All Status</option>
            <option value="ACTIVE">ACTIVE</option>
            <option value="SUSPENDED">SUSPENDED</option>
          </select>
        </div>
      </div>

      {/* Users Table */}
      <SectionCard padded={false}>
        <div className="sa-table-wrap">
          <table className="sa-table sa-table-clickable">
            <thead>
              <tr>
                <th>User &amp; Email</th>
                <th>Company Workspace</th>
                <th>Platform Role</th>
                <th>2FA Security</th>
                <th>Last Active</th>
                <th>Status</th>
                <th className="sa-text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {paginatedUsers.length === 0 ? (
                <tr>
                  <td colSpan={7}>
                    <EmptyState
                      title="No users found"
                      description="No user matches your search filters."
                      action={
                        <button
                          type="button"
                          className="sa-btn sa-btn-secondary sa-btn-sm"
                          onClick={() => {
                            setSearch('');
                            setCompanyFilter('ALL');
                            setRoleFilter('ALL');
                            setStatusFilter('ALL');
                          }}
                        >
                          Reset Filters
                        </button>
                      }
                    />
                  </td>
                </tr>
              ) : (
                paginatedUsers.map((u) => (
                  <tr
                    key={u.id}
                    onClick={() => setSelectedUser(u)}
                    title="Click to view user details"
                  >
                    <td>
                      <div className="sa-user-cell">
                        <div className="sa-avatar sa-avatar-sm">
                          {initials(u.name)}
                        </div>
                        <div className="sa-table-primary">
                          <strong>{u.name}</strong>
                          <span className="sa-text-muted">{u.email}</span>
                        </div>
                      </div>
                    </td>
                    <td>
                      <div className="sa-table-compact-text">
                        <strong>{u.company}</strong>
                        <span className="sa-code-tag">{u.companyId}</span>
                      </div>
                    </td>
                    <td>
                      <span
                        className={`sa-badge sa-badge-${u.roleKey.includes('super') ? 'purple' : u.roleKey.includes('admin') ? 'blue' : u.roleKey.includes('sales') ? 'indigo' : 'neutral'}`}
                      >
                        {u.role}
                      </span>
                    </td>
                    <td>
                      {u.twoFactor ? (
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
                      <span className="sa-text-regular">{u.lastActive}</span>
                    </td>
                    <td>
                      <StatusBadge status={u.status} />
                    </td>
                    <td className="sa-text-right" onClick={(e) => e.stopPropagation()}>
                      <div className="sa-row-actions">
                        <button
                          type="button"
                          className="sa-btn sa-btn-ghost sa-btn-icon"
                          onClick={() => setSelectedUser(u)}
                          title="View User Details"
                        >
                          <Eye size={16} />
                        </button>
                        <button
                          type="button"
                          className="sa-btn sa-btn-ghost sa-btn-icon"
                          onClick={() => handleResetPassword(u)}
                          title="Send Password Reset"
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

        {/* Pagination Bar */}
        <div className="sa-card-foot">
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={filteredUsers.length}
            onChange={(newPage) => setPage(newPage)}
          />
        </div>
      </SectionCard>

      {/* User Detail View Modal */}
      <Modal
        isOpen={Boolean(selectedUser)}
        onClose={() => setSelectedUser(null)}
        title={selectedUser?.name || 'User Profile'}
        subtitle={`User ID: ${selectedUser?.id} · Platform Directory Record`}
      >
        {selectedUser ? (
          <div className="sa-user-detail">
            <div className="sa-detail-badges">
              <StatusBadge status={selectedUser.status} />
              <span className="sa-badge sa-badge-indigo">{selectedUser.role}</span>
              <span className="sa-badge sa-badge-neutral">{selectedUser.companyId}</span>
            </div>

            <div className="sa-drawer-stat-grid">
              <div className="sa-drawer-stat-box">
                <span className="sa-stat-label">Two-Factor Auth</span>
                <strong className={selectedUser.twoFactor ? 'sa-text-success' : 'sa-text-warning'}>
                  {selectedUser.twoFactor ? 'TOTP 2FA Active' : 'Not Configured'}
                </strong>
                <small className="sa-text-muted">Security Policy</small>
              </div>
              <div className="sa-drawer-stat-box">
                <span className="sa-stat-label">Last Active</span>
                <strong>{selectedUser.lastActive}</strong>
                <small className="sa-text-muted">Recorded Timestamp</small>
              </div>
            </div>

            <div className="sa-info-grid">
              <div className="sa-info-item">
                <span>Full Name</span>
                <strong>{selectedUser.name}</strong>
              </div>
              <div className="sa-info-item">
                <span>Email Address</span>
                <span>{selectedUser.email}</span>
              </div>
              <div className="sa-info-item">
                <span>Associated Company</span>
                <strong>{selectedUser.company}</strong>
              </div>
              <div className="sa-info-item">
                <span>Account Created</span>
                <span>{selectedUser.createdAt}</span>
              </div>
            </div>

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => handleResetPassword(selectedUser)}
              >
                <KeyRound size={15} /> Trigger Password Reset
              </button>
              <button
                type="button"
                className={`sa-btn ${selectedUser.status === 'SUSPENDED' ? 'sa-btn-primary' : 'sa-btn-danger-soft'}`}
                onClick={() => handleToggleUserStatus(selectedUser)}
              >
                {selectedUser.status === 'SUSPENDED' ? 'Reactivate Account' : 'Suspend Account'}
              </button>
            </div>
          </div>
        ) : null}
      </Modal>

      {/* Add Platform User Modal */}
      <Modal
        isOpen={inviteModalOpen}
        onClose={() => setInviteModalOpen(false)}
        title="Add Platform User"
        subtitle="Grant console administrator or auditor privileges (Visual Form Demo)"
      >
        <form onSubmit={handleInviteSubmit} className="sa-form">
          <div className="sa-field">
            <label>Full Name *</label>
            <input type="text" name="name" required placeholder="e.g. Rahul Sen" />
          </div>

          <div className="sa-field">
            <label>Email Address *</label>
            <input
              type="email"
              name="email"
              required
              placeholder="e.g. rahul.sen@wapluscrm.in"
            />
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Role</label>
              <select name="role" defaultValue="Super Admin">
                <option value="Super Admin">Super Admin</option>
                <option value="Platform Security Auditor">Platform Security Auditor</option>
                <option value="Support Operations Lead">Support Operations Lead</option>
              </select>
            </div>
            <div className="sa-field">
              <label>Workspace Assignment</label>
              <select name="company" defaultValue="Platform Operations (WA!CRM)">
                <option value="Platform Operations (WA!CRM)">Platform Operations (WA!CRM)</option>
              </select>
            </div>
          </div>

          <div className="sa-checkbox-row">
            <label className="sa-checkbox-label">
              <input type="checkbox" defaultChecked />
              <span>Enforce mandatory Two-Factor Authentication on first login</span>
            </label>
          </div>

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setInviteModalOpen(false)}
            >
              Cancel
            </button>
            <button type="submit" className="sa-btn sa-btn-primary">
              Send Platform Invitation (Demo)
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

export default Users;
