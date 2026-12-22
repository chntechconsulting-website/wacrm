import React, { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  ArrowRight,
  Building2,
  Calendar,
  CheckCircle2,
  IndianRupee,
  UserCheck,
  X
} from 'lucide-react';
import API from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import PingoPopupService from '../../services/pingoPopupService';
import ConvertToSupportDialog from './ConvertToSupportDialog';

const SALES_ROLES = ['ADMIN', 'SALES_MANAGER', 'MANAGER', 'SALES_EXECUTIVE', 'SALES', 'EMPLOYEE'];
const PAYMENT_CONFIRMED_WON_TYPE = 'PAYMENT_CONFIRMED_WON';
const FALLBACK_TITLE = 'Payment Confirmed – Lead Won!';
const FALLBACK_MESSAGE =
  'Payment has been confirmed by Finance. This customer is now WON. ' +
  'Please review and convert the lead to Support for onboarding.';

const formatAmount = (value) => {
  const number = Number(value);
  if (!Number.isFinite(number) || number <= 0) return '—';
  return `₹${number.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`;
};

const formatDate = (value) => {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleDateString('en-IN', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  });
};

const leadIdFromLink = (linkUrl) => {
  const match = /openLeadId=(\d+)/i.exec(linkUrl || '');
  return match ? Number(match[1]) : null;
};

/**
 * Persistent Sales action popup for a Finance-confirmed WON deal.
 *
 * The notification is never auto-completed here. It stays unread in the
 * notification centre (and therefore reappears after re-login) until the
 * explicit Convert to Support action succeeds, at which point the backend
 * marks it read.
 */
const PaymentConfirmedWonModal = () => {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [items, setItems] = useState([]);
  const [dismissedLeadIds, setDismissedLeadIds] = useState([]);
  const [dialogItem, setDialogItem] = useState(null);
  const [loading, setLoading] = useState(false);

  const role = String(user?.role || '').toUpperCase();
  const isSalesUser = SALES_ROLES.includes(role);

  const fetchPending = useCallback(async () => {
    if (!isSalesUser) return;
    setLoading(true);
    try {
      const [notificationRes, pendingRes] = await Promise.all([
        API.get('/notifications', { params: { is_read: false, limit: 100 } }),
        API.get('/workflow/sales/pending-support-conversions')
      ]);

      const pendingByLead = new Map(
        (pendingRes.data || []).map((row) => [Number(row.lead_id), row])
      );

      const nextItems = (notificationRes.data || [])
        .filter(
          (notification) =>
            String(notification.notification_type || '').toUpperCase() ===
            PAYMENT_CONFIRMED_WON_TYPE
        )
        .map((notification) => {
          const leadId = leadIdFromLink(notification.link_url);
          const pending = leadId ? pendingByLead.get(Number(leadId)) : null;
          if (!pending) return null;
          return {
            ...pending,
            notification_id: notification.id,
            title: notification.title || FALLBACK_TITLE,
            message: notification.message || FALLBACK_MESSAGE
          };
        })
        .filter(Boolean);

      setItems(nextItems);
    } catch (err) {
      // Support/Finance roles receive 403 from the Sales queue; that is an
      // expected, silent outcome rather than an error for those users.
      if (err.response?.status !== 403) {
        console.error('Failed to load pending Support conversions:', err);
      }
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, [isSalesUser]);

  useEffect(() => {
    if (!isSalesUser) return undefined;
    fetchPending();

    const handleRefresh = () => fetchPending();
    window.addEventListener('notificationUpdated', handleRefresh);
    window.addEventListener('revenueUpdated', handleRefresh);
    window.addEventListener('leadStatsUpdated', handleRefresh);
    const timer = window.setInterval(fetchPending, 60000);

    return () => {
      window.removeEventListener('notificationUpdated', handleRefresh);
      window.removeEventListener('revenueUpdated', handleRefresh);
      window.removeEventListener('leadStatsUpdated', handleRefresh);
      window.clearInterval(timer);
    };
  }, [fetchPending, isSalesUser]);

  const activeItem = items.find(
    (item) => !dismissedLeadIds.includes(Number(item.lead_id))
  );

  if (!isSalesUser || !activeItem) return null;

  const dismissForSession = (leadId) => {
    setDismissedLeadIds((previous) =>
      previous.includes(Number(leadId)) ? previous : [...previous, Number(leadId)]
    );
  };

  const handleConvert = async (item) => {
    const leadId = Number(item.lead_id);
    await API.post(`/leads/${leadId}/convert-to-support`, {});

    PingoPopupService.triggerStatusUpdate({
      module: 'Lead',
      status: 'CONVERTED TO SUPPORT',
      reference: `Lead #${leadId}`
    });

    setItems((previous) =>
      previous.filter((row) => Number(row.lead_id) !== leadId)
    );
    setDialogItem(null);

    window.dispatchEvent(
      new CustomEvent('revenueUpdated', {
        detail: { lead_id: leadId, status: 'CONVERTED_TO_SUPPORT' }
      })
    );
    window.dispatchEvent(new Event('leadStatsUpdated'));
    window.dispatchEvent(new Event('notificationUpdated'));
  };

  return (
    <>
      <div
        className="lead-assignment-overlay"
        style={{
          position: 'fixed',
          inset: 0,
          minHeight: '100dvh',
          backgroundColor: 'rgba(15, 23, 42, 0.62)',
          backdropFilter: 'blur(4px)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          zIndex: 10040,
          padding: 'clamp(8px, 2vw, 16px)'
        }}
        role="dialog"
        aria-modal="true"
        aria-label={FALLBACK_TITLE}
      >
        <div
          className="lead-assignment-card"
          style={{
            width: '100%',
            maxWidth: '660px',
            maxHeight: '90dvh',
            overflowY: 'auto',
            overflowX: 'hidden',
            background: '#ffffff',
            borderRadius: '20px',
            boxShadow: '0 28px 60px -18px rgba(15, 23, 42, 0.55)'
          }}
        >
          <div
            className="lead-assignment-header"
            style={{
              padding: '20px 24px',
              background: 'linear-gradient(135deg, #047857 0%, #0d9488 55%, #0284c7 100%)',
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
                  width: '44px',
                  height: '44px',
                  borderRadius: '14px',
                  background: 'rgba(255,255,255,0.18)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  flexShrink: 0
                }}
              >
                <CheckCircle2 size={24} />
              </div>
              <div style={{ minWidth: 0 }}>
                <h2 style={{ margin: 0, fontSize: '1.18rem', fontWeight: 800, lineHeight: 1.25, overflowWrap: 'anywhere' }}>
                  {activeItem.title || FALLBACK_TITLE}
                </h2>
                <p style={{ margin: '5px 0 0', fontSize: '0.84rem', lineHeight: 1.5, color: 'rgba(255,255,255,0.9)' }}>
                  {activeItem.message || FALLBACK_MESSAGE}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => dismissForSession(activeItem.lead_id)}
              aria-label="Remind me later"
              title="Remind me later"
              style={{
                border: 'none',
                background: 'rgba(255,255,255,0.16)',
                color: '#ffffff',
                width: '32px',
                height: '32px',
                borderRadius: '10px',
                cursor: 'pointer',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0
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
                gap: '10px',
                fontSize: '0.83rem'
              }}
            >
              <div style={{ padding: '11px 13px', background: '#f8fafc', borderRadius: '11px', border: '1px solid #e2e8f0' }}>
                <div style={{ color: '#64748b', fontSize: '0.72rem', fontWeight: 700, textTransform: 'uppercase' }}>
                  Customer
                </div>
                <div style={{ color: '#0f172a', fontWeight: 800, marginTop: '2px' }}>
                  {activeItem.customer_name || `Lead #${activeItem.lead_id}`}
                </div>
              </div>
              <div style={{ padding: '11px 13px', background: '#f8fafc', borderRadius: '11px', border: '1px solid #e2e8f0' }}>
                <div style={{ color: '#64748b', fontSize: '0.72rem', fontWeight: 700, display: 'flex', alignItems: 'center', gap: '5px', textTransform: 'uppercase' }}>
                  <Building2 size={13} /> Company
                </div>
                <div style={{ color: '#0f172a', fontWeight: 700, marginTop: '2px' }}>
                  {activeItem.company_name || '—'}
                </div>
              </div>
              <div style={{ padding: '11px 13px', background: '#ecfdf5', borderRadius: '11px', border: '1px solid #a7f3d0' }}>
                <div style={{ color: '#047857', fontSize: '0.72rem', fontWeight: 700, display: 'flex', alignItems: 'center', gap: '5px', textTransform: 'uppercase' }}>
                  <IndianRupee size={13} /> Confirmed Amount
                </div>
                <div style={{ color: '#047857', fontWeight: 800, marginTop: '2px' }}>
                  {formatAmount(activeItem.amount)}
                </div>
              </div>
              <div style={{ padding: '11px 13px', background: '#f8fafc', borderRadius: '11px', border: '1px solid #e2e8f0' }}>
                <div style={{ color: '#64748b', fontSize: '0.72rem', fontWeight: 700, display: 'flex', alignItems: 'center', gap: '5px', textTransform: 'uppercase' }}>
                  <Calendar size={13} /> Payment Confirmed
                </div>
                <div style={{ color: '#0f172a', fontWeight: 700, marginTop: '2px' }}>
                  {formatDate(activeItem.payment_confirmed_at)}
                </div>
              </div>
              <div style={{ padding: '11px 13px', background: '#f8fafc', borderRadius: '11px', border: '1px solid #e2e8f0' }}>
                <div style={{ color: '#64748b', fontSize: '0.72rem', fontWeight: 700, display: 'flex', alignItems: 'center', gap: '5px', textTransform: 'uppercase' }}>
                  <UserCheck size={13} /> Sales Owner
                </div>
                <div style={{ color: '#0f172a', fontWeight: 700, marginTop: '2px' }}>
                  {activeItem.sales_employee_name || '—'}
                </div>
              </div>
              {items.length > 1 && (
                <div style={{ padding: '11px 13px', background: '#eff6ff', borderRadius: '11px', border: '1px solid #bfdbfe' }}>
                  <div style={{ color: '#1d4ed8', fontSize: '0.72rem', fontWeight: 700, textTransform: 'uppercase' }}>
                    Pending Conversions
                  </div>
                  <div style={{ color: '#1d4ed8', fontWeight: 800, marginTop: '2px' }}>
                    {items.length} customers
                  </div>
                </div>
              )}
            </div>

            {loading && (
              <div style={{ marginTop: '12px', fontSize: '0.76rem', color: '#94a3b8' }}>
                Refreshing pending conversions…
              </div>
            )}
          </div>

          <div
            className="lead-assignment-footer"
            style={{
              padding: '15px 24px',
              borderTop: '1px solid #e2e8f0',
              background: '#f8fafc',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              gap: '10px',
              flexWrap: 'wrap'
            }}
          >
            <button
              type="button"
              className="btn btn-outline"
              onClick={() => dismissForSession(activeItem.lead_id)}
              style={{ fontSize: '0.83rem', fontWeight: 700 }}
            >
              Later
            </button>
            <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
              <button
                type="button"
                className="btn btn-outline"
                onClick={() => {
                  const target = activeItem.lead_url || `/leads?openLeadId=${activeItem.lead_id}`;
                  dismissForSession(activeItem.lead_id);
                  navigate(target);
                }}
                style={{ fontSize: '0.83rem', fontWeight: 700 }}
              >
                View Lead
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => setDialogItem(activeItem)}
                style={{
                  fontSize: '0.83rem',
                  fontWeight: 800,
                  backgroundColor: '#6d28d9',
                  borderColor: '#6d28d9',
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '7px'
                }}
              >
                Convert to Support <ArrowRight size={15} />
              </button>
            </div>
          </div>
        </div>
      </div>

      <ConvertToSupportDialog
        isOpen={Boolean(dialogItem)}
        lead={dialogItem}
        onClose={() => setDialogItem(null)}
        onConfirm={handleConvert}
      />
    </>
  );
};

export default PaymentConfirmedWonModal;
