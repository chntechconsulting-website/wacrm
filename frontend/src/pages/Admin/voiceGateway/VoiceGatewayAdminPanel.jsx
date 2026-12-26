import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  CheckCircle,
  Info,
  PhoneCall,
  Plus,
  RefreshCw,
  Server,
  Smartphone,
  UserCheck,
  X,
} from 'lucide-react';
import API from '../../../services/api';
import GatewayCard from './GatewayCard';
import { CreateGatewayModal } from './GatewayModals';
import { getApiErrorMessage } from './utils';
import './VoiceGatewayAdminPanel.css';

const VoiceGatewayAdminPanel = () => {
  const [gateways, setGateways] = useState([]);
  const [employees, setEmployees] = useState([]);
  const [employeesError, setEmployeesError] = useState('');
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [notice, setNotice] = useState(null);
  const [showCreate, setShowCreate] = useState(false);
  const requestSeqRef = useRef(0);

  const loadAll = useCallback(
    async ({ showLoading = false, showRefreshing = false } = {}) => {
      const seq = ++requestSeqRef.current;
      if (showLoading) setLoading(true);
      if (showRefreshing) setRefreshing(true);
      try {
        const [gatewayResult, employeeResult] = await Promise.allSettled([
          API.get('/voice-gateway/admin/gateways', { cacheTTL: 0 }),
          API.get('/admin/employees', {
            params: { department: 'ALL', status: 'ACTIVE' },
            cacheTTL: 0,
          }),
        ]);
        if (seq !== requestSeqRef.current) return;

        if (gatewayResult.status === 'fulfilled') {
          const list = gatewayResult.value?.data?.gateways;
          setGateways(Array.isArray(list) ? list : []);
          setLoadError('');
        } else {
          setLoadError(
            getApiErrorMessage(
              gatewayResult.reason,
              'Failed to load Voice Gateway administration data.'
            )
          );
        }

        if (employeeResult.status === 'fulfilled') {
          const items = employeeResult.value?.data?.items;
          setEmployees(Array.isArray(items) ? items : []);
          setEmployeesError('');
        } else {
          setEmployeesError(
            getApiErrorMessage(
              employeeResult.reason,
              'Failed to load the employee directory.'
            )
          );
        }
      } finally {
        if (seq === requestSeqRef.current) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    []
  );

  useEffect(() => {
    void loadAll({ showLoading: true });
    return () => {
      requestSeqRef.current += 1;
    };
  }, [loadAll]);

  useEffect(() => {
    const intervalId = window.setInterval(() => {
      if (document.visibilityState !== 'hidden') {
        void loadAll();
      }
    }, 15000);
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        void loadAll();
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);
    return () => {
      window.clearInterval(intervalId);
      document.removeEventListener('visibilitychange', handleVisibility);
    };
  }, [loadAll]);

  const notify = useCallback((type, message) => {
    setNotice({ type, message });
  }, []);

  const sortedGateways = useMemo(() => [...gateways].reverse(), [gateways]);

  const allAssignments = useMemo(
    () =>
      gateways.flatMap((gateway) =>
        Array.isArray(gateway.assignments) ? gateway.assignments : []
      ),
    [gateways]
  );

  const assignedEmployeeIds = useMemo(
    () => new Set(allAssignments.map((item) => Number(item.employee_id))),
    [allAssignments]
  );

  const assignedChannelIds = useMemo(
    () => new Set(allAssignments.map((item) => item.channel_id)),
    [allAssignments]
  );

  const summary = useMemo(() => {
    const channels = gateways.flatMap((gateway) =>
      Array.isArray(gateway.channels) ? gateway.channels : []
    );
    return {
      gatewaysTotal: gateways.length,
      gatewaysOnline: gateways.filter((gateway) => gateway.online).length,
      channelsTotal: channels.length,
      channelsOnline: channels.filter((channel) => channel.online).length,
      assignmentsTotal: allAssignments.length,
      softphonesOnline: allAssignments.filter((item) => item.softphone_online)
        .length,
    };
  }, [gateways, allAssignments]);

  const handleManualRefresh = () => {
    void loadAll({ showRefreshing: true });
  };

  const handleGatewayCreated = async (createdGateway) => {
    setShowCreate(false);
    await loadAll({ showRefreshing: true });
    setNotice({
      type: 'success',
      message: `Created Voice Gateway "${
        createdGateway?.name || 'Voice Gateway'
      }" (${createdGateway?.gateway_id || 'new'}). Next: generate a pairing code and pair the gateway device, add a SIM channel, then assign an employee with PBX-matching SIP credentials.`,
    });
  };

  return (
    <div className="vgw-admin">
      <div className="admin-section-card vgw-overview">
        <div className="admin-section-head">
          <div>
            <h2 className="vgw-title">
              <PhoneCall size={19} /> Voice Gateway calling
              <span className="vgw-title-tag">GSM SIM → PBX → SIP/WebRTC</span>
            </h2>
            <p>
              Connect an office GSM/VoLTE gateway and SIM channel to employees so
              they can place customer calls from the actual office SIM using the
              browser softphone. Gateway configuration is admin-only; pairing does
              not make the gateway online.
            </p>
          </div>
          <div className="admin-head-actions">
            <button
              type="button"
              className="admin-btn ghost"
              onClick={handleManualRefresh}
              disabled={loading || refreshing}
            >
              <RefreshCw
                size={14}
                className={loading || refreshing ? 'spin' : ''}
              />{' '}
              Refresh
            </button>
            <button
              type="button"
              className="admin-btn primary"
              onClick={() => setShowCreate(true)}
            >
              <Plus size={14} /> New Gateway
            </button>
          </div>
        </div>

        <div className="admin-kpi-grid vgw-summary-grid">
          <div className="admin-kpi-card">
            <div className="admin-kpi-icon">
              <Server size={18} />
            </div>
            <div className="admin-kpi-label">Gateways online</div>
            <div className="admin-kpi-value">
              {summary.gatewaysOnline} / {summary.gatewaysTotal}
            </div>
            <div className="admin-kpi-sub">
              Confirmed by authenticated heartbeat
            </div>
          </div>
          <div className="admin-kpi-card green">
            <div className="admin-kpi-icon">
              <Smartphone size={18} />
            </div>
            <div className="admin-kpi-label">SIM channels online</div>
            <div className="admin-kpi-value">
              {summary.channelsOnline} / {summary.channelsTotal}
            </div>
            <div className="admin-kpi-sub">
              Matching registered SIM reported by gateway
            </div>
          </div>
          <div className="admin-kpi-card purple">
            <div className="admin-kpi-icon">
              <UserCheck size={18} />
            </div>
            <div className="admin-kpi-label">Employee assignments</div>
            <div className="admin-kpi-value">{summary.assignmentsTotal}</div>
            <div className="admin-kpi-sub">
              {summary.softphonesOnline} browser softphone
              {summary.softphonesOnline === 1 ? '' : 's'} online
            </div>
          </div>
        </div>

        <div className="vgw-flow">
          <div className="vgw-flow-head">
            <Info size={15} /> Setup order
          </div>
          <div className="vgw-flow-steps">
            <div>
              <span className="vgw-step-num">1</span>
              <div>
                <strong>Create gateway</strong>
                <p>Register the office GSM/VoLTE gateway device.</p>
              </div>
            </div>
            <div>
              <span className="vgw-step-num">2</span>
              <div>
                <strong>Pair device</strong>
                <p>
                  Generate a one-time code; the gateway exchanges it for its token
                  and starts heartbeats.
                </p>
              </div>
            </div>
            <div>
              <span className="vgw-step-num">3</span>
              <div>
                <strong>Add SIM channel</strong>
                <p>
                  Configure the office SIM number, slot/ICCID and PBX SIP dial
                  target.
                </p>
              </div>
            </div>
            <div>
              <span className="vgw-step-num">4</span>
              <div>
                <strong>Assign employee</strong>
                <p>
                  Map an employee to a SIM channel with SIP credentials matching
                  the PBX extension.
                </p>
              </div>
            </div>
          </div>
          <div className="vgw-flow-warning">
            <AlertCircle size={15} />
            <span>
              Gateway and SIM status stay Offline until an authenticated gateway
              heartbeat confirms them. The browser cannot mark a call connected or
              completed; call state, duration and recording depend on the gateway
              and PBX.
            </span>
          </div>
        </div>
      </div>

      {notice ? (
        <div
          className={`admin-notice ${notice.type === 'error' ? 'error' : ''}`}
          role={notice.type === 'error' ? 'alert' : 'status'}
        >
          {notice.type === 'error' ? (
            <AlertCircle size={17} />
          ) : (
            <CheckCircle size={17} />
          )}
          <span>{notice.message}</span>
          <button
            type="button"
            onClick={() => setNotice(null)}
            title="Dismiss"
            aria-label="Dismiss message"
          >
            <X size={15} />
          </button>
        </div>
      ) : null}

      {loadError ? (
        <div className="admin-error vgw-load-error" role="alert">
          <AlertCircle size={17} />
          <span>{loadError}</span>
          <button
            type="button"
            className="admin-btn ghost small"
            onClick={handleManualRefresh}
            disabled={refreshing}
          >
            <RefreshCw size={13} className={refreshing ? 'spin' : ''} /> Retry
          </button>
        </div>
      ) : null}

      {loading && gateways.length === 0 && !loadError ? (
        <div className="admin-section-card">
          <div className="admin-loading">
            <RefreshCw size={20} className="spin" /> Loading Voice Gateway
            configuration...
          </div>
        </div>
      ) : null}

      {!loading && !loadError && gateways.length === 0 ? (
        <div className="admin-section-card vgw-empty-card">
          <div className="admin-empty">
            <Server size={30} />
            <strong>No Voice Gateways configured yet</strong>
            <span>
              Create a gateway to start pairing a GSM/VoLTE device, add SIM
              channels and assign employees.
            </span>
            <button
              type="button"
              className="admin-btn primary"
              onClick={() => setShowCreate(true)}
            >
              <Plus size={14} /> Create first gateway
            </button>
          </div>
        </div>
      ) : null}

      {sortedGateways.length > 0 ? (
        <div className="vgw-list">
          {sortedGateways.map((gateway) => (
            <GatewayCard
              key={gateway.gateway_id}
              gateway={gateway}
              employees={employees}
              employeesError={employeesError}
              assignedEmployeeIds={assignedEmployeeIds}
              assignedChannelIds={assignedChannelIds}
              onRefresh={() => loadAll()}
              onNotify={notify}
            />
          ))}
        </div>
      ) : null}

      {showCreate ? (
        <CreateGatewayModal
          onClose={() => setShowCreate(false)}
          onCreated={handleGatewayCreated}
        />
      ) : null}
    </div>
  );
};

export default VoiceGatewayAdminPanel;
