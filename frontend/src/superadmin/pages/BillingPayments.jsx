import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  CreditCard,
  Eye,
  FileText,
  Plus,
  Printer,
  RefreshCw,
  Search,
  TrendingUp,
  Wallet,
  X,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import {
  formatCurrency,
  formatDate,
  formatDateTime,
} from '../format';
import {
  EmptyState,
  ErrorBanner,
  Modal,
  PageLoader,
  Pagination,
  SectionCard,
  StatCard,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';

const PAGE_SIZE = 8;

const INVOICE_STATUSES = ['DRAFT', 'SENT', 'PAID', 'OVERDUE', 'VOID'];
const PAYMENT_STATUSES = ['PENDING', 'SUCCEEDED', 'FAILED', 'REFUNDED'];
const GATEWAYS = [
  'MANUAL',
  'BANK_TRANSFER',
  'UPI',
  'CARD',
  'RAZORPAY',
  'STRIPE',
  'OTHER',
];

const todayInput = () => new Date().toISOString().slice(0, 10);

const EMPTY_INVOICE = {
  company_id: '',
  description: '',
  subtotal: '',
  tax_amount: '',
  currency: 'INR',
  status: 'DRAFT',
  due_date: '',
  notes: '',
};

const EMPTY_PAYMENT = {
  company_id: '',
  invoice_id: '',
  amount: '',
  currency: 'INR',
  gateway: 'MANUAL',
  reference: '',
  method: '',
  status: 'SUCCEEDED',
  notes: '',
};

const BillingPayments = () => {
  const [activeTab, setActiveTab] = useState('invoices');

  const [metrics, setMetrics] = useState(null);
  const [metricsError, setMetricsError] = useState('');
  const [companies, setCompanies] = useState([]);

  const [invoices, setInvoices] = useState([]);
  const [invoiceTotal, setInvoiceTotal] = useState(0);
  const [invoiceSearch, setInvoiceSearch] = useState('');
  const [debouncedInvoiceSearch, setDebouncedInvoiceSearch] = useState('');
  const [invoiceStatus, setInvoiceStatus] = useState('ALL');
  const [invoicePage, setInvoicePage] = useState(1);
  const [invoicesLoading, setInvoicesLoading] = useState(true);
  const [invoicesError, setInvoicesError] = useState('');

  const [payments, setPayments] = useState([]);
  const [paymentTotal, setPaymentTotal] = useState(0);
  const [paymentStatus, setPaymentStatus] = useState('ALL');
  const [paymentPage, setPaymentPage] = useState(1);
  const [paymentsLoading, setPaymentsLoading] = useState(true);
  const [paymentsError, setPaymentsError] = useState('');

  const [success, setSuccess] = useState('');
  const [previewInvoice, setPreviewInvoice] = useState(null);
  const [selectedPayment, setSelectedPayment] = useState(null);
  const [paymentStatusForm, setPaymentStatusForm] = useState({
    status: 'SUCCEEDED',
    failure_reason: '',
  });

  const [invoiceModalOpen, setInvoiceModalOpen] = useState(false);
  const [invoiceForm, setInvoiceForm] = useState(EMPTY_INVOICE);
  const [invoiceSaving, setInvoiceSaving] = useState(false);
  const [invoiceFormError, setInvoiceFormError] = useState('');

  const [paymentModalOpen, setPaymentModalOpen] = useState(false);
  const [paymentForm, setPaymentForm] = useState(EMPTY_PAYMENT);
  const [paymentSaving, setPaymentSaving] = useState(false);
  const [paymentFormError, setPaymentFormError] = useState('');
  const [paymentInvoices, setPaymentInvoices] = useState([]);
  const [actionBusy, setActionBusy] = useState('');

  useEffect(() => {
    const timer = setTimeout(
      () => setDebouncedInvoiceSearch(invoiceSearch.trim()),
      300,
    );
    return () => clearTimeout(timer);
  }, [invoiceSearch]);

  useEffect(() => {
    setInvoicePage(1);
  }, [debouncedInvoiceSearch, invoiceStatus]);

  const loadMetrics = useCallback(async () => {
    setMetricsError('');
    try {
      const response = await platformApi.billing.metrics();
      setMetrics(response.data || null);
    } catch (err) {
      setMetricsError(getErrorMessage(err, 'Could not load billing metrics.'));
    }
  }, []);

  const loadCompanies = useCallback(async () => {
    try {
      const response = await platformApi.companies.list({ page_size: 100 });
      setCompanies(response.data?.items || []);
    } catch {
      setCompanies([]);
    }
  }, []);

  const loadInvoices = useCallback(async () => {
    setInvoicesLoading(true);
    setInvoicesError('');
    try {
      const params = { page: invoicePage, page_size: PAGE_SIZE };
      if (debouncedInvoiceSearch) params.search = debouncedInvoiceSearch;
      if (invoiceStatus !== 'ALL') params.status = invoiceStatus;
      const response = await platformApi.billing.invoices.list(params);
      setInvoices(response.data?.items || []);
      setInvoiceTotal(response.data?.total || 0);
    } catch (err) {
      setInvoicesError(getErrorMessage(err, 'Could not load invoices.'));
      setInvoices([]);
      setInvoiceTotal(0);
    } finally {
      setInvoicesLoading(false);
    }
  }, [invoicePage, debouncedInvoiceSearch, invoiceStatus]);

  const loadPayments = useCallback(async () => {
    setPaymentsLoading(true);
    setPaymentsError('');
    try {
      const params = { page: paymentPage, page_size: PAGE_SIZE };
      if (paymentStatus !== 'ALL') params.status = paymentStatus;
      const response = await platformApi.billing.payments.list(params);
      setPayments(response.data?.items || []);
      setPaymentTotal(response.data?.total || 0);
    } catch (err) {
      setPaymentsError(getErrorMessage(err, 'Could not load payments.'));
      setPayments([]);
      setPaymentTotal(0);
    } finally {
      setPaymentsLoading(false);
    }
  }, [paymentPage, paymentStatus]);

  useEffect(() => {
    loadMetrics();
    loadCompanies();
  }, [loadMetrics, loadCompanies]);

  useEffect(() => {
    loadInvoices();
  }, [loadInvoices]);

  useEffect(() => {
    loadPayments();
  }, [loadPayments]);

  const refreshAll = () => {
    loadMetrics();
    loadInvoices();
    loadPayments();
  };

  const invoiceStats = metrics?.invoices || {};
  const paymentStats = metrics?.payments || {};
  const currency = metrics?.currency || 'INR';

  const companyName = useMemo(() => {
    const map = new Map(companies.map((company) => [company.id, company.name]));
    return (id, fallback) => fallback || map.get(id) || `Company #${id}`;
  }, [companies]);

  const openInvoiceModal = () => {
    setInvoiceForm({
      ...EMPTY_INVOICE,
      company_id: companies[0] ? String(companies[0].id) : '',
      due_date: todayInput(),
    });
    setInvoiceFormError('');
    setInvoiceModalOpen(true);
  };

  const handleCreateInvoice = async (event) => {
    event.preventDefault();
    setInvoiceSaving(true);
    setInvoiceFormError('');
    try {
      const payload = {
        company_id: Number(invoiceForm.company_id),
        description: invoiceForm.description.trim() || null,
        subtotal: Number(invoiceForm.subtotal),
        tax_amount: Number(invoiceForm.tax_amount || 0),
        currency: invoiceForm.currency || 'INR',
        status: invoiceForm.status,
        due_date: invoiceForm.due_date
          ? new Date(`${invoiceForm.due_date}T23:59:59Z`).toISOString()
          : null,
        notes: invoiceForm.notes.trim() || null,
      };
      await platformApi.billing.invoices.create(payload);
      setInvoiceModalOpen(false);
      setSuccess('Invoice created.');
      refreshAll();
    } catch (err) {
      setInvoiceFormError(getErrorMessage(err, 'Could not create the invoice.'));
    } finally {
      setInvoiceSaving(false);
    }
  };

  const openPaymentModal = async (invoice = null) => {
    const initialCompany = invoice
      ? String(invoice.company_id)
      : companies[0]
        ? String(companies[0].id)
        : '';
    setPaymentForm({
      ...EMPTY_PAYMENT,
      company_id: initialCompany,
      invoice_id: invoice ? String(invoice.id) : '',
      amount: invoice ? String(invoice.outstanding || '') : '',
      currency: invoice?.currency || 'INR',
    });
    setPaymentFormError('');
    setPaymentModalOpen(true);
    setPaymentInvoices([]);
    if (initialCompany) {
      try {
        const response = await platformApi.billing.invoices.list({
          company_id: Number(initialCompany),
          page_size: 100,
        });
        setPaymentInvoices(
          (response.data?.items || []).filter(
            (row) => row.status !== 'PAID' && row.status !== 'VOID',
          ),
        );
      } catch {
        setPaymentInvoices([]);
      }
    }
  };

  const handlePaymentCompanyChange = async (value) => {
    setPaymentForm((current) => ({
      ...current,
      company_id: value,
      invoice_id: '',
    }));
    setPaymentInvoices([]);
    if (!value) return;
    try {
      const response = await platformApi.billing.invoices.list({
        company_id: Number(value),
        page_size: 100,
      });
      setPaymentInvoices(
        (response.data?.items || []).filter(
          (row) => row.status !== 'PAID' && row.status !== 'VOID',
        ),
      );
    } catch {
      setPaymentInvoices([]);
    }
  };

  const handlePaymentInvoiceChange = (value) => {
    const invoice = paymentInvoices.find((row) => String(row.id) === value);
    setPaymentForm((current) => ({
      ...current,
      invoice_id: value,
      amount: invoice ? String(invoice.outstanding || '') : current.amount,
      currency: invoice?.currency || current.currency,
    }));
  };

  const handleCreatePayment = async (event) => {
    event.preventDefault();
    setPaymentSaving(true);
    setPaymentFormError('');
    try {
      const payload = {
        company_id: Number(paymentForm.company_id),
        invoice_id: paymentForm.invoice_id
          ? Number(paymentForm.invoice_id)
          : null,
        amount: Number(paymentForm.amount),
        currency: paymentForm.currency || 'INR',
        gateway: paymentForm.gateway,
        reference: paymentForm.reference.trim() || null,
        method: paymentForm.method.trim() || null,
        status: paymentForm.status,
        notes: paymentForm.notes.trim() || null,
      };
      await platformApi.billing.payments.create(payload);
      setPaymentModalOpen(false);
      setSuccess('Payment recorded.');
      refreshAll();
    } catch (err) {
      setPaymentFormError(getErrorMessage(err, 'Could not record the payment.'));
    } finally {
      setPaymentSaving(false);
    }
  };

  const handleVoidInvoice = async (invoice) => {
    const reason = window.prompt(
      `Void invoice ${invoice.invoice_number}? Enter a reason (optional).`,
    );
    if (reason === null) return;
    setActionBusy(`void-${invoice.id}`);
    try {
      const response = await platformApi.billing.invoices.void(invoice.id, reason);
      setPreviewInvoice(response.data);
      setSuccess(`Invoice ${invoice.invoice_number} was voided.`);
      refreshAll();
    } catch (err) {
      setInvoicesError(getErrorMessage(err, 'Could not void the invoice.'));
    } finally {
      setActionBusy('');
    }
  };

  const openPayment = (payment) => {
    setSelectedPayment(payment);
    setPaymentStatusForm({
      status: payment.status,
      failure_reason: payment.failure_reason || '',
    });
  };

  const handleUpdatePaymentStatus = async (event) => {
    event.preventDefault();
    if (!selectedPayment) return;
    setActionBusy(`payment-${selectedPayment.id}`);
    try {
      const response = await platformApi.billing.payments.updateStatus(
        selectedPayment.id,
        {
          status: paymentStatusForm.status,
          failure_reason: paymentStatusForm.failure_reason.trim() || null,
        },
      );
      setSelectedPayment(response.data);
      setSuccess(`Payment ${response.data.payment_number} is now ${response.data.status}.`);
      refreshAll();
    } catch (err) {
      setPaymentsError(getErrorMessage(err, 'Could not update the payment.'));
    } finally {
      setActionBusy('');
    }
  };

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Billing &amp; Payments Administration</h2>
          <p>
            Platform invoices, settlement records, and revenue totals for every
            tenant company.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={refreshAll}
          >
            <RefreshCw size={15} /> Refresh Ledger
          </button>
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => openPaymentModal()}
            disabled={companies.length === 0}
          >
            <Wallet size={15} /> Record Payment
          </button>
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={openInvoiceModal}
            disabled={companies.length === 0}
          >
            <Plus size={15} /> Create Invoice
          </button>
        </div>
      </div>

      <ErrorBanner message={metricsError} onRetry={loadMetrics} />
      <SuccessBanner message={success} />

      <div className="sa-stats-grid">
        <StatCard
          label="Total Invoiced"
          value={formatCurrency(invoiceStats.invoiced || 0, currency)}
          hint={`${invoiceStats.total || 0} platform invoices`}
          icon={TrendingUp}
          tone="indigo"
        />
        <StatCard
          label="Collected"
          value={formatCurrency(invoiceStats.collected || 0, currency)}
          hint="Succeeded payments applied to invoices"
          icon={CheckCircle2}
          tone="emerald"
        />
        <StatCard
          label="Outstanding"
          value={formatCurrency(invoiceStats.outstanding || 0, currency)}
          hint={`${invoiceStats.overdue_count || 0} overdue invoice(s)`}
          icon={AlertTriangle}
          tone="amber"
        />
        <StatCard
          label="Failed Payments"
          value={paymentStats.failed_count || 0}
          hint={formatCurrency(paymentStats.failed_amount || 0, currency)}
          icon={CreditCard}
          tone="rose"
        />
      </div>

      <div className="sa-subnav-tabs">
        <button
          type="button"
          className={`sa-subnav-btn ${activeTab === 'invoices' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('invoices')}
        >
          <FileText size={16} /> Platform Invoices ({invoiceTotal})
        </button>
        <button
          type="button"
          className={`sa-subnav-btn ${activeTab === 'payments' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('payments')}
        >
          <CreditCard size={16} /> Payments ({paymentTotal})
        </button>
      </div>

      {activeTab === 'invoices' ? (
        <>
          <div className="sa-filter-bar">
            <div className="sa-search-wrap">
              <Search size={16} className="sa-search-icon" />
              <input
                type="text"
                className="sa-search-input"
                placeholder="Search invoice number or description…"
                value={invoiceSearch}
                onChange={(event) => setInvoiceSearch(event.target.value)}
              />
              {invoiceSearch ? (
                <button
                  type="button"
                  className="sa-search-clear"
                  onClick={() => setInvoiceSearch('')}
                >
                  <X size={14} />
                </button>
              ) : null}
            </div>

            <div className="sa-tab-pills">
              {['ALL', ...INVOICE_STATUSES].map((status) => (
                <button
                  key={status}
                  type="button"
                  className={`sa-tab-pill ${invoiceStatus === status ? 'is-active' : ''}`}
                  onClick={() => setInvoiceStatus(status)}
                >
                  {status === 'ALL' ? 'All Invoices' : status}
                </button>
              ))}
            </div>
          </div>

          <ErrorBanner message={invoicesError} onRetry={loadInvoices} />

          <SectionCard padded={false}>
            {invoicesLoading ? (
              <PageLoader label="Loading invoices…" />
            ) : (
              <>
                <div className="sa-table-wrap">
                  <table className="sa-table sa-table-clickable">
                    <thead>
                      <tr>
                        <th>Invoice #</th>
                        <th>Company</th>
                        <th>Description</th>
                        <th>Total</th>
                        <th>Paid</th>
                        <th>Outstanding</th>
                        <th>Due Date</th>
                        <th>Status</th>
                        <th className="sa-text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {invoices.length === 0 ? (
                        <tr>
                          <td colSpan={9}>
                            <EmptyState
                              title="No invoices found"
                              description="Create an invoice or clear the current filters."
                              action={
                                <button
                                  type="button"
                                  className="sa-btn sa-btn-secondary sa-btn-sm"
                                  onClick={openInvoiceModal}
                                  disabled={companies.length === 0}
                                >
                                  Create Invoice
                                </button>
                              }
                            />
                          </td>
                        </tr>
                      ) : (
                        invoices.map((invoice) => (
                          <tr
                            key={invoice.id}
                            onClick={() => setPreviewInvoice(invoice)}
                            title="Click to view the invoice"
                          >
                            <td>
                              <strong>{invoice.invoice_number}</strong>
                            </td>
                            <td>
                              {invoice.company_name ||
                                companyName(invoice.company_id)}
                            </td>
                            <td>
                              <span className="sa-text-muted">
                                {invoice.description || '—'}
                              </span>
                            </td>
                            <td>
                              <strong>
                                {formatCurrency(
                                  invoice.total_amount,
                                  invoice.currency,
                                )}
                              </strong>
                            </td>
                            <td>
                              {formatCurrency(
                                invoice.amount_paid,
                                invoice.currency,
                              )}
                            </td>
                            <td>
                              {formatCurrency(
                                invoice.outstanding,
                                invoice.currency,
                              )}
                            </td>
                            <td>{formatDate(invoice.due_date)}</td>
                            <td>
                              <StatusBadge status={invoice.status} />
                            </td>
                            <td
                              className="sa-text-right"
                              onClick={(event) => event.stopPropagation()}
                            >
                              <div className="sa-row-actions">
                                <button
                                  type="button"
                                  className="sa-btn sa-btn-ghost sa-btn-icon"
                                  onClick={() => setPreviewInvoice(invoice)}
                                  title="View Invoice"
                                >
                                  <Eye size={16} />
                                </button>
                                {invoice.status !== 'PAID' &&
                                invoice.status !== 'VOID' ? (
                                  <button
                                    type="button"
                                    className="sa-btn sa-btn-ghost sa-btn-icon"
                                    onClick={() => openPaymentModal(invoice)}
                                    title="Record Payment"
                                  >
                                    <Wallet size={16} />
                                  </button>
                                ) : null}
                              </div>
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>

                <div className="sa-card-foot">
                  <Pagination
                    page={invoicePage}
                    pageSize={PAGE_SIZE}
                    total={invoiceTotal}
                    onChange={setInvoicePage}
                  />
                </div>
              </>
            )}
          </SectionCard>
        </>
      ) : (
        <>
          <div className="sa-filter-bar">
            <div className="sa-tab-pills">
              {['ALL', ...PAYMENT_STATUSES].map((status) => (
                <button
                  key={status}
                  type="button"
                  className={`sa-tab-pill ${paymentStatus === status ? 'is-active' : ''}`}
                  onClick={() => {
                    setPaymentStatus(status);
                    setPaymentPage(1);
                  }}
                >
                  {status === 'ALL' ? 'All Payments' : status}
                </button>
              ))}
            </div>
          </div>

          <ErrorBanner message={paymentsError} onRetry={loadPayments} />

          <SectionCard
            title="Platform Payment Records"
            subtitle="Every settlement is linked to a platform company and, when applicable, an invoice."
            icon={CreditCard}
            padded={false}
          >
            {paymentsLoading ? (
              <PageLoader label="Loading payments…" />
            ) : (
              <>
                <div className="sa-table-wrap">
                  <table className="sa-table sa-table-clickable">
                    <thead>
                      <tr>
                        <th>Payment #</th>
                        <th>Invoice #</th>
                        <th>Company</th>
                        <th>Gateway</th>
                        <th>Reference</th>
                        <th>Amount</th>
                        <th>Method</th>
                        <th>Status</th>
                        <th>Created</th>
                        <th className="sa-text-right">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {payments.length === 0 ? (
                        <tr>
                          <td colSpan={10}>
                            <EmptyState
                              title="No payments found"
                              description="Record a payment or change the status filter."
                            />
                          </td>
                        </tr>
                      ) : (
                        payments.map((payment) => (
                          <tr
                            key={payment.id}
                            onClick={() => openPayment(payment)}
                            title="Click to view the payment"
                          >
                            <td>
                              <strong>{payment.payment_number}</strong>
                            </td>
                            <td>
                              {payment.invoice_number ? (
                                <code>{payment.invoice_number}</code>
                              ) : (
                                <span className="sa-text-muted">—</span>
                              )}
                            </td>
                            <td>
                              {payment.company_name ||
                                companyName(payment.company_id)}
                            </td>
                            <td>
                              <span className="sa-badge sa-badge-indigo">
                                {payment.gateway}
                              </span>
                            </td>
                            <td>
                              <code>{payment.reference || '—'}</code>
                            </td>
                            <td>
                              <strong>
                                {formatCurrency(
                                  payment.amount,
                                  payment.currency,
                                )}
                              </strong>
                            </td>
                            <td>{payment.method || '—'}</td>
                            <td>
                              <StatusBadge status={payment.status} />
                            </td>
                            <td>
                              <span className="sa-text-muted">
                                {formatDateTime(payment.created_at)}
                              </span>
                            </td>
                            <td
                              className="sa-text-right"
                              onClick={(event) => event.stopPropagation()}
                            >
                              <button
                                type="button"
                                className="sa-btn sa-btn-ghost sa-btn-icon"
                                onClick={() => openPayment(payment)}
                                title="View Payment"
                              >
                                <Eye size={16} />
                              </button>
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>

                <div className="sa-card-foot">
                  <Pagination
                    page={paymentPage}
                    pageSize={PAGE_SIZE}
                    total={paymentTotal}
                    onChange={setPaymentPage}
                  />
                </div>
              </>
            )}
          </SectionCard>
        </>
      )}

      <Modal
        isOpen={Boolean(previewInvoice)}
        onClose={() => setPreviewInvoice(null)}
        title={`Invoice ${previewInvoice?.invoice_number || ''}`}
        subtitle="Platform billing record"
        maxWidth="720px"
      >
        {previewInvoice ? (
          <div className="sa-invoice-preview">
            <div className="sa-inv-header">
              <div className="sa-inv-brand">
                <div className="sa-brand-mark sa-brand-mark-sm">
                  <span>WA</span>
                  <i className="sa-brand-bang">!</i>
                </div>
                <div>
                  <strong>WA!CRM Platform Billing</strong>
                  <small>Platform invoice ledger</small>
                </div>
              </div>
              <div className="sa-inv-meta">
                <StatusBadge status={previewInvoice.status} />
                <span className="sa-inv-num">
                  {previewInvoice.invoice_number}
                </span>
              </div>
            </div>

            <div className="sa-inv-parties">
              <div className="sa-inv-party">
                <span>Billed To:</span>
                <strong>
                  {previewInvoice.company_name ||
                    companyName(previewInvoice.company_id)}
                </strong>
                <p>{previewInvoice.description || 'Platform subscription'}</p>
                <small>
                  Currency: {previewInvoice.currency} ·{' '}
                  {previewInvoice.subscription_id
                    ? `Subscription #${previewInvoice.subscription_id}`
                    : 'No subscription linked'}
                </small>
              </div>
              <div className="sa-inv-dates">
                <div>
                  <span>Issue Date:</span>
                  <strong>{formatDate(previewInvoice.issue_date)}</strong>
                </div>
                <div>
                  <span>Due Date:</span>
                  <strong>{formatDate(previewInvoice.due_date)}</strong>
                </div>
              </div>
            </div>

            <div style={{ overflowX: 'auto' }}>
            <table className="sa-table sa-inv-table">
              <thead>
                <tr>
                  <th>Description</th>
                  <th className="sa-text-right">Amount</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>Subtotal</td>
                  <td className="sa-text-right">
                    {formatCurrency(
                      previewInvoice.subtotal,
                      previewInvoice.currency,
                    )}
                  </td>
                </tr>
                <tr>
                  <td>Tax</td>
                  <td className="sa-text-right">
                    {formatCurrency(
                      previewInvoice.tax_amount,
                      previewInvoice.currency,
                    )}
                  </td>
                </tr>
                <tr>
                  <td>Paid</td>
                  <td className="sa-text-right">
                    {formatCurrency(
                      previewInvoice.amount_paid,
                      previewInvoice.currency,
                    )}
                  </td>
                </tr>
                <tr className="sa-inv-total-row">
                  <td>
                    <strong>Outstanding</strong>
                  </td>
                  <td className="sa-text-right">
                    <strong className="sa-text-primary">
                      {formatCurrency(
                        previewInvoice.outstanding,
                        previewInvoice.currency,
                      )}
                    </strong>
                  </td>
                </tr>
              </tbody>
            </table>
            </div>

            {previewInvoice.notes ? (
              <div className="sa-audit-desc-box">
                <span>Notes</span>
                <p>{previewInvoice.notes}</p>
              </div>
            ) : null}

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => window.print()}
              >
                <Printer size={15} /> Print Invoice
              </button>
              {previewInvoice.status !== 'PAID' &&
              previewInvoice.status !== 'VOID' ? (
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary"
                  onClick={() => openPaymentModal(previewInvoice)}
                >
                  <Wallet size={15} /> Record Payment
                </button>
              ) : null}
              {previewInvoice.status !== 'VOID' &&
              previewInvoice.amount_paid === 0 ? (
                <button
                  type="button"
                  className="sa-btn sa-btn-danger-soft"
                  onClick={() => handleVoidInvoice(previewInvoice)}
                  disabled={actionBusy === `void-${previewInvoice.id}`}
                >
                  Void Invoice
                </button>
              ) : null}
            </div>
          </div>
        ) : null}
      </Modal>

      <Modal
        isOpen={Boolean(selectedPayment)}
        onClose={() => setSelectedPayment(null)}
        title={`Payment ${selectedPayment?.payment_number || ''}`}
        subtitle="Platform settlement record"
      >
        {selectedPayment ? (
          <div className="sa-form">
            <div className="sa-info-grid">
              <div className="sa-info-item">
                <span>Company</span>
                <strong>
                  {selectedPayment.company_name ||
                    companyName(selectedPayment.company_id)}
                </strong>
              </div>
              <div className="sa-info-item">
                <span>Invoice</span>
                <span>{selectedPayment.invoice_number || 'Not linked'}</span>
              </div>
              <div className="sa-info-item">
                <span>Amount</span>
                <strong>
                  {formatCurrency(
                    selectedPayment.amount,
                    selectedPayment.currency,
                  )}
                </strong>
              </div>
              <div className="sa-info-item">
                <span>Gateway</span>
                <span>{selectedPayment.gateway}</span>
              </div>
              <div className="sa-info-item">
                <span>Reference</span>
                <code>{selectedPayment.reference || '—'}</code>
              </div>
              <div className="sa-info-item">
                <span>Paid At</span>
                <span>{formatDateTime(selectedPayment.paid_at)}</span>
              </div>
            </div>

            <form onSubmit={handleUpdatePaymentStatus} className="sa-form">
              <div className="sa-form-row">
                <div className="sa-field">
                  <label>Payment Status</label>
                  <select
                    value={paymentStatusForm.status}
                    onChange={(event) =>
                      setPaymentStatusForm({
                        ...paymentStatusForm,
                        status: event.target.value,
                      })
                    }
                  >
                    {PAYMENT_STATUSES.map((status) => (
                      <option key={status} value={status}>
                        {status}
                      </option>
                    ))}
                  </select>
                </div>
                {paymentStatusForm.status === 'FAILED' ? (
                  <div className="sa-field">
                    <label>Failure Reason</label>
                    <input
                      type="text"
                      value={paymentStatusForm.failure_reason}
                      onChange={(event) =>
                        setPaymentStatusForm({
                          ...paymentStatusForm,
                          failure_reason: event.target.value,
                        })
                      }
                    />
                  </div>
                ) : null}
              </div>
              <div className="sa-modal-actions">
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary"
                  onClick={() => setSelectedPayment(null)}
                >
                  Close
                </button>
                <button
                  type="submit"
                  className="sa-btn sa-btn-primary"
                  disabled={actionBusy === `payment-${selectedPayment.id}`}
                >
                  Update Payment Status
                </button>
              </div>
            </form>
          </div>
        ) : null}
      </Modal>

      <Modal
        isOpen={invoiceModalOpen}
        onClose={() => setInvoiceModalOpen(false)}
        title="Create Platform Invoice"
        subtitle="Invoices are independent of the tenant CRM Finance ledger."
      >
        <form onSubmit={handleCreateInvoice} className="sa-form">
          <div className="sa-field">
            <label>Company *</label>
            <select
              required
              value={invoiceForm.company_id}
              onChange={(event) =>
                setInvoiceForm({
                  ...invoiceForm,
                  company_id: event.target.value,
                })
              }
            >
              <option value="">Select a company</option>
              {companies.map((company) => (
                <option key={company.id} value={company.id}>
                  {company.name}
                </option>
              ))}
            </select>
          </div>

          <div className="sa-field">
            <label>Description</label>
            <input
              type="text"
              value={invoiceForm.description}
              onChange={(event) =>
                setInvoiceForm({
                  ...invoiceForm,
                  description: event.target.value,
                })
              }
              placeholder="e.g. Enterprise plan — monthly subscription"
            />
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Subtotal *</label>
              <input
                type="number"
                min="0"
                step="0.01"
                required
                value={invoiceForm.subtotal}
                onChange={(event) =>
                  setInvoiceForm({
                    ...invoiceForm,
                    subtotal: event.target.value,
                  })
                }
              />
            </div>
            <div className="sa-field">
              <label>Tax Amount</label>
              <input
                type="number"
                min="0"
                step="0.01"
                value={invoiceForm.tax_amount}
                onChange={(event) =>
                  setInvoiceForm({
                    ...invoiceForm,
                    tax_amount: event.target.value,
                  })
                }
              />
            </div>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Currency</label>
              <input
                type="text"
                maxLength={10}
                value={invoiceForm.currency}
                onChange={(event) =>
                  setInvoiceForm({
                    ...invoiceForm,
                    currency: event.target.value.toUpperCase(),
                  })
                }
              />
            </div>
            <div className="sa-field">
              <label>Status</label>
              <select
                value={invoiceForm.status}
                onChange={(event) =>
                  setInvoiceForm({
                    ...invoiceForm,
                    status: event.target.value,
                  })
                }
              >
                <option value="DRAFT">DRAFT</option>
                <option value="SENT">SENT</option>
              </select>
            </div>
          </div>

          <div className="sa-field">
            <label>Due Date</label>
            <input
              type="date"
              value={invoiceForm.due_date}
              onChange={(event) =>
                setInvoiceForm({
                  ...invoiceForm,
                  due_date: event.target.value,
                })
              }
            />
          </div>

          <div className="sa-field">
            <label>Notes</label>
            <textarea
              rows={2}
              value={invoiceForm.notes}
              onChange={(event) =>
                setInvoiceForm({ ...invoiceForm, notes: event.target.value })
              }
            />
          </div>

          <ErrorBanner message={invoiceFormError} />

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setInvoiceModalOpen(false)}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="sa-btn sa-btn-primary"
              disabled={invoiceSaving}
            >
              {invoiceSaving ? 'Creating…' : 'Create Invoice'}
            </button>
          </div>
        </form>
      </Modal>

      <Modal
        isOpen={paymentModalOpen}
        onClose={() => setPaymentModalOpen(false)}
        title="Record Platform Payment"
        subtitle="Recording a succeeded payment updates the linked invoice balance."
      >
        <form onSubmit={handleCreatePayment} className="sa-form">
          <div className="sa-field">
            <label>Company *</label>
            <select
              required
              value={paymentForm.company_id}
              onChange={(event) =>
                handlePaymentCompanyChange(event.target.value)
              }
            >
              <option value="">Select a company</option>
              {companies.map((company) => (
                <option key={company.id} value={company.id}>
                  {company.name}
                </option>
              ))}
            </select>
          </div>

          <div className="sa-field">
            <label>Invoice (optional)</label>
            <select
              value={paymentForm.invoice_id}
              onChange={(event) =>
                handlePaymentInvoiceChange(event.target.value)
              }
              disabled={!paymentForm.company_id}
            >
              <option value="">No linked invoice</option>
              {paymentInvoices.map((invoice) => (
                <option key={invoice.id} value={invoice.id}>
                  {invoice.invoice_number} · outstanding{' '}
                  {formatCurrency(invoice.outstanding, invoice.currency)}
                </option>
              ))}
            </select>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Amount *</label>
              <input
                type="number"
                min="0.01"
                step="0.01"
                required
                value={paymentForm.amount}
                onChange={(event) =>
                  setPaymentForm({
                    ...paymentForm,
                    amount: event.target.value,
                  })
                }
              />
            </div>
            <div className="sa-field">
              <label>Currency</label>
              <input
                type="text"
                maxLength={10}
                value={paymentForm.currency}
                onChange={(event) =>
                  setPaymentForm({
                    ...paymentForm,
                    currency: event.target.value.toUpperCase(),
                  })
                }
              />
            </div>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Gateway</label>
              <select
                value={paymentForm.gateway}
                onChange={(event) =>
                  setPaymentForm({
                    ...paymentForm,
                    gateway: event.target.value,
                  })
                }
              >
                {GATEWAYS.map((gateway) => (
                  <option key={gateway} value={gateway}>
                    {gateway}
                  </option>
                ))}
              </select>
            </div>
            <div className="sa-field">
              <label>Status</label>
              <select
                value={paymentForm.status}
                onChange={(event) =>
                  setPaymentForm({
                    ...paymentForm,
                    status: event.target.value,
                  })
                }
              >
                <option value="SUCCEEDED">SUCCEEDED</option>
                <option value="PENDING">PENDING</option>
                <option value="FAILED">FAILED</option>
              </select>
            </div>
          </div>

          <div className="sa-form-row">
            <div className="sa-field">
              <label>Gateway Reference</label>
              <input
                type="text"
                value={paymentForm.reference}
                onChange={(event) =>
                  setPaymentForm({
                    ...paymentForm,
                    reference: event.target.value,
                  })
                }
              />
            </div>
            <div className="sa-field">
              <label>Method</label>
              <input
                type="text"
                value={paymentForm.method}
                onChange={(event) =>
                  setPaymentForm({
                    ...paymentForm,
                    method: event.target.value,
                  })
                }
                placeholder="e.g. UPI, Net Banking"
              />
            </div>
          </div>

          <div className="sa-field">
            <label>Notes</label>
            <textarea
              rows={2}
              value={paymentForm.notes}
              onChange={(event) =>
                setPaymentForm({ ...paymentForm, notes: event.target.value })
              }
            />
          </div>

          <ErrorBanner message={paymentFormError} />

          <div className="sa-modal-actions">
            <button
              type="button"
              className="sa-btn sa-btn-secondary"
              onClick={() => setPaymentModalOpen(false)}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="sa-btn sa-btn-primary"
              disabled={paymentSaving}
            >
              {paymentSaving ? 'Recording…' : 'Record Payment'}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
};

export default BillingPayments;

