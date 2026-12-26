import React, { useState } from 'react';
import { AlertCircle, Check, Info, Loader2, Smartphone } from 'lucide-react';
import API from '../../../services/api';
import { CopyButton, ModalShell } from './ui';
import { formatDateTime, getApiErrorMessage } from './utils';

export const CreateGatewayModal = ({ onClose, onCreated }) => {
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const requestClose = () => {
    if (!saving) onClose();
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (saving) return;
    const cleanName = name.trim();
    if (!cleanName) {
      setError('Enter a name for the Voice Gateway.');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const response = await API.post('/voice-gateway/admin/gateways', {
        name: cleanName,
        description: description.trim() || null,
      });
      await onCreated(response.data?.gateway || null);
    } catch (err) {
      setError(getApiErrorMessage(err, 'Could not create the Voice Gateway.'));
      setSaving(false);
    }
  };

  return (
    <ModalShell
      title="New Voice Gateway"
      subtitle="Register a GSM/VoLTE gateway device for this tenant."
      onClose={requestClose}
    >
      <form onSubmit={handleSubmit}>
        <div className="admin-form-grid">
          <label className="span-2">
            Gateway name
            <input
              type="text"
              value={name}
              onChange={(event) => setName(event.target.value)}
              maxLength={150}
              placeholder="e.g. Office GSM Gateway"
              autoFocus
              disabled={saving}
              required
            />
          </label>
          <label className="span-2">
            Description
            <textarea
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              maxLength={1000}
              rows={3}
              placeholder="Optional: location, SIMs installed, device model..."
              disabled={saving}
            />
          </label>
        </div>

        <div className="vgw-hint">
          <Info size={16} />
          <span>
            Creating a gateway does not make it online. After creation, generate a
            one-time pairing code for the gateway device, add at least one SIM
            channel, and assign employees with SIP credentials that match the PBX.
          </span>
        </div>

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
          <button type="submit" className="admin-btn primary" disabled={saving}>
            {saving ? <Loader2 size={14} className="spin" /> : null}
            {saving ? 'Creating...' : 'Create gateway'}
          </button>
        </div>
      </form>
    </ModalShell>
  );
};

export const PairingCodeModal = ({ pairing, onClose }) => {
  const code = pairing?.code || '';
  const expiresAt = formatDateTime(pairing?.expiresAt, 'the expiry time shown by the server');

  return (
    <ModalShell
      title="Pair gateway device"
      subtitle={`${pairing?.gatewayName || 'Voice Gateway'} · ${pairing?.gatewayId || ''}`}
      onClose={onClose}
    >
      <div className="vgw-secret-box">
        <div className="vgw-secret-head">
          <span>
            <Smartphone size={16} /> One-time pairing code
          </span>
          <CopyButton
            value={code}
            label="Copy code"
            copiedLabel="Copied"
            className="admin-btn primary small"
          />
        </div>
        <code className="vgw-pairing-code">{code}</code>
        <p>
          Enter this code in the gateway device before it expires at{' '}
          <strong>{expiresAt}</strong>. It can be used only once; generating
          another code replaces this one.
        </p>
      </div>

      <ol className="vgw-modal-steps">
        <li>
          <strong>Pair the device.</strong> The gateway sends the code to{' '}
          <code>POST /api/voice-gateway/pair</code>. It receives its gateway token
          and webhook secret directly; those secrets are not shown again in the CRM.
        </li>
        <li>
          <strong>Send authenticated heartbeats.</strong> The gateway must report
          each SIM channel with its matching SIM phone number, slot and ICCID
          before the gateway and channel become Online in the CRM.
        </li>
        <li>
          <strong>Connect the PBX.</strong> Use the gateway token for heartbeats
          and the webhook secret to sign call events to{' '}
          <code>POST /api/voice-gateway/webhooks/calls</code>, including{' '}
          <code>crm_session_id</code>. Route the SIP leg to the SIM channel&apos;s
          dial target.
        </li>
      </ol>

      <div className="vgw-hint">
        <Info size={16} />
        <span>
          The browser softphone only places the SIP/WebRTC leg. The gateway and PBX
          confirm call state, duration and recording; the browser cannot mark a
          call connected or completed on its own.
        </span>
      </div>

      <div className="admin-modal-actions">
        <button type="button" className="admin-btn primary" onClick={onClose}>
          <Check size={14} /> Done
        </button>
      </div>
    </ModalShell>
  );
};

const initialChannelForm = (channel) => ({
  label: channel?.label || '',
  sim_phone_number: channel?.sim_phone_number || '',
  sim_slot:
    channel?.sim_slot === null || channel?.sim_slot === undefined
      ? ''
      : String(channel.sim_slot),
  sim_carrier: channel?.sim_carrier || '',
  sim_iccid: channel?.sim_iccid || '',
  sip_dial_target: channel?.sip_dial_target || '',
  is_active: channel ? Boolean(channel.is_active) : true,
});

export const ChannelModal = ({ gateway, channel, onClose, onSaved }) => {
  const isEdit = Boolean(channel);
  const [form, setForm] = useState(() => initialChannelForm(channel));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const requestClose = () => {
    if (!saving) onClose();
  };

  const updateField = (field) => (event) => {
    const value =
      field === 'is_active' ? event.target.checked : event.target.value;
    setForm((previous) => ({ ...previous, [field]: value }));
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (saving) return;

    const cleanLabel = form.label.trim();
    const cleanPhone = form.sim_phone_number.trim();
    const cleanTarget = form.sip_dial_target.trim();
    if (!cleanLabel) {
      setError('Enter a channel label.');
      return;
    }
    if (!cleanPhone) {
      setError('Enter the SIM phone number (7–15 digits, optional +).');
      return;
    }
    const digits = cleanPhone.replace(/\D/g, '');
    if (digits.length < 7 || digits.length > 15) {
      setError('SIM phone number must contain 7–15 digits (optional leading +).');
      return;
    }
    if (!cleanTarget) {
      setError('Enter the SIP dial target or extension for this SIM.');
      return;
    }

    const slotText = form.sim_slot.trim();
    let slotValue;
    if (slotText !== '') {
      if (!/^\d+$/.test(slotText)) {
        setError('SIM slot must be a whole number between 0 and 16.');
        return;
      }
      slotValue = Number(slotText);
      if (slotValue < 0 || slotValue > 16) {
        setError('SIM slot must be a whole number between 0 and 16.');
        return;
      }
    } else if (
      isEdit &&
      channel?.sim_slot !== null &&
      channel?.sim_slot !== undefined
    ) {
      setError(
        'SIM slot cannot be cleared once set. Enter a value between 0 and 16 or keep the current slot.'
      );
      return;
    }

    const payload = {
      label: cleanLabel,
      sim_phone_number: cleanPhone,
      sip_dial_target: cleanTarget,
    };
    if (slotValue !== undefined) payload.sim_slot = slotValue;
    const carrier = form.sim_carrier.trim();
    const iccid = form.sim_iccid.trim();
    if (carrier) payload.sim_carrier = carrier;
    else if (isEdit) payload.sim_carrier = '';
    if (iccid) payload.sim_iccid = iccid;
    else if (isEdit) payload.sim_iccid = '';
    if (isEdit) payload.is_active = Boolean(form.is_active);

    setSaving(true);
    setError('');
    try {
      const response = isEdit
        ? await API.patch(`/voice-gateway/admin/channels/${channel.channel_id}`, payload)
        : await API.post(
            `/voice-gateway/admin/gateways/${gateway.gateway_id}/channels`,
            payload
          );
      const saved = response.data?.channel;
      await onSaved(
        saved,
        isEdit
          ? `Updated SIM channel "${saved?.label || cleanLabel}". Online status is re-confirmed by a fresh matching gateway heartbeat.`
          : `Added SIM channel "${saved?.label || cleanLabel}" (${saved?.sim_phone_number || cleanPhone}). It stays offline until the gateway reports it registered in a heartbeat.`
      );
    } catch (err) {
      setError(
        getApiErrorMessage(
          err,
          isEdit
            ? 'Could not update the SIM channel.'
            : 'Could not add the SIM channel.'
        )
      );
      setSaving(false);
    }
  };

  return (
    <ModalShell
      title={isEdit ? 'Edit SIM channel' : 'Add SIM channel'}
      subtitle={`${gateway.name} · ${gateway.gateway_id}`}
      onClose={requestClose}
    >
      <form onSubmit={handleSubmit}>
        <div className="admin-form-grid">
          <label>
            Channel label
            <input
              type="text"
              value={form.label}
              onChange={updateField('label')}
              maxLength={120}
              placeholder="e.g. Office SIM 1"
              autoFocus
              disabled={saving}
              required
            />
          </label>
          <label>
            SIM phone number
            <input
              type="tel"
              value={form.sim_phone_number}
              onChange={updateField('sim_phone_number')}
              maxLength={30}
              placeholder="+9198XXXXXXXX"
              disabled={saving}
              required
            />
          </label>
          <label>
            SIM slot
            <input
              type="number"
              min={0}
              max={16}
              step={1}
              value={form.sim_slot}
              onChange={updateField('sim_slot')}
              placeholder="e.g. 0"
              disabled={saving}
            />
          </label>
          <label>
            Mobile carrier
            <input
              type="text"
              value={form.sim_carrier}
              onChange={updateField('sim_carrier')}
              maxLength={100}
              placeholder="e.g. Airtel"
              disabled={saving}
            />
          </label>
          <label>
            SIM ICCID
            <input
              type="text"
              value={form.sim_iccid}
              onChange={updateField('sim_iccid')}
              maxLength={40}
              placeholder="Optional; must match heartbeat"
              disabled={saving}
            />
          </label>
          <label>
            SIP dial target / extension
            <input
              type="text"
              value={form.sip_dial_target}
              onChange={updateField('sip_dial_target')}
              maxLength={200}
              placeholder="e.g. gsm1 or sip:gsm1@pbx.example.com"
              disabled={saving}
              required
            />
          </label>
          {isEdit ? (
            <label className="vgw-check-field span-2">
              <input
                type="checkbox"
                checked={form.is_active}
                onChange={updateField('is_active')}
                disabled={saving}
              />
              <span>
                <strong>Channel active</strong>
                <small>
                  Inactive channels cannot be used for calls. Changing SIM identity
                  or reactivating resets Online status until a fresh matching
                  heartbeat arrives.
                </small>
              </span>
            </label>
          ) : null}
        </div>

        <div className="vgw-hint">
          <Info size={16} />
          <span>
            The SIM slot and ICCID are optional, but when provided they must match
            what the gateway reports in its heartbeat. The SIP dial target is the
            PBX extension or URI that routes this SIM&apos;s leg.
          </span>
        </div>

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
          <button type="submit" className="admin-btn primary" disabled={saving}>
            {saving ? <Loader2 size={14} className="spin" /> : null}
            {saving
              ? 'Saving...'
              : isEdit
                ? 'Save channel'
                : 'Add channel'}
          </button>
        </div>
      </form>
    </ModalShell>
  );
};
