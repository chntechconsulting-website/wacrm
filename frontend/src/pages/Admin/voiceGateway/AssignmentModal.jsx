import React, { useMemo, useState } from 'react';
import {
  AlertCircle,
  Eye,
  EyeOff,
  Info,
  KeyRound,
  Loader2,
  Smartphone,
  UserCheck,
  Users,
} from 'lucide-react';
import API from '../../../services/api';
import { CopyButton, ModalShell } from './ui';
import {
  channelStatusMeta,
  employeeDisplayName,
  generateSipPassword,
  getApiErrorMessage,
} from './utils';

const SIP_USERNAME_RE = /^[A-Za-z0-9_.@+-]+$/;

export const AssignmentModal = ({
  gateway,
  assignment,
  employees = [],
  employeesError = '',
  assignedEmployeeIds,
  assignedChannelIds,
  onClose,
  onSaved,
}) => {
  const isEdit = Boolean(assignment);
  const [form, setForm] = useState(() => ({
    employee_id: '',
    channel_id: '',
    sip_username: assignment?.sip_username || '',
    sip_password: '',
    sip_domain: assignment?.sip_domain || '',
    sip_ws_url: assignment?.sip_ws_url || '',
  }));
  const [showPassword, setShowPassword] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const usedEmployeeIds = useMemo(
    () =>
      assignedEmployeeIds instanceof Set
        ? assignedEmployeeIds
        : new Set(assignedEmployeeIds || []),
    [assignedEmployeeIds]
  );
  const usedChannelIds = useMemo(
    () =>
      assignedChannelIds instanceof Set
        ? assignedChannelIds
        : new Set(assignedChannelIds || []),
    [assignedChannelIds]
  );

  const employeesList = Array.isArray(employees) ? employees : [];
  const gatewayChannels = Array.isArray(gateway?.channels)
    ? gateway.channels
    : [];

  const availableEmployees = useMemo(
    () =>
      employeesList
        .filter((employee) => !usedEmployeeIds.has(Number(employee.id)))
        .sort((a, b) =>
          employeeDisplayName(a).localeCompare(employeeDisplayName(b))
        ),
    [employeesList, usedEmployeeIds]
  );
  const availableChannels = useMemo(
    () =>
      gatewayChannels.filter(
        (channel) => !usedChannelIds.has(channel.channel_id)
      ),
    [gatewayChannels, usedChannelIds]
  );

  const editChannel =
    assignment?.channel ||
    gatewayChannels.find((channel) => channel.channel_id === assignment?.channel_id) ||
    null;
  const editEmployee =
    employeesList.find(
      (employee) => Number(employee.id) === Number(assignment?.employee_id)
    ) || null;
  const editEmployeeName = editEmployee
    ? employeeDisplayName(editEmployee)
    : assignment?.employee_name || `Employee #${assignment?.employee_id || ''}`;
  const editChannelLabel =
    editChannel?.label || assignment?.channel_label || assignment?.channel_id || 'SIM channel';
  const editChannelPhone = editChannel?.sim_phone_number || '';

  const requestClose = () => {
    if (!saving) onClose();
  };

  const updateField = (field) => (event) => {
    setForm((previous) => ({ ...previous, [field]: event.target.value }));
  };

  const handleGenerate = () => {
    try {
      const password = generateSipPassword(24);
      setForm((previous) => ({ ...previous, sip_password: password }));
      setShowPassword(true);
      setError('');
    } catch (err) {
      setError(getApiErrorMessage(err, 'Could not generate a SIP password.'));
    }
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (saving) return;

    if (!isEdit) {
      if (!form.employee_id) {
        setError('Select the employee who should receive this SIM channel.');
        return;
      }
      if (!form.channel_id) {
        setError('Select an unassigned SIM channel for this employee.');
        return;
      }
      if (!form.sip_password) {
        setError(
          'Enter an explicit SIP password (8–128 characters) that matches the PBX extension. Generated passwords are not shown again after saving.'
        );
        return;
      }
    } else if (!form.sip_username.trim()) {
      setError('Enter a SIP username.');
      return;
    }

    if (form.sip_password) {
      if (!form.sip_password.trim()) {
        setError('SIP password cannot be blank spaces.');
        return;
      }
      if (form.sip_password.length < 8 || form.sip_password.length > 128) {
        setError('SIP password must be between 8 and 128 characters.');
        return;
      }
    }

    const username = form.sip_username.trim();
    if (username && !SIP_USERNAME_RE.test(username)) {
      setError(
        'SIP username may only contain letters, numbers, and . _ @ + - characters.'
      );
      return;
    }

    setSaving(true);
    setError('');
    try {
      let response;
      if (isEdit) {
        const payload = {
          sip_username: username,
          sip_domain: form.sip_domain.trim(),
          sip_ws_url: form.sip_ws_url.trim(),
        };
        if (form.sip_password) payload.sip_password = form.sip_password;
        response = await API.put(
          `/voice-gateway/admin/assignments/${assignment.id}`,
          payload
        );
      } else {
        const payload = {
          employee_id: Number(form.employee_id),
          channel_id: form.channel_id,
          sip_password: form.sip_password,
        };
        if (username) payload.sip_username = username;
        if (form.sip_domain.trim()) payload.sip_domain = form.sip_domain.trim();
        if (form.sip_ws_url.trim()) payload.sip_ws_url = form.sip_ws_url.trim();
        response = await API.post('/voice-gateway/admin/assignments', payload);
      }

      const saved = response.data?.assignment;
      if (isEdit) {
        const savedName =
          saved?.employee_name || editEmployeeName || 'the employee';
        await onSaved(
          saved,
          `Updated SIP credentials for ${savedName}. If credentials changed, the browser softphone must reconnect with the new settings.`
        );
      } else {
        const employee = employeesList.find(
          (item) => Number(item.id) === Number(form.employee_id)
        );
        const channel = gatewayChannels.find(
          (item) => item.channel_id === form.channel_id
        );
        await onSaved(
          saved,
          `Assigned ${employeeDisplayName(employee)} to SIM channel "${
            channel?.label || saved?.channel?.label || saved?.channel_id || form.channel_id
          }". The PBX extension must use the same SIP username and password; ask the employee to connect the browser softphone.`
        );
      }
    } catch (err) {
      setError(
        getApiErrorMessage(
          err,
          isEdit
            ? 'Could not update the Voice Gateway assignment.'
            : 'Could not assign the Voice Gateway channel.'
        )
      );
      setSaving(false);
    }
  };

  const passwordHelper = isEdit
    ? assignment?.has_sip_password
      ? `Leave blank to keep the existing password (ending in ${
          assignment?.sip_password_last4 || '••••'
        }). Enter 8–128 characters to replace it; the PBX extension must use the same password.`
      : 'No SIP password is stored yet. Enter 8–128 characters that match the PBX extension.'
    : 'Required. Enter 8–128 characters that match the PBX extension password. Admin screens only show the last 4 characters after saving.';

  return (
    <ModalShell
      title={isEdit ? 'Edit SIP credentials' : 'Assign employee'}
      subtitle={
        gateway
          ? `${gateway.name} · ${gateway.gateway_id}`
          : 'Voice Gateway assignment'
      }
      onClose={requestClose}
    >
      <form onSubmit={handleSubmit}>
        {isEdit ? (
          <div className="vgw-assignment-target">
            <div>
              <span>
                <Users size={13} /> Employee
              </span>
              <strong>{editEmployeeName}</strong>
              <small>
                {editEmployee
                  ? `${editEmployee.department || '—'} · ${String(
                      editEmployee.role || '—'
                    ).replace(/_/g, ' ')}`
                  : `Employee #${assignment?.employee_id || '—'}`}
              </small>
            </div>
            <div>
              <span>
                <Smartphone size={13} /> SIM channel
              </span>
              <strong>{editChannelLabel}</strong>
              <small>
                {[
                  editChannelPhone,
                  editChannel?.channel_id || assignment?.channel_id,
                  editChannel
                    ? channelStatusMeta(editChannel.status).label
                    : null,
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </small>
            </div>
          </div>
        ) : (
          <div className="admin-form-grid">
            <label className="span-2">
              Employee
              <select
                value={form.employee_id}
                onChange={updateField('employee_id')}
                disabled={
                  saving ||
                  Boolean(employeesError) ||
                  availableEmployees.length === 0
                }
                required
              >
                <option value="">Select an employee...</option>
                {availableEmployees.map((employee) => (
                  <option key={employee.id} value={String(employee.id)}>
                    {employeeDisplayName(employee)}
                    {employee.email ? ` · ${employee.email}` : ''} (#
                    {employee.id})
                  </option>
                ))}
              </select>
            </label>
            <label className="span-2">
              SIM channel
              <select
                value={form.channel_id}
                onChange={updateField('channel_id')}
                disabled={saving || availableChannels.length === 0}
                required
              >
                <option value="">Select an unassigned SIM channel...</option>
                {availableChannels.map((channel) => (
                  <option key={channel.channel_id} value={channel.channel_id}>
                    {channel.label} · {channel.sim_phone_number}
                    {channel.is_active === false ? ' · inactive' : ''} ·{' '}
                    {channelStatusMeta(channel.status).label}
                  </option>
                ))}
              </select>
            </label>
          </div>
        )}

        {!isEdit && employeesError ? (
          <div className="admin-warning">
            <AlertCircle size={16} />
            <span>
              The employee directory could not be loaded: {employeesError} Close
              this dialog and use Refresh before assigning.
            </span>
          </div>
        ) : null}

        {!isEdit && !employeesError && availableEmployees.length === 0 ? (
          <div className="admin-warning">
            <AlertCircle size={16} />
            <span>
              No active unassigned employees are available. Only active
              Sales/Support employees from the Admin directory are listed; revoke
              an existing Voice Gateway assignment first if needed.
            </span>
          </div>
        ) : null}

        {!isEdit && availableChannels.length === 0 ? (
          <div className="admin-warning">
            <AlertCircle size={16} />
            <span>
              This gateway has no unassigned SIM channels. Add a SIM channel first,
              or revoke the existing assignment using that channel.
            </span>
          </div>
        ) : null}

        {gateway?.admin_enabled === false ? (
          <div className="admin-warning">
            <AlertCircle size={16} />
            <span>
              This gateway is disabled by an administrator. You can still configure
              credentials, but calls stay unavailable until the gateway is enabled
              and sends a fresh authenticated heartbeat.
            </span>
          </div>
        ) : null}

        <div className="vgw-form-section-title">
          <KeyRound size={15} /> SIP / WebRTC credentials
        </div>

        <div className="admin-form-grid">
          <label>
            SIP username
            <input
              type="text"
              value={form.sip_username}
              onChange={updateField('sip_username')}
              maxLength={100}
              placeholder={
                isEdit ? 'PBX extension username' : 'Blank = auto-generate'
              }
              autoComplete="off"
              disabled={saving}
              required={isEdit}
            />
          </label>
          <label>
            SIP domain / realm
            <input
              type="text"
              value={form.sip_domain}
              onChange={updateField('sip_domain')}
              maxLength={180}
              placeholder="e.g. pbx.example.com (optional if server default)"
              autoComplete="off"
              disabled={saving}
            />
          </label>

          <div className="vgw-field span-2">
            <label htmlFor="vgw-sip-password">
              SIP password
              {!isEdit ? null : (
                <span className="vgw-optional-tag">Optional to keep current</span>
              )}
            </label>
            <div className="vgw-password-row">
              <div className="vgw-password-input">
                <input
                  id="vgw-sip-password"
                  type={showPassword ? 'text' : 'password'}
                  value={form.sip_password}
                  onChange={updateField('sip_password')}
                  minLength={8}
                  maxLength={128}
                  placeholder={
                    isEdit
                      ? `Leave blank to keep ••••${assignment?.sip_password_last4 || ''}`
                      : '8–128 characters (must match PBX extension)'
                  }
                  autoComplete="new-password"
                  disabled={saving}
                  required={!isEdit}
                />
                <button
                  type="button"
                  className="admin-icon-btn"
                  onClick={() => setShowPassword((value) => !value)}
                  title={showPassword ? 'Hide password' : 'Show password'}
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  disabled={saving}
                >
                  {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                </button>
              </div>
              <button
                type="button"
                className="admin-btn ghost small"
                onClick={handleGenerate}
                disabled={saving}
                title="Generate a random 24-character password"
              >
                Generate
              </button>
              <CopyButton
                value={form.sip_password}
                label="Copy"
                copiedLabel="Copied"
                className="admin-btn ghost small"
                disabled={!form.sip_password || saving}
              />
            </div>
            <small className="vgw-field-help">
              {passwordHelper}
              {form.sip_password ? ` (${form.sip_password.length} chars)` : ''}
            </small>
          </div>

          <label className="span-2">
            SIP WebSocket URL
            <input
              type="text"
              value={form.sip_ws_url}
              onChange={updateField('sip_ws_url')}
              maxLength={300}
              placeholder="wss://pbx.example.com:7443/ws (optional if server default)"
              autoComplete="off"
              disabled={saving}
            />
          </label>
        </div>

        {gateway?.admin_enabled === false ? null : (
          <div className="vgw-hint">
            <Info size={16} />
            <span>
              An assignment alone does not allow calls. The gateway and SIM channel
              must be Online from gateway heartbeats, the PBX must route the SIP leg
              to the SIM channel, and the employee must connect the browser
              softphone.
            </span>
          </div>
        )}

        {error ? (
          <div className="admin-error" role="alert">
            <AlertCircle size={16} /> {error}
          </div>
        ) : null}

        <div className="admin-modal-actions">
          <button
            type="button"
            className="admin-btn ghost"
            onClick={requestClose}
            disabled={saving}
          >
            Cancel
          </button>
          <button
            type="submit"
            className="admin-btn primary"
            disabled={
              saving ||
              (!isEdit &&
                (Boolean(employeesError) ||
                  availableEmployees.length === 0 ||
                  availableChannels.length === 0))
            }
          >
            {saving ? (
              <Loader2 size={14} className="spin" />
            ) : (
              <UserCheck size={14} />
            )}
            {saving
              ? 'Saving...'
              : isEdit
                ? 'Save SIP credentials'
                : 'Assign employee'}
          </button>
        </div>
      </form>
    </ModalShell>
  );
};
