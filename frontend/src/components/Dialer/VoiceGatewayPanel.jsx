import React, { useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  AlertCircle,
  ArrowLeft,
  Bell,
  CheckCircle2,
  ChevronDown,
  Clock,
  FileText,
  Hash,
  Headphones,
  Loader2,
  Mic,
  MicOff,
  Pause,
  PhoneCall,
  PhoneIncoming,
  PhoneOff,
  Play,
  RefreshCw,
  Smartphone,
  User,
  Wifi
} from 'lucide-react';

const DTMF_TONES = [
  '1',
  '2',
  '3',
  'A',
  '4',
  '5',
  '6',
  'B',
  '7',
  '8',
  '9',
  'C',
  '*',
  '0',
  '#',
  'D'
];

const TERMINAL_STATUSES = new Set(['ENDED', 'FAILED', 'CANCELLED']);
const SEP = ' \u00b7 ';

const parseServerDate = (value) => {
  if (!value) return null;
  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? null : value;
  }
  const text = String(value).trim();
  if (!text) return null;
  const hasZone = /([zZ]|[+-]\d{2}:?\d{2})$/.test(text);
  const normalized = hasZone ? text : `${text}+05:30`;
  const parsed = new Date(normalized);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
};

const formatServerTime = (value) => {
  const parsed = parseServerDate(value);
  if (!parsed) return '';
  return parsed.toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit'
  });
};

const formatDuration = (seconds) => {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, '0')}:${String(
      secs
    ).padStart(2, '0')}`;
  }
  return `${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
};

const getInitials = (name, phone) => {
  const cleanName = String(name || '').trim();
  const source = cleanName || String(phone || '').trim();
  if (!source) return '?';
  const words = source.split(/\s+/).filter(Boolean);
  if (words.length >= 2) {
    return `${words[0][0] || ''}${words[1][0] || ''}`.toUpperCase();
  }
  const alphanumeric = source.replace(/[^A-Za-z0-9]/g, '');
  if (!alphanumeric) return '#';
  return alphanumeric.slice(0, 2).toUpperCase();
};

const getContactDisplayName = (contact, fallbackPhone) => {
  const c = contact || {};
  return (
    c.name ||
    c.customer_name ||
    c.lead_name ||
    c.poc_name ||
    fallbackPhone ||
    'Customer'
  );
};

const isTerminalSession = (session) =>
  Boolean(session) &&
  (Boolean(session.is_terminal) ||
    TERMINAL_STATUSES.has(String(session.status || '').toUpperCase()));

const describeSessionSim = (session) => {
  const sim = session?.sim || {};
  const channel = session?.channel || {};
  const parts = [];
  const label = sim.label || channel.label || '';
  const carrier = sim.carrier || channel.sim_carrier || '';
  if (label) parts.push(label);
  else if (carrier) parts.push(carrier);
  else parts.push('Office SIM');
  if (carrier && carrier !== parts[0]) parts.push(carrier);
  const slot = sim.slot ?? channel.sim_slot;
  if (slot !== null && slot !== undefined && slot !== '') {
    parts.push(`SIM ${slot}`);
  }
  const number = sim.phone_number || channel.sim_phone_number || '';
  if (number) parts.push(number);
  return parts.join(SEP);
};

const describeSessionChannel = (session) => {
  const channel = session?.channel || {};
  const sim = session?.sim || {};
  const parts = [];
  const label = channel.label || sim.label || '';
  const carrier = channel.sim_carrier || sim.carrier || '';
  if (label) parts.push(label);
  if (carrier && carrier !== label) parts.push(carrier);
  const slot = channel.sim_slot ?? sim.slot;
  if (slot !== null && slot !== undefined && slot !== '') {
    parts.push(`SIM slot ${slot}`);
  }
  const phone = channel.sim_phone_number || sim.phone_number || '';
  if (phone) parts.push(phone);
  return parts.join(SEP) || 'Gateway SIM channel';
};

const describeDtmfDisabledReason = (gateway, session) => {
  if (!gateway.sipEstablished) {
    return 'DTMF is available only after the browser SIP call is established.';
  }
  if (!gateway.activeLegAttached) {
    return 'DTMF requires the SIP call leg to be attached to this session.';
  }
  if (gateway.held) {
    return 'Resume the call before sending DTMF tones.';
  }
  if (gateway.endRequested) {
    return 'DTMF is unavailable while the call is ending.';
  }
  if (!gateway.registered || gateway.connectState !== 'connected') {
    return 'DTMF requires the browser softphone SIP connection to be registered.';
  }
  if (gateway.dtmfSending) {
    return 'Sending DTMF tone...';
  }
  if (gateway.holding) {
    return 'DTMF is unavailable while the hold state is changing.';
  }
  if (gateway.muted) {
    return 'DTMF is temporarily unavailable.';
  }
  return 'DTMF is not available right now.';
};

const PanelRow = ({ label, value, sub, badge, badgeTone }) => {
  const valueText = String(value ?? '').trim();
  const subText = String(sub ?? '').trim();
  const showSub = subText !== '' && subText !== valueText;
  return (
    <div className="msc-detail-row">
      <span className="msc-detail-label">{label}</span>
      <span className="msc-detail-value">
        <span className="msc-detail-main">
          {badge ? (
            <span className={`msc-mini-badge ${badgeTone || ''}`}>{badge}</span>
          ) : null}
          <span>{valueText || '-'}</span>
        </span>
        {showSub ? <span className="msc-detail-sub">{subText}</span> : null}
      </span>
    </div>
  );
};

const GatewayAlerts = ({ gateway, inline = false }) => {
  if (!gateway.actionError && !gateway.actionMessage) return null;
  return (
    <>
      {gateway.actionError ? (
        <div
          className={`msc-alert is-error${inline ? ' msc-inline-alert' : ''}`}
        >
          <AlertCircle size={15} />
          <span>{gateway.actionError}</span>
        </div>
      ) : null}
      {gateway.actionMessage ? (
        <div
          className={`msc-alert is-success${inline ? ' msc-inline-alert' : ''}`}
        >
          <CheckCircle2 size={15} />
          <span>{gateway.actionMessage}</span>
        </div>
      ) : null}
    </>
  );
};

const AudioBlockedBanner = ({ gateway }) => {
  if (!gateway.audioBlocked) return null;
  return (
    <div className="vgw-audio-banner" role="alert">
      <AlertCircle size={16} />
      <div>
        <strong>Browser blocked call audio playback</strong>
        <p>
          Playback must be allowed in this browser tab so you can hear the
          remote call audio. The gateway call status is unaffected.
        </p>
      </div>
      <button
        type="button"
        className="vgw-audio-btn"
        onClick={() => gateway.enableAudioPlayback()}
      >
        Enable browser audio
      </button>
    </div>
  );
};

const SetupView = ({
  gateway,
  chooser,
  notes,
  onNotesChange,
  onBack,
  onShowActiveCall,
  onStartCall
}) => {
  const ctx = gateway.context || null;

  useEffect(() => {
    gateway.refreshDevices();
    // Devices are refreshed once when setup opens; the hook also refreshes
    // them after connect, on focus and on devicechange.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const connectBusy =
    gateway.connectState === 'connecting' ||
    gateway.connectState === 'reconnecting';
  const actionBusy = Boolean(gateway.startingCall) || connectBusy;

  const assignment = ctx?.assignment || null;
  const gatewayInfo = ctx?.gateway || assignment?.gateway || null;
  const channel = ctx?.channel || assignment?.channel || null;
  const officeSim = ctx?.office_sim || { configured: false };

  const chooserPhone = chooser?.phone || '';
  const customerName = chooser
    ? getContactDisplayName(chooser.contact, chooserPhone)
    : 'Customer';
  const customerPhone =
    chooserPhone && String(chooserPhone).trim() !== String(customerName).trim()
      ? chooserPhone
      : null;

  let gatewayBadge = 'Not assigned';
  let gatewayTone = 'is-warn';
  const gatewaySubParts = [];
  if (gatewayInfo) {
    const statusText = String(gatewayInfo.status || '').trim();
    if (gatewayInfo.admin_enabled === false) {
      gatewayBadge = 'Disabled';
      gatewayTone = 'is-warn';
    } else if (!gatewayInfo.paired) {
      gatewayBadge = 'Not paired';
      gatewayTone = 'is-warn';
    } else if (
      gatewayInfo.online &&
      statusText.toUpperCase() === 'ONLINE'
    ) {
      gatewayBadge = 'Online';
      gatewayTone = 'is-ok';
    } else {
      gatewayBadge = statusText ? statusText.replace(/_/g, ' ') : 'Offline';
      gatewayTone = 'is-warn';
    }
    if (gatewayInfo.gateway_id) {
      gatewaySubParts.push(`ID ${gatewayInfo.gateway_id}`);
    }
    gatewaySubParts.push(
      gatewayInfo.admin_enabled === false
        ? 'Disabled by admin'
        : 'Enabled by admin'
    );
    gatewaySubParts.push(
      gatewayInfo.paired ? 'Paired' : 'Pairing not completed'
    );
    gatewaySubParts.push(
      gatewayInfo.last_heartbeat_at
        ? `Last heartbeat ${formatServerTime(gatewayInfo.last_heartbeat_at)}`
        : 'No gateway heartbeat yet'
    );
    if (gatewayInfo.firmware_version) {
      gatewaySubParts.push(`FW ${gatewayInfo.firmware_version}`);
    }
    if (gatewayInfo.software_version) {
      gatewaySubParts.push(`SW ${gatewayInfo.software_version}`);
    }
  }

  let channelBadge = 'Not assigned';
  let channelTone = 'is-warn';
  const channelSubParts = [];
  if (channel) {
    const statusText = String(channel.status || '').trim();
    if (channel.is_active === false) {
      channelBadge = 'Disabled';
      channelTone = 'is-warn';
    } else if (channel.online && statusText.toUpperCase() === 'ONLINE') {
      channelBadge = 'Online';
      channelTone = 'is-ok';
    } else {
      channelBadge = statusText ? statusText.replace(/_/g, ' ') : 'Offline';
      channelTone = 'is-warn';
    }
    if (channel.channel_id) {
      channelSubParts.push(`Channel ${channel.channel_id}`);
    }
    if (
      channel.sim_slot !== null &&
      channel.sim_slot !== undefined &&
      channel.sim_slot !== ''
    ) {
      channelSubParts.push(`SIM slot ${channel.sim_slot}`);
    }
    if (channel.sim_phone_number) {
      channelSubParts.push(channel.sim_phone_number);
    }
    if (channel.sim_carrier) channelSubParts.push(channel.sim_carrier);
    if (channel.is_active === false) {
      channelSubParts.push('Disabled by admin');
    }
    if (channel.last_status_reason) {
      channelSubParts.push(`Reason: ${channel.last_status_reason}`);
    }
    if (channel.last_heartbeat_at) {
      channelSubParts.push(
        `Last heartbeat ${formatServerTime(channel.last_heartbeat_at)}`
      );
    }
  }

  const officeSimParts = [];
  if (officeSim.configured) {
    if (officeSim.label) officeSimParts.push(officeSim.label);
    if (officeSim.carrier && officeSim.carrier !== officeSim.label) {
      officeSimParts.push(officeSim.carrier);
    }
    if (officeSim.phone_number) officeSimParts.push(officeSim.phone_number);
    if (
      officeSim.sim_slot !== null &&
      officeSim.sim_slot !== undefined &&
      officeSim.sim_slot !== ''
    ) {
      officeSimParts.push(`SIM slot ${officeSim.sim_slot}`);
    }
  }
  const officeSimOnline =
    Boolean(officeSim.configured) &&
    String(officeSim.status || '').toUpperCase() === 'ONLINE';
  const officeSimValue = officeSim.configured
    ? officeSimParts.join(SEP) || 'Configured Office SIM'
    : 'Not configured';
  const officeSimBadge = officeSim.configured
    ? officeSimOnline
      ? 'Online'
      : 'Offline'
    : 'Not configured';
  const officeSimTone = officeSimOnline ? 'is-ok' : 'is-warn';

  const sipConfigured = Boolean(assignment?.sip_credentials_configured);
  const sipValue = assignment
    ? `${assignment.sip_username || 'No SIP username'} @ ${
        assignment.sip_domain || 'no SIP domain'
      }`
    : 'Not configured';
  const sipSubParts = [];
  if (assignment) {
    sipSubParts.push(
      assignment.sip_ws_url
        ? `WSS: ${assignment.sip_ws_url}`
        : 'WSS URL not configured'
    );
    sipSubParts.push(
      assignment.has_sip_password
        ? 'SIP password stored (hidden)'
        : 'SIP password not set'
    );
    if (assignment.is_active === false) {
      sipSubParts.push('Assignment disabled');
    }
  }
  const sipBadge = assignment
    ? sipConfigured
      ? 'Configured'
      : 'Incomplete'
    : 'Not assigned';
  const sipTone = sipConfigured ? 'is-ok' : 'is-warn';

  let connectLabel = 'Disconnected';
  let connectTone = 'is-warn';
  if (gateway.connectState === 'connecting') {
    connectLabel = 'Connecting...';
    connectTone = 'is-pending';
  } else if (gateway.connectState === 'reconnecting') {
    connectLabel = 'Reconnecting...';
    connectTone = 'is-pending';
  } else if (gateway.connectState === 'error') {
    connectLabel = 'Connection error';
    connectTone = 'is-warn';
  } else if (gateway.registered && gateway.connectState === 'connected') {
    connectLabel = gateway.presenceOk
      ? 'Online'
      : 'Registered - waiting for presence';
    connectTone = gateway.presenceOk ? 'is-ok' : 'is-pending';
  } else if (gateway.registered) {
    connectLabel = 'Registered';
    connectTone = gateway.presenceOk ? 'is-ok' : 'is-pending';
  }

  const showConnect =
    !gateway.registered &&
    gateway.connectState !== 'error' &&
    gateway.connectState !== 'reconnecting';
  const showReconnect =
    gateway.connectState === 'error' ||
    gateway.connectState === 'reconnecting';
  const showDisconnect = Boolean(
    gateway.canDisconnect &&
      (gateway.registered ||
        gateway.connectState === 'connecting' ||
        gateway.connectState === 'reconnecting' ||
        gateway.connectState === 'error')
  );

  let notifLabel = 'Not requested';
  let notifTone = 'is-warn';
  if (gateway.notificationPermission === 'granted') {
    notifLabel = 'Allowed';
    notifTone = 'is-ok';
  } else if (gateway.notificationPermission === 'denied') {
    notifLabel = 'Blocked';
    notifTone = 'is-warn';
  } else if (gateway.notificationPermission === 'unsupported') {
    notifLabel = 'Not supported';
    notifTone = 'is-warn';
  }
  const notifDisabled =
    gateway.notificationPermission === 'granted' ||
    gateway.notificationPermission === 'unsupported';

  return (
    <div className="msc-body vgw-body">
      <div className="vgw-toolbar">
        <button
          type="button"
          className="msc-back-btn"
          onClick={onBack}
          disabled={actionBusy}
        >
          <ArrowLeft size={14} /> Change calling method
        </button>
        <button
          type="button"
          className="vgw-refresh-btn"
          onClick={() => gateway.refreshContext()}
          disabled={gateway.contextLoading || Boolean(gateway.startingCall)}
        >
          <RefreshCw
            size={14}
            className={gateway.contextLoading ? 'msc-spin' : undefined}
          />
          Refresh
        </button>
      </div>

      <GatewayAlerts gateway={gateway} />

      {gateway.contextLoading && !ctx ? (
        <div className="msc-loading">
          <Loader2 size={20} className="msc-spin" />
          <span>
            Checking Voice Gateway assignment, gateway health and SIP setup...
          </span>
        </div>
      ) : !ctx && gateway.contextError ? (
        <>
          <div className="msc-error-panel">
            <AlertCircle size={18} />
            <div>
              <strong>Could not check Voice Gateway availability</strong>
              <p>{gateway.contextError}</p>
            </div>
          </div>
          <div className="msc-actions">
            <button
              type="button"
              className="msc-btn-secondary"
              onClick={() => gateway.refreshContext()}
              disabled={gateway.contextLoading}
            >
              <RefreshCw size={14} /> Retry check
            </button>
          </div>
        </>
      ) : !ctx ? (
        <>
          <div className="msc-error-panel">
            <AlertCircle size={18} />
            <div>
              <strong>Voice Gateway availability not checked</strong>
              <p>
                Refresh to check your assignment, gateway connection and SIP
                configuration before calling.
              </p>
            </div>
          </div>
          <div className="msc-actions">
            <button
              type="button"
              className="msc-btn-secondary"
              onClick={() => gateway.refreshContext()}
              disabled={gateway.contextLoading}
            >
              <RefreshCw size={14} /> Check availability
            </button>
          </div>
        </>
      ) : (
        <>
          {gateway.contextError ? (
            <div className="vgw-alert is-warn">
              <AlertCircle size={15} />
              <span>
                Could not refresh Voice Gateway availability: {gateway.contextError}
              </span>
            </div>
          ) : null}

          {!gateway.gatewayReady ? (
            <div className="vgw-alert is-error">
              <AlertCircle size={16} />
              <div>
                <strong>Voice Gateway calling is not ready</strong>
                {gateway.contextFailureCode ? (
                  <span className="vgw-alert-code">
                    {gateway.contextFailureCode}
                  </span>
                ) : null}
                {gateway.contextFailureMessage ? (
                  <p>{gateway.contextFailureMessage}</p>
                ) : null}
                {gateway.contextGuidance ? (
                  <p className="vgw-guidance">{gateway.contextGuidance}</p>
                ) : null}
              </div>
            </div>
          ) : null}

          {gateway.sipWarning ? (
            <div className="vgw-alert is-warn">
              <AlertCircle size={15} />
              <span>{gateway.sipWarning}</span>
            </div>
          ) : null}

          <div className="msc-summary-grid">
            <PanelRow
              label="Customer"
              value={customerName}
              sub={customerPhone}
            />
            <PanelRow
              label="Employee"
              value={assignment?.employee_name || 'Not assigned'}
              sub={
                assignment
                  ? assignment.is_active === false
                    ? 'Assignment disabled by admin'
                    : 'Active Voice Gateway assignment'
                  : 'No Voice Gateway assignment'
              }
            />
            <PanelRow
              label="Voice Gateway"
              value={gatewayInfo?.name || 'Not assigned'}
              badge={gatewayBadge}
              badgeTone={gatewayTone}
              sub={gatewaySubParts.join(SEP)}
            />
            <PanelRow
              label="SIM channel"
              value={
                channel
                  ? channel.label || channel.sim_carrier || 'Office SIM channel'
                  : 'Not assigned'
              }
              badge={channelBadge}
              badgeTone={channelTone}
              sub={channelSubParts.join(SEP)}
            />
            <PanelRow
              label="Office SIM"
              value={officeSimValue}
              badge={officeSimBadge}
              badgeTone={officeSimTone}
              sub={
                officeSim.configured
                  ? 'Customer calls are placed from this assigned gateway SIM channel only.'
                  : 'No Office SIM channel is assigned to your account.'
              }
            />
            <PanelRow
              label="SIP assignment"
              value={sipValue}
              badge={sipBadge}
              badgeTone={sipTone}
              sub={sipSubParts.join(SEP)}
            />
          </div>

          <div className="vgw-status-card">
            <div className="vgw-card-head">
              <span className="vgw-card-title">
                <Wifi size={15} /> Browser softphone (SIP / WebRTC)
              </span>
              <span className={`vgw-badge ${connectTone}`}>
                {connectLabel}
              </span>
            </div>
            <div className="vgw-status-rows">
              <div>
                <span>SIP registration</span>
                <strong>{gateway.registered ? 'Registered' : 'Not registered'}</strong>
              </div>
              <div>
                <span>Server presence</span>
                <strong>
                  {gateway.presenceOk
                    ? 'Confirmed online'
                    : gateway.registered
                      ? 'Waiting for confirmation'
                      : 'Offline'}
                </strong>
              </div>
              <div>
                <span>CRM softphone record</span>
                <strong>{gateway.softphoneOnline ? 'Online' : 'Offline'}</strong>
              </div>
              <div>
                <span>Browser WebRTC audio</span>
                <strong>{gateway.audioSupported ? 'Supported' : 'Not supported'}</strong>
              </div>
            </div>

            {gateway.connectError ? (
              <div className="vgw-alert is-error">
                <AlertCircle size={15} />
                <span>{gateway.connectError}</span>
              </div>
            ) : null}
            {gateway.presenceError ? (
              <div className="vgw-alert is-error">
                <AlertCircle size={15} />
                <span>{gateway.presenceError}</span>
              </div>
            ) : null}

            <div className="vgw-card-actions">
              {showConnect ? (
                <button
                  type="button"
                  className="msc-btn-primary msc-btn-sm"
                  onClick={() => gateway.connect()}
                  disabled={!gateway.canConnect}
                >
                  {gateway.connectState === 'connecting' ? (
                    <>
                      <Loader2 size={14} className="msc-spin" /> Connecting
                      browser softphone...
                    </>
                  ) : (
                    <>
                      <Wifi size={14} /> Connect browser softphone
                    </>
                  )}
                </button>
              ) : null}
              {showReconnect ? (
                <button
                  type="button"
                  className="msc-btn-secondary msc-btn-sm"
                  onClick={() => gateway.reconnect()}
                  disabled={!gateway.canReconnect}
                >
                  <RefreshCw size={14} />{' '}
                  {gateway.connectState === 'reconnecting'
                    ? 'Reconnecting...'
                    : 'Reconnect browser softphone'}
                </button>
              ) : null}
              {showDisconnect ? (
                <button
                  type="button"
                  className="msc-btn-secondary msc-btn-sm"
                  onClick={() => gateway.disconnect()}
                  disabled={!gateway.canDisconnect}
                >
                  <PhoneOff size={14} /> Disconnect
                </button>
              ) : null}
            </div>

            {!gateway.registered && gateway.connectBlockReason ? (
              <p className="vgw-hint">{gateway.connectBlockReason}</p>
            ) : null}
            <p className="vgw-hint">
              SIP registration and call audio run in this browser tab. Keep the
              tab open while connected; the server marks the softphone offline
              if browser heartbeats stop.
            </p>
          </div>

          <div className="vgw-card">
            <div className="vgw-card-head">
              <span className="vgw-card-title">
                <Headphones size={15} /> Audio devices
              </span>
              <button
                type="button"
                className="msc-btn-link vgw-inline-action"
                onClick={() => gateway.refreshDevices()}
              >
                <RefreshCw size={13} /> Refresh devices
              </button>
            </div>

            {gateway.devicesError ? (
              <div className="vgw-alert is-error">
                <AlertCircle size={15} />
                <span>{gateway.devicesError}</span>
              </div>
            ) : null}
            {!gateway.devicesLoaded ? (
              <p className="vgw-hint">
                Checking available microphones and speakers...
              </p>
            ) : null}

            <div className="vgw-device-grid">
              <label className="vgw-field" htmlFor="vgw-mic-select">
                Microphone / headset input
                <select
                  id="vgw-mic-select"
                  value={gateway.micDeviceId}
                  onChange={(event) =>
                    gateway.selectMicDeviceId(event.target.value)
                  }
                  disabled={!gateway.audioSupported}
                >
                  <option value="">System default microphone</option>
                  {(gateway.devices?.microphones || []).map((device, index) => (
                    <option
                      key={device.deviceId || `vgw-mic-${index}`}
                      value={device.deviceId}
                    >
                      {device.label || `Microphone ${index + 1}`}
                    </option>
                  ))}
                </select>
              </label>
              <label className="vgw-field" htmlFor="vgw-speaker-select">
                Speaker / headset output
                <select
                  id="vgw-speaker-select"
                  value={gateway.speakerDeviceId}
                  onChange={(event) =>
                    gateway.selectSpeakerDeviceId(event.target.value)
                  }
                  disabled={!gateway.speakerSelectionSupported}
                >
                  <option value="">
                    {gateway.speakerSelectionSupported
                      ? 'System default speaker'
                      : 'Speaker selection not supported'}
                  </option>
                  {(gateway.devices?.speakers || []).map((device, index) => (
                    <option
                      key={device.deviceId || `vgw-speaker-${index}`}
                      value={device.deviceId}
                    >
                      {device.label || `Speaker ${index + 1}`}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            {!gateway.speakerSelectionSupported ? (
              <p className="vgw-hint">
                This browser cannot select the speaker from the page. Choose the
                output device in your operating system sound settings instead.
              </p>
            ) : null}
            <p className="vgw-hint">
              Connecting asks for microphone permission. The selected microphone
              applies to the next WebRTC connection; a connected call keeps the
              microphone it started with. Headset selection depends on the
              browser and operating system exposing the device.
            </p>
          </div>

          <div className="vgw-card">
            <div className="vgw-card-head">
              <span className="vgw-card-title">
                <Bell size={15} /> Incoming call notifications
              </span>
              <span className={`vgw-badge ${notifTone}`}>{notifLabel}</span>
            </div>
            <p className="vgw-hint">
              Desktop notifications alert you to incoming Voice Gateway calls
              while this browser tab is open.
              {gateway.notificationPermission === 'denied'
                ? ' Notifications are blocked in the browser site settings; allow them there to receive alerts.'
                : ''}
            </p>
            <div className="vgw-card-actions">
              <button
                type="button"
                className="msc-btn-secondary msc-btn-sm"
                onClick={() => gateway.requestNotifications()}
                disabled={notifDisabled}
              >
                <Bell size={14} />{' '}
                {gateway.notificationPermission === 'granted'
                  ? 'Notifications enabled'
                  : 'Enable notifications'}
              </button>
            </div>
          </div>

          {gateway.busy ? (
            <div className="vgw-active-panel">
              <PhoneIncoming size={18} />
              <div>
                <strong>Voice Gateway call in progress</strong>
                <p>
                  This account already has an active gateway call or an incoming
                  call waiting. Open the live call view to answer or manage it.
                </p>
              </div>
            </div>
          ) : gateway.canStartCall ? (
            <div className="msc-ready-panel">
              <CheckCircle2 size={18} />
              <div>
                <strong>Ready to start a Voice Gateway call</strong>
                <p>
                  Start opens the CRM call session and sends the SIP invitation
                  from this browser tab. Customer audio uses WebRTC and the
                  customer is called through the assigned Voice Gateway and
                  Office SIM. Final status, duration and logs come only from
                  authenticated gateway reports.
                </p>
              </div>
            </div>
          ) : null}

          <label className="vgw-field" htmlFor="vgw-call-notes">
            <span className="vgw-field-label">
              <FileText size={14} /> Call notes (optional)
            </span>
            <textarea
              id="vgw-call-notes"
              className="msc-textarea"
              rows={2}
              maxLength={2000}
              value={notes}
              onChange={(event) => onNotesChange?.(event.target.value)}
              placeholder="Context for this call, e.g. customer requirement or follow-up..."
            />
          </label>

          <div className="msc-actions">
            {gateway.busy ? (
              <button
                type="button"
                className="msc-btn-secondary"
                onClick={onShowActiveCall}
              >
                <PhoneCall size={14} /> Show active call
              </button>
            ) : null}
            <button
              type="button"
              className="msc-btn-primary"
              onClick={onStartCall}
              disabled={!gateway.canStartCall || gateway.startingCall}
            >
              {gateway.startingCall ? (
                <>
                  <Loader2 size={16} className="msc-spin" /> Starting gateway
                  call...
                </>
              ) : (
                <>
                  <PhoneCall size={16} /> Start gateway call
                </>
              )}
            </button>
          </div>

          {!gateway.canStartCall &&
          !gateway.startingCall &&
          gateway.startBlockedReason ? (
            <p className="msc-hint vgw-block-reason">
              {gateway.startBlockedReason}
            </p>
          ) : null}

          <p className="msc-hint vgw-foot-hint">
            Voice Gateway calls use this browser tab&apos;s microphone and
            speaker over WebRTC to the assigned gateway, which places the call
            through its configured Office SIM only. Closing or minimizing the
            browser tab does not end a call that the gateway already placed. Call
            status, duration and CRM call logs are authoritative only after
            authenticated gateway events.
          </p>
        </>
      )}
    </div>
  );
};

const LiveView = ({ gateway, onViewCallLogs }) => {
  const session = gateway.session || null;
  const pendingIncoming = gateway.pendingIncoming || null;
  const contextGatewayName = gateway.context?.gateway?.name || null;

  if (!session && pendingIncoming) {
    const name =
      pendingIncoming.fromName ||
      pendingIncoming.fromNumber ||
      'Unknown caller';
    const phone =
      pendingIncoming.fromName &&
      pendingIncoming.fromNumber &&
      String(pendingIncoming.fromNumber).trim() !==
        String(pendingIncoming.fromName).trim()
        ? pendingIncoming.fromNumber
        : null;
    return (
      <>
        <div className="msc-call-hero vgw-live-hero">
          <div className="msc-incall-top">
            <span className="msc-incall-sim-pill">
              <Smartphone size={13} />
              <span>Incoming Voice Gateway call</span>
            </span>
          </div>
          <div className="msc-incall-avatar is-pending" aria-hidden="true">
            {getInitials(name, phone)}
          </div>
          <h3 id="msc-popup-title" className="msc-incall-name">
            {name}
          </h3>
          {phone ? <span className="msc-incall-phone">{phone}</span> : null}
          <div className="msc-incall-status-pill" role="status">
            <span className="msc-incall-status-dot is-pending" />
            <span>
              {gateway.answering
                ? 'Answering incoming call...'
                : gateway.rejecting
                  ? 'Declining incoming call...'
                  : 'Incoming call - awaiting CRM identification'}
            </span>
          </div>
          <p className="msc-status-desc">
            The browser received a SIP invitation. Waiting for the CRM gateway
            session to attach so the customer and gateway-recorded call details
            can be confirmed.
          </p>
        </div>

        <div className="vgw-live-controls">
          <button
            type="button"
            className="vgw-answer-btn"
            onClick={() => gateway.answerIncoming()}
            disabled={!gateway.canAnswer}
          >
            {gateway.answering ? (
              <>
                <Loader2 size={16} className="msc-spin" /> Answering...
              </>
            ) : (
              <>
                <PhoneIncoming size={16} /> Answer
              </>
            )}
          </button>
          <button
            type="button"
            className="msc-btn-danger vgw-decline-btn"
            onClick={() => gateway.rejectIncoming()}
            disabled={!gateway.canReject}
          >
            {gateway.rejecting ? (
              <>
                <Loader2 size={16} className="msc-spin" /> Declining...
              </>
            ) : (
              <>
                <PhoneOff size={16} /> Decline
              </>
            )}
          </button>
        </div>

        <p className="vgw-note">
          Answer and Decline require the SIP invitation to still be ringing in
          this tab. The registered gateway session, customer mapping and final
          call status come from the CRM server, not from browser audio state.
        </p>

        <GatewayAlerts gateway={gateway} inline />
      </>
    );
  }

  if (!session) {
    return (
      <div className="msc-body vgw-body">
        <div className="vgw-alert is-info">
          <AlertCircle size={16} />
          <span>
            No Voice Gateway call is active in this tab. Open the calling method
            chooser to start a new gateway call.
          </span>
        </div>
        <GatewayAlerts gateway={gateway} />
      </div>
    );
  }

  const status = String(session.status || 'CREATED').toUpperCase();
  const terminal = isTerminalSession(session);
  const statusMeta = gateway.statusMeta || null;
  const statusLabel =
    session.status_label || statusMeta?.label || status.replace(/_/g, ' ');
  const statusTone = statusMeta?.tone || 'is-pending';
  const direction = String(session.direction || 'OUTBOUND').toUpperCase();

  let displayDuration = null;
  if (!terminal && status === 'CONNECTED') {
    const answeredDate = parseServerDate(session.answered_at);
    if (answeredDate) {
      displayDuration = Math.max(
        0,
        Math.floor((Number(gateway.nowTick) - answeredDate.getTime()) / 1000)
      );
    }
  } else if (terminal) {
    const finalDuration = Number(session.duration_seconds);
    if (Number.isFinite(finalDuration) && finalDuration > 0) {
      displayDuration = Math.floor(finalDuration);
    }
  }
  const showDuration = displayDuration !== null;

  const gatewayLabel =
    session.gateway?.name ||
    session.gateway?.gateway_id ||
    contextGatewayName ||
    'Voice Gateway';
  const simPillText = `${describeSessionSim(session)}${SEP}${gatewayLabel}`;

  const customerName =
    session.customer_name ||
    session.lead_name ||
    session.customer_phone ||
    'Unknown caller';
  const customerPhone =
    session.customer_phone &&
    String(session.customer_phone).trim() !== String(customerName).trim()
      ? session.customer_phone
      : null;

  const isInboundRinging =
    !terminal && status === 'RINGING' && direction === 'INBOUND';
  const showCancel = !terminal && status === 'CREATED';
  const showEnd =
    !terminal && (status === 'RINGING' || status === 'CONNECTED');
  const showCallControls =
    !terminal && (status === 'RINGING' || status === 'CONNECTED');

  const showFailurePanel = Boolean(
    session.failure_code ||
      session.failure_message ||
      (terminal && status === 'FAILED')
  );

  const historyEntries = Array.isArray(session.status_history)
    ? [...session.status_history].reverse()
    : [];

  const evidence =
    gateway.audioEvidence && typeof gateway.audioEvidence === 'object'
      ? gateway.audioEvidence
      : {};

  const microphones = gateway.devices?.microphones || [];
  const selectedMic = microphones.find(
    (device) => device.deviceId === gateway.micDeviceId
  );
  const micLabel = gateway.micDeviceId
    ? selectedMic?.label || 'Selected microphone unavailable'
    : 'System default microphone';

  let speakerLabel = 'System default speaker';
  if (!gateway.speakerSelectionSupported) {
    speakerLabel = 'Controlled by OS / browser does not support selection';
  } else if (gateway.speakerDeviceId) {
    const selectedSpeaker = (gateway.devices?.speakers || []).find(
      (device) => device.deviceId === gateway.speakerDeviceId
    );
    speakerLabel = selectedSpeaker?.label || 'Selected speaker unavailable';
  }

  const createdTime = formatServerTime(session.created_at);
  const ringingTime = formatServerTime(session.ringing_at);
  const answeredTime = formatServerTime(session.answered_at);
  const endedTime = formatServerTime(session.ended_at);
  const confirmedTime = formatServerTime(session.gateway_confirmed_at);
  const finalizedTime = formatServerTime(session.log_finalized_at);

  const directionLabel =
    direction === 'INBOUND'
      ? 'Inbound - customer to gateway SIM'
      : 'Outbound - browser to gateway SIM to customer';

  const gatewayValue =
    session.gateway?.name ||
    contextGatewayName ||
    session.gateway?.gateway_id ||
    'Voice Gateway';
  const gatewaySub =
    session.gateway?.gateway_id
      ? `Gateway ${session.gateway.gateway_id}`
      : null;
  const channelId = session.channel?.channel_id;
  const channelSubParts = [];
  if (channelId) channelSubParts.push(`Channel ${channelId}`);
  channelSubParts.push(`Voice Gateway: ${gatewayLabel}`);

  return (
    <>
      <div className="msc-call-hero vgw-live-hero">
        <div className="msc-incall-top">
          <span className="msc-incall-sim-pill" title={simPillText}>
            <Smartphone size={13} />
            <span>{simPillText}</span>
          </span>
        </div>
        <div
          className={`msc-incall-avatar ${statusTone}`}
          aria-hidden="true"
        >
          {getInitials(customerName, session.customer_phone)}
        </div>
        <h3 id="msc-popup-title" className="msc-incall-name">
          {customerName}
        </h3>
        {customerPhone ? (
          <span className="msc-incall-phone">{customerPhone}</span>
        ) : null}
        <div className="msc-incall-status-pill" role="status">
          <span className={`msc-incall-status-dot ${statusTone}`} />
          <span>{statusLabel}</span>
          {showDuration ? (
            <>
              <span className="msc-incall-divider" />
              <span className="msc-incall-duration">
                {formatDuration(displayDuration)}
              </span>
            </>
          ) : null}
        </div>
        {statusMeta?.description ? (
          <p className="msc-status-desc">{statusMeta.description}</p>
        ) : null}

        {showFailurePanel ? (
          <div
            className={`msc-failure-panel ${
              status === 'CANCELLED' ? 'is-neutral' : ''
            }`}
          >
            <AlertCircle size={16} />
            <div>
              {session.failure_code ? (
                <span className="msc-failure-code">{session.failure_code}</span>
              ) : null}
              {session.failure_message ? (
                <p>{session.failure_message}</p>
              ) : null}
              {gateway.sessionGuidance ? (
                <p className="msc-guidance">{gateway.sessionGuidance}</p>
              ) : null}
            </div>
          </div>
        ) : null}
      </div>

      <AudioBlockedBanner gateway={gateway} />

      <div className="msc-incall-controls vgw-live-controls">
        {isInboundRinging ? (
          <>
            <button
              type="button"
              className="vgw-answer-btn"
              onClick={() => gateway.answerIncoming()}
              disabled={!gateway.canAnswer}
            >
              {gateway.answering ? (
                <>
                  <Loader2 size={16} className="msc-spin" /> Answering...
                </>
              ) : (
                <>
                  <PhoneIncoming size={16} /> Answer
                </>
              )}
            </button>
            <button
              type="button"
              className="msc-btn-danger vgw-decline-btn"
              onClick={() => gateway.rejectIncoming()}
              disabled={!gateway.canReject}
            >
              {gateway.rejecting ? (
                <>
                  <Loader2 size={16} className="msc-spin" /> Declining...
                </>
              ) : (
                <>
                  <PhoneOff size={16} /> Decline
                </>
              )}
            </button>
          </>
        ) : null}

        {showCancel ? (
          <button
            type="button"
            className="msc-btn-danger msc-incall-cancel-btn vgw-cancel-btn"
            onClick={() => gateway.cancelCall()}
            disabled={!gateway.canCancel}
          >
            {gateway.cancelling ? (
              <>
                <Loader2 size={15} className="msc-spin" /> Cancelling...
              </>
            ) : (
              <>
                <PhoneOff size={15} /> Cancel before confirmation
              </>
            )}
          </button>
        ) : null}

        {showEnd ? (
          <button
            type="button"
            className={`msc-incall-end-btn ${
              gateway.endRequested && !terminal ? 'is-pending' : ''
            }`}
            onClick={() => gateway.endCall()}
            disabled={!gateway.canEnd || !gateway.activeLegAttached}
          >
            {gateway.ending ? (
              <>
                <Loader2 size={16} className="msc-spin" /> Ending...
              </>
            ) : gateway.endRequested && !terminal ? (
              <>
                <Clock size={16} /> End requested - waiting for gateway
              </>
            ) : (
              <>
                <PhoneOff size={16} /> End Call
              </>
            )}
          </button>
        ) : null}

        {terminal ? (
          <>
            {session.call_log_id ? (
              <button
                type="button"
                className="msc-btn-secondary"
                onClick={() => {
                  gateway.dismissSession(session.session_id);
                  onViewCallLogs();
                }}
              >
                View Call Logs
              </button>
            ) : null}
            <button
              type="button"
              className="msc-btn-secondary"
              onClick={() => gateway.dismissSession(session.session_id)}
            >
              <PhoneOff size={15} /> Dismiss
            </button>
          </>
        ) : null}

        {showCancel &&
        !gateway.canCancel &&
        !gateway.cancelling ? (
          <span className="msc-end-note">
            The gateway already confirmed this call, so pending-call cancel is
            no longer available. End the call from the SIP controls; the final
            status comes from the gateway.
          </span>
        ) : null}

        {showEnd &&
        !gateway.activeLegAttached &&
        !gateway.endRequested ? (
          <span className="msc-end-note">
            End Call is disabled because the browser SIP call leg is not
            attached to this session. Waiting for the gateway to report the
            outcome.
          </span>
        ) : null}
      </div>

      {!terminal && status === 'CONNECTED' && !gateway.sipEstablished ? (
        <p className="vgw-note">
          The Voice Gateway confirmed the call is connected, but the browser
          SIP media session is not established yet. Audio controls stay
          disabled until the SIP call is established.
        </p>
      ) : null}

      {!terminal &&
      gateway.sipEstablished &&
      status !== 'CONNECTED' &&
      status !== 'ENDED' ? (
        <p className="vgw-note">
          The browser SIP call leg is established, but the CRM status remains
          &quot;{statusLabel}&quot; until the Voice Gateway confirms the call
          state.
        </p>
      ) : null}

      {!terminal && !gateway.activeLegAttached ? (
        <p className="vgw-note">
          The browser SIP call leg is not attached to this call session, so
          browser call controls are disabled. Status and logs still come from
          the Voice Gateway.
        </p>
      ) : null}

      {gateway.endRequested && !terminal ? (
        <p className="msc-hint msc-end-hint">
          End was requested from this browser. This screen changes to the final
          status only after the Voice Gateway confirms the call ended; duration
          and outcome stay unconfirmed until then.
        </p>
      ) : null}

      <GatewayAlerts gateway={gateway} inline />

      {showCallControls ? (
        <section
          className="vgw-control-panel"
          aria-label="Voice Gateway call controls"
        >
          <div className="vgw-control-grid">
            <button
              type="button"
              className={`vgw-control-btn ${gateway.muted ? 'is-active' : ''}`}
              onClick={() => gateway.toggleMute()}
              disabled={!gateway.canMute}
              aria-pressed={Boolean(gateway.muted)}
            >
              {gateway.muted ? <MicOff size={16} /> : <Mic size={16} />}
              {gateway.muted ? 'Unmute' : 'Mute'}
            </button>
            <button
              type="button"
              className={`vgw-control-btn ${gateway.held ? 'is-active' : ''}`}
              onClick={() => gateway.toggleHold()}
              disabled={!gateway.canHold}
              aria-pressed={Boolean(gateway.held)}
            >
              {gateway.holding ? (
                <Loader2 size={16} className="msc-spin" />
              ) : gateway.held ? (
                <Play size={16} />
              ) : (
                <Pause size={16} />
              )}
              {gateway.holding
                ? 'Updating hold...'
                : gateway.held
                  ? 'Resume'
                  : 'Hold'}
            </button>
          </div>

          <div className="vgw-dtmf">
            <div className="vgw-dtmf-head">
              <span className="msc-section-title">
                <Hash size={14} /> DTMF keypad
              </span>
              <span className="vgw-dtmf-caption">
                Sent over SIP INFO after connection
              </span>
            </div>
            <div
              className="vgw-dtmf-grid"
              role="group"
              aria-label="DTMF keypad"
            >
              {DTMF_TONES.map((tone) => (
                <button
                  key={tone}
                  type="button"
                  className="vgw-dtmf-key"
                  onClick={() => gateway.sendDtmf(tone)}
                  disabled={!gateway.canDtmf}
                  aria-label={`Send DTMF ${tone}`}
                >
                  {tone}
                </button>
              ))}
            </div>
            {gateway.dtmfSending ? (
              <p className="vgw-note">Sending DTMF tone...</p>
            ) : null}
            {!gateway.canDtmf && !gateway.dtmfSending ? (
              <p className="vgw-note">
                {describeDtmfDisabledReason(gateway, session)}
              </p>
            ) : null}
          </div>
        </section>
      ) : null}

      {terminal ? (
        <p className="vgw-note vgw-terminal-note">
          {session.call_log_id
            ? `Call log #${session.call_log_id} was finalized by the CRM from the gateway-confirmed call status.`
            : 'No CRM call log was created for this session. Calls cancelled or failed before gateway confirmation are never logged from browser evidence alone.'}
        </p>
      ) : null}

      <div className="msc-details">
        <PanelRow
          label="Customer"
          value={customerName}
          sub={customerPhone}
        />
        <PanelRow
          label="Direction"
          value={directionLabel}
          sub={session.call_origin || null}
        />
        <PanelRow
          label="Calling method"
          value={session.calling_method_label || 'Call via Voice Gateway'}
          sub="CRM browser softphone via Voice Gateway"
        />
        <PanelRow
          label="Employee"
          value={
            session.employee_name ||
            gateway.context?.assignment?.employee_name ||
            '-'
          }
        />
        <PanelRow
          label="Voice Gateway"
          value={gatewayValue}
          sub={gatewaySub}
        />
        <PanelRow
          label="SIM channel"
          value={describeSessionChannel(session)}
          sub={channelSubParts.join(SEP)}
        />
        {createdTime ? (
          <PanelRow label="Created" value={createdTime} />
        ) : null}
        {ringingTime ? (
          <PanelRow label="Ringing" value={ringingTime} />
        ) : null}
        {answeredTime ? (
          <PanelRow label="Answered" value={answeredTime} />
        ) : null}
        {endedTime ? <PanelRow label="Ended" value={endedTime} /> : null}
        <PanelRow
          label="Gateway confirmation"
          value={
            session.gateway_confirmed
              ? 'Confirmed by Voice Gateway'
              : terminal
                ? 'Not confirmed - call ended first'
                : 'Not confirmed yet'
          }
          badge={session.gateway_confirmed ? 'Confirmed' : 'Pending'}
          badgeTone={session.gateway_confirmed ? 'is-ok' : 'is-warn'}
          sub={
            session.gateway_confirmed
              ? confirmedTime
                ? `Confirmed at ${confirmedTime} by authenticated gateway event.`
                : 'Confirmed by authenticated gateway event.'
              : 'Status, duration and logs are authoritative only after an authenticated gateway event.'
          }
        />
        <PanelRow
          label="CRM call log"
          value={
            session.call_log_id
              ? `Call log #${session.call_log_id}`
              : terminal
                ? 'No call log created'
                : 'Created after gateway confirmation'
          }
          sub={
            session.call_log_id
              ? finalizedTime
                ? `Finalized ${finalizedTime}`
                : 'Finalized from gateway-confirmed call status.'
              : 'Browser-side cancellations and failures never create a call log.'
          }
        />
        <PanelRow
          label="Session ID"
          value={session.session_id}
          sub={
            session.idempotency_key
              ? 'Idempotent server call session'
              : null
          }
        />
        <PanelRow label="Call notes" value={session.notes || 'None'} />
      </div>

      {historyEntries.length > 0 ? (
        <details className="msc-history">
          <summary>
            Status history ({historyEntries.length})
            <ChevronDown size={14} />
          </summary>
          <ul>
            {historyEntries.map((entry, index) => {
              const entryStatus = String(entry?.status || '').toUpperCase();
              const entryLabel =
                entry?.label ||
                entryStatus.replace(/_/g, ' ') ||
                'Status update';
              return (
                <li
                  key={`${entryStatus}-${entry?.at || index}-${index}`}
                  className="msc-history-item"
                >
                  <span className="msc-history-dot" />
                  <span className="msc-history-label">
                    {entryLabel}
                    {entry?.failure_code ? (
                      <code>{entry.failure_code}</code>
                    ) : null}
                  </span>
                  <span className="msc-history-time">
                    {formatServerTime(entry?.at)}
                  </span>
                </li>
              );
            })}
          </ul>
        </details>
      ) : null}

      <section
        className="vgw-evidence"
        aria-label="Browser audio and WebRTC evidence"
      >
        <div className="vgw-evidence-head">
          <span className="msc-section-title">
            <Headphones size={14} /> Browser audio &amp; WebRTC
          </span>
          <span className="vgw-evidence-tag">
            Non-authoritative diagnostics
          </span>
        </div>
        <div className="vgw-evidence-grid">
          <div>
            <span>Audio status</span>
            <strong>{gateway.audioStatus || 'IDLE'}</strong>
          </div>
          <div>
            <span>Peer connection</span>
            <strong>{gateway.peerConnectionState || '-'}</strong>
          </div>
          <div>
            <span>ICE connection</span>
            <strong>{gateway.iceConnectionState || '-'}</strong>
          </div>
          <div>
            <span>Remote audio track</span>
            <strong>
              {typeof evidence.remote_audio_track === 'boolean'
                ? evidence.remote_audio_track
                  ? 'Live track'
                  : 'Not present'
                : '-'}
            </strong>
          </div>
          <div>
            <span>Audio element paused</span>
            <strong>
              {typeof evidence.audio_paused === 'boolean'
                ? evidence.audio_paused
                  ? 'Yes'
                  : 'No'
                : '-'}
            </strong>
          </div>
          <div>
            <span>Audio ready state</span>
            <strong>
              {evidence.audio_ready_state !== undefined &&
              evidence.audio_ready_state !== null
                ? String(evidence.audio_ready_state)
                : '-'}
            </strong>
          </div>
          <div>
            <span>Selected microphone</span>
            <strong>{micLabel}</strong>
          </div>
          <div>
            <span>Speaker output</span>
            <strong>{speakerLabel}</strong>
          </div>
        </div>
        {evidence.audio_error ? (
          <p className="vgw-note">
            Last browser audio error: {String(evidence.audio_error)}
          </p>
        ) : null}
        <p className="vgw-note">
          Browser audio and WebRTC states are shown for diagnostics only. They
          never determine CRM call status, duration or logging; those come only
          from authenticated Voice Gateway events.
        </p>
      </section>

      <div className="msc-popup-foot">
        <span>
          <User size={13} />{' '}
          {session.employee_name ||
            gateway.context?.assignment?.employee_name ||
            'Employee'}
        </span>
        <span>Source: Voice Gateway WebRTC</span>
      </div>
    </>
  );
};

export default function VoiceGatewayPanel({
  gateway,
  mode = 'setup',
  chooser,
  notes = '',
  onNotesChange,
  onBack,
  onShowActiveCall,
  onStartCall
}) {
  const navigate = useNavigate();
  if (!gateway) return null;
  if (mode === 'live') {
    return <LiveView gateway={gateway} onViewCallLogs={() => navigate('/communication/calls')} />;
  }
  return (
    <SetupView
      gateway={gateway}
      chooser={chooser}
      notes={notes}
      onNotesChange={onNotesChange}
      onBack={onBack}
      onShowActiveCall={onShowActiveCall}
      onStartCall={onStartCall}
    />
  );
}
