import React, { useMemo, useState } from 'react';
import {
  AlertTriangle,
  Clock,
  CreditCard,
  Download,
  Eye,
  FileText,
  IndianRupee,
  Printer,
  RefreshCw,
  Search,
  TrendingUp,
  X,
} from 'lucide-react';
import { billingSummary, invoicesList, paymentTransactionsList } from '../mockData';
import {
  DemoToast,
  EmptyState,
  Modal,
  Pagination,
  SectionCard,
  StatCard,
  StatusBadge,
} from '../components/UI';

const PAGE_SIZE = 6;

const BillingPayments = () => {
  const [activeTab, setActiveTab] = useState('invoices'); // 'invoices' | 'transactions'
  const [invoices] = useState(invoicesList);
  const [transactions] = useState(paymentTransactionsList);
  const [invoiceSearch, setInvoiceSearch] = useState('');
  const [invoiceStatus, setInvoiceStatus] = useState('ALL');
  const [page, setPage] = useState(1);

  // Invoice Preview Modal
  const [previewInvoice, setPreviewInvoice] = useState(null);

  // Toast
  const [toastMessage, setToastMessage] = useState('');
  const [toastVisible, setToastVisible] = useState(false);

  const triggerToast = (msg) => {
    setToastMessage(msg);
    setToastVisible(true);
  };

  // Filter invoices
  const filteredInvoices = useMemo(() => {
    return invoices.filter((inv) => {
      const matchSearch =
        invoiceSearch === '' ||
        inv.invoiceNumber.toLowerCase().includes(invoiceSearch.toLowerCase()) ||
        inv.companyName.toLowerCase().includes(invoiceSearch.toLowerCase()) ||
        inv.plan.toLowerCase().includes(invoiceSearch.toLowerCase());

      const matchStatus =
        invoiceStatus === 'ALL' || inv.status === invoiceStatus;

      return matchSearch && matchStatus;
    });
  }, [invoices, invoiceSearch, invoiceStatus]);

  const paginatedInvoices = useMemo(() => {
    const start = (page - 1) * PAGE_SIZE;
    return filteredInvoices.slice(start, start + PAGE_SIZE);
  }, [filteredInvoices, page]);

  return (
    <div className="sa-page">
      {/* Intro */}
      <div className="sa-page-intro">
        <div>
          <h2>Billing &amp; Payments Administration</h2>
          <p>
            Track multi-tenant recurring revenue, invoice settlements, GST statements, and payment gateways.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => triggerToast('Invoices reconciled with Razorpay gateway (Demo).')}
          >
            <RefreshCw size={15} /> Reconcile Gateways
          </button>
          <button
            type="button"
            className="sa-btn sa-btn-primary"
            onClick={() => triggerToast('Demo: Exporting financial ledger CSV.')}
          >
            <Download size={15} /> Export Ledger CSV
          </button>
        </div>
      </div>

      {/* Revenue Summary Cards */}
      <div className="sa-stats-grid">
        <StatCard
          label="Total Gross Revenue (YTD)"
          value={billingSummary.totalRevenueYtd}
          hint="Financial Year 2026-27"
          icon={TrendingUp}
          tone="emerald"
          trend="+22.4% vs FY25"
          trendPositive={true}
        />
        <StatCard
          label="Monthly Run Rate (MRR)"
          value={billingSummary.currentMrr}
          hint="From 96 active paid subscriptions"
          icon={IndianRupee}
          tone="indigo"
          trend="+18.2% MoM"
          trendPositive={true}
        />
        <StatCard
          label="Pending Invoices"
          value={billingSummary.pendingAmount}
          hint={`${billingSummary.pendingCount} tenant invoices awaiting payment`}
          icon={Clock}
          tone="amber"
          trend="Due in next 7 days"
        />
        <StatCard
          label="Failed Transactions"
          value={billingSummary.failedCount}
          hint="Payment gateway auto-retry scheduled"
          icon={AlertTriangle}
          tone="rose"
          trend="2 accounts in grace period"
        />
      </div>

      {/* Primary Tab Bar */}
      <div className="sa-subnav-tabs">
        <button
          type="button"
          className={`sa-subnav-btn ${activeTab === 'invoices' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('invoices')}
        >
          <FileText size={16} /> Platform Invoices ({invoices.length})
        </button>
        <button
          type="button"
          className={`sa-subnav-btn ${activeTab === 'transactions' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('transactions')}
        >
          <CreditCard size={16} /> Gateway Transactions ({transactions.length})
        </button>
      </div>

      {/* Tab 1: Invoices Listing */}
      {activeTab === 'invoices' ? (
        <>
          <div className="sa-filter-bar">
            <div className="sa-search-wrap">
              <Search size={16} className="sa-search-icon" />
              <input
                type="text"
                className="sa-search-input"
                placeholder="Search invoice number, tenant company, or plan…"
                value={invoiceSearch}
                onChange={(e) => {
                  setInvoiceSearch(e.target.value);
                  setPage(1);
                }}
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
              {['ALL', 'PAID', 'PENDING', 'OVERDUE'].map((st) => (
                <button
                  key={st}
                  type="button"
                  className={`sa-tab-pill ${invoiceStatus === st ? 'is-active' : ''}`}
                  onClick={() => {
                    setInvoiceStatus(st);
                    setPage(1);
                  }}
                >
                  {st === 'ALL' ? 'All Invoices' : st}
                </button>
              ))}
            </div>
          </div>

          <SectionCard padded={false}>
            <div className="sa-table-wrap">
              <table className="sa-table sa-table-clickable">
                <thead>
                  <tr>
                    <th>Invoice #</th>
                    <th>Company Name</th>
                    <th>Subscribed Plan</th>
                    <th>Base (Excl. Tax)</th>
                    <th>GST (18%)</th>
                    <th>Total Amount</th>
                    <th>Issue Date</th>
                    <th>Status</th>
                    <th className="sa-text-right">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {paginatedInvoices.length === 0 ? (
                    <tr>
                      <td colSpan={9}>
                        <EmptyState
                          title="No invoices found"
                          description="No invoice matches your search filter."
                        />
                      </td>
                    </tr>
                  ) : (
                    paginatedInvoices.map((inv) => (
                      <tr
                        key={inv.id}
                        onClick={() => setPreviewInvoice(inv)}
                        title="Click to preview invoice"
                      >
                        <td>
                          <strong>{inv.invoiceNumber}</strong>
                        </td>
                        <td>
                          <span className="sa-table-primary">
                            <strong>{inv.companyName}</strong>
                          </span>
                        </td>
                        <td>
                          <span className="sa-badge sa-badge-neutral">{inv.plan}</span>
                        </td>
                        <td>₹{inv.baseAmount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</td>
                        <td>₹{inv.gstAmount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</td>
                        <td>
                          <strong>{inv.amountFormatted}</strong>
                        </td>
                        <td>{inv.issueDate}</td>
                        <td>
                          <StatusBadge status={inv.status} />
                        </td>
                        <td className="sa-text-right" onClick={(e) => e.stopPropagation()}>
                          <div className="sa-row-actions">
                            <button
                              type="button"
                              className="sa-btn sa-btn-ghost sa-btn-icon"
                              onClick={() => setPreviewInvoice(inv)}
                              title="Preview Invoice"
                            >
                              <Eye size={16} />
                            </button>
                            <button
                              type="button"
                              className="sa-btn sa-btn-ghost sa-btn-icon"
                              onClick={() => triggerToast(`Demo: Downloaded ${inv.invoiceNumber}.pdf`)}
                              title="Download PDF"
                            >
                              <Download size={16} />
                            </button>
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
                page={page}
                pageSize={PAGE_SIZE}
                total={filteredInvoices.length}
                onChange={(newPage) => setPage(newPage)}
              />
            </div>
          </SectionCard>
        </>
      ) : (
        /* Tab 2: Payment Gateway Transactions */
        <SectionCard
          title="Payment Gateway Transaction History"
          subtitle="Real-time settlement webhook records from Razorpay, Stripe and Bank Transfers"
          icon={CreditCard}
          padded={false}
        >
          <div className="sa-table-wrap">
            <table className="sa-table">
              <thead>
                <tr>
                  <th>Transaction ID</th>
                  <th>Gateway</th>
                  <th>Gateway Reference</th>
                  <th>Company Name</th>
                  <th>Settled Amount</th>
                  <th>Method</th>
                  <th>Status</th>
                  <th>Timestamp</th>
                </tr>
              </thead>
              <tbody>
                {transactions.map((txn) => (
                  <tr key={txn.id}>
                    <td>
                      <strong>{txn.id}</strong>
                    </td>
                    <td>
                      <span className="sa-badge sa-badge-indigo">{txn.gateway}</span>
                    </td>
                    <td>
                      <code>{txn.gatewayRef}</code>
                    </td>
                    <td>
                      <strong>{txn.companyName}</strong>
                    </td>
                    <td>
                      <strong>{txn.amount}</strong>
                    </td>
                    <td>{txn.method}</td>
                    <td>
                      <StatusBadge status={txn.status} />
                    </td>
                    <td>
                      <span className="sa-text-muted">{txn.timestamp}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </SectionCard>
      )}

      {/* Invoice Preview Modal */}
      <Modal
        isOpen={Boolean(previewInvoice)}
        onClose={() => setPreviewInvoice(null)}
        title={`Tax Invoice: ${previewInvoice?.invoiceNumber}`}
        subtitle="WA!CRM Enterprise Technologies Official Tax Invoice"
        maxWidth="680px"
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
                  <strong>WA!CRM Platform Technologies Pvt Ltd</strong>
                  <small>GSTIN: 27AABCT8912P1ZM</small>
                </div>
              </div>
              <div className="sa-inv-meta">
                <span className={`sa-badge sa-badge-${previewInvoice.status === 'PAID' ? 'success' : previewInvoice.status === 'PENDING' ? 'warning' : 'danger'}`}>
                  {previewInvoice.status}
                </span>
                <span className="sa-inv-num">{previewInvoice.invoiceNumber}</span>
              </div>
            </div>

            <div className="sa-inv-parties">
              <div className="sa-inv-party">
                <span>Billed To:</span>
                <strong>{previewInvoice.companyName}</strong>
                <p>Enterprise Tenant Account</p>
                <small>Payment Method: {previewInvoice.paymentMethod}</small>
              </div>
              <div className="sa-inv-dates">
                <div>
                  <span>Issue Date:</span>
                  <strong>{previewInvoice.issueDate}</strong>
                </div>
                <div>
                  <span>Due Date:</span>
                  <strong>{previewInvoice.dueDate}</strong>
                </div>
              </div>
            </div>

            <table className="sa-table sa-inv-table">
              <thead>
                <tr>
                  <th>Description</th>
                  <th className="sa-text-right">Qty</th>
                  <th className="sa-text-right">Rate</th>
                  <th className="sa-text-right">Amount (₹)</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>
                    <strong>{previewInvoice.plan}</strong>
                    <p className="sa-text-muted">Subscription period 30 days SaaS platform license</p>
                  </td>
                  <td className="sa-text-right">1</td>
                  <td className="sa-text-right">₹{previewInvoice.baseAmount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</td>
                  <td className="sa-text-right">₹{previewInvoice.baseAmount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</td>
                </tr>
                <tr>
                  <td colSpan={3} className="sa-text-right">CGST (9%)</td>
                  <td className="sa-text-right">₹{(previewInvoice.gstAmount / 2).toLocaleString('en-IN', { minimumFractionDigits: 2 })}</td>
                </tr>
                <tr>
                  <td colSpan={3} className="sa-text-right">SGST (9%)</td>
                  <td className="sa-text-right">₹{(previewInvoice.gstAmount / 2).toLocaleString('en-IN', { minimumFractionDigits: 2 })}</td>
                </tr>
                <tr className="sa-inv-total-row">
                  <td colSpan={3} className="sa-text-right">
                    <strong>Total Amount (INR):</strong>
                  </td>
                  <td className="sa-text-right">
                    <strong className="sa-text-primary">{previewInvoice.amountFormatted}</strong>
                  </td>
                </tr>
              </tbody>
            </table>

            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => triggerToast(`Demo: Printing invoice ${previewInvoice.invoiceNumber}`)}
              >
                <Printer size={15} /> Print Invoice
              </button>
              <button
                type="button"
                className="sa-btn sa-btn-primary"
                onClick={() => triggerToast(`Demo: Downloaded ${previewInvoice.invoiceNumber}.pdf`)}
              >
                <Download size={15} /> Download PDF
              </button>
            </div>
          </div>
        ) : null}
      </Modal>

      {/* Demo Toast Notification */}
      <DemoToast
        visible={toastVisible}
        message={toastMessage}
        onClose={() => setToastVisible(false)}
      />
    </div>
  );
};

export default BillingPayments;
