import React, { useMemo, useState } from 'react';
import {
  AlertCircle,
  KeyRound,
  Loader2,
  Pencil,
  Plus,
  Power,
  PowerOff,
  Server,
  Smartphone,
  Trash2,
  UserCheck,
  Users,
  Wifi,
  WifiOff,
} from 'lucide-react';
import API from '../../../services/api';
import { AssignmentModal } from './AssignmentModal';
import { ChannelModal, PairingCodeModal } from './GatewayModals';
import { ConfirmModal, CopyButton } from './ui';
import {
  channelStatusMeta,
  employeeDisplayName,
  formatDateTime,
  formatFileVersion,
  formatStatusReason,
  gatewayStatusMeta,
  getApiErrorMessage,
  softphoneStatusMeta,
} from './utils';

const GatewayCard = ({
  gateway,
  employees = [],
  employeesError = '',
  assignedEmployeeIds,
  assignedChannelIds,
  onRefresh,
  onNotify,
}) => {
  const [busyAction, setBusyAction] = useState('');
  const [actionError, setActionError] = useState('');
  const [confirmState, setConfirmState] = useState(null);
  const [pairingInfo, setPairingInfo] = useState(null);
  const [channelModal, setChannelModal] = useState(null);
  const [assignmentModal, setAssignmentModal] = useState(null);

  const channels = Array.isArray(gateway.channels) ? gateway.channels : [];
  const assignments = Array.isArray(gateway.assignments)
    ? gateway.assignments
    : [];
  const statusMeta = gatewayStatusMeta(gateway.status);
  const reasonText = formatStatusReason(gateway.last_status_reason);
  const fwSw = formatFileVersion(gateway);
  const heartbeatText = gateway.last_heartbeat_at
    ? formatDateTime(gateway.last_heartbeat_at)
    : 'No heartbeat yet';
  const pairingExpiry = gateway.pairing_code_expires_at
    ? formatDateTime(gateway.pairing_code_expires_at)
    : '';

  const employeeMap = useMemo(
    () =>
      new Map(
        (Array.isArray(employees) ? employees : []).map((employee) => [
          Number(employee.id),
          employee,
        ])
      ),
    [employees]
  );

  const usedChannelIds = useMemo(
    () =>
      assignedChannelIds instanceof Set
        ? assignedChannelIds
        : new Set(assignedChannelIds || []),
    [assignedChannelIds]
  );
  const unassignedChannels = channels.filter(
    (channel) => !usedChannelIds.has(channel.channel_id)
  );

  const getEmployee = (assignment) =>
    employeeMap.get(Number(assignment.employee_id)) || null;

  const getEmployeeName = (assignment) => {
    const employee = getEmployee(assignment);
    if (employee) return employeeDisplayName(employee);
    return assignment.employee_name || `Employee #${assignment.employee_id}`;
  };

  const getAssignmentChannel = (assignment) =>
    assignment.channel ||
    channels.find((channel) => channel.channel_id === assignment.channel_id) ||
    null;

  const getReadiness = (assignment) => {
    if (assignment.is_active === false) {
      return { label: 'Inactive', tone: 'slate' };
    }
    if (!assignment.sip_credentials_configured) {
      return { label: 'SIP incomplete', tone: 'red' };
    }
    if (!gateway.admin_enabled) {
      return { label: 'Gateway disabled', tone: 'red' };
    }
    if (!gateway.online) {
      return { label: 'Gateway offline', tone: 'amber' };
    }
    const channel = getAssignmentChannel(assignment);
    if (!channel || channel.is_active === false) {
      return { label: 'SIM disabled', tone: 'red' };
    }
    if (!channel.online) {
      return { label: 'SIM offline', tone: 'amber' };
    }
    if (!assignment.softphone_online) {
      return { label: 'Softphone offline', tone: 'amber' };
    }
    return { label: 'Ready', tone: 'green' };
  };

  const enableGateway = async () => {
    setBusyAction('toggle');
    setActionError('');
    try {
      await API.post(
        `/voice-gateway/admin/gateways/${gateway.gateway_id}/enable`,
        { enabled: true, reason: 'Enabled from Admin Panel' }
      );
      await onRefresh();
      onNotify(
        'success',
        `Enabled "${gateway.name}". Enabling does not claim online status; waiting for an authenticated gateway heartbeat.`
      );
    } catch (err) {
      setActionError(getApiErrorMessage(err, 'Could not enable the gateway.'));
    } finally {
      setBusyAction('');
    }
  };

  const handleToggleGateway = () => {
    if (!gateway.admin_enabled) {
      void enableGateway();
      return;
    }
    setConfirmState({
      title: 'Disable this Voice Gateway?',
      message: `"${gateway.name}" will stop accepting calls until it is re-enabled and sends a fresh authenticated heartbeat. Existing SIM channels and employee assignments are kept.`,
      detail:
        'If a gateway call is currently active, the server will refuse to disable the gateway; end the call first.',
      confirmLabel: 'Disable gateway',
      tone: 'danger',
      onConfirm: async () => {
        await API.post(
          `/voice-gateway/admin/gateways/${gateway.gateway_id}/enable`,
          { enabled: false, reason: 'Disabled from Admin Panel' }
        );
        await onRefresh();
        onNotify('success', `Disabled "${gateway.name}".`);
      },
    });
  };

  const generatePairingCode = async () => {
    const response = await API.post(
      `/voice-gateway/admin/gateways/${gateway.gateway_id}/pairing-code`
    );
    const data = response.data || {};
    setPairingInfo({
      gatewayId: gateway.gateway_id,
      gatewayName: gateway.name,
      code: data.pairing_code,
      expiresAt: data.pairing_code_expires_at,
    });
    await onRefresh();
    onNotify(
      'success',
      `Pairing code generated for "${gateway.name}". Enter it on the gateway device before it expires.`
    );
  };

  const handleDirectPairing = async () => {
    setBusyAction('pairing');
    setActionError('');
    try {
      await generatePairingCode();
    } catch (err) {
      setActionError(
        getApiErrorMessage(err, 'Could not generate a pairing code.')
      );
    } finally {
      setBusyAction('');
    }
  };

  const handlePairDevice = () => {
    if (!gateway.admin_enabled) return;
    if (!gateway.paired) {
      void handleDirectPairing();
      return;
    }
    setConfirmState({
      title: 'Re-pair this gateway device?',
      message: `"${gateway.name}" is already paired. Generating a new pairing code lets the gateway device re-pair; when it completes pairing, its old gateway token and webhook secret stop working.`,
      detail:
        'After re-pairing, the gateway stays Offline until it sends a fresh authenticated heartbeat with the new credentials. Only generate a new code if you can update the gateway device now.',
      confirmLabel: 'Generate new code',
      tone: 'danger',
      onConfirm: generatePairingCode,
    });
  };

  const openRevokeConfirm = (assignment) => {
    const employeeName = getEmployeeName(assignment);
    const channel = getAssignmentChannel(assignment);
    setConfirmState({
      title: 'Revoke Voice Gateway assignment?',
      message: `${employeeName} will lose access to call through "${
        channel?.label || assignment.channel_id
      }". Their SIP credentials are deleted, and the employee and SIM channel become available for reassignment.`,
      detail:
        'Existing call logs and recordings are preserved. An active gateway call must end before the assignment can be revoked.',
      confirmLabel: 'Revoke assignment',
      tone: 'danger',
      onConfirm: async () => {
        await API.delete(
          `/voice-gateway/admin/assignments/${assignment.id}`
        );
        await onRefresh();
        onNotify(
          'success',
          `Revoked Voice Gateway assignment for ${employeeName}.`
        );
      },
    });
  };

  const handleChannelSaved = async (_saved, message) => {
    setChannelModal(null);
    await onRefresh();
    onNotify('success', message);
  };

  const handleAssignmentSaved = async (_saved, message) => {
    setAssignmentModal(null);
    await onRefresh();
    onNotify('success', message);
  };

  const assignDisabled = unassignedChannels.length === 0;
  const assignDisabledTitle =
    channels.length === 0
      ? 'Add a SIM channel before assigning an employee.'
      : 'Every SIM channel on this gateway is already assigned. Revoke an assignment first.';

  return (
    <article className={`vgw-card ${gateway.online ? 'is-online' : ''}`}>
      <div className="vgw-card-head">
        <div className="vgw-card-title">
          <div className="vgw-gw-icon">
            <Server size={20} />
          </div>
          <div className="vgw-card-title-text">
            <div className="vgw-card-name-row">
              <h3>{gateway.name}</h3>
              <span className={`admin-pill ${statusMeta.tone}`}>
                {statusMeta.label}
              </span>
              <span
                className={`admin-pill ${
                  gateway.admin_enabled ? 'green' : 'red'
                }`}
              >
                {gateway.admin_enabled ? 'Enabled' : 'Admin disabled'}
              </span>
              <span
                className={`admin-pill ${gateway.paired ? 'blue' : 'amber'}`}
              >
                {gateway.paired ? 'Paired' : 'Not paired'}
              </span>
              {gateway.pairing_pending ? (
                <span className="admin-pill amber">Pairing code pending</span>
              ) : null}
            </div>
            <div className="vgw-card-sub">
              <span className="vgw-inline-id">
                <code>{gateway.gateway_id}</code>
                <CopyButton
                  value={gateway.gateway_id}
                  label="Copy ID"
                  copiedLabel="Copied"
                  className="vgw-link-btn"
                  iconSize={12}
                  title="Copy gateway ID"
                />
              </span>
              {gateway.description ? (
                <span className="vgw-desc">{gateway.description}</span>
              ) : null}
            </div>
          </div>
        </div>

        <div className="vgw-card-actions">
          <button
            type="button"
            className="admin-btn ghost small"
            onClick={handlePairDevice}
            disabled={!gateway.admin_enabled || busyAction === 'pairing'}
            title={
              !gateway.admin_enabled
                ? 'Enable the gateway before pairing it.'
                : gateway.paired
                  ? 'Generate a new code; re-pairing rotates device credentials.'
                  : 'Generate a one-time pairing code for the gateway device.'
            }
          >
            {busyAction === 'pairing' ? (
              <Loader2 size={14} className="spin" />
            ) : (
              <KeyRound size={14} />
            )}
            {gateway.paired ? 'Re-pair device' : 'Generate pairing code'}
          </button>
          <button
            type="button"
            className={`admin-btn ${
              gateway.admin_enabled ? 'ghost' : 'primary'
            } small`}
            onClick={handleToggleGateway}
            disabled={busyAction === 'toggle'}
          >
            {busyAction === 'toggle' ? (
              <Loader2 size={14} className="spin" />
            ) : gateway.admin_enabled ? (
              <PowerOff size={14} />
            ) : (
              <Power size={14} />
            )}
            {gateway.admin_enabled ? 'Disable' : 'Enable gateway'}
          </button>
        </div>
      </div>

      <div className="vgw-meta-grid">
        <div>
          <span>Last heartbeat</span>
          <strong>{heartbeatText}</strong>
        </div>
        <div>
          <span>Pairing</span>
          <strong>
            {gateway.paired ? 'Paired' : 'Not paired'}
            {gateway.pairing_pending && pairingExpiry
              ? ` · code expires ${pairingExpiry}`
              : ''}
          </strong>
        </div>
        <div>
          <span>Device versions</span>
          <strong>{fwSw || 'Not reported'}</strong>
        </div>
        <div>
          <span>Status reason</span>
          <strong>
            {reasonText ||
              (gateway.online
                ? 'Authenticated heartbeat accepted.'
                : 'No status reason reported.')}
          </strong>
        </div>
      </div>

      {actionError ? (
        <div className="admin-error vgw-card-message" role="alert">
          <AlertCircle size={16} /> {actionError}
        </div>
      ) : null}

      <section className="vgw-subsection">
        <div className="vgw-subhead">
          <div>
            <h4>
              <Smartphone size={16} /> SIM channels
              <span className="vgw-count-badge">{channels.length}</span>
            </h4>
            <p>
              SIMs the gateway reports in heartbeats. Online status is confirmed
              only when a fresh authenticated heartbeat reports the matching SIM
              as registered.
            </p>
          </div>
          <button
            type="button"
            className="admin-btn ghost small"
            onClick={() => setChannelModal({ channel: null })}
          >
            <Plus size={14} /> Add SIM channel
          </button>
        </div>

        <div className="admin-table-wrap">
          <table className="admin-table vgw-table">
            <thead>
              <tr>
                <th>SIM channel</th>
                <th>SIM number / carrier / slot</th>
                <th>ICCID</th>
                <th>SIP dial target</th>
                <th>Status</th>
                <th>Last heartbeat</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {channels.length === 0 ? (
                <tr>
                  <td colSpan={7}>
                    <div className="admin-empty vgw-table-empty">
                      <Smartphone size={24} />
                      <strong>No SIM channels yet</strong>
                      <span>
                        Add the office SIM&apos;s number and PBX dial target so the
                        gateway can report it and employees can be assigned.
                      </span>
                    </div>
                  </td>
                </tr>
              ) : (
                channels.map((channel) => {
                  const channelMeta = channelStatusMeta(channel.status);
                  const channelReason = formatStatusReason(
                    channel.last_status_reason
                  );
                  return (
                    <tr key={channel.channel_id}>
                      <td>
                        <div className="vgw-cell-title">{channel.label}</div>
                        <div className="vgw-inline-id">
                          <code>{channel.channel_id}</code>
                          <CopyButton
                            value={channel.channel_id}
                            label="Copy"
                            copiedLabel="Copied"
                            className="vgw-link-btn"
                            iconSize={12}
                            title="Copy channel ID"
                          />
                        </div>
                        <div className="vgw-cell-pills">
                          <span
                            className={`admin-pill ${
                              channel.is_active ? 'green' : 'slate'
                            }`}
                          >
                            {channel.is_active ? 'Active' : 'Inactive'}
                          </span>
                        </div>
                      </td>
                      <td>
                        <strong>{channel.sim_phone_number}</strong>
                        <small className="admin-block-sub">
                          {[
                            channel.sim_carrier || 'Carrier not set',
                            channel.sim_slot !== null &&
                            channel.sim_slot !== undefined
                              ? `SIM slot ${channel.sim_slot}`
                              : 'SIM slot not set',
                          ].join(' · ')}
                        </small>
                      </td>
                      <td>
                        <span className="vgw-mono">
                          {channel.sim_iccid || 'Not set'}
                        </span>
                      </td>
                      <td>
                        <code className="vgw-dial-target">
                          {channel.sip_dial_target}
                        </code>
                      </td>
                      <td>
                        <span
                          className={`admin-pill ${channelMeta.tone}`}
                        >
                          {channelMeta.label}
                        </span>
                        {channelReason ? (
                          <small className="vgw-reason-text">
                            {channelReason}
                          </small>
                        ) : null}
                      </td>
                      <td>
                        <span className="vgw-nowrap">
                          {channel.last_heartbeat_at
                            ? formatDateTime(channel.last_heartbeat_at)
                            : 'No heartbeat yet'}
                        </span>
                      </td>
                      <td>
                        <button
                          type="button"
                          className="admin-btn ghost small"
                          onClick={() => setChannelModal({ channel })}
                        >
                          <Pencil size={13} /> Edit
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="vgw-subsection">
        <div className="vgw-subhead">
          <div>
            <h4>
              <Users size={16} /> Employee assignments
              <span className="vgw-count-badge">{assignments.length}</span>
            </h4>
            <p>
              Map one employee to one SIM channel with SIP credentials that match
              the PBX extension. An employee can have only one assignment.
            </p>
          </div>
          <button
            type="button"
            className="admin-btn primary small"
            onClick={() => setAssignmentModal({ assignment: null })}
            disabled={assignDisabled}
            title={assignDisabled ? assignDisabledTitle : 'Assign an employee to a SIM channel'}
          >
            <UserCheck size={14} /> Assign employee
          </button>
        </div>

        {employeesError ? (
          <div className="admin-warning">
            <AlertCircle size={16} />
            <span>
              Employee names may be incomplete because the employee directory
              could not be loaded: {employeesError}
            </span>
          </div>
        ) : null}

        <div className="admin-table-wrap">
          <table className="admin-table vgw-table vgw-assignment-table">
            <thead>
              <tr>
                <th>Employee</th>
                <th>SIM channel</th>
                <th>SIP credentials</th>
                <th>Browser softphone</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {assignments.length === 0 ? (
                <tr>
                  <td colSpan={5}>
                    <div className="admin-empty vgw-table-empty">
                      <Users size={24} />
                      <strong>No employee assignments yet</strong>
                      <span>
                        {channels.length === 0
                          ? 'Add a SIM channel before assigning an employee.'
                          : assignDisabled
                            ? 'Every SIM channel on this gateway is already assigned.'
                            : 'Use "Assign employee" to map an employee to a SIM channel and set PBX-matching SIP credentials.'}
                      </span>
                    </div>
                  </td>
                </tr>
              ) : (
                assignments.map((assignment) => {
                  const employee = getEmployee(assignment);
                  const employeeName = getEmployeeName(assignment);
                  const channel = getAssignmentChannel(assignment);
                  const readiness = getReadiness(assignment);
                  const softphoneMeta = softphoneStatusMeta(assignment);
                  const channelMeta = channelStatusMeta(channel?.status);
                  return (
                    <tr key={assignment.id}>
                      <td>
                        <div className="vgw-person">
                          <span className="admin-avatar">
                            {employeeName.slice(0, 1).toUpperCase()}
                          </span>
                          <div>
                            <strong>{employeeName}</strong>
                            <small className="admin-block-sub">
                              {employee
                                ? [
                                    employee.department,
                                    String(employee.role || '').replaceAll(
                                      '_',
                                      ' '
                                    ),
                                  ]
                                    .filter(Boolean)
                                    .join(' · ')
                                : `Employee #${assignment.employee_id}`}
                            </small>
                          </div>
                        </div>
                        <div className="vgw-cell-pills">
                          <span className={`admin-pill ${readiness.tone}`}>
                            {readiness.label}
                          </span>
                        </div>
                      </td>
                      <td>
                        <strong>{channel?.label || assignment.channel_id}</strong>
                        <small className="admin-block-sub">
                          {[
                            channel?.sim_phone_number,
                            channel?.sim_carrier,
                            channel?.sim_slot !== null &&
                            channel?.sim_slot !== undefined
                              ? `Slot ${channel.sim_slot}`
                              : null,
                          ]
                            .filter(Boolean)
                            .join(' · ') || 'SIM details unavailable'}
                        </small>
                        <div className="vgw-cell-pills">
                          <span className={`admin-pill ${channelMeta.tone}`}>
                            SIM {channelMeta.label}
                          </span>
                        </div>
                      </td>
                      <td>
                        <strong className="vgw-sip-line">
                          {assignment.sip_username || 'No username'}
                          <span>
                            @{assignment.sip_domain || 'no SIP domain'}
                          </span>
                        </strong>
                        <small className="admin-block-sub vgw-break">
                          {assignment.sip_ws_url || 'No SIP WebSocket URL'}
                        </small>
                        <small className="admin-block-sub">
                          Password:{' '}
                          {assignment.has_sip_password
                            ? `•••• ${assignment.sip_password_last4 || 'set'}`
                            : 'Not set'}
                        </small>
                        <div className="vgw-cell-pills">
                          <span
                            className={`admin-pill ${
                              assignment.sip_credentials_configured
                                ? 'green'
                                : 'red'
                            }`}
                          >
                            {assignment.sip_credentials_configured
                              ? 'SIP configured'
                              : 'SIP incomplete'}
                          </span>
                        </div>
                      </td>
                      <td>
                        <span className={`admin-pill ${softphoneMeta.tone}`}>
                          {assignment.softphone_online ? (
                            <Wifi size={12} />
                          ) : (
                            <WifiOff size={12} />
                          )}
                          {softphoneMeta.label}
                        </span>
                        <small className="admin-block-sub vgw-block-line">
                          Last seen:{' '}
                          {assignment.softphone_last_seen_at
                            ? formatDateTime(assignment.softphone_last_seen_at)
                            : 'Never'}
                        </small>
                        {assignment.softphone_last_error ? (
                          <small className="admin-block-sub vgw-error-text">
                            {assignment.softphone_last_error}
                          </small>
                        ) : null}
                      </td>
                      <td>
                        <div className="vgw-row-actions">
                          <button
                            type="button"
                            className="admin-btn ghost small"
                            onClick={() =>
                              setAssignmentModal({ assignment })
                            }
                          >
                            <Pencil size={13} /> Edit credentials
                          </button>
                          <button
                            type="button"
                            className="admin-btn ghost small vgw-danger-outline"
                            onClick={() => openRevokeConfirm(assignment)}
                          >
                            <Trash2 size={13} /> Revoke
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      {channelModal ? (
        <ChannelModal
          gateway={gateway}
          channel={channelModal.channel}
          onClose={() => setChannelModal(null)}
          onSaved={handleChannelSaved}
        />
      ) : null}

      {assignmentModal ? (
        <AssignmentModal
          gateway={gateway}
          assignment={assignmentModal.assignment}
          employees={employees}
          employeesError={employeesError}
          assignedEmployeeIds={assignedEmployeeIds}
          assignedChannelIds={assignedChannelIds}
          onClose={() => setAssignmentModal(null)}
          onSaved={handleAssignmentSaved}
        />
      ) : null}

      {pairingInfo ? (
        <PairingCodeModal
          pairing={pairingInfo}
          onClose={() => setPairingInfo(null)}
        />
      ) : null}

      {confirmState ? (
        <ConfirmModal
          title={confirmState.title}
          message={confirmState.message}
          detail={confirmState.detail}
          confirmLabel={confirmState.confirmLabel}
          tone={confirmState.tone}
          onClose={() => setConfirmState(null)}
          onConfirm={confirmState.onConfirm}
        />
      ) : null}
    </article>
  );
};

export default GatewayCard;
