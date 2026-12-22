import React, { useState, useEffect } from 'react';
import API from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import { formatDateDDMMYYYY } from '../../utils/dateUtils';
import { normalizeFinanceHandoffStatus, normalizePaymentStatus } from '../../utils/paymentStatus';
import PingoPopupService from '../../services/pingoPopupService';
import './Workflow.css';
import {
  CreditCard,
  CheckCircle2,
  Clock,
  AlertCircle,
  AlertTriangle,
  Search,
  RefreshCw,
  Eye,
  Check,
  X,
  FileText,
  DollarSign,
  Building2,
  User,
  ShieldCheck,
  ArrowRight,
  Download,
  Landmark,
  Link2,
  MessageSquare,
  UserCheck,
  ExternalLink,
  Upload
} from 'lucide-react';


const formatINR = (val) => {
  if (val === null || val === undefined || isNaN(val)) return '₹0';
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    maximumFractionDigits: 0
  }).format(val);
};

// Normalizes the Proforma / Finance handoff line items for display. Handles
// arrays, JSON strings and legacy key/value maps without throwing.
const normalizeProductLines = (products) => {
  if (!products) return [];
  let list = products;
  if (typeof list === 'string') {
    try {
      list = JSON.parse(list);
    } catch {
      return [{ label: list }];
    }
  }
  if (Array.isArray(list)) {
    return list
      .map((item, index) => {
        if (item === null || item === undefined) return null;
        if (typeof item === 'string') return { label: item };
        const label =
          item.description ||
          item.name ||
          item.productName ||
          item.itemName ||
          item.title ||
          `Item ${index + 1}`;
        const qty = item.qty ?? item.quantity ?? null;
        const rate = item.rate ?? item.price ?? null;
        const amount =
          item.amount ??
          item.total ??
          (rate !== null && qty !== null ? Number(rate) * Number(qty) : rate);
        return { label, qty, rate, amount };
      })
      .filter(Boolean);
  }
  if (typeof list === 'object') {
    return Object.entries(list).map(([key, value]) => ({
      label: `${key}: ${typeof value === 'object' ? JSON.stringify(value) : value}`
    }));
  }
  return [];
};

const paymentDateLabel = (value) => (value ? formatDateDDMMYYYY(value) : '—');

const toDateTimeLocal = (value) => {
  if (!value) return '';
  const match = String(value).match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
  return match ? `${match[1]}T${match[2]}` : '';
};

const FinanceQueuePage = () => {
  const { user } = useAuth();
  const [handoffs, setHandoffs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [activeTab, setActiveTab] = useState('all'); // all, PAYMENT_PENDING, PAID
  const [searchTerm, setSearchTerm] = useState('');

  // Payment Confirmation Modal
  const [confirmModalDoc, setConfirmModalDoc] = useState(null);
  const [confirmForm, setConfirmForm] = useState({
    paid_amount: '',
    payment_mode: 'BANK_TRANSFER',
    bank_reference: '',
    payment_reference: '',
    bank_name: 'HDFC Bank',
    invoice_number: '',
    payment_date: '',
    payment_proof_url: '',
    internal_finance_notes: ''
  });
  const [confirming, setConfirming] = useState(false);
  const [uploadingProof, setUploadingProof] = useState(false);
  const [proofFileName, setProofFileName] = useState('');
  const [toastMessage, setToastMessage] = useState(null);

  // Finance clarification / rejection modal
  const [reviewModal, setReviewModal] = useState(null);
  const [reviewReason, setReviewReason] = useState('');
  const [reviewing, setReviewing] = useState(false);

  // Complete Sales -> Finance handoff details (customer, GST, proforma, links)
  const [detailsModalDoc, setDetailsModalDoc] = useState(null);

  const fetchHandoffs = async () => {
    try {
      setLoading(true);
      setLoadError(null);
      const params = {};
      if (activeTab !== 'all') params.status = activeTab;
      if (searchTerm.trim()) params.search = searchTerm.trim();

      const res = await API.get('/workflow/finance/handoffs', { params });
      setHandoffs(
        (res.data || []).map((handoff) => ({
          ...handoff,
          status: normalizeFinanceHandoffStatus(handoff.status),
          payment_status: normalizePaymentStatus(handoff.payment_status)
        }))
      );
    } catch (err) {
      console.error('Failed to load finance handoffs', err);
      setHandoffs([]);
      setLoadError(
        err.response?.data?.detail ||
        err.message ||
        'Unable to load Finance records.'
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchHandoffs();
  }, [activeTab]);

  const handleSearchSubmit = (e) => {
    e.preventDefault();
    fetchHandoffs();
  };

  const handleOpenConfirmModal = (doc) => {
    setConfirmModalDoc(doc);
    setProofFileName('');
    setConfirmForm({
      paid_amount: doc.final_amount,
      payment_mode: 'BANK_TRANSFER',
      bank_reference: doc.bank_reference || doc.payment_reference || '',
      payment_reference: doc.payment_reference || doc.bank_reference || '',
      bank_name: doc.bank_name || 'HDFC Bank',
      invoice_number: `CHN/INV/${new Date().getFullYear().toString().slice(-2)}/${String(doc.id).padStart(4, '0')}`,
      payment_date: toDateTimeLocal(doc.payment_date),
      payment_proof_url: doc.payment_proof_url || '',
      internal_finance_notes: doc.notes_for_finance || doc.internal_finance_notes || ''
    });
  };

  const handleProofUpload = async (event) => {
    const file = event.target.files?.[0];
    if (!file || !confirmModalDoc) return;
    setUploadingProof(true);
    try {
      const formData = new FormData();
      formData.append('file', file);
      const res = await API.post(
        `/workflow/finance/handoffs/${confirmModalDoc.id}/payment-proof`,
        formData
      );
      setConfirmForm((prev) => ({
        ...prev,
        payment_proof_url: res.data?.url || ''
      }));
      setProofFileName(res.data?.filename || file.name);
    } catch (err) {
      alert(
        'Could not upload the payment proof: ' +
          (err.response?.data?.detail || err.message)
      );
      event.target.value = '';
    } finally {
      setUploadingProof(false);
    }
  };

  const handleConfirmPayment = async (e) => {
    e.preventDefault();
    if (!confirmModalDoc) return;

    const bankReference = confirmForm.bank_reference.trim();
    const paidAmount = Number(confirmForm.paid_amount);
    if (!bankReference) {
      alert('Enter the Bank Reference / UTR before confirming the payment.');
      return;
    }
    if (!confirmForm.payment_date) {
      alert('Select the actual payment date before confirming the payment.');
      return;
    }
    if (!paidAmount || paidAmount <= 0) {
      alert('Enter a valid Confirmed Payment Amount.');
      return;
    }

    try {
      setConfirming(true);
      await API.post(`/workflow/finance/handoffs/${confirmModalDoc.id}/confirm-payment`, {
        paid_amount: paidAmount,
        payment_mode: 'BANK_TRANSFER',
        bank_reference: bankReference,
        payment_reference: confirmForm.payment_reference || bankReference,
        bank_name: confirmForm.bank_name,
        invoice_number: confirmForm.invoice_number,
        payment_date: confirmForm.payment_date,
        payment_proof_url: confirmForm.payment_proof_url || null,
        internal_finance_notes: confirmForm.internal_finance_notes
      });

      setToastMessage(`Payment of ${formatINR(paidAmount)} verified! Deal marked WON and the Convert to Support card is ready.`);
      setTimeout(() => setToastMessage(null), 6000);
      PingoPopupService.triggerStatusUpdate({
        module: 'Finance',
        status: 'PAID',
        reference: `Handoff #${confirmModalDoc.id}`,
        customMessage: `Payment of ${formatINR(confirmForm.paid_amount)} verified! Deal marked WON.`
      });
      setConfirmModalDoc(null);
      fetchHandoffs();
    } catch (err) {
      alert('Error confirming payment: ' + (err.response?.data?.detail || err.message));
    } finally {
      setConfirming(false);
    }
  };

  const handleOpenReviewModal = (doc, type) => {
    setReviewModal({ doc, type });
    setReviewReason('');
  };

  const handleSubmitReview = async (e) => {
    e.preventDefault();
    if (!reviewModal?.doc) return;
    if (!reviewReason.trim()) {
      alert('Enter a reason so Sales knows what to correct.');
      return;
    }
    const { doc, type } = reviewModal;
    const endpoint =
      type === 'clarification'
        ? `/workflow/finance/handoffs/${doc.id}/request-clarification`
        : `/workflow/finance/handoffs/${doc.id}/reject-payment`;
    try {
      setReviewing(true);
      await API.post(endpoint, { reason: reviewReason.trim() });
      setToastMessage(
        type === 'clarification'
          ? 'Clarification requested. Sales has been notified to update and resubmit.'
          : 'Payment rejected. Sales has been notified to correct and resubmit.'
      );
      setTimeout(() => setToastMessage(null), 6000);
      setReviewModal(null);
      setReviewReason('');
      fetchHandoffs();
    } catch (err) {
      alert(
        `Error ${type === 'clarification' ? 'requesting clarification' : 'rejecting payment'}: ` +
          (err.response?.data?.detail || err.message)
      );
    } finally {
      setReviewing(false);
    }
  };

  const handleDownloadProforma = async (item) => {
    if (!item) return;
    try {
      let endpoint = null;
      if (item.proforma_id) {
        endpoint = `/integrations/waquote/proformas/${item.proforma_id}/download`;
      } else if (item.proforma_url) {
        endpoint = String(item.proforma_url).replace(/^\/api\/v1/, '').replace(/^\/api/, '');
      } else if (item.quotation_url) {
        endpoint = String(item.quotation_url).replace(/^\/api\/v1/, '').replace(/^\/api/, '');
      }
      if (!endpoint) {
        alert('Proforma document is not available for this record.');
        return;
      }
      const response = await API.get(endpoint, { responseType: 'blob' });
      const blob = new Blob([response.data], { type: 'application/pdf' });
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      const cleanNum = (item.proforma_number || item.quotation_number || `PROFORMA-${item.id}`)
        .replace(/[\\/]/g, '-')
        .replace(/[^a-zA-Z0-9-_]/g, '');
      link.download = `Proforma_${cleanNum}.pdf`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } catch (err) {
      console.error('Failed to download proforma', err);
      alert('Error downloading proforma: ' + (err.response?.data?.detail || err.message));
    }
  };

  const handleOpenDetailsModal = (doc) => {
    setDetailsModalDoc(doc);
  };

  const handleDownloadInvoice = async (item) => {
    try {
      let endpoint = `/workflow/finance/handoffs/${item.id}/download-invoice`;
      if (item.invoice_url) {
        endpoint = item.invoice_url.replace(/^\/api/, '');
      } else if (item.id) {
        endpoint = `/workflow/finance/handoffs/${item.id}/download-invoice`;
      } else if (item.lead_id) {
        endpoint = `/leads/${item.lead_id}/download-invoice`;
      } else if (item.invoice_number) {
        endpoint = `/integrations/waquote/invoices/${encodeURIComponent(item.invoice_number)}/download`;
      } else {
        alert('Invoice details not found for this record.');
        return;
      }
      const response = await API.get(endpoint, { responseType: 'blob' });
      const blob = new Blob([response.data], { type: 'application/pdf' });
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      const cleanNum = (item.invoice_number || `INV-${item.id}`).replace(/[\\/]/g, '-').replace(/[^a-zA-Z0-9-_]/g, '');
      link.download = `Tax_Invoice_${cleanNum}.pdf`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
      PingoPopupService.triggerDownloadSuccess({
        docType: 'Tax Invoice',
        reference: cleanNum,
        customMessage: `Tax Invoice ${cleanNum} downloaded successfully!`
      });
    } catch (err) {
      console.error('Failed to download tax invoice', err);
      alert('Error downloading tax invoice: ' + (err.response?.data?.detail || err.message));
    }
  };


  // KPI Calculations
  const pendingCount = handoffs.filter((h) => h.status === 'PAYMENT_PENDING').length;
  const pendingAmount = handoffs.filter((h) => h.status === 'PAYMENT_PENDING').reduce((acc, h) => acc + (h.final_amount || 0), 0);
  const paidCount = handoffs.filter((h) => h.status === 'PAID').length;
  const paidAmount = handoffs.filter((h) => h.status === 'PAID').reduce((acc, h) => acc + (h.paid_amount || h.final_amount || 0), 0);

  const isFinanceOrAdmin = (() => {
    const role = String(user?.role || '').trim().toUpperCase();
    const department = String(user?.department || '').trim().toUpperCase();
    return (
      role === 'ADMIN' ||
      role === 'MANAGER' ||
      ['FINANCE', 'FINANCE_EXECUTIVE', 'FINANCE_MANAGER', 'ACCOUNTS'].includes(role) ||
      department === 'FINANCE'
    );
  })();

  const canConfirmPayment = (() => {
    const role = String(user?.role || '').trim().toUpperCase();
    const department = String(user?.department || '').trim().toUpperCase();
    const canApprove =
      user?.permissions?.payments?.can_approve === true ||
      user?.permissions?.invoices?.can_approve === true;
    return (
      canApprove ||
      role === 'ADMIN' ||
      ['FINANCE', 'FINANCE_EXECUTIVE', 'FINANCE_MANAGER', 'ACCOUNTS'].includes(role) ||
      department === 'FINANCE'
    );
  })();

  const detailProducts = detailsModalDoc
    ? normalizeProductLines(detailsModalDoc.products_services)
    : [];
  const detailLeadHref =
    detailsModalDoc?.lead_url || (detailsModalDoc?.lead_id ? `/leads?openLeadId=${detailsModalDoc.lead_id}` : null);
  const detailCustomerHref =
    detailsModalDoc?.customer_url || (detailsModalDoc?.customer_id ? `/customers?customerId=${detailsModalDoc.customer_id}` : null);
  const detailProformaHref = detailsModalDoc?.proforma_id
    ? `/waquotes?doc=local_${detailsModalDoc.proforma_id}`
    : (detailsModalDoc?.proforma_url || null);

  return (
    <div className="workflow-page">
      {/* Toast Alert */}
      {toastMessage && (
        <div style={{
          position: 'fixed',
          top: '20px',
          right: '20px',
          zIndex: 2000,
          background: '#ecfdf5',
          border: '1px solid #10b981',
          color: '#065f46',
          borderRadius: '10px',
          padding: '14px 20px',
          display: 'flex',
          alignItems: 'center',
          gap: '10px',
          boxShadow: '0 10px 15px -3px rgba(0,0,0,0.1)'
        }}>
          <CheckCircle2 size={20} className="text-emerald-600" />
          <span style={{ fontSize: '0.88rem', fontWeight: 600 }}>{toastMessage}</span>
        </div>
      )}

      {/* Header */}
      <div className="workflow-header">
        <div>
          <h1 className="workflow-header-title">
            <CreditCard size={30} className="text-emerald-600" />
            Finance & Payment Verification Queue
          </h1>
          <p className="workflow-subtitle">
            Sales &rarr; Finance Handoff: Verify received customer payments, generate tax invoices, and authorize Support onboarding.
          </p>
        </div>
        <button
          type="button"
          onClick={fetchHandoffs}
          className="btn btn-secondary flex items-center gap-2"
          disabled={loading}
        >
          <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />
          Refresh
        </button>
      </div>

      {loadError && (
        <div style={{
          display: 'flex',
          alignItems: 'center',
          gap: '10px',
          backgroundColor: '#fef2f2',
          border: '1px solid #fecaca',
          color: '#b91c1c',
          borderRadius: '10px',
          padding: '12px 16px',
          fontSize: '0.86rem',
          fontWeight: '600'
        }}>
          <AlertCircle size={18} />
          <span>{loadError}</span>
        </div>
      )}

      {/* KPI Cards */}
      <div className="workflow-kpi-grid">
        <div className="workflow-kpi-card">
          <div className="workflow-kpi-icon" style={{ backgroundColor: '#fef3c7', color: '#b45309' }}>
            <Clock size={24} />
          </div>
          <div>
            <div className="workflow-kpi-label">Pending Verification</div>
            <div className="workflow-kpi-value text-amber-600">{pendingCount}</div>
            <div className="workflow-kpi-sub">Total: {formatINR(pendingAmount)}</div>
          </div>
        </div>

        <div className="workflow-kpi-card">
          <div className="workflow-kpi-icon" style={{ backgroundColor: '#dcfce7', color: '#15803d' }}>
            <CheckCircle2 size={24} />
          </div>
          <div>
            <div className="workflow-kpi-label">Confirmed & Paid</div>
            <div className="workflow-kpi-value text-emerald-700">{paidCount}</div>
            <div className="workflow-kpi-sub">Total: {formatINR(paidAmount)}</div>
          </div>
        </div>

        <div className="workflow-kpi-card">
          <div className="workflow-kpi-icon" style={{ backgroundColor: '#eff6ff', color: '#2563eb' }}>
            <DollarSign size={24} />
          </div>
          <div>
            <div className="workflow-kpi-label">Total Verified Revenue</div>
            <div className="workflow-kpi-value text-blue-700">{formatINR(paidAmount)}</div>
            <div className="workflow-kpi-sub">Across closed deals</div>
          </div>
        </div>
      </div>

      {/* Main Content Card */}
      <div className="workflow-main-card">
        <div className="workflow-toolbar">
          <div className="workflow-tabs">
            <button
              type="button"
              className={`workflow-tab-btn ${activeTab === 'all' ? 'active' : ''}`}
              onClick={() => setActiveTab('all')}
            >
              All Records ({handoffs.length})
            </button>
            <button
              type="button"
              className={`workflow-tab-btn ${activeTab === 'PAYMENT_PENDING' ? 'active' : ''}`}
              onClick={() => setActiveTab('PAYMENT_PENDING')}
            >
              Payment Pending ({pendingCount})
            </button>
            <button
              type="button"
              className={`workflow-tab-btn ${activeTab === 'PAID' ? 'active' : ''}`}
              onClick={() => setActiveTab('PAID')}
            >
              Paid & Verified ({paidCount})
            </button>
          </div>

          <form onSubmit={handleSearchSubmit} className="workflow-search-box">
            <Search size={16} className="workflow-search-icon" />
            <input
              type="text"
              placeholder="Search customer, quotation, invoice..."
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
            />
          </form>
        </div>

        <div style={{ overflowX: 'auto' }}>
          <table className="workflow-table">
            <thead>
              <tr>
                <th>Deal ID / Date</th>
                <th>Customer & Company</th>
                <th>Sales Rep</th>
                <th>Quotation / Amount</th>
                <th>Mode / Verification</th>
                <th>Payment Status</th>
                <th>Invoice #</th>
                {isFinanceOrAdmin && <th>Sensitive Ref</th>}
                <th style={{ textAlign: 'right' }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {handoffs.length === 0 ? (
                <tr>
                  <td colSpan={isFinanceOrAdmin ? 9 : 8} style={{ textAlign: 'center', padding: '48px', color: '#94a3b8' }}>
                    <AlertCircle size={32} style={{ margin: '0 auto 8px auto', color: '#cbd5e1' }} />
                    <p style={{ fontWeight: 600, color: '#475569', margin: 0 }}>
                      {loadError ? 'Unable to load Finance records' : 'No Finance records found'}
                    </p>
                    <small>
                      {loadError
                        ? loadError
                        : 'When Sales marks deals as WON, they will appear here automatically.'}
                    </small>
                  </td>
                </tr>
              ) : (
                handoffs.map((item) => {
                  const isPaid =
                    item.status === 'PAID' ||
                    item.finance_verification_status === 'VERIFIED';
                  const awaitingGateway =
                    item.payment_mode === 'ONLINE_LINK' && !isPaid;
                  const canReview =
                    !isPaid &&
                    canConfirmPayment &&
                    item.payment_mode !== 'ONLINE_LINK';
                  return (
                  <tr key={item.id}>
                    <td>
                      <strong style={{ color: '#0f172a' }}>Deal #{item.lead_id}</strong>
                      <div style={{ fontSize: '0.74rem', color: '#64748b' }}>
                        {formatDateDDMMYYYY(item.created_at)}
                      </div>
                    </td>
                    <td>
                      <div style={{ fontWeight: 600, color: '#1e293b' }}>{item.customer_name}</div>
                      {item.company_name && (
                        <div style={{ fontSize: '0.76rem', color: '#64748b' }}>{item.company_name}</div>
                      )}
                      {item.contact_person && item.contact_person !== item.customer_name && (
                        <div style={{ fontSize: '0.72rem', color: '#64748b' }}>
                          Contact: {item.contact_person}
                        </div>
                      )}
                      {item.phone && (
                        <div style={{ fontSize: '0.72rem', color: '#94a3b8' }}>{item.phone}</div>
                      )}
                      {item.email && (
                        <div style={{ fontSize: '0.72rem', color: '#94a3b8' }}>{item.email}</div>
                      )}
                      {item.customer_gstin && (
                        <div style={{ fontSize: '0.7rem', color: '#64748b', fontWeight: 600 }}>
                          GST: {item.customer_gstin}
                        </div>
                      )}
                      {(item.company_address || item.address) && (
                        <div
                          title={item.company_address || item.address}
                          style={{ fontSize: '0.7rem', color: '#64748b', maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                        >
                          {item.company_address || item.address}
                        </div>
                      )}
                      {item.notes_for_finance && (
                        <div
                          title={item.notes_for_finance}
                          style={{ fontSize: '0.7rem', color: '#92400e', maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                        >
                          Note: {item.notes_for_finance}
                        </div>
                      )}
                    </td>
                    <td>
                      <span style={{ fontWeight: 500, color: '#334155' }}>
                        {item.sales_employee_name || 'Sales Rep'}
                      </span>
                    </td>
                    <td>
                      <div style={{ fontWeight: 700, color: '#0f172a' }}>{formatINR(item.final_amount)}</div>
                      <span style={{ fontSize: '0.74rem', color: '#0f766e' }}>
                        {item.proforma_number || item.quotation_number || 'Quotation'}
                      </span>
                    </td>
                    <td>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '5px', fontSize: '0.76rem', fontWeight: 700, color: item.payment_mode === 'ONLINE_LINK' ? '#6d28d9' : '#0f766e' }}>
                        {item.payment_mode === 'ONLINE_LINK' ? <Link2 size={13} /> : <Landmark size={13} />}
                        {item.payment_mode_label || (item.payment_mode ? item.payment_mode.replaceAll('_', ' ') : 'Mode not selected')}
                      </div>
                      <div style={{ marginTop: '3px', display: 'flex', gap: '4px', flexWrap: 'wrap' }}>
                        <span style={{
                          fontSize: '0.66rem',
                          padding: '1px 6px',
                          borderRadius: '8px',
                          fontWeight: 800,
                          textTransform: 'uppercase',
                          letterSpacing: '0.03em',
                          backgroundColor:
                            item.finance_verification_status === 'VERIFIED'
                              ? '#dcfce7'
                              : item.finance_verification_status === 'REJECTED'
                                ? '#fee2e2'
                                : item.finance_verification_status === 'CLARIFICATION_REQUESTED'
                                  ? '#fef3c7'
                                  : '#e0f2fe',
                          color:
                            item.finance_verification_status === 'VERIFIED'
                              ? '#15803d'
                              : item.finance_verification_status === 'REJECTED'
                                ? '#b91c1c'
                                : item.finance_verification_status === 'CLARIFICATION_REQUESTED'
                                  ? '#b45309'
                                  : '#0369a1'
                        }}>
                          {(item.finance_verification_status || 'AWAITING_PAYMENT').replaceAll('_', ' ')}
                        </span>
                        {['READY', 'CONVERTED'].includes(item.support_conversion_status) && (
                          <span style={{ fontSize: '0.66rem', padding: '1px 6px', borderRadius: '8px', fontWeight: 800, backgroundColor: '#ecfdf5', color: '#047857', border: '1px solid #a7f3d0' }}>
                            {item.support_conversion_status === 'CONVERTED' ? 'Support: Converted' : 'Support: Ready'}
                          </span>
                        )}
                      </div>
                      {item.payment_date && (
                        <div style={{ marginTop: '4px', fontSize: '0.7rem', color: '#64748b' }}>
                          Paid: {paymentDateLabel(item.payment_date)}
                        </div>
                      )}
                    </td>
                    <td>
                      <span className={`wf-badge ${item.status === 'PAID' ? 'wf-badge-paid' : 'wf-badge-pending'}`}>
                        {item.status === 'PAID' ? 'Paid' : 'Payment Pending'}
                      </span>
                    </td>
                    <td>
                      {item.invoice_number ? (
                        <strong style={{ color: '#0369a1', fontSize: '0.8rem' }}>{item.invoice_number}</strong>
                      ) : (
                        <span style={{ color: '#94a3b8', fontSize: '0.76rem' }}>Pending</span>
                      )}
                    </td>
                    {isFinanceOrAdmin && (
                      <td>
                        <span style={{ fontSize: '0.76rem', color: '#475569', fontFamily: 'monospace' }}>
                          {item.bank_reference || '—'}
                        </span>
                      </td>
                    )}
                      <td style={{ textAlign: 'right' }}>
                        <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                          <button
                            type="button"
                            onClick={() => handleOpenDetailsModal(item)}
                            className="btn btn-sm btn-outline flex items-center gap-1"
                            style={{ color: '#0f766e', borderColor: '#99f6e4', backgroundColor: '#f0fdfa', padding: '5px 8px', fontSize: '0.72rem' }}
                            title="View complete customer, GST, proforma and payment details"
                          >
                            <Eye size={12} />
                            View
                          </button>
                          {isPaid ? (
                            <>
                              <span style={{ fontSize: '0.78rem', color: '#16a34a', fontWeight: 600, display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                                <CheckCircle2 size={14} />
                                Verified
                              </span>
                              <button
                                type="button"
                                onClick={() => handleDownloadInvoice(item)}
                                className="btn btn-sm btn-outline flex items-center gap-1"
                                style={{ color: '#0369a1', borderColor: '#bae6fd', backgroundColor: '#f0f9ff', padding: '4px 8px', fontSize: '0.74rem' }}
                                title="Download Tax Invoice PDF"
                              >
                                <Download size={12} />
                                Tax Invoice
                              </button>
                            </>
                          ) : awaitingGateway ? (
                            <div style={{ display: 'inline-flex', flexDirection: 'column', alignItems: 'flex-end', gap: '4px' }}>
                              <span style={{ fontSize: '0.76rem', color: '#6d28d9', fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                                <Link2 size={13} /> Awaiting gateway
                              </span>
                              <span style={{ fontSize: '0.68rem', color: '#94a3b8' }}>
                                WON only after verified payment
                              </span>
                            </div>
                          ) : canReview ? (
                            <>
                              <button
                                type="button"
                                onClick={() => handleOpenConfirmModal(item)}
                                className="btn btn-sm btn-primary flex items-center gap-1.5"
                                style={{ backgroundColor: '#16a34a', borderColor: '#16a34a', padding: '6px 10px', fontSize: '0.74rem' }}
                              >
                                <Check size={13} />
                                Confirm Payment
                              </button>
                              <button
                                type="button"
                                onClick={() => handleOpenReviewModal(item, 'clarification')}
                                className="btn btn-sm btn-outline flex items-center gap-1"
                                style={{ color: '#b45309', borderColor: '#fde68a', backgroundColor: '#fffbeb', padding: '5px 8px', fontSize: '0.72rem' }}
                                title="Ask Sales for more information"
                              >
                                <MessageSquare size={12} />
                                Clarify
                              </button>
                              <button
                                type="button"
                                onClick={() => handleOpenReviewModal(item, 'rejection')}
                                className="btn btn-sm btn-outline flex items-center gap-1"
                                style={{ color: '#b91c1c', borderColor: '#fecaca', backgroundColor: '#fef2f2', padding: '5px 8px', fontSize: '0.72rem' }}
                                title="Reject this payment"
                              >
                                <X size={12} />
                                Reject
                              </button>
                            </>
                          ) : (
                            <span style={{ fontSize: '0.78rem', color: '#b45309', fontWeight: 600, display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                              <Clock size={14} /> Payment Pending
                            </span>
                          )}
                        </div>
                      </td>
                  </tr>
                  );
                }))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Complete Sales -> Finance Handoff Details */}
      {detailsModalDoc && (
        <div className="wf-modal-overlay" onClick={() => setDetailsModalDoc(null)}>
          <div
            className="wf-modal"
            onClick={(e) => e.stopPropagation()}
            style={{ maxWidth: 880, width: '96vw' }}
          >
            <div className="wf-modal-header">
              <div>
                <h3 style={{ margin: 0, fontSize: '1.15rem', fontWeight: 800, color: '#0f172a', display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <FileText size={20} className="text-emerald-600" />
                  Sales &rarr; Finance Handoff Details
                </h3>
                <span style={{ fontSize: '0.78rem', color: '#64748b' }}>
                  Deal #{detailsModalDoc.lead_id} &bull;{' '}
                  {detailsModalDoc.proforma_number || detailsModalDoc.quotation_number || 'Proforma'}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setDetailsModalDoc(null)}
                style={{ background: 'none', border: 'none', cursor: 'pointer', color: '#94a3b8' }}
              >
                <X size={20} />
              </button>
            </div>

            <div className="wf-modal-body">
              <div className="wf-info-banner">
                The complete customer and Proforma information submitted by Sales. Use the direct links to open the original Lead, Customer and Proforma records.
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 230px), 1fr))', gap: '10px 18px', fontSize: '0.82rem', marginBottom: '16px' }}>
                <div><span style={{ color: '#64748b' }}>Customer Name:</span> <strong>{detailsModalDoc.customer_name || '—'}</strong></div>
                <div><span style={{ color: '#64748b' }}>Company Name:</span> <strong>{detailsModalDoc.company_name || '—'}</strong></div>
                <div><span style={{ color: '#64748b' }}>Contact Person:</span> <strong>{detailsModalDoc.contact_person || detailsModalDoc.customer_name || '—'}</strong></div>
                <div><span style={{ color: '#64748b' }}>Mobile Number:</span> <strong>{detailsModalDoc.phone || '—'}</strong></div>
                <div style={{ wordBreak: 'break-word' }}><span style={{ color: '#64748b' }}>Email Address:</span> <strong>{detailsModalDoc.email || '—'}</strong></div>
                <div><span style={{ color: '#64748b' }}>GST Number:</span> <strong>{detailsModalDoc.customer_gstin || '—'}</strong></div>
                <div style={{ gridColumn: '1 / -1' }}>
                  <span style={{ color: '#64748b' }}>Company Address:</span>{' '}
                  <strong>{detailsModalDoc.company_address || detailsModalDoc.address || '—'}</strong>
                </div>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 230px), 1fr))', gap: '10px 18px', fontSize: '0.82rem', marginBottom: '16px', background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 10, padding: '12px 14px' }}>
                <div><span style={{ color: '#64748b' }}>Lead ID:</span> <strong>#{detailsModalDoc.lead_id}</strong></div>
                <div><span style={{ color: '#64748b' }}>Proforma Number:</span> <strong>{detailsModalDoc.proforma_number || detailsModalDoc.quotation_number || '—'}</strong></div>
                <div><span style={{ color: '#64748b' }}>Proforma Amount:</span> <strong>{formatINR(detailsModalDoc.final_amount)}</strong></div>
                <div><span style={{ color: '#64748b' }}>Sales Employee:</span> <strong>{detailsModalDoc.sales_employee_name || 'Unassigned'}</strong></div>
                <div><span style={{ color: '#64748b' }}>Payment Mode:</span> <strong>{detailsModalDoc.payment_mode_label || 'Not selected'}</strong></div>
                <div><span style={{ color: '#64748b' }}>Payment Reference / UTR:</span> <strong style={{ fontFamily: 'monospace' }}>{detailsModalDoc.payment_reference || detailsModalDoc.bank_reference || '—'}</strong></div>
                <div><span style={{ color: '#64748b' }}>Payment Date:</span> <strong>{paymentDateLabel(detailsModalDoc.payment_date)}</strong></div>
                <div><span style={{ color: '#64748b' }}>Finance Verification:</span> <strong>{(detailsModalDoc.finance_verification_status || 'AWAITING_PAYMENT').replaceAll('_', ' ')}</strong></div>
                {detailsModalDoc.payment_proof_url && (
                  <div>
                    <span style={{ color: '#64748b' }}>Payment Proof:</span>{' '}
                    <a
                      href={detailsModalDoc.payment_proof_url}
                      target="_blank"
                      rel="noreferrer"
                      style={{ color: '#2563eb', fontWeight: 700 }}
                    >
                      View Proof
                    </a>
                  </div>
                )}
              </div>

              <div style={{ marginBottom: '16px' }}>
                <div style={{ fontSize: '0.74rem', fontWeight: 800, color: '#475569', textTransform: 'uppercase', letterSpacing: '0.03em', marginBottom: '6px' }}>
                  Product Details
                </div>
                {detailProducts.length > 0 ? (
                  <div style={{ border: '1px solid #e2e8f0', borderRadius: 8, overflow: 'hidden' }}>
                    {detailProducts.map((product, index) => (
                      <div
                        key={`${product.label}-${index}`}
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          gap: '10px',
                          flexWrap: 'wrap',
                          padding: '8px 12px',
                          fontSize: '0.8rem',
                          backgroundColor: index % 2 === 0 ? '#ffffff' : '#f8fafc',
                          borderTop: index === 0 ? 'none' : '1px solid #f1f5f9'
                        }}
                      >
                        <span>
                          {product.label}
                          {product.qty !== null && product.qty !== undefined ? ` × ${product.qty}` : ''}
                        </span>
                        <span style={{ fontWeight: 700, color: '#475569' }}>
                          {formatINR(product.amount ?? product.rate ?? 0)}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div style={{ fontSize: '0.8rem', color: '#64748b' }}>No product details captured.</div>
                )}
              </div>

              <div style={{ marginBottom: '4px' }}>
                <div style={{ fontSize: '0.74rem', fontWeight: 800, color: '#475569', textTransform: 'uppercase', letterSpacing: '0.03em', marginBottom: '6px' }}>
                  Notes for Finance
                </div>
                <div style={{ fontSize: '0.82rem', color: '#0f172a', background: '#fffbeb', border: '1px solid #fde68a', borderRadius: 8, padding: '10px 12px', whiteSpace: 'pre-wrap' }}>
                  {detailsModalDoc.notes_for_finance || detailsModalDoc.internal_finance_notes || detailsModalDoc.customer_requirements || 'No notes submitted.'}
                </div>
              </div>
            </div>

            <div className="wf-modal-footer" style={{ flexWrap: 'wrap', gap: 8 }}>
              {detailLeadHref && (
                <a
                  href={detailLeadHref}
                  className="btn btn-sm btn-outline flex items-center gap-1"
                  style={{ color: '#1d4ed8', borderColor: '#bfdbfe', backgroundColor: '#eff6ff' }}
                >
                  <ExternalLink size={13} /> Open Lead
                </a>
              )}
              {detailCustomerHref && (
                <a
                  href={detailCustomerHref}
                  className="btn btn-sm btn-outline flex items-center gap-1"
                  style={{ color: '#6d28d9', borderColor: '#ddd6fe', backgroundColor: '#f5f3ff' }}
                >
                  <ExternalLink size={13} /> Open Customer
                </a>
              )}
              {detailProformaHref && (
                <a
                  href={detailProformaHref}
                  className="btn btn-sm btn-outline flex items-center gap-1"
                  style={{ color: '#0f766e', borderColor: '#99f6e4', backgroundColor: '#f0fdfa' }}
                >
                  <ExternalLink size={13} /> Open Proforma
                </a>
              )}
              <button
                type="button"
                onClick={() => handleDownloadProforma(detailsModalDoc)}
                className="btn btn-sm btn-outline flex items-center gap-1"
                style={{ color: '#0369a1', borderColor: '#bae6fd', backgroundColor: '#f0f9ff' }}
              >
                <Download size={13} /> Proforma PDF
              </button>
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => setDetailsModalDoc(null)}
                style={{ marginLeft: 'auto' }}
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Payment Confirmation Modal */}
      {confirmModalDoc && (
        <div className="wf-modal-overlay" onClick={() => setConfirmModalDoc(null)}>
          <div className="wf-modal" onClick={(e) => e.stopPropagation()}>
            <div className="wf-modal-header">
              <div>
                <h3 style={{ margin: 0, fontSize: '1.2rem', fontWeight: 800, color: '#0f172a', display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <ShieldCheck size={22} className="text-emerald-600" />
                  Confirm Customer Payment
                </h3>
                <span style={{ fontSize: '0.78rem', color: '#64748b' }}>
                  Deal #{confirmModalDoc.lead_id} &bull; {confirmModalDoc.customer_name} ({confirmModalDoc.company_name})
                </span>
              </div>
              <button
                type="button"
                onClick={() => setConfirmModalDoc(null)}
                style={{ background: 'none', border: 'none', cursor: 'pointer', color: '#94a3b8' }}
              >
                <X size={20} />
              </button>
            </div>

            <form onSubmit={handleConfirmPayment}>
              <div className="wf-modal-body">
                <div className="wf-info-banner">
                  <strong>Finance Verification & Invoicing:</strong> Review the received bank transfer, customer billing details, and GST information. Enter the <strong>Bank Reference / UTR</strong> and <strong>actual payment date</strong>; the confirmed amount must match the Proforma (or follow the partial-payment rule). Confirming this action generates an official <strong>Statutory Tax Invoice</strong>, records the verifying Finance user and timestamp, marks the deal <strong>WON</strong>, and opens the <strong>Convert to Support</strong> card. An Online Payment Link can never be confirmed here; it requires a verified gateway webhook.
                </div>

                {/* Commercial Review Details */}
                <div style={{ background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: '8px', padding: '12px 14px', marginBottom: '14px', display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px', fontSize: '0.8rem' }}>
                  <div><span style={{ color: '#64748b' }}>Customer:</span> <strong>{confirmModalDoc.customer_name}</strong></div>
                  <div><span style={{ color: '#64748b' }}>Company:</span> <strong>{confirmModalDoc.company_name || 'Individual'}</strong></div>
                  <div><span style={{ color: '#64748b' }}>Phone:</span> <strong>{confirmModalDoc.phone || '—'}</strong></div>
                  <div><span style={{ color: '#64748b' }}>Email:</span> <strong>{confirmModalDoc.email || '—'}</strong></div>
                  <div><span style={{ color: '#64748b' }}>Proforma:</span> <strong>{confirmModalDoc.proforma_number || confirmModalDoc.quotation_number || '—'}</strong></div>
                  <div><span style={{ color: '#64748b' }}>Payment Mode:</span> <strong>{confirmModalDoc.payment_mode_label || 'Bank Transfer – Direct Account Payment'}</strong></div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px' }}>
                  <div className="wf-form-group">
                    <label>Total Deal Amount</label>
                    <input
                      type="text"
                      disabled
                      value={formatINR(confirmModalDoc.final_amount)}
                      style={{ background: '#f8fafc', fontWeight: 700 }}
                    />
                  </div>

                  <div className="wf-form-group">
                    <label>Confirmed Paid Amount (₹)</label>
                    <input
                      type="number"
                      step="0.01"
                      min="0.01"
                      max={confirmModalDoc.final_amount}
                      required
                      value={confirmForm.paid_amount}
                      onChange={(e) => setConfirmForm({ ...confirmForm, paid_amount: e.target.value })}
                    />
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px' }}>
                  <div className="wf-form-group">
                    <label>Payment Mode</label>
                    <select
                      value={confirmForm.payment_mode}
                      onChange={(e) => setConfirmForm({ ...confirmForm, payment_mode: e.target.value })}
                    >
                      <option value="BANK_TRANSFER">Bank Transfer – Direct Account Payment</option>
                    </select>
                  </div>

                  <div className="wf-form-group">
                    <label>Tax Invoice Number</label>
                    <input
                      type="text"
                      required
                      value={confirmForm.invoice_number}
                      onChange={(e) => setConfirmForm({ ...confirmForm, invoice_number: e.target.value })}
                    />
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px' }}>
                  <div className="wf-form-group">
                    <label>Bank Reference / UTR / Transaction ID *</label>
                    <input
                      type="text"
                      placeholder="e.g. UTR12349876..."
                      required
                      value={confirmForm.bank_reference}
                      onChange={(e) => setConfirmForm({ ...confirmForm, bank_reference: e.target.value })}
                    />
                  </div>

                  <div className="wf-form-group">
                    <label>Actual Payment Date *</label>
                    <input
                      type="datetime-local"
                      required
                      value={confirmForm.payment_date}
                      onChange={(e) => setConfirmForm({ ...confirmForm, payment_date: e.target.value })}
                    />
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px' }}>
                  <div className="wf-form-group">
                    <label>Deposited Bank</label>
                    <input
                      type="text"
                      placeholder="e.g. HDFC Bank, ICICI..."
                      value={confirmForm.bank_name}
                      onChange={(e) => setConfirmForm({ ...confirmForm, bank_name: e.target.value })}
                    />
                  </div>

                  <div className="wf-form-group">
                    <label>Payment Proof / Bank Screenshot (optional)</label>
                    <label
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: '8px',
                        border: '1px dashed #cbd5e1',
                        borderRadius: '6px',
                        padding: '8px 10px',
                        cursor: uploadingProof ? 'wait' : 'pointer',
                        background: '#f8fafc',
                        fontSize: '0.8rem',
                        color: '#475569'
                      }}
                    >
                      <Upload size={15} />
                      <span>{uploadingProof ? 'Uploading…' : proofFileName || 'Choose JPG, PNG, WEBP or PDF'}</span>
                      <input
                        type="file"
                        accept="image/jpeg,image/png,image/webp,application/pdf"
                        onChange={handleProofUpload}
                        disabled={uploadingProof}
                        style={{ display: 'none' }}
                      />
                    </label>
                    {confirmForm.payment_proof_url && (
                      <a
                        href={confirmForm.payment_proof_url}
                        target="_blank"
                        rel="noreferrer"
                        style={{ fontSize: '0.75rem', color: '#2563eb', fontWeight: 600, marginTop: 4 }}
                      >
                        View uploaded proof
                      </a>
                    )}
                  </div>
                </div>

                <div className="wf-form-group">
                  <label>Payment Notes / Internal Finance Notes (Protected from Support)</label>
                  <textarea
                    rows="2"
                    placeholder="e.g. Reconciled with corporate statement..."
                    value={confirmForm.internal_finance_notes}
                    onChange={(e) => setConfirmForm({ ...confirmForm, internal_finance_notes: e.target.value })}
                  />
                </div>
              </div>

              <div className="wf-modal-footer">
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setConfirmModalDoc(null)}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="btn btn-primary flex items-center gap-2"
                  style={{ backgroundColor: '#16a34a', borderColor: '#16a34a' }}
                  disabled={confirming}
                >
                  <Check size={16} />
                  <span>{confirming ? 'Processing...' : 'Verify Payment & Mark WON'}</span>
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
      {/* Finance Clarification / Rejection Modal */}
      {reviewModal && (
        <div className="wf-modal-overlay" onClick={() => !reviewing && setReviewModal(null)}>
          <div className="wf-modal" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 520 }}>
            <div className="wf-modal-header">
              <div>
                <h3 style={{ margin: 0, fontSize: '1.1rem', fontWeight: 800, color: '#0f172a', display: 'flex', alignItems: 'center', gap: '8px' }}>
                  {reviewModal.type === 'clarification' ? (
                    <MessageSquare size={20} className="text-amber-600" />
                  ) : (
                    <AlertTriangle size={20} className="text-red-600" />
                  )}
                  {reviewModal.type === 'clarification'
                    ? 'Request Clarification'
                    : 'Reject Payment'}
                </h3>
                <span style={{ fontSize: '0.78rem', color: '#64748b' }}>
                  Deal #{reviewModal.doc.lead_id} &bull; {reviewModal.doc.customer_name} ({reviewModal.doc.proforma_number || reviewModal.doc.quotation_number || 'Proforma'})
                </span>
              </div>
              <button
                type="button"
                onClick={() => setReviewModal(null)}
                disabled={reviewing}
                style={{ background: 'none', border: 'none', cursor: 'pointer', color: '#94a3b8' }}
              >
                <X size={20} />
              </button>
            </div>
            <form onSubmit={handleSubmitReview}>
              <div className="wf-modal-body">
                <div
                  style={{
                    background: reviewModal.type === 'clarification' ? '#fffbeb' : '#fef2f2',
                    border: `1px solid ${reviewModal.type === 'clarification' ? '#fde68a' : '#fecaca'}`,
                    color: reviewModal.type === 'clarification' ? '#92400e' : '#991b1b',
                    borderRadius: 8,
                    padding: '10px 12px',
                    fontSize: '0.8rem',
                    marginBottom: 14,
                    lineHeight: 1.45,
                  }}
                >
                  {reviewModal.type === 'clarification'
                    ? 'Sales will be notified to correct the payment details and resubmit. The Lead stays out of WON.'
                    : 'Sales will be notified that the payment was rejected. The Lead stays out of WON and Sales must resubmit the payment details.'}
                </div>
                <div className="wf-form-group">
                  <label>
                    {reviewModal.type === 'clarification'
                      ? 'What information is missing?'
                      : 'Why is this payment being rejected?'}
                  </label>
                  <textarea
                    rows="3"
                    required
                    value={reviewReason}
                    onChange={(e) => setReviewReason(e.target.value)}
                    placeholder={
                      reviewModal.type === 'clarification'
                        ? 'e.g. UTR does not match the bank statement. Please confirm the exact transaction reference.'
                        : 'e.g. No funds received against the submitted UTR.'
                    }
                  />
                </div>
              </div>
              <div className="wf-modal-footer">
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setReviewModal(null)}
                  disabled={reviewing}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="btn btn-primary flex items-center gap-2"
                  style={{
                    backgroundColor: reviewModal.type === 'clarification' ? '#d97706' : '#dc2626',
                    borderColor: reviewModal.type === 'clarification' ? '#d97706' : '#dc2626',
                  }}
                  disabled={reviewing}
                >
                  {reviewing ? <RefreshCw size={15} className="animate-spin" /> : reviewModal.type === 'clarification' ? <MessageSquare size={15} /> : <AlertTriangle size={15} />}
                  {reviewing
                    ? 'Sending...'
                    : reviewModal.type === 'clarification'
                      ? 'Send Clarification Request'
                      : 'Reject Payment'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};

export default FinanceQueuePage;
