import React, { useEffect, useState } from 'react';
import { AlertTriangle, ArrowRight, Building2, Calendar, IndianRupee, UserCheck, X } from 'lucide-react';
import API from '../../services/api';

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

/**
 * Confirmation dialog for the explicit Sales -> Support handover.
 *
 * The backend validates Finance payment confirmation and Sales ownership
 * again, so this dialog is a deliberate second step rather than the security
 * boundary. It can either call the conversion endpoint itself or delegate to
 * a caller-provided async `onConfirm` handler.
 */
const ConvertToSupportDialog = ({
  isOpen,
  lead,
  onClose,
  onConverted,
  onConfirm,
  title = 'Convert to Support?',
  description = 'This hands the customer to Support for onboarding. Sales ownership and payment history are preserved.'
}) => {
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (isOpen) {
      setSubmitting(false);
      setError('');
    }
  }, [isOpen, lead?.id, lead?.lead_id]);

  const leadId = Number(lead?.lead_id || lead?.id);
  if (!isOpen || !leadId) return null;

  const customerName = lead.customer_name || lead.name || `Lead #${leadId}`;
  const companyName = lead.company_name || lead.company || '—';
  const amount = lead.amount ?? lead.paid_amount ?? lead.final_amount ?? lead.total_deal_amount;
  const paymentDate = lead.payment_confirmed_at || lead.finance_verified_at || lead.payment_date;
  const salesOwner = lead.sales_employee_name || lead.assigned_to_name || lead.sales_owner || '—';

  const handleConfirm = async () => {
    if (submitting) return;
    setSubmitting(true);
    setError('');
    try {
      if (typeof onConfirm === 'function') {
        await onConfirm(lead);
      } else {
        const response = await API.post(`/leads/${leadId}/convert-to-support`, {});
        if (typeof onConverted === 'function') {
          onConverted(response.data, lead);
        }
      }
      if (typeof onClose === 'function') onClose();
    } catch (err) {
      console.error('Convert to Support failed:', err);
      setError(
        err.response?.data?.detail ||
        err.message ||
        'Failed to convert this deal to Support. Please try again.'
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="lead-assignment-overlay"
      style={{
        position: 'fixed',
        inset: 0,
        minHeight: '100dvh',
        backgroundColor: 'rgba(15, 23, 42, 0.72)',
        backdropFilter: 'blur(5px)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 10050,
        padding: 'clamp(8px, 2vw, 16px)'
      }}
      role="dialog"
      aria-modal="true"
      aria-label="Confirm Convert to Support"
    >
      <div
        className="lead-assignment-card"
        style={{
          width: '100%',
          maxWidth: '560px',
          maxHeight: '90dvh',
          overflowY: 'auto',
          overflowX: 'hidden',
          background: '#ffffff',
          borderRadius: '18px',
          boxShadow: '0 25px 50px -12px rgba(0, 0, 0, 0.35)'
        }}
      >
        <div
          className="lead-assignment-header"
          style={{
            padding: '18px 22px',
            background: 'linear-gradient(135deg, #5b21b6 0%, #7c3aed 100%)',
            color: '#ffffff',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '12px'
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', minWidth: 0, flex: 1 }}>
            <div
              style={{
                width: '40px',
                height: '40px',
                borderRadius: '12px',
                background: 'rgba(255,255,255,0.18)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0
              }}
            >
              <UserCheck size={21} />
            </div>
            <div style={{ minWidth: 0 }}>
              <h2 style={{ margin: 0, fontSize: '1.08rem', fontWeight: 800, overflowWrap: 'anywhere' }}>{title}</h2>
              <p style={{ margin: '2px 0 0', fontSize: '0.78rem', color: 'rgba(255,255,255,0.82)' }}>
                Customer {customerName}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={submitting}
            aria-label="Close"
            style={{
              border: 'none',
              background: 'rgba(255,255,255,0.16)',
              color: '#ffffff',
              width: '30px',
              height: '30px',
              borderRadius: '9px',
              cursor: submitting ? 'not-allowed' : 'pointer',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center'
            }}
          >
            <X size={17} />
          </button>
        </div>

        <div className="lead-assignment-body" style={{ padding: '20px 22px' }}>
          <div
            style={{
              display: 'flex',
              gap: '10px',
              padding: '12px 14px',
              borderRadius: '12px',
              border: '1px solid #fde68a',
              background: '#fffbeb',
              color: '#92400e',
              fontSize: '0.82rem',
              lineHeight: 1.5,
              marginBottom: '16px'
            }}
          >
            <AlertTriangle size={19} style={{ flexShrink: 0, marginTop: '1px' }} />
            <div>
              <strong>This action enables Support onboarding.</strong>
              <div style={{ marginTop: '2px' }}>{description}</div>
            </div>
          </div>

          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 180px), 1fr))',
              gap: '10px',
              fontSize: '0.82rem'
            }}
          >
            <div style={{ padding: '10px 12px', background: '#f8fafc', borderRadius: '10px', border: '1px solid #e2e8f0' }}>
              <div style={{ color: '#64748b', fontSize: '0.72rem', fontWeight: 700, display: 'flex', alignItems: 'center', gap: '5px' }}>
                <Building2 size={13} /> COMPANY
              </div>
              <div style={{ color: '#0f172a', fontWeight: 700, marginTop: '2px' }}>{companyName}</div>
            </div>
            <div style={{ padding: '10px 12px', background: '#f8fafc', borderRadius: '10px', border: '1px solid #e2e8f0' }}>
              <div style={{ color: '#64748b', fontSize: '0.72rem', fontWeight: 700, display: 'flex', alignItems: 'center', gap: '5px' }}>
                <IndianRupee size={13} /> CONFIRMED AMOUNT
              </div>
              <div style={{ color: '#047857', fontWeight: 800, marginTop: '2px' }}>{formatAmount(amount)}</div>
            </div>
            <div style={{ padding: '10px 12px', background: '#f8fafc', borderRadius: '10px', border: '1px solid #e2e8f0' }}>
              <div style={{ color: '#64748b', fontSize: '0.72rem', fontWeight: 700, display: 'flex', alignItems: 'center', gap: '5px' }}>
                <Calendar size={13} /> PAYMENT CONFIRMED
              </div>
              <div style={{ color: '#0f172a', fontWeight: 700, marginTop: '2px' }}>{formatDate(paymentDate)}</div>
            </div>
            <div style={{ padding: '10px 12px', background: '#f8fafc', borderRadius: '10px', border: '1px solid #e2e8f0' }}>
              <div style={{ color: '#64748b', fontSize: '0.72rem', fontWeight: 700 }}>SALES OWNER</div>
              <div style={{ color: '#0f172a', fontWeight: 700, marginTop: '2px' }}>{salesOwner}</div>
            </div>
          </div>

          {error && (
            <div
              style={{
                marginTop: '14px',
                padding: '10px 12px',
                borderRadius: '10px',
                background: '#fef2f2',
                border: '1px solid #fecaca',
                color: '#b91c1c',
                fontSize: '0.8rem',
                fontWeight: 600
              }}
            >
              {error}
            </div>
          )}
        </div>

        <div
          className="lead-assignment-footer"
          style={{
            padding: '14px 22px',
            borderTop: '1px solid #e2e8f0',
            background: '#f8fafc',
            display: 'flex',
            justifyContent: 'flex-end',
            gap: '10px',
            flexWrap: 'wrap'
          }}
        >
          <button
            type="button"
            className="btn btn-outline"
            onClick={onClose}
            disabled={submitting}
            style={{ fontSize: '0.84rem', fontWeight: 700 }}
          >
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleConfirm}
            disabled={submitting}
            style={{
              fontSize: '0.84rem',
              fontWeight: 800,
              backgroundColor: '#6d28d9',
              borderColor: '#6d28d9',
              display: 'inline-flex',
              alignItems: 'center',
              gap: '7px'
            }}
          >
            {submitting ? 'Converting…' : 'Yes, Convert to Support'}
            {!submitting && <ArrowRight size={15} />}
          </button>
        </div>
      </div>
    </div>
  );
};

export default ConvertToSupportDialog;
