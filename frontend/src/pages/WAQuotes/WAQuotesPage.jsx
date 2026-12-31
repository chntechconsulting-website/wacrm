import React, { useState, useEffect, useMemo, useRef, Suspense } from 'react';
import { useLocation, useNavigate, Navigate } from 'react-router-dom';
import API from '../../services/api';
import './WAQuotesPage.css';
import {
  FileText,
  Receipt,
  CreditCard,
  AlertCircle,
  CheckCircle2,
  Search,
  RefreshCw,
  ExternalLink,
  Eye,
  Download,
  X,
  Filter,
  Calendar,
  Building2,
  User,
  Mail,
  Phone,
  ArrowUpRight,
  Plus,
  Pencil,
  Link2,
  ChevronDown,
  ChevronRight,
  History,
  Sparkles
} from 'lucide-react';
import { formatDateDDMMYYYY } from '../../utils/dateUtils';
import { getCompanyById, resolveIssuerCompanyId } from '../../utils/companyBranding';
import { splitDescriptionIntoLines } from '../../utils/quotationText';
import { useAuth } from '../../context/AuthContext';
import PingoEmptyState from '../../components/Common/PingoEmptyState';
import PingoPopupService from '../../services/pingoPopupService';

// pdfmake, the font bundle and the full quotation studio are ~4.8 MB. They are
// loaded only when the user actually opens a document modal, so the WAQuote
// list can render without waiting for them.
const QuotationModal = React.lazy(() => import('../../components/Billing/QuotationModal'));
const DocumentPdfPreviewModal = React.lazy(() => import('../../components/Billing/PdfPreviewModal'));
const LinkQuotationToLeadModal = React.lazy(() => import('../../components/Billing/LinkQuotationToLeadModal'));

const INR_FORMATTER = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  maximumFractionDigits: 0
});

const formatINR = (val) => {
  if (val === null || val === undefined || isNaN(val)) return '₹0';
  return INR_FORMATTER.format(val);
};

const documentKey = (document) =>
  String(document?.rawId ?? document?.id ?? '')
    .replace('local_', '')
    .trim();

const formatDocDate = (formatted, raw) => {
  if (formatted && typeof formatted === 'string' && formatted !== '—') return formatted;
  if (!raw) return '—';
  if (typeof raw === 'number' || (!isNaN(raw) && !isNaN(parseFloat(raw)) && /^\d+$/.test(String(raw).trim()))) {
    const num = Number(raw);
    const d = new Date(num > 1e11 ? num : num * 1000);
    return formatDateDDMMYYYY(d);
  }
  return formatDateDDMMYYYY(raw);
};

const WAQuotesPage = () => {
  const location = useLocation();
  const navigate = useNavigate();

  const [summary, setSummary] = useState(null);
  const [documents, setDocuments] = useState([]);
  const [loading, setLoading] = useState(true);
  const [summaryLoading, setSummaryLoading] = useState(true);
  const [error, setError] = useState(null);

  // Filters
  const [activeTab, setActiveTab] = useState('all'); // all, quotation, proforma, invoice, po
  const [searchQuery, setSearchQuery] = useState('');
  const [paymentFilter, setPaymentFilter] = useState('all'); // all, paid, unpaid, partial
  const [categoryFilter, setCategoryFilter] = useState('all'); // all, wahrms, biometric

  // Modal Detail
  const [selectedDoc, setSelectedDoc] = useState(null);

  // Native Billing & Quotation Studio Modal
  const [showQuoteModal, setShowQuoteModal] = useState(false);
  const [modalInitialData, setModalInitialData] = useState({});

  // Duplicate Prevention & Automatic Client Context State
  const [leadContextLoading, setLeadContextLoading] = useState(false);
  const [duplicatePromptData, setDuplicatePromptData] = useState(null);

  // Action status / Toast feedback
  const [convertingQuoteId, setConvertingQuoteId] = useState(null);
  const [retryingSyncId, setRetryingSyncId] = useState(null);
  const [openingDocId, setOpeningDocId] = useState(null);
  const [actionToast, setActionToast] = useState(null);

  // PDF Interactive Preview State
  const [previewPdfDoc, setPreviewPdfDoc] = useState(null);
  const [showPdfPreviewModal, setShowPdfPreviewModal] = useState(false);

  // Existing quotation -> existing lead linking
  const [showLinkLeadModal, setShowLinkLeadModal] = useState(false);

  // Expandable customer purchase history (existing-customer transactions)
  const [expandedHistoryKey, setExpandedHistoryKey] = useState(null);
  const [historyByCustomer, setHistoryByCustomer] = useState({});
  const [historyLoadingId, setHistoryLoadingId] = useState(null);
  const [historyError, setHistoryError] = useState(null);

  const { user } = useAuth();
  const userRole = (user?.role || '').toUpperCase();
  const isFinance = userRole === 'FINANCE';
  const canLinkToLead =
    !isFinance &&
    !userRole.startsWith('SUPPORT') &&
    (userRole === 'ADMIN' || userRole.includes('SALES'));
  const canLinkSelectedDoc =
    canLinkToLead &&
    ['quotation', 'proforma'].includes(
      (selectedDoc?.docType || 'quotation').toLowerCase()
    );

  const fetchSummary = async ({ force = false } = {}) => {
    try {
      setSummaryLoading(true);
      const res = await API.get('/integrations/waquote/summary', {
        cacheTTL: 30000,
        ...(force ? { skipCache: true } : {}),
      });
      if (res.data?.ok) {
        setSummary(res.data.metrics || null);
      }
    } catch (err) {
      console.error('Failed to load WA Quote summary', err);
      setSummary(null);
    } finally {
      setSummaryLoading(false);
    }
  };

  const fetchDocuments = async (query = searchQuery, tabOverride = activeTab, { force = false } = {}) => {
    const requestId = latestDocsRequestRef.current + 1;
    latestDocsRequestRef.current = requestId;
    try {
      setLoading(true);
      setError(null);
      const params = { compact: true };
      if (tabOverride === 'drafts') {
        // Drafts are deliberately isolated from issued quotations.
        params.doc_type = 'quotation';
        params.docType = 'quotation';
        params.status = 'draft';
      } else if (tabOverride && tabOverride !== 'all') {
        params.doc_type = tabOverride;
        params.docType = tabOverride;
      }
      if (query && query.trim()) {
        params.search = query.trim();
      }
      if (paymentFilter && paymentFilter !== 'all') {
        params.payment_status = paymentFilter;
        params.paymentStatus = paymentFilter;
      }
      if (categoryFilter && categoryFilter !== 'all') {
        params.product_category = categoryFilter;
        params.productCategory = categoryFilter;
      }

      const res = await API.get('/integrations/waquote/documents', {
        params,
        cacheTTL: 15000,
        ...(force ? { skipCache: true } : {}),
      });
      if (requestId !== latestDocsRequestRef.current) return;
      if (res.data?.ok) {
        setDocuments(res.data.documents || []);
      } else {
        setDocuments([]);
      }
    } catch (err) {
      if (requestId !== latestDocsRequestRef.current) return;
      console.error('Failed to load documents', err);
      if (err.response?.status === 403) {
        setError('Access restricted: You do not have permission to view sales billing documents.');
      } else {
        setError('Could not load billing documents.');
      }
      setDocuments([]);
    } finally {
      if (requestId === latestDocsRequestRef.current) setLoading(false);
    }
  };

  // Re-fetch and clear cache when user/account changes
  useEffect(() => {
    setDocuments([]);
    setSummary(null);
    fetchSummary();
  }, [user?.id, user?.employee_id]);

  const isFirstMount = useRef(true);
  const latestDocsRequestRef = useRef(0);
  const searchDebounceRef = useRef(null);

  // Instant fetch on tab/status/category switch, debounced fetch on search query typing
  useEffect(() => {
    if (isFirstMount.current) {
      isFirstMount.current = false;
      fetchDocuments(searchQuery);
      return;
    }
    searchDebounceRef.current = setTimeout(() => {
      fetchDocuments(searchQuery);
    }, 300);
    return () => {
      if (searchDebounceRef.current) clearTimeout(searchDebounceRef.current);
      searchDebounceRef.current = null;
    };
  }, [activeTab, paymentFilter, categoryFilter, searchQuery, user?.id, user?.employee_id]);

  // Handle immediate form submit. Cancel the pending debounce so typing and
  // pressing Enter cannot produce two identical list requests.
  const handleSearchSubmit = (e) => {
    if (e) e.preventDefault();
    if (searchDebounceRef.current) {
      clearTimeout(searchDebounceRef.current);
      searchDebounceRef.current = null;
    }
    fetchDocuments(searchQuery);
  };

  // Check URL params for automated create / lead context trigger
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const leadIdParam = params.get('leadId');
    const createType = params.get('create');
    const qParam = params.get('q');
    const docParam = params.get('doc');

    if (qParam !== null) {
      setSearchQuery(qParam);
    }

    // Deep-link a specific document, e.g. from the linked quotations list in
    // the lead drawer. This opens the existing detail modal without a reload.
    if (docParam) {
      let cancelled = false;
      const openDocumentFromUrl = async () => {
        try {
          const cleanId = String(docParam).replace('local_', '').trim();
          const res = await API.get(`/integrations/waquote/documents/${cleanId}`);
          if (!cancelled && res.data?.ok && res.data.document) {
            setSelectedDoc(res.data.document);
          }
        } catch (err) {
          console.error('Failed to open quotation from URL:', err);
        }
      };
      openDocumentFromUrl();
      return () => {
        cancelled = true;
      };
    }

    if (leadIdParam) {
      const fetchLeadQuotationContext = async () => {
        try {
          setLeadContextLoading(true);
          const res = await API.get(`/integrations/waquote/lead-context/${leadIdParam}`);
          if (res.data?.ok) {
            const client = res.data.client || {};
            const existing = res.data.existingQuotations || [];
            if (res.data.hasExistingQuote && existing.length > 0) {
              setDuplicatePromptData({
                client,
                existingQuotes: existing,
                latestQuote: res.data.latestQuotation || existing[0]
              });
            } else {
              setModalInitialData({
                docType: createType || 'quotation',
                customerName: client.customerName || '',
                companyName: client.companyName || '',
                phone: client.phone || '',
                email: client.email || '',
                address: client.address || '',
                state: client.state || 'Tamil Nadu',
                stateCode: client.stateCode || '33',
                gstin: client.gstin || '',
                leadId: client.leadId,
                customerId: client.customerId,
                notes: client.notes || ''
              });
              setShowQuoteModal(true);
            }
          }
        } catch (err) {
          console.error('Failed to load lead context for quotation:', err);
          // Graceful fallback to query params
          setModalInitialData({
            docType: createType || 'quotation',
            customerName: params.get('customerName') || params.get('name') || '',
            companyName: params.get('companyName') || params.get('company') || '',
            phone: params.get('phone') || '',
            email: params.get('email') || '',
            address: params.get('address') || params.get('location') || '',
            state: params.get('state') || 'Tamil Nadu',
            gstin: params.get('gstin') || '',
            leadId: leadIdParam ? Number(leadIdParam) : null,
            notes: params.get('notes') || params.get('leadNotes') || ''
          });
          setShowQuoteModal(true);
        } finally {
          setLeadContextLoading(false);
        }
      };
      fetchLeadQuotationContext();
    } else if (createType) {
      setModalInitialData({
        docType: createType,
        customerName: params.get('customerName') || params.get('name') || '',
        companyName: params.get('companyName') || params.get('company') || '',
        phone: params.get('phone') || '',
        email: params.get('email') || '',
        address: params.get('address') || params.get('location') || '',
        state: params.get('state') || 'Tamil Nadu',
        gstin: params.get('gstin') || '',
        leadId: null,
        notes: params.get('notes') || params.get('leadNotes') || ''
      });
      setShowQuoteModal(true);
    }
  }, [location.search]);

  const handleOpenNewDoc = (type = 'quotation') => {
    setModalInitialData({ docType: type });
    setShowQuoteModal(true);
  };

  // The list endpoint returns a compact projection (no line items or terms).
  // Fetch the full document only when the user opens Edit, Details or Preview.
  const documentNeedsDetail = (doc) =>
    doc?.compact === true ||
    !Array.isArray(doc?.lineItems) ||
    doc.lineItems.length === 0;

  const fetchDocumentDetail = async (doc) => {
    const cleanId = documentKey(doc);
    if (!cleanId) return doc;
    const res = await API.get(`/integrations/waquote/documents/${cleanId}`, {
      cacheTTL: 60000,
    });
    return res.data?.ok && res.data.document ? res.data.document : doc;
  };

  const loadFullDocument = async (doc) => {
    if (!doc || !documentNeedsDetail(doc)) return doc;
    return fetchDocumentDetail(doc);
  };

  const handleToggleHistory = async (doc) => {
    if (!doc) return;
    const rowKey = documentKey(doc) || String(doc.id || doc.number || '');
    if (expandedHistoryKey === rowKey) {
      setExpandedHistoryKey(null);
      return;
    }
    setExpandedHistoryKey(rowKey);
    const customerId = doc.customerId || doc.customer_id || null;
    if (!customerId) return;
    if (historyByCustomer[customerId]) return;
    setHistoryLoadingId(customerId);
    setHistoryError(null);
    try {
      const res = await API.get(`/customers/${customerId}/upsell-context`);
      setHistoryByCustomer((prev) => ({ ...prev, [customerId]: res.data || {} }));
    } catch (err) {
      try {
        const fallbackRes = await API.get('/integrations/waquote/documents', {
          params: { customerId },
        });
        const docs = fallbackRes.data?.documents || [];
        setHistoryByCustomer((prev) => ({
          ...prev,
          [customerId]: {
            history: docs,
            documents: docs,
            payments: [],
            summary: null,
            fallback: true,
          },
        }));
      } catch (fallbackErr) {
        setHistoryError(
          fallbackErr.response?.data?.detail
          || err.response?.data?.detail
          || 'Unable to load customer purchase history.'
        );
      }
    } finally {
      setHistoryLoadingId(null);
    }
  };

  const handleEditDoc = async (doc) => {
    if (!doc) return;
    let fullDoc = doc;
    if (documentNeedsDetail(doc)) {
      setOpeningDocId(doc.id || doc.rawId);
      try {
        fullDoc = await loadFullDocument(doc);
      } catch (err) {
        console.warn('Failed to load full quotation, using list data:', err);
      } finally {
        setOpeningDocId(null);
      }
    }
    const cleanId = String(fullDoc.id || '').replace('local_', '') || null;
    const productCategory = fullDoc.productCategory || fullDoc.product_category || '';
    // Never substitute the first/default issuer here. Explicit saved identity
    // wins; otherwise resolve from the saved category (historical documents).
    const companyId = resolveIssuerCompanyId({
      ...fullDoc,
      productCategory
    });
    setModalInitialData({
      id: cleanId,
      docId: cleanId,
      docType: (fullDoc.docType || 'quotation').toLowerCase(),
      status: String(fullDoc.status || '').toLowerCase(),
      companyId,
      issuer: fullDoc.issuer || null,
      logoRef: fullDoc.logoRef || fullDoc.logo_ref || fullDoc.issuer?.logoRef || null,
      issuerGstin: fullDoc.issuerGstin || fullDoc.issuer_gstin || fullDoc.issuer?.gstin || null,
      issuerPan: fullDoc.issuerPan || fullDoc.issuer_pan || fullDoc.issuer?.pan || null,
      documentPrefix: fullDoc.documentPrefix || fullDoc.document_prefix || fullDoc.issuer?.documentPrefix || null,
      customerName: fullDoc.customer?.name || fullDoc.customerName || fullDoc.customer_name || '',
      companyName: fullDoc.customer?.companyName || fullDoc.companyName || fullDoc.company_name || '',
      phone: fullDoc.customer?.phone || fullDoc.phone || '',
      email: fullDoc.customer?.email || fullDoc.email || '',
      address: fullDoc.customer?.address?.line1 || fullDoc.address || '',
      state: fullDoc.customer?.address?.state || fullDoc.state || 'Tamil Nadu',
      stateCode: fullDoc.customer?.address?.stateCode || fullDoc.stateCode || '33',
      gstin: fullDoc.customer?.gstin || fullDoc.gstin || '',
      lineItems: fullDoc.lineItems || fullDoc.items || fullDoc.line_items || [],
      terms: fullDoc.termsAndConditions || fullDoc.terms || fullDoc.terms_and_conditions || '',
      notes: fullDoc.notes !== undefined ? fullDoc.notes : '',
      leadId: fullDoc.leadId || fullDoc.lead_id || null,
      customerId: fullDoc.customerId || fullDoc.customer_id || null,
      docNumber: fullDoc.number || fullDoc.doc_number || '',
      selectedBundle: fullDoc.selectedBundle || fullDoc.selected_bundle || null,
      productCategory: productCategory || getCompanyById(companyId)?.productCategory || 'wahrms',
      preparedBy: fullDoc.preparedBy || fullDoc.prepared_by || '',
      isUpsell: Boolean(fullDoc.isUpsell || fullDoc.is_upsell),
      is_upsell: Boolean(fullDoc.isUpsell || fullDoc.is_upsell),
      parentQuotationId: fullDoc.parentQuotationId || fullDoc.parent_quotation_id || null,
      parentQuotationNumber: fullDoc.parentQuotationNumber || fullDoc.parent_quotation_number || null,
      upsellOriginalLicences: fullDoc.upsellOriginalLicences ?? fullDoc.upsell_original_licences ?? null,
      upsellAddedLicences: fullDoc.upsellAddedLicences ?? fullDoc.upsell_added_licences ?? null
    });
    setShowQuoteModal(true);
  };

  const handleOpenDetails = async (doc) => {
    if (!doc) return;
    if (!documentNeedsDetail(doc)) {
      setSelectedDoc(doc);
      return;
    }
    setOpeningDocId(doc.id || doc.rawId);
    try {
      setSelectedDoc(await loadFullDocument(doc));
    } catch (err) {
      console.warn('Failed to load full quotation detail:', err);
      setSelectedDoc(doc);
    } finally {
      setOpeningDocId(null);
    }
  };

  const handleDocSuccess = (savedDoc) => {
    if (location.search) {
      navigate('/waquotes', { replace: true });
    }
    const savedStatus = String(savedDoc?.status || '').toLowerCase();
    const savedType = String(savedDoc?.docType || savedDoc?.doc_type || '').toLowerCase();
    const isDraftQuotation = savedStatus === 'draft' && savedType === 'quotation';
    const nextTab = isDraftQuotation
      ? 'drafts'
      : (activeTab === 'drafts' ? 'quotation' : activeTab);

    if (nextTab !== activeTab) {
      setActiveTab(nextTab);
    } else {
      fetchDocuments(searchQuery, nextTab);
    }
    fetchSummary();
  };

  const handleOpenExistingQuote = async (quote) => {
    try {
      const cleanId = String(quote.id || '').replace('local_', '');
      const res = await API.get(`/integrations/waquote/documents/${cleanId}`);
      if (res.data?.ok && res.data.document) {
        setDuplicatePromptData(null);
        handleEditDoc(res.data.document);
        return;
      }
    } catch (err) {
      console.warn('Failed to fetch full quotation doc, using summary:', err);
    }
    setDuplicatePromptData(null);
    handleEditDoc(quote);
  };

  const handleProceedWithNewQuote = () => {
    if (!duplicatePromptData) return;
    const client = duplicatePromptData.client || {};
    setModalInitialData({
      docType: 'quotation',
      customerName: client.customerName || '',
      companyName: client.companyName || '',
      phone: client.phone || '',
      email: client.email || '',
      address: client.address || '',
      state: client.state || 'Tamil Nadu',
      stateCode: client.stateCode || '33',
      gstin: client.gstin || '',
      leadId: client.leadId,
      customerId: client.customerId,
      notes: client.notes || '',
      allowDuplicate: true
    });
    setDuplicatePromptData(null);
    setShowQuoteModal(true);
  };

  const handleCancelDuplicatePrompt = () => {
    setDuplicatePromptData(null);
    if (location.search) {
      navigate('/waquotes', { replace: true });
    }
  };

  const handleQuotationLinked = (payload) => {
    const updated = payload?.document;
    setShowLinkLeadModal(false);
    if (updated) {
      const updatedKey = documentKey(updated);
      setSelectedDoc((previous) => {
        if (!previous || documentKey(previous) !== updatedKey) return previous;
        return { ...previous, ...updated };
      });
      setDocuments((previous) =>
        previous.map((document) =>
          documentKey(document) === updatedKey
            ? { ...document, ...updated }
            : document
        )
      );
    }
    setActionToast({
      type: 'success',
      text: payload?.message || 'Quotation linked to lead successfully.'
    });
    setTimeout(() => setActionToast(null), 6000);
  };

  const handleGenerateProforma = async (quote) => {
    const cleanId = String(quote.id || '').replace('local_', '');
    try {
      setConvertingQuoteId(quote.id);
      const res = await API.post(`/integrations/waquote/quotations/${cleanId}/generate-proforma`);
      if (res.data?.ok) {
        const msg = res.data.already_exists
          ? `Existing Proforma Invoice #${res.data.document?.number} opened for this quotation.`
          : `Proforma Invoice #${res.data.document?.number} generated successfully!`;
        setActionToast({ type: 'success', text: msg });
        setTimeout(() => setActionToast(null), 5000);
        fetchSummary();
        fetchDocuments();
      } else {
        setActionToast({ type: 'error', text: res.data?.detail || 'Failed to generate proforma.' });
      }
    } catch (err) {
      const errText = err.response?.data?.detail || err.message || 'Error generating proforma invoice';
      setActionToast({ type: 'error', text: errText });
    } finally {
      setConvertingQuoteId(null);
    }
  };

  const handleRetrySync = async (doc) => {
    if (!doc) return;
    const cleanId = String(doc.id || doc.docId || '').replace('local_', '');
    try {
      setRetryingSyncId(doc.id || doc.docId);
      const res = await API.post(`/integrations/waquote/proformas/${cleanId}/sync-destination`);
      if (res.data?.ok) {
        setActionToast({
          type: 'success',
          text: `Destination ERP Sync Successful! (Client ID: ${res.data.external_client_id || 'OK'}, Proforma ID: ${res.data.external_proforma_id || 'OK'})`
        });
        setTimeout(() => setActionToast(null), 6000);
        fetchDocuments();
        if (selectedDoc && (selectedDoc.id === doc.id || selectedDoc.number === doc.number)) {
          setSelectedDoc(prev => ({
            ...prev,
            destinationSyncStatus: 'SYNCED',
            externalClientId: res.data.external_client_id,
            externalProformaId: res.data.external_proforma_id,
            destinationSyncedAt: new Date().toISOString(),
            destinationSyncError: null
          }));
        }
      } else {
        const errorMsg = res.data?.error || res.data?.detail || 'ERP synchronization failed.';
        setActionToast({
          type: 'error',
          text: `ERP Sync Failed: ${errorMsg}`
        });
        fetchDocuments();
      }
    } catch (err) {
      const errText = err.response?.data?.detail || err.response?.data?.error || err.message || 'Error syncing to ERP';
      setActionToast({ type: 'error', text: `ERP Sync Error: ${errText}` });
      fetchDocuments();
    } finally {
      setRetryingSyncId(null);
    }
  };

  const handleOpenPdfPreview = async (doc) => {
    if (!doc) return;
    let fullDoc = doc;
    if (documentNeedsDetail(doc)) {
      setOpeningDocId(doc.id || doc.rawId);
      try {
        fullDoc = await loadFullDocument(doc);
      } catch (err) {
        console.warn('Failed to load full quotation for PDF, using list data:', err);
      } finally {
        setOpeningDocId(null);
      }
    }
    const dType = (fullDoc.docType || fullDoc.doc_type || 'quotation').toLowerCase();
    const companyId = resolveIssuerCompanyId(fullDoc);
    const productCategory = fullDoc.productCategory
      || fullDoc.product_category
      || getCompanyById(companyId)?.productCategory
      || '';
    const docData = {
      ...fullDoc,
      id: fullDoc.id || fullDoc.docId || null,
      docId: fullDoc.id || fullDoc.docId || null,
      docType: dType,
      doc_type: dType,
      companyId,
      logoRef: fullDoc.logoRef || fullDoc.logo_ref || fullDoc.issuer?.logoRef || null,
      issuerGstin: fullDoc.issuerGstin || fullDoc.issuer_gstin || fullDoc.issuer?.gstin || null,
      issuerPan: fullDoc.issuerPan || fullDoc.issuer_pan || fullDoc.issuer?.pan || null,
      documentPrefix: fullDoc.documentPrefix || fullDoc.document_prefix || fullDoc.issuer?.documentPrefix || null,
      productCategory,
      number: fullDoc.number || fullDoc.doc_number || fullDoc.docNumber || 'DOC',
      customerName: fullDoc.customer?.name || fullDoc.customer_name || fullDoc.customerName || 'Customer',
      companyName: fullDoc.customer?.companyName || fullDoc.company_name || fullDoc.companyName || '',
      phone: fullDoc.customer?.phone || fullDoc.phone || '',
      email: fullDoc.customer?.email || fullDoc.email || '',
      address: fullDoc.customer?.address?.line1 || fullDoc.address || '',
      state: fullDoc.customer?.address?.state || fullDoc.state || 'Tamil Nadu',
      stateCode: fullDoc.customer?.address?.stateCode || fullDoc.state_code || '33',
      gstin: fullDoc.customer?.gstin || fullDoc.gstin || '',
      lineItems: fullDoc.lineItems || fullDoc.line_items || fullDoc.items || [],
      terms: fullDoc.termsAndConditions || fullDoc.terms_and_conditions || fullDoc.terms || '',
      preparedBy: fullDoc.preparedBy || fullDoc.prepared_by || ''
    };
    setPreviewPdfDoc(docData);
    setShowPdfPreviewModal(true);
  };

  const handleDownloadDoc = async (doc) => {
    // Open preview dialog first so user reviews before downloading
    handleOpenPdfPreview(doc);
  };

  const handleRefresh = () => {
    // Explicit refresh must bypass the short-lived GET cache.
    fetchSummary({ force: true });
    fetchDocuments(searchQuery, activeTab, { force: true });
  };

  const financials = summary?.financials || {};
  const quotations = summary?.quotations || {};
  const proformas = summary?.proformas || {};
  const invoices = summary?.invoices || {};

  return (
    <div className="waquotes-page">
      {/* Header */}
      <div className="waquotes-header">
        <div className="waquotes-title-area">
          <h1>
            <FileText size={28} className="text-blue-600" />
            WA Quotes & Invoices
          </h1>
          <p className="waquotes-subtitle">
            Native CRM workspace for quotations, proformas & invoices.
          </p>
        </div>
        <div className="waquotes-actions">
          <button 
            type="button" 
            onClick={() => handleOpenNewDoc('quotation')} 
            className="btn btn-teal flex items-center gap-1.5"
            style={{ backgroundColor: '#0f766e', color: '#fff', borderColor: '#0f766e', padding: '8px 14px', borderRadius: '8px', fontSize: '0.84rem' }}
          >
            <Plus size={16} />
            New Quotation
          </button>
          <button 
            type="button" 
            onClick={() => handleOpenNewDoc('proforma')} 
            className="btn btn-teal-outline flex items-center gap-1.5"
            style={{ backgroundColor: '#f0fdfa', color: '#0f766e', borderColor: '#99f6e4', padding: '8px 14px', borderRadius: '8px', fontSize: '0.84rem' }}
          >
            <Plus size={16} />
            New Proforma
          </button>
          {isFinance && (
            <button 
              type="button" 
              onClick={() => handleOpenNewDoc('invoice')} 
              className="btn flex items-center gap-1.5"
              style={{ backgroundColor: '#1e40af', color: '#fff', borderColor: '#1e40af', padding: '8px 14px', borderRadius: '8px', fontSize: '0.84rem' }}
              title="Finance Only: Issue official Tax Invoice"
            >
              <Plus size={16} />
              New Tax Invoice
            </button>
          )}
          <button 
            type="button" 
            onClick={handleRefresh} 
            className="btn btn-secondary flex items-center gap-2"
            disabled={loading || summaryLoading}
          >
            <RefreshCw size={16} className={(loading || summaryLoading) ? 'animate-spin' : ''} />
            Refresh
          </button>
        </div>
      </div>

      {/* KPI Cards */}
      <div className="waquotes-kpi-grid">
        <div className="waquotes-card">
          <div className="waquotes-card-icon" style={{ backgroundColor: '#eff6ff', color: '#2563eb' }}>
            <CreditCard size={24} />
          </div>
          <div>
            <div className="waquotes-card-label">Total Billed</div>
            <div className="waquotes-card-val">
              {summaryLoading ? '...' : formatINR(financials.totalBilled || 0)}
            </div>
            <div className="waquotes-card-sub">From issued invoices & proformas</div>
          </div>
        </div>

        <div className="waquotes-card">
          <div className="waquotes-card-icon" style={{ backgroundColor: '#fee2e2', color: '#dc2626' }}>
            <AlertCircle size={24} />
          </div>
          <div>
            <div className="waquotes-card-label">Outstanding Balance</div>
            <div className="waquotes-card-val text-red-600">
              {summaryLoading ? '...' : formatINR(financials.totalOutstanding ?? financials.totalUnpaid ?? 0)}
            </div>
            <div className="waquotes-card-sub">Pending customer payments</div>
          </div>
        </div>

        <div className="waquotes-card">
          <div className="waquotes-card-icon" style={{ backgroundColor: '#f0fdf4', color: '#16a34a' }}>
            <CheckCircle2 size={24} />
          </div>
          <div>
            <div className="waquotes-card-label">Total Paid</div>
            <div className="waquotes-card-val text-emerald-600">
              {summaryLoading ? '...' : formatINR(financials.totalPaid || 0)}
            </div>
            <div className="waquotes-card-sub">{financials.collectionRatePercent || 0}% collection rate</div>
          </div>
        </div>

        <div className="waquotes-card">
          <div className="waquotes-card-icon" style={{ backgroundColor: '#eff6ff', color: '#3b82f6' }}>
            <FileText size={24} />
          </div>
          <div>
            <div className="waquotes-card-label">Quotations</div>
            <div className="waquotes-card-val">
              {summaryLoading ? '...' : quotations.totalCount || 0}
            </div>
            <div className="waquotes-card-sub">Value: {formatINR(quotations.totalAmount || 0)}</div>
          </div>
        </div>

        <div className="waquotes-card">
          <div className="waquotes-card-icon" style={{ backgroundColor: '#faf5ff', color: '#9333ea' }}>
            <Receipt size={24} />
          </div>
          <div>
            <div className="waquotes-card-label">Proformas</div>
            <div className="waquotes-card-val">
              {summaryLoading ? '...' : proformas.total || 0}
            </div>
            <div className="waquotes-card-sub">Unpaid: {formatINR(proformas.unpaid?.amount || 0)}</div>
          </div>
        </div>
      </div>

      {/* Main Table Container */}
      <div className="waquotes-table-container">
        {/* Toolbar */}
        <div className="waquotes-toolbar">
          {/* Document Type Tabs */}
          <div className="waquotes-tabs">
            <button
              type="button"
              className={`waquotes-tab ${activeTab === 'all' ? 'active' : ''}`}
              onClick={() => setActiveTab('all')}
            >
              All Documents
            </button>
            <button
              type="button"
              className={`waquotes-tab ${activeTab === 'quotation' ? 'active' : ''}`}
              onClick={() => setActiveTab('quotation')}
            >
              Quotations
            </button>
            <button
              type="button"
              className={`waquotes-tab ${activeTab === 'drafts' ? 'active' : ''}`}
              onClick={() => setActiveTab('drafts')}
            >
              Drafts
            </button>
            <button
              type="button"
              className={`waquotes-tab ${activeTab === 'proforma' ? 'active' : ''}`}
              onClick={() => setActiveTab('proforma')}
            >
              Proformas
            </button>
            <button
              type="button"
              className={`waquotes-tab ${activeTab === 'invoice' ? 'active' : ''}`}
              onClick={() => setActiveTab('invoice')}
            >
              Tax Invoices
            </button>
            <button
              type="button"
              className={`waquotes-tab ${activeTab === 'po' ? 'active' : ''}`}
              onClick={() => setActiveTab('po')}
            >
              Purchase Orders
            </button>
          </div>

          {/* Search & Filter Controls */}
          <div className="waquotes-search-filters">
            <form onSubmit={handleSearchSubmit} className="waquotes-search-box" style={{ position: 'relative' }}>
              <Search size={16} />
              <input
                type="text"
                placeholder="Search number, customer, phone..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                style={{ paddingRight: searchQuery ? '28px' : '10px' }}
              />
              {searchQuery && (
                <button
                  type="button"
                  onClick={() => setSearchQuery('')}
                  style={{
                    position: 'absolute',
                    right: '8px',
                    top: '50%',
                    transform: 'translateY(-50%)',
                    background: 'none',
                    border: 'none',
                    cursor: 'pointer',
                    color: '#94a3b8',
                    padding: 0,
                    display: 'flex',
                    alignItems: 'center'
                  }}
                  title="Clear search"
                >
                  <X size={14} />
                </button>
              )}
            </form>

            <select
              className="waquotes-filter-select"
              value={paymentFilter}
              onChange={(e) => setPaymentFilter(e.target.value)}
            >
              <option value="all">All Payment Statuses</option>
              <option value="paid">Paid</option>
              <option value="unpaid">Unpaid</option>
              <option value="partial">Partial</option>
            </select>

            <select
              className="waquotes-filter-select"
              value={categoryFilter}
              onChange={(e) => setCategoryFilter(e.target.value)}
              title="Filter by product category"
            >
              <option value="all">All Categories</option>
              <option value="wahrms">WAHRMS Software</option>
              <option value="biometric">Biometric Hardware</option>
            </select>
          </div>
        </div>

        {/* Action Toast / Feedback Banner */}
        {actionToast && (
          <div style={{
            padding: '12px 24px',
            backgroundColor: actionToast.type === 'error' ? '#fef2f2' : '#f0fdf4',
            color: actionToast.type === 'error' ? '#b91c1c' : '#15803d',
            borderBottom: '1px solid #cbd5e1',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            fontSize: '0.86rem',
            fontWeight: 600
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              {actionToast.type === 'error' ? <AlertCircle size={16} /> : <CheckCircle2 size={16} />}
              <span>{actionToast.text}</span>
            </div>
            <button
              type="button"
              onClick={() => setActionToast(null)}
              style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'inherit' }}
            >
              <X size={16} />
            </button>
          </div>
        )}

        {/* Error Banner */}
        {error && (
          <div style={{ padding: '16px 24px', backgroundColor: '#fef2f2', color: '#b91c1c', borderBottom: '1px solid #fee2e2', display: 'flex', alignItems: 'center', gap: '10px' }}>
            <AlertCircle size={18} />
            <span>{error}</span>
          </div>
        )}

        {/* Table Content */}
        <div style={{ overflowX: 'auto' }}>
          <table className="waquotes-table">
            <thead>
              <tr>
                <th>Document #</th>
                <th>Type & Category</th>
                <th>Customer / Company</th>
                <th>Issue Date</th>
                <th>Due Date</th>
                <th>Total</th>
                <th>Balance</th>
                <th>Payment</th>
                <th style={{ textAlign: 'right' }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                Array.from({ length: 6 }).map((_, rowIndex) => (
                  <tr key={`skeleton-${rowIndex}`} className="waquotes-skeleton-row" aria-hidden="true">
                    {['32%', '58%', '70%', '46%', '46%', '38%', '38%', '52%', '64%'].map((width, colIndex) => (
                      <td key={`skeleton-${rowIndex}-${colIndex}`}>
                        <span className="waquotes-skeleton-bar" style={{ width }} />
                      </td>
                    ))}
                  </tr>
                ))
              ) : documents.length === 0 ? (
                <tr>
                  <td colSpan="9" style={{ padding: '36px 16px', background: '#f8fafc' }}>
                    <PingoEmptyState
                      pose="playful"
                      height={120}
                      title="No Billing Documents Found"
                      description={
                        searchQuery || activeTab !== 'all' || paymentFilter !== 'all' || categoryFilter !== 'all'
                          ? "No documents match your active search or filters."
                          : "Create your first professional Quotation or Proforma Invoice with Pingo!"
                      }
                      actionLabel="Create Quotation"
                      onAction={() => handleOpenNewDoc('quotation')}
                      actionIcon={Plus}
                      secondaryActionLabel={
                        searchQuery || activeTab !== 'all' || paymentFilter !== 'all' || categoryFilter !== 'all'
                          ? "Clear Filters"
                          : null
                      }
                      onSecondaryAction={() => {
                        setSearchQuery('');
                        setActiveTab('all');
                        setPaymentFilter('all');
                        setCategoryFilter('all');
                      }}
                    />
                  </td>
                </tr>
              ) : (
                documents.map((doc) => {
                  const docType = (doc.docType || 'quotation').toLowerCase();
                  const docStatus = (doc.status || 'issued').toLowerCase();
                  const paymentStatus = (doc.paymentStatus || 'unpaid').toLowerCase();
                  const customerName = doc.customer?.name || 'Walk-in / Unknown';
                  const companyName = doc.customer?.companyName || '';
                  const total = doc.financials?.grandTotal ?? doc.grandTotal ?? 0;
                  const balance = doc.financials?.balance ?? doc.balance ?? (paymentStatus === 'paid' ? 0 : total);
                  const isBiometric = (doc.productCategory || 'wahrms').toLowerCase() === 'biometric';
                  const isUpsellDoc = Boolean(doc.isUpsell || doc.is_upsell);
                  const parentQuotationNumber = doc.parentQuotationNumber || doc.parent_quotation_number || null;
                  const customerId = doc.customerId || doc.customer_id || null;
                  const rowKey = documentKey(doc) || String(doc.id || doc.number || '');
                  const historyOpen = expandedHistoryKey === rowKey;
                  const historyContext = customerId ? historyByCustomer[customerId] : null;
                  const historyDocs = historyContext?.history || historyContext?.documents || [];
                  const historyPayments = historyContext?.payments || [];
                  const historySummary = historyContext?.summary || null;
                  const currentDocNumericId = String(doc.rawId ?? documentKey(doc));

                  return (
                    <React.Fragment key={doc.id || doc.number}>
                    <tr>
                      <td>
                        <div className="waquotes-doc-number-row">
                          <strong style={{ color: '#0f172a' }}>{doc.number}</strong>
                          {customerId && (
                            <button
                              type="button"
                              className={`waquotes-history-toggle ${historyOpen ? 'active' : ''}`}
                              onClick={() => handleToggleHistory(doc)}
                              title={historyOpen ? 'Hide customer purchase history' : 'Show customer purchase history'}
                              aria-label="Toggle customer purchase history"
                              aria-expanded={historyOpen}
                            >
                              {historyOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                            </button>
                          )}
                        </div>
                        <span className={`waquotes-doc-status waquotes-doc-status-${docStatus}`}>
                          {docStatus}
                        </span>
                      </td>
                      <td>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', alignItems: 'flex-start' }}>
                          <span className={`waquotes-type-badge waquotes-type-${docType}`}>
                            {docType}
                          </span>
                          <span style={{
                            fontSize: '0.67rem',
                            fontWeight: 700,
                            textTransform: 'uppercase',
                            padding: '2px 6px',
                            borderRadius: '4px',
                            backgroundColor: isBiometric ? '#fef3c7' : '#e0f2fe',
                            color: isBiometric ? '#b45309' : '#0369a1',
                            letterSpacing: '0.03em'
                          }}>
                            {isBiometric ? 'Biometric' : 'WAHRMS'}
                          </span>
                          {doc.sourceQuotationNumber && (
                            <span style={{ fontSize: '0.69rem', color: '#0f766e', fontWeight: 600 }}>
                              From {doc.sourceQuotationNumber}
                            </span>
                          )}
                          {isUpsellDoc && (
                            <span
                              className="waquotes-upsell-badge"
                              title={`Additional purchase${parentQuotationNumber ? ` linked to ${parentQuotationNumber}` : ''}`}
                            >
                              <Sparkles size={10} /> Upsell
                              {(doc.upsellAddedLicences ?? doc.upsell_added_licences)
                                ? ` +${doc.upsellAddedLicences ?? doc.upsell_added_licences}`
                                : ''}
                            </span>
                          )}
                          {parentQuotationNumber && (
                            <span className="waquotes-parent-ref">
                              Parent: {parentQuotationNumber}
                            </span>
                          )}
                          {docType === 'proforma' && (
                            <span
                              style={{
                                fontSize: '0.66rem',
                                fontWeight: 700,
                                padding: '2px 6px',
                                borderRadius: '4px',
                                backgroundColor:
                                  doc.destinationSyncStatus === 'SYNCED'
                                    ? '#dcfce7'
                                    : doc.destinationSyncStatus === 'FAILED'
                                    ? '#fee2e2'
                                    : doc.destinationSyncStatus === 'NOT_APPLICABLE'
                                    ? '#f1f5f9'
                                    : '#eff6ff',
                                color:
                                  doc.destinationSyncStatus === 'SYNCED'
                                    ? '#15803d'
                                    : doc.destinationSyncStatus === 'FAILED'
                                    ? '#b91c1c'
                                    : doc.destinationSyncStatus === 'NOT_APPLICABLE'
                                    ? '#64748b'
                                    : '#1d4ed8',
                                cursor: doc.destinationSyncStatus === 'FAILED' ? 'pointer' : 'default',
                                border: `1px solid ${
                                  doc.destinationSyncStatus === 'SYNCED'
                                    ? '#bbf7d0'
                                    : doc.destinationSyncStatus === 'FAILED'
                                    ? '#fecaca'
                                    : '#e2e8f0'
                                }`,
                                marginTop: '2px'
                              }}
                              title={
                                doc.destinationSyncStatus === 'SYNCED'
                                  ? `Synced with Destination ERP (Doc ID: ${doc.externalProformaId || doc.externalClientId || 'OK'})`
                                  : doc.destinationSyncStatus === 'FAILED'
                                  ? `Sync Failed: ${doc.destinationSyncError || 'Click to retry'}`
                                  : doc.destinationSyncStatus === 'NOT_APPLICABLE'
                                  ? 'Biometric and mixed documents remain exclusively inside CRM (External Sync Not Applicable)'
                                  : 'Destination ERP Sync Pending'
                              }
                              onClick={() => {
                                if (doc.destinationSyncStatus === 'FAILED') {
                                  handleRetrySync(doc);
                                }
                              }}
                            >
                              {doc.destinationSyncStatus === 'SYNCED'
                                ? '✓ ERP Synced'
                                : doc.destinationSyncStatus === 'FAILED'
                                ? '✕ ERP Sync Failed'
                                : doc.destinationSyncStatus === 'NOT_APPLICABLE'
                                ? '— Internal CRM Only'
                                : '○ ERP Pending'}
                            </span>
                          )}
                        </div>
                      </td>
                      <td>
                        <div style={{ fontWeight: 600, color: '#1e293b' }}>{customerName}</div>
                        {companyName && (
                          <div style={{ fontSize: '0.76rem', color: '#64748b' }}>{companyName}</div>
                        )}
                        {doc.customer?.phone && (
                          <div style={{ fontSize: '0.72rem', color: '#94a3b8' }}>{doc.customer.phone}</div>
                        )}
                      </td>
                      <td>{formatDocDate(doc.issueDateFormatted, doc.issueDate)}</td>
                      <td>{formatDocDate(doc.dueDateFormatted, doc.dueDate)}</td>
                      <td>
                        <strong style={{ color: '#0f172a' }}>{formatINR(total)}</strong>
                      </td>
                      <td>
                        <span style={{ color: balance > 0 ? '#dc2626' : '#16a34a', fontWeight: 600 }}>
                          {formatINR(balance)}
                        </span>
                      </td>
                      <td>
                        <span className={`waquotes-payment-badge waquotes-payment-${paymentStatus}`}>
                          {paymentStatus}
                        </span>
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <div style={{ display: 'flex', gap: '6px', justifyContent: 'flex-end', alignItems: 'center' }}>
                          {/* Proforma ERP Retry Action */}
                          {docType === 'proforma' && doc.destinationSyncStatus === 'FAILED' && (
                            <button
                              type="button"
                              onClick={() => handleRetrySync(doc)}
                              className="btn btn-sm btn-outline flex items-center gap-1"
                              style={{ color: '#dc2626', borderColor: '#fca5a5', backgroundColor: '#fef2f2' }}
                              title={`Retry ERP synchronization: ${doc.destinationSyncError || 'Failed'}`}
                              disabled={retryingSyncId === doc.id}
                            >
                              <RefreshCw size={12} className={retryingSyncId === doc.id ? "animate-spin" : ""} />
                              Retry ERP
                            </button>
                          )}

                          {/* If Quotation is issued, allow instant one-click Proforma Invoice generation */}
                          {docType === 'quotation' && docStatus === 'issued' && (
                            <button
                              type="button"
                              onClick={() => handleGenerateProforma(doc)}
                              className="btn btn-sm btn-outline flex items-center gap-1"
                              style={{ color: '#0f766e', borderColor: '#99f6e4', backgroundColor: '#f0fdfa' }}
                              title="Convert this quotation to an independent Proforma Invoice"
                              disabled={convertingQuoteId === doc.id}
                            >
                              {convertingQuoteId === doc.id ? (
                                <RefreshCw size={13} className="animate-spin" />
                              ) : (
                                <ArrowUpRight size={13} />
                              )}
                              To Proforma
                            </button>
                          )}

                          {/* Tax Invoices: only Finance can Edit; Sales can View */}
                          {(docType !== 'invoice' || isFinance) ? (
                            <button
                              type="button"
                              onClick={() => handleEditDoc(doc)}
                              className="btn btn-sm btn-outline flex items-center gap-1"
                              style={{ color: '#2563eb', borderColor: '#bfdbfe', backgroundColor: '#eff6ff' }}
                              title={docType === 'invoice' ? "Edit Tax Invoice (Finance)" : "Edit Document"}
                              disabled={openingDocId === doc.id}
                            >
                              {openingDocId === doc.id ? (
                                <RefreshCw size={13} className="animate-spin" />
                              ) : (
                                <Pencil size={13} />
                              )}
                              Edit
                            </button>
                          ) : (
                            <button
                              type="button"
                              onClick={() => handleEditDoc(doc)}
                              className="btn btn-sm btn-outline flex items-center gap-1"
                              style={{ color: '#475569', borderColor: '#cbd5e1', backgroundColor: '#f8fafc' }}
                              title="View Tax Invoice (Read-Only)"
                              disabled={openingDocId === doc.id}
                            >
                              {openingDocId === doc.id ? (
                                <RefreshCw size={13} className="animate-spin" />
                              ) : (
                                <Eye size={13} />
                              )}
                              View
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => handleOpenDetails(doc)}
                            className="btn btn-sm btn-outline flex items-center gap-1"
                            title="View Document Details"
                            disabled={openingDocId === doc.id}
                          >
                            {openingDocId === doc.id ? (
                              <RefreshCw size={13} className="animate-spin" />
                            ) : (
                              <Eye size={13} />
                            )}
                            Details
                          </button>
                          <button
                            type="button"
                            onClick={() => handleOpenPdfPreview(doc)}
                            className="btn btn-sm btn-outline flex items-center gap-1"
                            style={{ color: '#0f766e', borderColor: '#99f6e4', backgroundColor: '#f0fdfa' }}
                            title="Preview PDF before downloading"
                            disabled={openingDocId === doc.id}
                          >
                            {openingDocId === doc.id ? (
                              <RefreshCw size={13} className="animate-spin" />
                            ) : (
                              <Eye size={13} />
                            )}
                            Preview PDF
                          </button>
                        </div>
                      </td>
                    </tr>
                    {historyOpen && (
                      <tr className="waquotes-history-row">
                        <td colSpan="9">
                          <div className="waquotes-history-panel">
                            <div className="waquotes-history-head">
                              <div>
                                <strong className="waquotes-history-title">
                                  <History size={15} /> Customer Purchase History
                                </strong>
                                <span className="waquotes-history-subtitle">
                                  {customerName}
                                  {companyName ? ` • ${companyName}` : ''}
                                  {customerId ? ` • Customer #${customerId}` : ''}
                                </span>
                              </div>
                              <span className="waquotes-history-count">
                                {historyDocs.length} transaction{historyDocs.length === 1 ? '' : 's'}
                              </span>
                            </div>

                            {historyLoadingId === customerId ? (
                              <div className="waquotes-history-empty">Loading purchase history...</div>
                            ) : historyError && !historyContext ? (
                              <div className="waquotes-history-error">{historyError}</div>
                            ) : historyContext ? (
                              <>
                                {historySummary && (
                                  <div className="waquotes-history-metrics">
                                    <div className="waquotes-history-metric">
                                      <span>Original Employees</span>
                                      <strong>{historySummary.originalEmployeeCount ?? 0}</strong>
                                    </div>
                                    <div className="waquotes-history-metric">
                                      <span>Additional Employees</span>
                                      <strong>{historySummary.additionalEmployeeCount ?? 0}</strong>
                                    </div>
                                    <div className="waquotes-history-metric">
                                      <span>Total Purchased</span>
                                      <strong>{historySummary.totalPurchasedEmployees ?? 0}</strong>
                                    </div>
                                    <div className="waquotes-history-metric">
                                      <span>Active Licences</span>
                                      <strong>{historySummary.activeEmployeeLicences ?? 0}</strong>
                                    </div>
                                    <div className="waquotes-history-metric">
                                      <span>Total Value</span>
                                      <strong>{formatINR(historySummary.totalPurchaseValue || 0)}</strong>
                                    </div>
                                    <div className="waquotes-history-metric">
                                      <span>Total Paid</span>
                                      <strong>{formatINR(historySummary.totalPaidAmount || 0)}</strong>
                                    </div>
                                    <div className="waquotes-history-metric waquotes-history-metric-due">
                                      <span>Outstanding</span>
                                      <strong>{formatINR(historySummary.outstandingBalance || 0)}</strong>
                                    </div>
                                  </div>
                                )}

                                {historyDocs.length === 0 ? (
                                  <div className="waquotes-history-empty">
                                    No previous billing transactions found for this customer.
                                  </div>
                                ) : (
                                  <div className="waquotes-history-table-wrap">
                                    <table className="waquotes-history-table">
                                      <thead>
                                        <tr>
                                          <th>Document #</th>
                                          <th>Type</th>
                                          <th>Date</th>
                                          <th style={{ textAlign: 'right' }}>Total</th>
                                          <th style={{ textAlign: 'right' }}>Paid</th>
                                          <th style={{ textAlign: 'right' }}>Balance</th>
                                          <th>Payment</th>
                                          <th>ERP Sync</th>
                                        </tr>
                                      </thead>
                                      <tbody>
                                        {historyDocs.map((entry) => {
                                          const entryId = String(entry.rawId ?? String(entry.id || '').replace('local_', ''));
                                          const entryType = (entry.docType || entry.doc_type || 'document').toLowerCase();
                                          const entryPayment = (entry.paymentStatus || entry.payment_status || 'unpaid').toLowerCase();
                                          const entryTotal = entry.financials?.grandTotal ?? entry.grandTotal ?? 0;
                                          const entryPaid = entry.amountPaid ?? entry.financials?.totalPaid ?? 0;
                                          const entryBalance = entry.balance ?? entry.financials?.balance ?? Math.max(0, entryTotal - entryPaid);
                                          const entryUpsell = Boolean(entry.isUpsell || entry.is_upsell);
                                          const entryParent = entry.parentQuotationNumber || entry.parent_quotation_number || null;
                                          const entryIsCurrent = Boolean(entryId) && entryId === currentDocNumericId;
                                          return (
                                            <tr key={entry.id || entry.number} className={entryIsCurrent ? 'is-current' : ''}>
                                              <td>
                                                <strong>{entry.number || entry.doc_number || '—'}</strong>
                                                {entryIsCurrent && <span className="waquotes-current-pill">This document</span>}
                                                {entryUpsell && <span className="waquotes-upsell-badge"><Sparkles size={10} /> Upsell</span>}
                                                {entryParent && <span className="waquotes-parent-ref">Parent: {entryParent}</span>}
                                              </td>
                                              <td style={{ textTransform: 'capitalize' }}>{entryType}</td>
                                              <td>{entry.issueDateFormatted || formatDocDate(null, entry.issueDate)}</td>
                                              <td style={{ textAlign: 'right' }}>{formatINR(entryTotal)}</td>
                                              <td style={{ textAlign: 'right', color: '#15803d' }}>{formatINR(entryPaid)}</td>
                                              <td style={{ textAlign: 'right', color: entryBalance > 0 ? '#b91c1c' : '#15803d' }}>
                                                {formatINR(entryBalance)}
                                              </td>
                                              <td>
                                                <span className={`waquotes-payment-badge waquotes-payment-${entryPayment}`}>
                                                  {entryPayment}
                                                </span>
                                              </td>
                                              <td>
                                                <span className="waquotes-history-sync">
                                                  {entry.destinationSyncStatus || '—'}
                                                </span>
                                              </td>
                                            </tr>
                                          );
                                        })}
                                      </tbody>
                                    </table>
                                  </div>
                                )}

                                {historyPayments.length > 0 && (
                                  <div className="waquotes-history-payments">
                                    <div className="waquotes-history-payments-title">Payment History</div>
                                    <div className="waquotes-history-payment-list">
                                      {historyPayments.map((payment) => (
                                        <div key={payment.id} className="waquotes-history-payment-row">
                                          <span>{payment.paymentNumber || `Payment #${payment.id}`}</span>
                                          <span>{payment.method || payment.payment_method || payment.type || '—'}</span>
                                          <span>{payment.paymentDate ? formatDocDate(null, payment.paymentDate) : '—'}</span>
                                          <strong>{formatINR(payment.amount || 0)}</strong>
                                          <span style={{ textTransform: 'capitalize' }}>{payment.status || '—'}</span>
                                        </div>
                                      ))}
                                    </div>
                                  </div>
                                )}
                              </>
                            ) : (
                              <div className="waquotes-history-empty">
                                Expand to load customer transactions.
                              </div>
                            )}
                          </div>
                        </td>
                      </tr>
                    )}
                    </React.Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Document Detail Modal */}
      {selectedDoc && (
        <div className="waquotes-modal-overlay" onClick={() => setSelectedDoc(null)}>
          <div className="waquotes-modal" onClick={(e) => e.stopPropagation()}>
            <div className="waquotes-modal-header">
              <div>
                <h3 style={{ margin: 0, fontSize: '1.25rem', fontWeight: 800, color: '#0f172a', display: 'flex', alignItems: 'center', gap: '10px' }}>
                  {selectedDoc.number}
                  <span className={`waquotes-type-badge waquotes-type-${(selectedDoc.docType || 'quotation').toLowerCase()}`}>
                    {selectedDoc.docType}
                  </span>
                </h3>
                <span style={{ fontSize: '0.8rem', color: '#64748b' }}>
                  Issued on {formatDocDate(selectedDoc.issueDateFormatted, selectedDoc.issueDate)}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setSelectedDoc(null)}
                style={{ background: 'none', border: 'none', cursor: 'pointer', color: '#94a3b8' }}
              >
                <X size={20} />
              </button>
            </div>

            <div className="waquotes-modal-body">
              {/* Customer and Meta Details Grid */}
              <div className="waquotes-detail-grid">
                <div className="waquotes-detail-item">
                  <label>Customer Name</label>
                  <strong>{selectedDoc.customer?.name || 'Walk-in'}</strong>
                </div>
                {selectedDoc.customer?.companyName && (
                  <div className="waquotes-detail-item">
                    <label>Company</label>
                    <strong>{selectedDoc.customer.companyName}</strong>
                  </div>
                )}
                {selectedDoc.customer?.phone && (
                  <div className="waquotes-detail-item">
                    <label>Phone</label>
                    <strong>{selectedDoc.customer.phone}</strong>
                  </div>
                )}
                {selectedDoc.customer?.email && (
                  <div className="waquotes-detail-item">
                    <label>Email</label>
                    <strong>{selectedDoc.customer.email}</strong>
                  </div>
                )}
                <div className="waquotes-detail-item">
                  <label>Payment Status</label>
                  <span className={`waquotes-payment-badge waquotes-payment-${(selectedDoc.paymentStatus || 'unpaid').toLowerCase()}`}>
                    {selectedDoc.paymentStatus || 'unpaid'}
                  </span>
                </div>
                <div className="waquotes-detail-item">
                  <label>Due Date</label>
                  <strong>{formatDocDate(selectedDoc.dueDateFormatted, selectedDoc.dueDate)}</strong>
                </div>
                <div className="waquotes-detail-item">
                  <label>Product Category</label>
                  <strong style={{ textTransform: 'uppercase', color: (selectedDoc.productCategory || 'wahrms').toLowerCase() === 'biometric' ? '#b45309' : '#0369a1' }}>
                    {(selectedDoc.productCategory || 'wahrms').toLowerCase() === 'biometric' ? 'Biometric Hardware' : 'WAHRMS Software'}
                  </strong>
                </div>
                {selectedDoc.sourceQuotationNumber && (
                  <div className="waquotes-detail-item">
                    <label>Source Quotation</label>
                    <strong style={{ color: '#0f766e' }}>{selectedDoc.sourceQuotationNumber}</strong>
                  </div>
                )}
                {(selectedDoc.isUpsell || selectedDoc.is_upsell) && (
                  <div className="waquotes-detail-item">
                    <label>Purchase Type</label>
                    <strong style={{ color: '#be123c' }}>Additional Purchase (Upsell)</strong>
                  </div>
                )}
                {(selectedDoc.parentQuotationNumber || selectedDoc.parent_quotation_number) && (
                  <div className="waquotes-detail-item">
                    <label>Original Purchase</label>
                    <strong style={{ color: '#0f766e' }}>
                      {selectedDoc.parentQuotationNumber || selectedDoc.parent_quotation_number}
                    </strong>
                  </div>
                )}
                {selectedDoc.upsellOriginalLicences != null && (
                  <div className="waquotes-detail-item">
                    <label>Original Employees</label>
                    <strong>{selectedDoc.upsellOriginalLicences}</strong>
                  </div>
                )}
                {selectedDoc.upsellAddedLicences != null && (
                  <div className="waquotes-detail-item">
                    <label>Additional Employees</label>
                    <strong>{selectedDoc.upsellAddedLicences}</strong>
                  </div>
                )}
              </div>

              {/* Linked CRM lead */}
              <div className={`waquotes-lead-link-card${selectedDoc.lead ? ' is-linked' : ''}`}>
                <div className="waquotes-lead-link-head">
                  <span className="waquotes-lead-link-title">
                    <Link2 size={15} />
                    CRM Lead
                  </span>
                  {selectedDoc.lead ? (
                    <span className="waquotes-lead-linked-badge">Linked</span>
                  ) : (
                    <span className="waquotes-lead-unlinked-badge">Not linked</span>
                  )}
                </div>

                {selectedDoc.lead ? (
                  <div className="waquotes-lead-link-body">
                    <div className="waquotes-lead-identity">
                      <span className="waquotes-lead-avatar" aria-hidden="true">
                        {(selectedDoc.lead.name || '?').trim().charAt(0).toUpperCase()}
                      </span>
                      <div>
                        <strong>{selectedDoc.lead.name || 'Unnamed Lead'}</strong>
                        <span>Lead #{selectedDoc.lead.id}</span>
                      </div>
                    </div>
                    <div className="waquotes-lead-meta">
                      {selectedDoc.lead.company && (
                        <div><Building2 size={13} /><span>{selectedDoc.lead.company}</span></div>
                      )}
                      {selectedDoc.lead.phone && (
                        <div><Phone size={13} /><span>{selectedDoc.lead.phone}</span></div>
                      )}
                      {selectedDoc.lead.email && (
                        <div><Mail size={13} /><span>{selectedDoc.lead.email}</span></div>
                      )}
                    </div>
                    <button
                      type="button"
                      className="btn btn-sm waquotes-open-lead-btn"
                      onClick={() => navigate(`/leads?openLeadId=${selectedDoc.lead.id}`)}
                    >
                      <ExternalLink size={13} />
                      Open Lead
                    </button>
                  </div>
                ) : (
                  <div className="waquotes-lead-link-empty">
                    <span>
                      {canLinkSelectedDoc
                        ? 'This quotation is not linked to a CRM lead. Link it to keep the lead timeline and contact details in sync.'
                        : 'This quotation is not linked to a CRM lead.'}
                    </span>
                    {canLinkSelectedDoc && (
                      <button
                        type="button"
                        className="btn btn-sm waquotes-link-lead-btn"
                        onClick={() => setShowLinkLeadModal(true)}
                      >
                        <Link2 size={14} />
                        Link to Lead
                      </button>
                    )}
                  </div>
                )}
              </div>

              {/* Destination ERP Integration Card for Proformas */}
              {(selectedDoc.docType || selectedDoc.doc_type || '').toLowerCase() === 'proforma' && (
                <div style={{
                  marginBottom: '20px',
                  padding: '14px 18px',
                  backgroundColor: selectedDoc.destinationSyncStatus === 'SYNCED' ? '#f0fdf4' : (selectedDoc.destinationSyncStatus === 'FAILED' ? '#fef2f2' : '#f8fafc'),
                  border: `1px solid ${selectedDoc.destinationSyncStatus === 'SYNCED' ? '#bbf7d0' : (selectedDoc.destinationSyncStatus === 'FAILED' ? '#fecaca' : '#e2e8f0')}`,
                  borderRadius: '10px'
                }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px', flexWrap: 'wrap', gap: '8px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <span style={{ fontSize: '0.86rem', fontWeight: 700, color: '#1e293b' }}>Destination ERP Synchronization</span>
                      <span style={{
                        fontSize: '0.70rem',
                        fontWeight: 700,
                        textTransform: 'uppercase',
                        padding: '2px 8px',
                        borderRadius: '4px',
                        backgroundColor: selectedDoc.destinationSyncStatus === 'SYNCED' ? '#dcfce7' : (selectedDoc.destinationSyncStatus === 'FAILED' ? '#fee2e2' : '#f1f5f9'),
                        color: selectedDoc.destinationSyncStatus === 'SYNCED' ? '#15803d' : (selectedDoc.destinationSyncStatus === 'FAILED' ? '#b91c1c' : '#475569')
                      }}>
                        {selectedDoc.destinationSyncStatus || 'PENDING'}
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleRetrySync(selectedDoc)}
                      disabled={retryingSyncId === (selectedDoc.id || selectedDoc.docId)}
                      className="btn btn-sm btn-outline flex items-center gap-1.5"
                      style={{
                        fontSize: '0.78rem',
                        padding: '5px 12px',
                        backgroundColor: '#ffffff',
                        borderColor: selectedDoc.destinationSyncStatus === 'FAILED' ? '#f87171' : '#cbd5e1',
                        color: selectedDoc.destinationSyncStatus === 'FAILED' ? '#dc2626' : '#1e293b',
                        borderRadius: '6px'
                      }}
                      title="Trigger server-to-server synchronization with destination ERP"
                    >
                      <RefreshCw size={13} className={retryingSyncId === (selectedDoc.id || selectedDoc.docId) ? 'animate-spin' : ''} />
                      {selectedDoc.destinationSyncStatus === 'SYNCED' ? 'Force Re-sync to ERP' : 'Retry ERP Sync'}
                    </button>
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))', gap: '10px', fontSize: '0.78rem', color: '#475569' }}>
                    <div>
                      <span style={{ color: '#64748b', display: 'block', fontSize: '0.72rem' }}>External Client ID</span>
                      <strong style={{ color: '#0f172a' }}>{selectedDoc.externalClientId || 'Not mapped yet'}</strong>
                    </div>
                    <div>
                      <span style={{ color: '#64748b', display: 'block', fontSize: '0.72rem' }}>External Proforma ID</span>
                      <strong style={{ color: '#0f172a' }}>{selectedDoc.externalProformaId || 'Not mapped yet'}</strong>
                    </div>
                    <div>
                      <span style={{ color: '#64748b', display: 'block', fontSize: '0.72rem' }}>Sync Attempts</span>
                      <strong style={{ color: '#0f172a' }}>{selectedDoc.destinationSyncAttempts || 0}</strong>
                    </div>
                    {selectedDoc.destinationSyncedAt && (
                      <div>
                        <span style={{ color: '#64748b', display: 'block', fontSize: '0.72rem' }}>Last Synced Timestamp</span>
                        <strong style={{ color: '#0f172a' }}>{formatDocDate(null, selectedDoc.destinationSyncedAt)}</strong>
                      </div>
                    )}
                  </div>
                  {selectedDoc.destinationSyncError && (
                    <div style={{
                      marginTop: '10px',
                      fontSize: '0.76rem',
                      color: '#b91c1c',
                      backgroundColor: '#fff5f5',
                      padding: '8px 12px',
                      borderRadius: '6px',
                      border: '1px solid #fee2e2',
                      wordBreak: 'break-word'
                    }}>
                      <strong>Error: </strong> {selectedDoc.destinationSyncError}
                    </div>
                  )}
                </div>
              )}

              {/* Line Items Table */}
              <h4 style={{ fontSize: '0.92rem', fontWeight: 700, color: '#334155', marginBottom: '12px' }}>
                Line Items
              </h4>
              <table className="waquotes-items-table">
                <thead>
                  <tr>
                    <th>Item Description</th>
                    <th style={{ textAlign: 'center' }}>Qty</th>
                    <th style={{ textAlign: 'right' }}>Rate</th>
                    <th style={{ textAlign: 'right' }}>Total</th>
                  </tr>
                </thead>
                <tbody>
                  {(selectedDoc.lineItemsSummary || selectedDoc.items || selectedDoc.lineItems || []).map((item, idx) => {
                    const descLines = splitDescriptionIntoLines(item.description || item.name || 'Custom Item');
                    const mainTitle = descLines[0] || 'Custom Item';
                    const subDetails = descLines.slice(1);
                    return (
                      <tr key={idx}>
                        <td>
                          <div style={{ fontWeight: 700, color: '#0f172a', lineHeight: '1.4' }}>
                            {mainTitle}
                          </div>
                          {subDetails.length > 0 && (
                            <div style={{ marginTop: '3px', display: 'flex', flexDirection: 'column', gap: '2px' }}>
                              {subDetails.map((sub, sIdx) => (
                                <div key={sIdx} style={{ fontSize: '0.80rem', color: '#475569', lineHeight: '1.3' }}>
                                  {sub}
                                </div>
                              ))}
                            </div>
                          )}
                          {item.notes && <div style={{ fontSize: '0.74rem', color: '#64748b', marginTop: '4px' }}>{item.notes}</div>}
                        </td>
                        <td style={{ textAlign: 'center' }}>{item.qty ?? item.quantity ?? 1}</td>
                        <td style={{ textAlign: 'right' }}>{formatINR(item.rate ?? 0)}</td>
                        <td style={{ textAlign: 'right', fontWeight: 600 }}>
                          {formatINR(item.total ?? ((item.qty || 1) * (item.rate || 0)))}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>

              {/* Totals Summary */}
              <div className="waquotes-totals-box">
                <div className="waquotes-total-row">
                  <span>Subtotal:</span>
                  <span>{formatINR(selectedDoc.financials?.subtotal ?? selectedDoc.subtotal ?? selectedDoc.financials?.grandTotal ?? selectedDoc.grandTotal ?? 0)}</span>
                </div>
                {((selectedDoc.financials?.taxAmount ?? selectedDoc.taxTotal ?? 0) > 0) && (
                  <div className="waquotes-total-row">
                    <span>Tax / GST:</span>
                    <span>{formatINR(selectedDoc.financials?.taxAmount ?? selectedDoc.taxTotal ?? 0)}</span>
                  </div>
                )}
                <div className="waquotes-total-row">
                  <span>Paid:</span>
                  <span style={{ color: '#16a34a' }}>{formatINR(selectedDoc.financials?.totalPaid ?? selectedDoc.amountPaid ?? 0)}</span>
                </div>
                <div className="waquotes-total-row">
                  <span>Balance Due:</span>
                  <span style={{ color: '#dc2626', fontWeight: 600 }}>
                    {formatINR(selectedDoc.financials?.balance ?? selectedDoc.balance ?? ((selectedDoc.paymentStatus || '').toLowerCase() === 'paid' ? 0 : (selectedDoc.financials?.grandTotal ?? selectedDoc.grandTotal ?? 0)))}
                  </span>
                </div>
                <div className="waquotes-total-row grand-total">
                  <span>Grand Total:</span>
                  <span>{formatINR(selectedDoc.financials?.grandTotal ?? selectedDoc.grandTotal ?? 0)}</span>
                </div>
              </div>
            </div>

            <div className="waquotes-modal-footer">
              <button
                type="button"
                onClick={() => {
                  const docToEdit = selectedDoc;
                  setSelectedDoc(null);
                  handleEditDoc(docToEdit);
                }}
                className="btn btn-outline flex items-center gap-1.5"
                style={{ color: '#2563eb', borderColor: '#bfdbfe', backgroundColor: '#eff6ff' }}
              >
                <Pencil size={15} />
                Edit Document
              </button>
              <button
                type="button"
                onClick={() => handleOpenPdfPreview(selectedDoc)}
                className="btn btn-primary flex items-center gap-2"
                style={{
                  backgroundColor: '#0f766e',
                  borderColor: '#0f766e'
                }}
              >
                <Eye size={16} />
                Preview & Download
              </button>
              <button
                type="button"
                onClick={() => setSelectedDoc(null)}
                className="btn btn-secondary"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Link Existing Quotation to CRM Lead */}
      {showLinkLeadModal && selectedDoc && (
        <Suspense fallback={null}>
          <LinkQuotationToLeadModal
            document={selectedDoc}
            onClose={() => setShowLinkLeadModal(false)}
            onLinked={handleQuotationLinked}
          />
        </Suspense>
      )}

      {/* Lead Context Loading Spinner Overlay */}
      {leadContextLoading && (
        <div className="waquotes-modal-overlay" style={{ zIndex: 1060 }}>
          <div style={{
            background: '#ffffff',
            padding: '24px 32px',
            borderRadius: 12,
            boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.1), 0 10px 10px -5px rgba(0, 0, 0, 0.04)',
            display: 'flex',
            alignItems: 'center',
            gap: 14
          }}>
            <RefreshCw size={22} className="spinning" style={{ color: '#0f766e' }} />
            <div>
              <div style={{ fontWeight: 600, color: '#0f172a', fontSize: 15 }}>Loading Client Details...</div>
              <div style={{ fontSize: 13, color: '#64748b' }}>Fetching authoritative lead and billing context</div>
            </div>
          </div>
        </div>
      )}

      {/* Duplicate Quotation Prevention Modal */}
      {duplicatePromptData && (
        <div className="waquotes-modal-overlay" style={{ zIndex: 1050 }}>
          <div className="waquotes-modal-container" style={{ maxWidth: 540, padding: 0, overflow: 'hidden' }}>
            <div className="waquotes-modal-header" style={{ borderBottom: '1px solid #e2e8f0', padding: '18px 24px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                <div style={{
                  width: 38,
                  height: 38,
                  borderRadius: '50%',
                  backgroundColor: '#fef3c7',
                  color: '#d97706',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  flexShrink: 0
                }}>
                  <AlertCircle size={22} />
                </div>
                <div>
                  <h3 style={{ margin: 0, fontSize: 17, fontWeight: 700, color: '#0f172a' }}>
                    Existing Quotation Found
                  </h3>
                  <p style={{ margin: 0, fontSize: 13, color: '#64748b' }}>
                    A quotation already exists for this lead
                  </p>
                </div>
              </div>
              <button
                type="button"
                className="waquotes-modal-close-btn"
                onClick={handleCancelDuplicatePrompt}
                title="Cancel and close"
              >
                <X size={20} />
              </button>
            </div>

            <div style={{ padding: '20px 24px' }}>
              <p style={{ fontSize: 14, color: '#334155', lineHeight: 1.5, margin: '0 0 16px 0' }}>
                A quotation has already been generated for{' '}
                <strong>{duplicatePromptData.client?.companyName || duplicatePromptData.client?.customerName || 'this client'}</strong>
                {duplicatePromptData.client?.leadId ? ` (Lead #${duplicatePromptData.client.leadId})` : ''}.
                To avoid accidental duplicates, please choose how you would like to proceed:
              </p>

              {/* Summary of Existing Quote */}
              <div style={{
                background: '#f8fafc',
                border: '1px solid #e2e8f0',
                borderRadius: 8,
                padding: '14px 16px',
                marginBottom: 20
              }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                  <span style={{ fontSize: 14, fontWeight: 700, color: '#0f172a' }}>
                    {duplicatePromptData.latestQuote?.number || duplicatePromptData.latestQuote?.doc_number || 'Quotation'}
                  </span>
                  <span style={{
                    fontSize: 11,
                    fontWeight: 700,
                    textTransform: 'uppercase',
                    padding: '2px 8px',
                    borderRadius: 12,
                    backgroundColor: '#dbeafe',
                    color: '#1d4ed8'
                  }}>
                    {duplicatePromptData.latestQuote?.status || 'Active'}
                  </span>
                </div>
                <div style={{ fontSize: 12, color: '#64748b', display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <div>
                    <strong>Category:</strong> {duplicatePromptData.latestQuote?.productCategory ? String(duplicatePromptData.latestQuote.productCategory).toUpperCase() : 'WAHRMS'}
                  </div>
                  {duplicatePromptData.latestQuote?.financials?.grandTotal !== undefined && (
                    <div>
                      <strong>Total:</strong> {formatINR(duplicatePromptData.latestQuote.financials.grandTotal)}
                    </div>
                  )}
                  {duplicatePromptData.latestQuote?.date && (
                    <div>
                      <strong>Date:</strong> {formatDateDDMMYYYY(duplicatePromptData.latestQuote.date)}
                    </div>
                  )}
                </div>
              </div>

              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                <button
                  type="button"
                  onClick={() => handleOpenExistingQuote(duplicatePromptData.latestQuote)}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    gap: 8,
                    width: '100%',
                    padding: '11px 16px',
                    backgroundColor: '#0f766e',
                    color: '#ffffff',
                    border: 'none',
                    borderRadius: 6,
                    fontWeight: 600,
                    fontSize: 14,
                    cursor: 'pointer'
                  }}
                >
                  <FileText size={16} />
                  Open Existing Quotation (Recommended)
                </button>

                <button
                  type="button"
                  onClick={handleProceedWithNewQuote}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    gap: 8,
                    width: '100%',
                    padding: '11px 16px',
                    backgroundColor: '#ffffff',
                    color: '#334155',
                    border: '1px solid #cbd5e1',
                    borderRadius: 6,
                    fontWeight: 600,
                    fontSize: 14,
                    cursor: 'pointer'
                  }}
                >
                  <Plus size={16} />
                  Create Another Quotation Intentionally
                </button>

                <button
                  type="button"
                  onClick={handleCancelDuplicatePrompt}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    width: '100%',
                    padding: '9px 16px',
                    backgroundColor: 'transparent',
                    color: '#64748b',
                    border: 'none',
                    fontWeight: 500,
                    fontSize: 13,
                    cursor: 'pointer'
                  }}
                >
                  Cancel & Preserve Lead
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Native Billing & Quotation Studio Modal (loaded on first use: pdfmake is heavy) */}
      {showQuoteModal && (
        <Suspense fallback={null}>
          <QuotationModal
            isOpen={showQuoteModal}
            onClose={() => {
              setShowQuoteModal(false);
              if (location.search) navigate('/waquotes', { replace: true });
            }}
            initialData={modalInitialData}
            onSuccess={handleDocSuccess}
          />
        </Suspense>
      )}

      {/* PDF Interactive Preview & Download Modal */}
      {showPdfPreviewModal && previewPdfDoc && (
        <Suspense fallback={null}>
          <DocumentPdfPreviewModal
            isOpen={showPdfPreviewModal}
            onClose={() => {
              setShowPdfPreviewModal(false);
              setPreviewPdfDoc(null);
            }}
            docData={previewPdfDoc}
          />
        </Suspense>
      )}
    </div>
  );
};

export default WAQuotesPage;
