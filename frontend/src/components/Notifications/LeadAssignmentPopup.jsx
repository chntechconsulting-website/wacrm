import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  ArrowRight,
  Building2,
  Calendar,
  Phone,
  Tag,
  UserCheck,
  UserPlus,
  X
} from 'lucide-react';
import API from '../../services/api';
import { formatISTDateTime } from '../../utils/dateUtils';

const FALLBACK_TITLE = 'New Lead Assigned!';

const DetailItem = ({ icon: Icon, label, value, accent = false }) => (
  <div
    style={{
      padding: '11px 13px',
      borderRadius: '11px',
      border: accent ? '1px solid #c7d2fe' : '1px solid #e2e8f0',
      background: accent ? '#eef2ff' : '#f8fafc',
      minWidth: 0
    }}
  >
    <div
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: '5px',
        fontSize: '0.7rem',
        fontWeight: 800,
        letterSpacing: '0.04em',
        textTransform: 'uppercase',
        color: accent ? '#4338ca' : '#64748b'
      }}
    >
      <Icon size={13} />
      <span>{label}</span>
    </div>
    <div
      style={{
        marginTop: '3px',
        fontSize: '0.86rem',
        fontWeight: 700,
        color: '#0f172a',
        overflowWrap: 'anywhere'
      }}
    >
      {value || '—'}
    </div>
  </div>
);

/**
 * One-time popup for a lead assigned to the signed-in employee.
 *
 * The backend persists the notification first and exposes an atomic claim.
 * A WebSocket hint makes the popup immediate while the tab is open; the
 * periodic claim-next fallback recovers missed signals and delivers anything
 * that happened while the employee was offline. Dismissing the popup does not
 * mark the notification read.
 */
const LeadAssignmentPopup = () => {
  const [popup, setPopup] = useState(null);
  const navigate = useNavigate();
  const location = useLocation();
  const popupRef = useRef(null);
  const mountedRef = useRef(true);
  const claimingRef = useRef(false);
  const socketRef = useRef(null);

  useEffect(() => {
    popupRef.current = popup;
  }, [popup]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const showPopup = useCallback((data) => {
    if (!data || !mountedRef.current) return;
    popupRef.current = data;
    setPopup(data);
    window.dispatchEvent(new Event('notificationUpdated'));
  }, []);

  const claimNext = useCallback(async () => {
    if (!mountedRef.current || claimingRef.current || popupRef.current) return;
    claimingRef.current = true;
    try {
      const res = await API.post('/notifications/lead-assignment/claim-next', {});
      showPopup(res.data);
    } catch {
      // Offline or a transient server error: the next poll retries.
    } finally {
      claimingRef.current = false;
    }
  }, [showPopup]);

  const claimById = useCallback(
    async (notificationId) => {
      if (
        !notificationId ||
        !mountedRef.current ||
        claimingRef.current ||
        popupRef.current
      ) {
        return;
      }
      claimingRef.current = true;
      try {
        const res = await API.post(
          `/notifications/lead-assignment/${notificationId}/claim`,
          {}
        );
        showPopup(res.data);
      } catch {
        // A concurrent tab may have claimed it first. Polling recovers any
        // remaining queued notifications.
      } finally {
        claimingRef.current = false;
      }
    },
    [showPopup]
  );

  // Real-time hint. The claim endpoint remains the single source of truth, so
  // two tabs or a dropped socket can never display the same popup twice.
  useEffect(() => {
    let stopped = false;
    let retryCount = 0;
    let reconnectTimer = null;

    const connect = () => {
      if (stopped) return;
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const socket = new WebSocket(
        `${protocol}//${window.location.host}/ws/notifications`
      );
      socketRef.current = socket;

      socket.onopen = () => {
        retryCount = 0;
        claimNext();
      };

      socket.onmessage = (event) => {
        let message = null;
        try {
          message = JSON.parse(event.data);
        } catch {
          return;
        }
        if (message?.type === 'lead_assignment' && message?.notification_id) {
          claimById(message.notification_id);
        } else if (message?.type === 'connected') {
          claimNext();
        }
      };

      socket.onclose = () => {
        socketRef.current = null;
        if (stopped) return;
        retryCount += 1;
        const delay = Math.min(1000 * 2 ** retryCount, 30000);
        reconnectTimer = window.setTimeout(connect, delay);
      };

      socket.onerror = () => {
        try {
          socket.close();
        } catch {
          // Socket already closed.
        }
      };
    };

    connect();
    return () => {
      stopped = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      if (socketRef.current) {
        try {
          socketRef.current.close();
        } catch {
          // Socket already closed.
        }
        socketRef.current = null;
      }
    };
  }, [claimById, claimNext]);

  // Fallback delivery path. It also runs immediately on mount, so a popup
  // persisted while the employee was offline appears on their next login.
  useEffect(() => {
    const refresh = () => {
      if (!document.hidden) claimNext();
    };
    refresh();
    const interval = window.setInterval(refresh, 15000);
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.clearInterval(interval);
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [claimNext]);

  const finishPopup = useCallback(() => {
    popupRef.current = null;
    setPopup(null);
    window.dispatchEvent(new Event('notificationUpdated'));
    window.setTimeout(() => claimNext(), 300);
  }, [claimNext]);

  const handleViewLead = () => {
    const leadId = popup?.lead_id;
    finishPopup();
    if (!leadId) return;
    if (location.pathname === '/leads') {
      window.dispatchEvent(
        new CustomEvent('openLeadDrawer', { detail: { leadId } })
      );
    }
    navigate(`/leads?openLeadId=${leadId}`);
  };

  if (!popup) return null;

  const title = popup.title || FALLBACK_TITLE;
  const isBulk = Boolean(popup.is_bulk);

  return (
    <div
      className="lead-assignment-overlay"
      style={{
        position: 'fixed',
        inset: 0,
        minHeight: '100dvh',
        zIndex: 10045,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 'clamp(8px, 2vw, 16px)',
        backgroundColor: 'rgba(15, 23, 42, 0.62)',
        backdropFilter: 'blur(4px)'
      }}
      role="dialog"
      aria-modal="true"
      aria-labelledby="lead-assignment-popup-title"
    >
      <div
        className="lead-assignment-card"
        style={{
          width: '100%',
          maxWidth: '640px',
          maxHeight: '90dvh',
          overflowY: 'auto',
          backgroundColor: '#ffffff',
          borderRadius: '20px',
          overflowX: 'hidden',
          boxShadow: '0 28px 60px -18px rgba(15, 23, 42, 0.55)'
        }}
      >
        <div
          className="lead-assignment-header"
          style={{
            padding: '20px 24px',
            background:
              'linear-gradient(135deg, #3730a3 0%, #4f46e5 55%, #7c3aed 100%)',
            color: '#ffffff',
            display: 'flex',
            alignItems: 'flex-start',
            justifyContent: 'space-between',
            gap: '14px'
          }}
        >
          <div style={{ display: 'flex', alignItems: 'flex-start', gap: '12px', minWidth: 0, flex: 1 }}>
            <div
              style={{
                width: '46px',
                height: '46px',
                borderRadius: '14px',
                background: 'rgba(255,255,255,0.18)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0
              }}
            >
              <UserPlus size={24} />
            </div>
            <div style={{ minWidth: 0 }}>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '8px',
                  flexWrap: 'wrap'
                }}
              >
                <h2
                  id="lead-assignment-popup-title"
                  style={{
                    margin: 0,
                    fontSize: '1.2rem',
                    fontWeight: 800,
                    lineHeight: 1.25
                  }}
                >
                  {title}
                </h2>
                {isBulk && (
                  <span
                    style={{
                      fontSize: '0.66rem',
                      fontWeight: 800,
                      letterSpacing: '0.05em',
                      textTransform: 'uppercase',
                      padding: '3px 8px',
                      borderRadius: '999px',
                      background: 'rgba(255,255,255,0.2)',
                      border: '1px solid rgba(255,255,255,0.3)'
                    }}
                  >
                    Bulk
                  </span>
                )}
              </div>
              <p
                style={{
                  margin: '6px 0 0',
                  fontSize: '0.84rem',
                  lineHeight: 1.5,
                  color: 'rgba(255,255,255,0.9)'
                }}
              >
                A lead has been assigned to you. Review the details and open
                the lead to start working on it.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={finishPopup}
            aria-label="Dismiss assignment popup"
            title="Dismiss"
            style={{
              flexShrink: 0,
              width: '32px',
              height: '32px',
              borderRadius: '10px',
              border: 'none',
              background: 'rgba(255,255,255,0.16)',
              color: '#ffffff',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center'
            }}
          >
            <X size={18} />
          </button>
        </div>

        <div className="lead-assignment-body" style={{ padding: '20px 24px' }}>
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 190px), 1fr))',
              gap: '10px'
            }}
          >
            <DetailItem
              icon={UserPlus}
              label="Lead Name"
              value={popup.lead_name}
              accent
            />
            <DetailItem
              icon={Building2}
              label="Company Name"
              value={popup.company_name}
            />
            <DetailItem
              icon={Phone}
              label="Phone Number"
              value={popup.phone_number}
            />
            <DetailItem
              icon={Tag}
              label="Lead Source"
              value={popup.lead_source}
            />
            <DetailItem
              icon={UserCheck}
              label="Assigned By"
              value={popup.assigned_by}
            />
            <DetailItem
              icon={Calendar}
              label="Assignment Date & Time"
              value={formatISTDateTime(popup.assigned_at)}
            />
          </div>
        </div>

        <div
          className="lead-assignment-footer"
          style={{
            padding: '15px 24px',
            borderTop: '1px solid #e2e8f0',
            background: '#f8fafc',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '10px',
            flexWrap: 'wrap'
          }}
        >
          <span style={{ fontSize: '0.76rem', color: '#64748b' }}>
            This notification stays in your Notification Centre.
          </span>
          <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn-outline"
              onClick={finishPopup}
              style={{ fontSize: '0.83rem', fontWeight: 700 }}
            >
              Dismiss
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={handleViewLead}
              style={{
                fontSize: '0.83rem',
                fontWeight: 800,
                backgroundColor: '#4f46e5',
                borderColor: '#4f46e5',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '7px'
              }}
            >
              View Lead <ArrowRight size={15} />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};

export default LeadAssignmentPopup;
