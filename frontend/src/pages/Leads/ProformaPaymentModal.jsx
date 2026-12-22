import React, { useEffect, useMemo, useState } from 'react';
import API from '../../services/api';
import {
  AlertCircle,
  ArrowRight,
  BadgeCheck,
  Building2,
  CheckCircle2,
  Clock,
  Copy,
  CreditCard,
  FileText,
  Landmark,
  Link2,
  Loader2,
  Mail,
  Phone,
  ShieldCheck,
  User,
  X,
} from 'lucide-react';

const formatINR = (value) => {
  const amount = Number(value || 0);
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    maximumFractionDigits: 0,
  }).format(amount);
};

// The backend returns ISO datetimes. Normalize them in one place so the
// read-only summary shows the Finance-entered payment date consistently.
const toDateTimeLocal = (value) => {
  if (!value) return '';
  const match = String(value).match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
  return match ? `${match[1]}T${match[2]}` : '';
};

const formatDateTime = (value) => {
  const local = toDateTimeLocal(value);
  if (!local) return '—';
  const [date, time] = local.split('T');
  const [year, month, day] = date.split('-');
  return `${day}/${month}/${year}, ${time}`;
};

const statusTone = (status) => {
  const key = String(status || '').toUpperCase();
  if (['PAID', 'VERIFIED', 'CONVERTED'].includes(key)) {
    return { bg: '#ecfdf5', border: '#a7f3d0', color: '#047857', dot: '#10b981' };
  }
  if (['REJECTED', 'FAILED'].includes(key)) {
    return { bg: '#fef2f2', border: '#fecaca', color: '#b91c1c', dot: '#ef4444' };
  }
  if (['CLARIFICATION_REQUESTED', 'PENDING_VERIFICATION', 'SENT', 'READY'].includes(key)) {
    return { bg: '#fffbeb', border: '#fde68a', color: '#b45309', dot: '#f59e0b' };
  }
  return { bg: '#eff6ff', border: '#bfdbfe', color: '#1d4ed8', dot: '#3b82f6' };
};

const StatusPill = ({ label, value }) => {
  const tone = statusTone(value);
  return (
    <div
      style={{
        background: tone.bg,
        border: `1px solid ${tone.border}`,
        color: tone.color,
        borderRadius: 10,
        padding: '8px 10px',
        display: 'flex',
        flexDirection: 'column',
        gap: 3,
        minWidth: 0,
      }}
    >
      <span style={{ fontSize: '0.66rem', fontWeight: 800, letterSpacing: '0.04em', textTransform: 'uppercase', opacity: 0.8 }}>
        {label}
      </span>
      <span style={{ fontSize: '0.8rem', fontWeight: 700, display: 'flex', alignItems: 'center', gap: 5 }}>
        <span style={{ width: 7, height: 7, borderRadius: '50%', background: tone.dot, flexShrink: 0 }} />
        {String(value || '—').replaceAll('_', ' ')}
      </span>
    </div>
  );
};

const ProformaPaymentModal = ({ isOpen, onClose, lead, proformaId, onUpdated }) => {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [selectedMode, setSelectedMode] = useState('');
  const [notes, setNotes] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [success, setSuccess] = useState('');
  const [copied, setCopied] = useState(false);

  const leadId = lead?.id;
  const canChoose = data?.can_select_payment_mode;
  const isVerified =
    data?.finance_verification_status === 'VERIFIED' ||
    data?.payment_status === 'PAID';
  const isSubmitted = Boolean(data?.payment_mode);
  const isWaitingForFinance =
    isSubmitted &&
    !isVerified &&
    ['PENDING_VERIFICATION', 'AWAITING_PAYMENT'].includes(
      data?.finance_verification_status
    );
  const paymentStatusDisplay =
    data?.payment_mode === 'BANK_TRANSFER' && isWaitingForFinance
      ? 'AWAITING FINANCE VERIFICATION'
      : data?.payment_status;

  useEffect(() => {
    if (!isOpen || !leadId) return undefined;
    let active = true;
    const fetchDetails = async () => {
      setLoading(true);
      setError('');
      setSuccess('');
      setSelectedMode('');
      setNotes('');
      try {
        const res = await API.get(`/workflow/leads/${leadId}/proforma-payment`, {
          params: proformaId ? { proforma_id: proformaId } : {},
        });
        if (!active) return;
        setData(res.data || null);
        setSelectedMode(res.data?.payment_mode || '');
        setNotes(res.data?.notes || '');
      } catch (err) {
        if (!active) return;
        setData(null);
        setError(
          err.response?.data?.detail ||
            'Unable to load the Proforma payment details for this lead.'
        );
      } finally {
        if (active) setLoading(false);
      }
    };
    fetchDetails();
    return () => {
      active = false;
    };
  }, [isOpen, leadId, proformaId]);

  const amountLabel = useMemo(
    () => formatINR(data?.proforma_amount),
    [data?.proforma_amount]
  );

  const handleCopyLink = async () => {
    if (!data?.payment_link) return;
    try {
      await navigator.clipboard.writeText(data.payment_link);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  const handleSubmit = async () => {
    if (!selectedMode) {
      setError('Select how the client will make the payment before proceeding.');
      return;
    }
    setSubmitting(true);
    setError('');
    setSuccess('');
    try {
      // Bank Transfer requests only carry the mode and the optional note.
      // Finance captures the UTR, actual payment date and confirmed amount
      // when it verifies the payment.
      const payload = {
        payment_mode: selectedMode,
        proforma_id: data?.proforma_id,
        notes: notes.trim() || null,
        send_link: selectedMode === 'ONLINE_LINK',
      };
      const res = await API.post(
        `/workflow/leads/${leadId}/proforma-payment-mode`,
        payload
      );
      setData(res.data || null);
      setSuccess(
        selectedMode === 'ONLINE_LINK'
          ? 'Payment link generated. The deal will move to WON only after the gateway verifies the payment.'
          : 'Bank transfer submitted to Finance. The deal will move to WON after Finance confirms the payment.'
      );
      if (typeof onUpdated === 'function') onUpdated(res.data || null);
    } catch (err) {
      setError(
        err.response?.data?.detail ||
          'Could not save the Proforma payment mode. Please try again.'
      );
    } finally {
      setSubmitting(false);
    }
  };

  if (!isOpen) return null;

  const modalTitle = 'Proforma Payment Details';

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={modalTitle}
      className="pm-modal-overlay"
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1200,
        background: 'rgba(15, 23, 42, 0.55)',
        backdropFilter: 'blur(2px)',
        display: 'flex',
        alignItems: 'flex-start',
        justifyContent: 'center',
        padding: '24px 14px',
        overflowY: 'auto',
      }}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !submitting) onClose?.();
      }}
    >
      <div
        className="pm-modal-card"
        style={{
          width: '100%',
          maxWidth: 620,
          background: '#ffffff',
          borderRadius: 16,
          boxShadow: '0 24px 60px rgba(15, 23, 42, 0.28)',
          overflow: 'hidden',
          margin: 'auto',
        }}
      >
        <div
          className="pm-modal-header"
          style={{
            display: 'flex',
            alignItems: 'flex-start',
            justifyContent: 'space-between',
            gap: 12,
            padding: '18px 20px',
            borderBottom: '1px solid #e2e8f0',
            background: 'linear-gradient(180deg, #f8fafc 0%, #ffffff 100%)',
          }}
        >
          <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
            <div
              style={{
                width: 38,
                height: 38,
                borderRadius: 10,
                background: '#ede9fe',
                color: '#6d28d9',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0,
              }}
            >
              <CreditCard size={20} />
            </div>
            <div>
              <h3 style={{ margin: 0, fontSize: '1.02rem', fontWeight: 800, color: '#0f172a' }}>
                {modalTitle}
              </h3>
              <p style={{ margin: '2px 0 0', fontSize: '0.76rem', color: '#64748b' }}>
                Choose how the client will pay this Proforma.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={submitting}
            aria-label="Close"
            style={{
              border: '1px solid #e2e8f0',
              background: '#ffffff',
              borderRadius: 8,
              width: 32,
              height: 32,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              cursor: submitting ? 'not-allowed' : 'pointer',
              color: '#475569',
            }}
          >
            <X size={16} />
          </button>
        </div>

        <div style={{ padding: '18px 20px 20px' }}>
          {loading && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '28px 8px', color: '#475569', fontSize: '0.86rem' }}>
              <Loader2 size={18} className="spin" /> Loading Proforma payment details…
            </div>
          )}

          {!loading && error && !data && (
            <div
              style={{
                display: 'flex',
                gap: 10,
                alignItems: 'flex-start',
                background: '#fef2f2',
                border: '1px solid #fecaca',
                color: '#991b1b',
                borderRadius: 10,
                padding: '12px 14px',
                fontSize: '0.82rem',
                lineHeight: 1.45,
              }}
            >
              <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 1 }} />
              <div>{error}</div>
            </div>
          )}

          {!loading && data && (
            <>
              <div
                style={{
                  border: '1px solid #e2e8f0',
                  borderRadius: 12,
                  overflow: 'hidden',
                  marginBottom: 16,
                }}
              >
                <div style={{ padding: '12px 14px', background: '#f8fafc', borderBottom: '1px solid #e2e8f0', display: 'flex', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <FileText size={16} style={{ color: '#7c3aed' }} />
                    <div>
                      <div style={{ fontSize: '0.66rem', textTransform: 'uppercase', letterSpacing: '0.05em', fontWeight: 800, color: '#64748b' }}>
                        Proforma
                      </div>
                      <div style={{ fontSize: '0.9rem', fontWeight: 800, color: '#0f172a' }}>
                        #{data.proforma_number || data.proforma_id}
                      </div>
                    </div>
                  </div>
                  <div style={{ textAlign: 'right' }}>
                    <div style={{ fontSize: '0.66rem', textTransform: 'uppercase', letterSpacing: '0.05em', fontWeight: 800, color: '#64748b' }}>
                      Proforma Amount
                    </div>
                    <div style={{ fontSize: '1rem', fontWeight: 800, color: '#0f172a' }}>
                      {amountLabel}
                    </div>
                  </div>
                </div>
                <div style={{ padding: '12px 14px', display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 170px), 1fr))', gap: 10 }}>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                    <User size={15} style={{ color: '#64748b', marginTop: 2 }} />
                    <div>
                      <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Client Name</div>
                      <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0f172a' }}>{data.client_name || '—'}</div>
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                    <Building2 size={15} style={{ color: '#64748b', marginTop: 2 }} />
                    <div>
                      <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Company Name</div>
                      <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0f172a' }}>{data.company_name || '—'}</div>
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                    <BadgeCheck size={15} style={{ color: '#64748b', marginTop: 2 }} />
                    <div>
                      <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Lead ID</div>
                      <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0f172a' }}>#{data.lead_id}</div>
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                    <CreditCard size={15} style={{ color: '#64748b', marginTop: 2 }} />
                    <div>
                      <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Payment Mode</div>
                      <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0f172a' }}>
                        {data.payment_mode_label || 'Not Selected'}
                      </div>
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                    <Phone size={15} style={{ color: '#64748b', marginTop: 2 }} />
                    <div>
                      <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Mobile Number</div>
                      <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0f172a' }}>{data.phone || '—'}</div>
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                    <Mail size={15} style={{ color: '#64748b', marginTop: 2 }} />
                    <div>
                      <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Email Address</div>
                      <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0f172a', wordBreak: 'break-word' }}>{data.email || '—'}</div>
                    </div>
                  </div>
                </div>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 130px), 1fr))', gap: 8, marginBottom: 16 }}>
                <StatusPill label="Payment" value={paymentStatusDisplay} />
                <StatusPill label="Finance Verification" value={data.finance_verification_status} />
                <StatusPill label="Support Conversion" value={data.support_conversion_status} />
              </div>

              {data.finance_verification_status === 'CLARIFICATION_REQUESTED' && data.clarification_reason && (
                <div style={{ background: '#fffbeb', border: '1px solid #fde68a', color: '#92400e', borderRadius: 10, padding: '10px 12px', fontSize: '0.8rem', marginBottom: 14 }}>
                  <strong>Finance needs clarification:</strong> {data.clarification_reason}
                </div>
              )}
              {data.finance_verification_status === 'REJECTED' && data.rejection_reason && (
                <div style={{ background: '#fef2f2', border: '1px solid #fecaca', color: '#991b1b', borderRadius: 10, padding: '10px 12px', fontSize: '0.8rem', marginBottom: 14 }}>
                  <strong>Payment rejected:</strong> {data.rejection_reason}
                </div>
              )}

              {canChoose ? (
                <>
                  <div style={{ fontSize: '0.86rem', fontWeight: 800, color: '#0f172a', marginBottom: 8 }}>
                    How will the client make the payment?
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 220px), 1fr))', gap: 10, marginBottom: 14 }}>
                    {[
                      {
                        value: 'ONLINE_LINK',
                        title: 'Online Payment',
                        subtitle: 'Payment Link',
                        icon: Link2,
                        description: 'Generate a secure payment link. WON only after the gateway verifies payment.',
                      },
                      {
                        value: 'BANK_TRANSFER',
                        title: 'Bank Transfer',
                        subtitle: 'Direct Account Payment',
                        icon: Landmark,
                        description: 'Send the bank transfer request to Finance. Finance enters the UTR and payment date during verification.',
                      },
                    ].map((option) => {
                      const Icon = option.icon;
                      const active = selectedMode === option.value;
                      return (
                        <button
                          key={option.value}
                          type="button"
                          onClick={() => {
                            setSelectedMode(option.value);
                            setError('');
                          }}
                          style={{
                            textAlign: 'left',
                            border: active ? '2px solid #7c3aed' : '1px solid #e2e8f0',
                            background: active ? '#f5f3ff' : '#ffffff',
                            borderRadius: 12,
                            padding: '12px 13px',
                            cursor: 'pointer',
                            display: 'flex',
                            gap: 10,
                            alignItems: 'flex-start',
                            transition: 'all 0.15s ease',
                          }}
                        >
                          <div style={{ width: 32, height: 32, borderRadius: 9, background: active ? '#ede9fe' : '#f1f5f9', color: active ? '#6d28d9' : '#475569', display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
                            <Icon size={17} />
                          </div>
                          <div>
                            <div style={{ fontSize: '0.84rem', fontWeight: 800, color: '#0f172a' }}>
                              {option.title} <span style={{ fontWeight: 600, color: '#64748b' }}>– {option.subtitle}</span>
                            </div>
                            <div style={{ fontSize: '0.72rem', color: '#64748b', marginTop: 3, lineHeight: 1.4 }}>
                              {option.description}
                            </div>
                          </div>
                        </button>
                      );
                    })}
                  </div>

                  <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: '0.74rem', fontWeight: 700, color: '#374151', marginBottom: 14 }}>
                    Notes for Finance (optional)
                    <textarea
                      rows={2}
                      value={notes}
                      onChange={(event) => setNotes(event.target.value)}
                      placeholder="Any payment context Finance should know."
                      style={{ border: '1px solid #cbd5e1', borderRadius: 8, padding: '8px 10px', fontSize: '0.8rem', resize: 'vertical' }}
                    />
                  </label>

                  <button
                    type="button"
                    onClick={handleSubmit}
                    disabled={submitting || !selectedMode}
                    style={{
                      width: '100%',
                      border: 'none',
                      borderRadius: 10,
                      padding: '11px 14px',
                      background: submitting || !selectedMode ? '#c4b5fd' : '#7c3aed',
                      color: '#ffffff',
                      fontSize: '0.86rem',
                      fontWeight: 800,
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      gap: 8,
                      cursor: submitting || !selectedMode ? 'not-allowed' : 'pointer',
                    }}
                  >
                    {submitting ? <Loader2 size={16} className="spin" /> : <ArrowRight size={16} />}
                    {submitting
                      ? 'Saving…'
                      : selectedMode === 'ONLINE_LINK'
                        ? 'Generate Payment Link'
                        : 'Submit to Finance'}
                  </button>
                </>
              ) : (
                <>
                  {isSubmitted ? (
                    <div style={{ border: '1px solid #e2e8f0', borderRadius: 10, overflow: 'hidden', marginBottom: 14 }}>
                      <div style={{ padding: '10px 12px', background: '#f8fafc', borderBottom: '1px solid #e2e8f0', display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.78rem', fontWeight: 800, color: '#0f172a' }}>
                        <ShieldCheck size={15} />
                        {isVerified ? 'Completed Payment Details' : 'Submitted Payment Details'}
                      </div>
                      <div style={{ padding: '10px 12px', display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 180px), 1fr))', gap: '10px 16px' }}>
                        <div>
                          <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Payment Mode</div>
                          <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0f172a' }}>{data.payment_mode_label || 'Not Selected'}</div>
                        </div>
                        {data.payment_mode === 'BANK_TRANSFER' && (
                          <div>
                            <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Bank Reference / UTR</div>
                            <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0f172a', fontFamily: 'monospace', wordBreak: 'break-all' }}>
                              {data.bank_reference || data.payment_reference || (isVerified ? '—' : 'Awaiting Finance verification')}
                            </div>
                          </div>
                        )}
                        {data.payment_mode === 'BANK_TRANSFER' && (
                          <div>
                            <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Payment Date</div>
                            <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0f172a' }}>
                              {data.payment_date ? formatDateTime(data.payment_date) : 'Awaiting Finance verification'}
                            </div>
                          </div>
                        )}
                        <div>
                          <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Submitted</div>
                          <div style={{ fontSize: '0.82rem', fontWeight: 700, color: '#0f172a' }}>{formatDateTime(data.submitted_at)}</div>
                        </div>
                        {data.notes && (
                          <div style={{ gridColumn: '1 / -1' }}>
                            <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Notes for Finance</div>
                            <div style={{ fontSize: '0.8rem', color: '#0f172a', whiteSpace: 'pre-wrap' }}>{data.notes}</div>
                          </div>
                        )}
                        {isVerified && (
                          <div style={{ gridColumn: '1 / -1' }}>
                            <div style={{ fontSize: '0.66rem', color: '#64748b', fontWeight: 700 }}>Verified By</div>
                            <div style={{ fontSize: '0.8rem', color: '#0f172a' }}>
                              {data.finance_verified_by_name || 'Finance'}
                              {data.finance_verified_at ? ` • ${formatDateTime(data.finance_verified_at)}` : ''}
                            </div>
                          </div>
                        )}
                      </div>
                    </div>
                  ) : (
                    <div style={{ background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 10, padding: '12px 14px', fontSize: '0.8rem', color: '#475569' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 800, color: '#0f172a', marginBottom: 4 }}>
                        <ShieldCheck size={15} /> Payment mode locked
                      </div>
                      This Proforma payment is read-only. Contact Sales if the payment details need to be changed.
                    </div>
                  )}
                </>
              )}

              {data.payment_link && (
                <div style={{ marginTop: 14, border: '1px solid #ddd6fe', background: '#f5f3ff', borderRadius: 10, padding: '10px 12px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginBottom: 6, flexWrap: 'wrap' }}>
                    <span style={{ fontSize: '0.72rem', fontWeight: 800, color: '#6d28d9', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                      Payment Link
                    </span>
                    <span style={{ fontSize: '0.7rem', fontWeight: 700, color: '#6d28d9' }}>
                      {(data.payment_link_status || 'NOT_SENT').replaceAll('_', ' ')}
                    </span>
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                    <input
                      readOnly
                      value={data.payment_link}
                      onFocus={(event) => event.target.select()}
                      style={{ flex: '1 1 220px', minWidth: 0, border: '1px solid #c4b5fd', borderRadius: 8, padding: '7px 9px', fontSize: '0.76rem', background: '#ffffff', color: '#4c1d95' }}
                    />
                    <button
                      type="button"
                      onClick={handleCopyLink}
                      style={{ border: '1px solid #c4b5fd', background: '#ffffff', color: '#6d28d9', borderRadius: 8, padding: '7px 10px', fontSize: '0.76rem', fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 5, cursor: 'pointer' }}
                    >
                      {copied ? <CheckCircle2 size={14} /> : <Copy size={14} />} {copied ? 'Copied' : 'Copy'}
                    </button>
                  </div>
                  {data.payment_link_error && (
                    <div style={{ marginTop: 6, fontSize: '0.72rem', color: '#b45309' }}>
                      WhatsApp delivery: {data.payment_link_error}
                    </div>
                  )}
                  <div style={{ marginTop: 6, fontSize: '0.72rem', color: '#6d28d9', display: 'flex', alignItems: 'center', gap: 5 }}>
                    <Clock size={12} /> The deal is not WON until the gateway confirms the payment.
                  </div>
                </div>
              )}

              {data.payment_mode === 'BANK_TRANSFER' && data.finance_verification_status === 'PENDING_VERIFICATION' && (
                <div style={{ marginTop: 14, border: '1px solid #fde68a', background: '#fffbeb', borderRadius: 10, padding: '10px 12px', fontSize: '0.78rem', color: '#92400e', display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                  <Clock size={16} style={{ flexShrink: 0, marginTop: 1 }} />
                  <div>
                    Submitted to Finance for verification. The deal moves to WON only after an authorized Finance user confirms the payment.
                  </div>
                </div>
              )}

              {data.finance_verification_status === 'VERIFIED' && (
                <div style={{ marginTop: 14, border: '1px solid #a7f3d0', background: '#ecfdf5', borderRadius: 10, padding: '10px 12px', fontSize: '0.78rem', color: '#047857', display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                  <CheckCircle2 size={16} style={{ flexShrink: 0, marginTop: 1 }} />
                  <div>
                    Payment verified
                    {data.finance_verified_by_name ? ` by ${data.finance_verified_by_name}` : ''}.
                    {data.payment_reference ? ` Reference: ${data.payment_reference}.` : ''}
                    {' '}The deal is WON and ready for Convert to Support.
                  </div>
                </div>
              )}

              {error && (
                <div style={{ marginTop: 12, background: '#fef2f2', border: '1px solid #fecaca', color: '#991b1b', borderRadius: 10, padding: '9px 11px', fontSize: '0.78rem', display: 'flex', gap: 7, alignItems: 'flex-start' }}>
                  <AlertCircle size={15} style={{ flexShrink: 0, marginTop: 1 }} /> {error}
                </div>
              )}
              {success && (
                <div style={{ marginTop: 12, background: '#ecfdf5', border: '1px solid #a7f3d0', color: '#047857', borderRadius: 10, padding: '9px 11px', fontSize: '0.78rem', display: 'flex', gap: 7, alignItems: 'flex-start' }}>
                  <CheckCircle2 size={15} style={{ flexShrink: 0, marginTop: 1 }} /> {success}
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
};

export default ProformaPaymentModal;
