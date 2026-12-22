import React, { useState, useEffect, useRef } from 'react';
import { Outlet, Navigate, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import Sidebar from './Sidebar/Sidebar';
import CRMDialer from './Dialer/CRMDialer';
import DooctiInAppDialer from './Dialer/DooctiInAppDialer';
import MobileSimCallWidget from './Dialer/MobileSimCallWidget';
import CallCompletionDispositionModal from './Dialer/CallCompletionDispositionModal';
import FollowupReminderCard from './FollowupReminder/FollowupReminderCard';
import IncomingCallSupportPanel from './Support/IncomingCallSupportPanel';
import PaymentConfirmedWonModal from './Sales/PaymentConfirmedWonModal';
import LeadAssignmentPopup from './Notifications/LeadAssignmentPopup';
import { Menu, Building2, PhoneIncoming, X, ArrowRight, Bell } from 'lucide-react';
import API from '../services/api';
import {
  callBelongsToEmployee,
  callEventMatchesAlert,
  getCurrentEmployeeId,
  isIncomingRingForEmployee
} from '../utils/incomingCallRouting';

const Layout = () => {
  const [isMobileOpen, setIsMobileOpen] = useState(false);
  const [incomingAlert, setIncomingAlert] = useState(null);
  const [dispositionCallData, setDispositionCallData] = useState(null);
  const [showDispositionModal, setShowDispositionModal] = useState(false);
  const lastCallIdRef = useRef(null);
  const isInitialMount = useRef(true);
  const incomingAlertRef = useRef(null);
  const navigate = useNavigate();
  const location = useLocation();
  const { user } = useAuth();
  const isMetaReviewer = user?.role === 'META_REVIEWER';
  const currentEmployeeId = getCurrentEmployeeId(user);
  const [unreadNotifCount, setUnreadNotifCount] = useState(0);

  useEffect(() => {
    if (isMetaReviewer) return undefined;
    let isMounted = true;
    const fetchUnread = async () => {
      try {
        const res = await API.get('/notifications/unread-count');
        if (isMounted) setUnreadNotifCount(res.data?.unread_count || 0);
      } catch (e) {}
    };
    fetchUnread();
    window.addEventListener('notificationUpdated', fetchUnread);
    return () => {
      isMounted = false;
      window.removeEventListener('notificationUpdated', fetchUnread);
    };
  }, [isMetaReviewer]);

  // Keep the polling closure current without restarting the interval whenever
  // an alert opens/closes.
  useEffect(() => {
    incomingAlertRef.current = incomingAlert;
  }, [incomingAlert]);

  // Real-time Incoming Call Alert & Polling Management
  useEffect(() => {
    if (isMetaReviewer || !currentEmployeeId) {
      setIncomingAlert(null);
      return undefined;
    }

    let isMounted = true;
    isInitialMount.current = true;
    lastCallIdRef.current = null;
    setIncomingAlert(null);

    // 1. Listen for immediate zero-lag real-time incoming call events from Doocti WebPhone.
    // A local browser event still carries the call owner: a stale/shared WebPhone
    // session must never raise a popup for a different employee.
    const handleIncomingCallEvent = (e) => {
      if (!isMounted) return;
      const data = e.detail;
      if (!data || !callBelongsToEmployee(data, currentEmployeeId)) return;

      setIncomingAlert({
        id: data.id || null,
        provider_call_id: data.provider_call_id,
        employee_id: data.employee_id,
        customer_phone: data.customer_phone || data.from_number,
        from_number: data.from_number || data.customer_phone,
        lead_name: data.lead_name || 'Incoming Caller',
        company: data.company || '',
        lead_status: data.lead_status || 'NEW LEAD',
        employee_name: data.employee_name || 'Assigned Representative',
        call_status: 'RINGING',
        call_direction: 'INBOUND',
        started_at: data.started_at || new Date().toISOString()
      });
    };

    const handleCallAnsweredEvent = (e) => {
      if (!isMounted) return;
      const detail = e.detail || {};
      setIncomingAlert(prev => {
        if (!prev || !callEventMatchesAlert(detail, prev)) return prev;
        return ({ ...prev, call_status: 'CONNECTED', answered_at: Date.now() });
      });
    };

    const handleCallEndedEvent = (e) => {
      if (!isMounted) return;
      const detail = e.detail || {};
      setIncomingAlert(prev => {
        if (!prev || !callEventMatchesAlert(detail, prev)) return prev;
        return null;
      });
    };

    const handleCallCompletedDisposition = (e) => {
      if (!isMounted) return;
      const data = e.detail;
      if (!data) return;

      // Only the employee who owns the call may be prompted to classify it.
      if (!callBelongsToEmployee(data, currentEmployeeId)) {
        return;
      }

      // 1. Strict Genuine Completion Filter:
      // Ringing, connecting, failed, busy, or unanswered calls MUST NEVER open the form
      const st = String(data.status || data.call_status || '').toUpperCase();
      const dur = Number(data.duration || data.duration_seconds || 0);
      const nonCompleted = [
        'RINGING', 'CONNECTING', 'INITIATING', 'FAILED', 'BUSY', 
        'NO_ANSWER', 'NO ANSWER', 'MISSED', 'REJECTED', 'DECLINED', 'CANCELLED'
      ];
      if (nonCompleted.includes(st)) {
        return;
      }

      const isCompleted = ['COMPLETED', 'ANSWERED', 'CONNECTED'].includes(st) || dur > 0;
      if (!isCompleted) {
        return;
      }

      // 2. Validate Customer Mobile Number:
      const rawPhone = data.phone_number || data.customer_phone || data.to_number || data.from_number || '';
      const cleanPhone = String(rawPhone || '').replace(/[^0-9]/g, '');
      if (!cleanPhone || cleanPhone.length < 6) {
        return;
      }

      // 3. Unique Call ID & One-Time Tracking (prevent duplicate/repeated events, refreshes, or historical polling):
      const callId = String(data.uniqueid || data.call_id || data.provider_call_id || data.id || '').trim();
      if (!callId) {
        return;
      }

      try {
        const handledKey = 'crm_call_lead_form_handled_' + callId;
        if (sessionStorage.getItem(handledKey) === 'true') {
          return; // Already processed, saved, or explicitly skipped
        }
      } catch (err) {}

      // 4. Historical Call Guard:
      // Only open for calls that genuinely completed during the active session (within past 5 minutes)
      const callTime = data.end_time || data.ended_at || data.start_time || data.started_at;
      if (callTime) {
        try {
          const callAgeMs = Date.now() - new Date(callTime).getTime();
          if (callAgeMs > 5 * 60 * 1000) {
            return; // Historical record - do not open
          }
        } catch (e) {}
      }

      setDispositionCallData(data);
      setShowDispositionModal(true);
    };

    window.addEventListener('crm-incoming-call', handleIncomingCallEvent);
    window.addEventListener('crm-call-answered', handleCallAnsweredEvent);
    window.addEventListener('crm-incoming-call-ended', handleCallEndedEvent);
    window.addEventListener('crm-call-completed', handleCallEndedEvent);
    window.addEventListener('crm-call-completed', handleCallCompletedDisposition);

    // 2. Resilient background polling: synchronizes active ringing/connected calls across tabs.
    // The backend filter is the security boundary: asking for this employee's calls
    // excludes team calls returned to managers and unassigned inbound calls.
    const checkRecentCalls = async () => {
      try {
        const res = await API.get(`/ivr/calls?limit=10&employee_id=${currentEmployeeId}`);
        const items = Array.isArray(res.data?.items) ? res.data.items : [];
        if (!items.length || !isMounted) {
          if (isInitialMount.current) isInitialMount.current = false;
          return;
        }

        const latestRinging = items.find((item) =>
          isIncomingRingForEmployee(item, currentEmployeeId)
        );
        const maxSeenId = items.reduce((max, item) => Math.max(max, Number(item.id) || 0), 0);

        const currentAlert = incomingAlertRef.current;
        if (currentAlert) {
          const tracked = items.find((item) =>
            (currentAlert.id && Number(item.id) === Number(currentAlert.id)) ||
            (currentAlert.provider_call_id && item.provider_call_id === currentAlert.provider_call_id)
          );
          if (tracked) {
            const trackedStatus = String(tracked.call_status || '').toUpperCase();
            if (['ANSWERED', 'CONNECTED'].includes(trackedStatus)) {
              setIncomingAlert(prev => prev ? ({ ...prev, call_status: 'CONNECTED' }) : null);
            } else if (['COMPLETED', 'MISSED', 'NO_ANSWER', 'FAILED', 'BUSY'].includes(trackedStatus)) {
              // Terminal state reached: dismiss active popup
              setIncomingAlert(null);
            }
          }
        }

        if (isInitialMount.current) {
          isInitialMount.current = false;
          lastCallIdRef.current = maxSeenId;
          // If already actively ringing for this employee on mount, show it
          if (latestRinging) setIncomingAlert(latestRinging);
          return;
        }

        // ONLY trigger a new inbound alert for this employee's own genuinely RINGING call
        if (latestRinging && Number(latestRinging.id) > (lastCallIdRef.current || 0)) {
          setIncomingAlert(latestRinging);
        }
        if (maxSeenId > (lastCallIdRef.current || 0)) {
          lastCallIdRef.current = maxSeenId;
        }
      } catch (e) {
        // Silent fail on background polling
      }
    };

    checkRecentCalls();
    // Backup polling only. Real-time call events arrive through the dialer,
    // so 10s is sufficient and avoids ~17 requests/minute per open tab.
    const interval = setInterval(() => {
      if (document.hidden) return;
      checkRecentCalls();
    }, 10000);

    return () => {
      isMounted = false;
      clearInterval(interval);
      window.removeEventListener('crm-incoming-call', handleIncomingCallEvent);
      window.removeEventListener('crm-call-answered', handleCallAnsweredEvent);
      window.removeEventListener('crm-incoming-call-ended', handleCallEndedEvent);
      window.removeEventListener('crm-call-completed', handleCallEndedEvent);
      window.removeEventListener('crm-call-completed', handleCallCompletedDisposition);
    };
  }, [isMetaReviewer, currentEmployeeId]);

  // The reviewer account is restricted to two screens. This is a UX guard;
  // the backend reviewer allowlist remains the security boundary.
  if (isMetaReviewer) {
    const allowedReviewerPaths = [
      '/communication/whatsapp',
      '/settings/whatsapp-connection',
    ];
    if (!allowedReviewerPaths.includes(location.pathname)) {
      return <Navigate to="/communication/whatsapp" replace />;
    }
  }

  // Answer Incoming Call action from global alert.
  // The DooCTI iframe exposes no answer command to the CRM, so this only surfaces the
  // provider's own phone panel, where the real Answer button lives. It must not fake
  // a CONNECTED state.
  const handleOpenSoftphone = () => {
    if (window.crmAnswerCall) {
      window.crmAnswerCall();
    }
    if (window.expandDoocti) {
      window.expandDoocti();
    }
    // The phone panel now owns the call; its UI is the authoritative state from here on.
    setIncomingAlert(null);
  };

  return (
    <div className="app-container">
      {/* Global Interactive Incoming Call Alert Banner */}
      {incomingAlert && (
        <div className="incoming-call-alert" role="alertdialog" aria-label="Incoming call">
          {/* Header Row */}
          <div className="incoming-call-alert-header">
            <div className="incoming-call-alert-identity">
              <div style={{
                width: '42px',
                height: '42px',
                borderRadius: '50%',
                backgroundColor: incomingAlert.call_status === 'CONNECTED' ? '#ecfdf5' : '#fef3c7',
                color: incomingAlert.call_status === 'CONNECTED' ? '#059669' : '#d97706',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0
              }}>
                <PhoneIncoming size={22} className="animate-pulse" />
              </div>
              <div style={{ minWidth: 0 }}>
                <div className="incoming-call-alert-title-row">
                  <span style={{ fontSize: '0.72rem', fontWeight: 800, color: '#0f172a', textTransform: 'uppercase', letterSpacing: '0.6px' }}>
                    Incoming Call
                  </span>
                  <span style={{
                    fontSize: '0.68rem',
                    padding: '2px 8px',
                    borderRadius: '9999px',
                    backgroundColor: incomingAlert.call_status === 'CONNECTED' ? '#ecfdf5' : '#fef3c7',
                    color: incomingAlert.call_status === 'CONNECTED' ? '#047857' : '#b45309',
                    fontWeight: 700,
                    border: incomingAlert.call_status === 'CONNECTED' ? '1px solid #a7f3d0' : '1px solid #fde68a',
                    whiteSpace: 'nowrap'
                  }}>
                    {incomingAlert.call_status === 'CONNECTED' ? 'CONNECTED' : 'RINGING...'}
                  </span>
                </div>
                <div className="incoming-call-alert-name">
                  {incomingAlert.lead_name || 'Incoming Caller'}
                </div>
              </div>
            </div>

            <button
              type="button"
              onClick={() => setIncomingAlert(null)}
              className="incoming-call-alert-dismiss"
              title="Dismiss Alert"
              aria-label="Dismiss Alert"
            >
              <X size={18} />
            </button>
          </div>

          {/* Caller Details Card */}
          <div className="incoming-call-alert-details">
            <div style={{ minWidth: 0 }}>
              <div className="incoming-call-alert-phone">
                {incomingAlert.customer_phone || incomingAlert.from_number}
              </div>
              {incomingAlert.company && (
                <div style={{ fontSize: '0.74rem', color: '#64748b', fontWeight: 500, marginTop: '1px' }}>
                  {incomingAlert.company}
                </div>
              )}
            </div>
            {incomingAlert.employee_name && (
              <div className="incoming-call-alert-agent">
                <span style={{ fontSize: '0.68rem', color: '#94a3b8', fontWeight: 600, display: 'block', textTransform: 'uppercase' }}>
                  Agent
                </span>
                <span style={{ fontSize: '0.78rem', color: '#334155', fontWeight: 700 }}>
                  {incomingAlert.employee_name}
                </span>
              </div>
            )}
          </div>

          {/* CRM-side Support customer context only. DooCTI keeps ownership of
              answer/connect/hangup controls; this panel never fabricates call events. */}
          <IncomingCallSupportPanel incomingAlert={incomingAlert} />

          {/* Call Controls: the DooCTI phone panel owns Answer / Hang up / Decline.
              The CRM only surfaces it, because the provider iframe accepts no call commands. */}
          <div className="incoming-call-alert-actions">
            {incomingAlert.call_status === 'CONNECTED' ? (
              <button
                type="button"
                onClick={handleOpenSoftphone}
                style={{
                  flex: 1,
                  backgroundColor: '#1e293b',
                  color: '#ffffff',
                  border: 'none',
                  borderRadius: '10px',
                  padding: '10px 14px',
                  fontSize: '0.84rem',
                  fontWeight: 700,
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: '6px'
                }}
                title="Open the DooCTI phone panel to hang up"
              >
                <PhoneIncoming size={16} />
                <span>Open Phone to Hang Up</span>
              </button>
            ) : (
              <>
                <button
                  type="button"
                  onClick={handleOpenSoftphone}
                  style={{
                    flex: 1,
                    backgroundColor: '#10b981',
                    color: '#ffffff',
                    border: 'none',
                    borderRadius: '10px',
                    padding: '10px 14px',
                    fontSize: '0.84rem',
                    fontWeight: 700,
                    cursor: 'pointer',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    gap: '6px',
                    boxShadow: '0 4px 12px rgba(16, 185, 129, 0.35)'
                  }}
                  title="Open the DooCTI phone panel and press its green Answer button"
                >
                  <PhoneIncoming size={16} />
                  <span>Open Phone to Answer</span>
                </button>
                <button
                  type="button"
                  onClick={() => setIncomingAlert(null)}
                  style={{
                    backgroundColor: '#f1f5f9',
                    color: '#1e293b',
                    border: '1px solid #e2e8f0',
                    borderRadius: '10px',
                    padding: '10px 14px',
                    fontSize: '0.84rem',
                    fontWeight: 600,
                    cursor: 'pointer'
                  }}
                  title="Hide this alert (the call keeps ringing in the phone panel)"
                >
                  Dismiss
                </button>
              </>
            )}
          </div>
        </div>
      )}

      {/* Sidebar Navigation */}
      <Sidebar 
        isMobileOpen={isMobileOpen}
        onMobileClose={() => setIsMobileOpen(false)}
      />

      {/* Main Right Wrapper */}
      <div className="main-wrapper">
        {/* Mobile Top Header (Visible on screens <= 1024px) */}
        <header className="mobile-topbar">
          <button 
            type="button"
            className="mobile-hamburger-btn"
            onClick={() => setIsMobileOpen(true)}
            aria-label="Open Navigation Menu"
            aria-expanded={isMobileOpen}
          >
            <Menu size={22} />
          </button>
          <div className="brand-title" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <img 
              src="/wa-crm-logo-transparent.png" 
              alt="WA! CRM Logo" 
              style={{
                height: '32px',
                width: 'auto',
                maxWidth: '130px',
                objectFit: 'contain',
                borderRadius: '6px'
              }}
            />
          </div>
          {!isMetaReviewer && (
            <button
              type="button"
              onClick={() => navigate('/notifications')}
              style={{
                position: 'relative',
                background: '#ffffff',
                border: '1px solid #e2e8f0',
                color: '#475569',
                width: '44px',
                height: '44px',
                minWidth: '44px',
                borderRadius: '8px',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                cursor: 'pointer',
                flexShrink: 0
              }}
              aria-label="Notifications"
              title={unreadNotifCount ? `${unreadNotifCount} unread notifications` : 'Notifications'}
            >
              <Bell size={18} />
              {unreadNotifCount > 0 && (
                <span style={{
                  position: 'absolute',
                  top: '-4px',
                  right: '-4px',
                  backgroundColor: '#ef4444',
                  color: '#ffffff',
                  fontSize: '0.65rem',
                  fontWeight: '800',
                  minWidth: '16px',
                  height: '16px',
                  borderRadius: '8px',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  padding: '0 4px',
                  lineHeight: 1
                }}>
                  {unreadNotifCount > 99 ? '99+' : unreadNotifCount}
                </span>
              )}
            </button>
          )}
        </header>

        {/* Dynamic Route Content */}
        <main className="content-area">
          <Outlet />
        </main>
      </div>

      {!isMetaReviewer && (
        <>
          {/* Global CRM Phone Dialer Widget */}
          <CRMDialer />

          {/* Doocti In-App WebRTC Softphone Widget */}
          <DooctiInAppDialer />

          {/* Call via Mobile SIM chooser + live remote call status popup */}
          <MobileSimCallWidget />

          {/* Global Automatic Follow-up Reminder Floating Notification Card */}
          <FollowupReminderCard />

          {/* Persistent Sales action popup for a Finance-confirmed WON deal */}
          <PaymentConfirmedWonModal />

          {/* One-time popup for the employee receiving a lead assignment */}
          <LeadAssignmentPopup />

          {/* Mandatory Product Classification & Call Completion Disposition Modal */}
          <CallCompletionDispositionModal
            isOpen={showDispositionModal}
            callData={dispositionCallData}
            onClose={() => {
              setShowDispositionModal(false);
              setDispositionCallData(null);
            }}
            onSaved={() => {
              setShowDispositionModal(false);
              setDispositionCallData(null);
            }}
          />
        </>
      )}
    </div>
  );
};

export default Layout;
