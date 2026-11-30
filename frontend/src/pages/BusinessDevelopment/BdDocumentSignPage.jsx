import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  FileSignature,
  FileText,
  Upload,
  Send,
  PenLine,
  XCircle,
  Download,
  Eye,
  Plus,
  Search,
  RefreshCw,
  X,
  Clock,
  User as UserIcon,
  Building2,
  Phone,
  Mail,
  CheckCircle2,
  AlertCircle,
} from 'lucide-react';
import API from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import { formatLocalDateTime } from '../../utils/dateUtils';
import './BdDocumentSignPage.css';

const STATUS_META = {
  PENDING: { label: 'Pending', className: 'bd-doc-badge--pending' },
  SENT: { label: 'Sent for Signature', className: 'bd-doc-badge--sent' },
  SIGNED: { label: 'Signed', className: 'bd-doc-badge--signed' },
  REJECTED: { label: 'Rejected', className: 'bd-doc-badge--rejected' },
};

const STATUS_FILTERS = [
  { value: '', label: 'All statuses' },
  { value: 'PENDING', label: 'Pending' },
  { value: 'SENT', label: 'Sent for Signature' },
  { value: 'SIGNED', label: 'Signed' },
  { value: 'REJECTED', label: 'Rejected' },
];

const emptyDocumentForm = {
  title: '',
  document_type: '',
  customer_name: '',
  company_name: '',
  phone: '',
  email: '',
  notes: '',
  assigned_employee_id: '',
};

const errorDetail = (err, fallback) =>
  err?.response?.data?.detail || err?.message || fallback;

const StatusBadge = ({ status }) => {
  const meta = STATUS_META[status] || { label: status, className: '' };
  return <span className={`bd-doc-badge ${meta.className}`}>{meta.label}</span>;
};

/* -------------------------------------------------------------------------- */
/* Signature pad                                                              */
/* -------------------------------------------------------------------------- */
const SignaturePad = ({ onChange }) => {
  const canvasRef = useRef(null);
  const drawingRef = useRef(false);
  const lastPointRef = useRef(null);

  const positionOf = (event) => {
    const canvas = canvasRef.current;
    const rect = canvas.getBoundingClientRect();
    const source = event.touches ? event.touches[0] : event;
    return {
      x: ((source.clientX - rect.left) / rect.width) * canvas.width,
      y: ((source.clientY - rect.top) / rect.height) * canvas.height,
    };
  };

  const start = (event) => {
    event.preventDefault();
    drawingRef.current = true;
    lastPointRef.current = positionOf(event);
  };

  const move = (event) => {
    if (!drawingRef.current) return;
    event.preventDefault();
    const canvas = canvasRef.current;
    const ctx = canvas.getContext('2d');
    const point = positionOf(event);
    ctx.strokeStyle = '#0f172a';
    ctx.lineWidth = 2.4;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.beginPath();
    ctx.moveTo(lastPointRef.current.x, lastPointRef.current.y);
    ctx.lineTo(point.x, point.y);
    ctx.stroke();
    lastPointRef.current = point;
  };

  const end = (event) => {
    if (!drawingRef.current) return;
    event.preventDefault();
    drawingRef.current = false;
    onChange?.(canvasRef.current.toDataURL('image/png'));
  };

  const clear = () => {
    const canvas = canvasRef.current;
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    onChange?.(null);
  };

  return (
    <div className="bd-doc-signature">
      <canvas
        ref={canvasRef}
        width={560}
        height={180}
        className="bd-doc-signature-canvas"
        onMouseDown={start}
        onMouseMove={move}
        onMouseUp={end}
        onMouseLeave={end}
        onTouchStart={start}
        onTouchMove={move}
        onTouchEnd={end}
      />
      <button type="button" className="bd-doc-btn bd-doc-btn--ghost" onClick={clear}>
        <X size={14} /> Clear signature
      </button>
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Main page                                                                  */
/* -------------------------------------------------------------------------- */
const BdDocumentSignPage = () => {
  const { user } = useAuth();
  const isAdmin =
    (user?.role || '').toUpperCase() === 'ADMIN' || Boolean(user?.bd_special_admin);

  const [documents, setDocuments] = useState([]);
  const [summary, setSummary] = useState(null);
  const [employees, setEmployees] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [busy, setBusy] = useState(false);

  const [statusFilter, setStatusFilter] = useState('');
  const [assigneeFilter, setAssigneeFilter] = useState('');
  const [search, setSearch] = useState('');

  const [activeDocument, setActiveDocument] = useState(null);
  const [history, setHistory] = useState([]);
  const [actionError, setActionError] = useState('');
  const [actionNotice, setActionNotice] = useState('');

  const [showCreate, setShowCreate] = useState(false);
  const [createForm, setCreateForm] = useState(emptyDocumentForm);
  const [createError, setCreateError] = useState('');

  const [signatureData, setSignatureData] = useState(null);
  const [signedByName, setSignedByName] = useState('');
  const [signedFile, setSignedFile] = useState(null);
  const [rejectReason, setRejectReason] = useState('');
  const [showReject, setShowReject] = useState(false);

  const loadDocuments = useCallback(async () => {
    setLoading(true);
    setLoadError('');
    try {
      const params = {};
      if (statusFilter) params.status = statusFilter;
      if (isAdmin && assigneeFilter) params.assigned_employee_id = assigneeFilter;
      if (search.trim()) params.search = search.trim();
      const res = await API.get('/bd/documents', { params });
      setDocuments(res.data || []);
    } catch (err) {
      setLoadError(errorDetail(err, 'Could not load your documents.'));
    } finally {
      setLoading(false);
    }
  }, [statusFilter, assigneeFilter, search, isAdmin]);

  const loadSummary = useCallback(async () => {
    try {
      const res = await API.get('/bd/documents/summary');
      setSummary(res.data || null);
    } catch (err) {
      setSummary(null);
    }
  }, []);

  const loadEmployees = useCallback(async () => {
    if (!isAdmin) return;
    try {
      const res = await API.get('/bd/documents/employees');
      setEmployees(res.data || []);
    } catch (err) {
      setEmployees([]);
    }
  }, [isAdmin]);

  useEffect(() => {
    loadDocuments();
    loadSummary();
    loadEmployees();
  }, [loadDocuments, loadSummary, loadEmployees]);

  const counts = useMemo(
    () => ({
      total: summary?.total ?? documents.length,
      pending: summary?.pending ?? 0,
      sent: summary?.sent ?? 0,
      signed: summary?.signed ?? 0,
      rejected: summary?.rejected ?? 0,
    }),
    [summary, documents.length],
  );

  const refreshAll = async () => {
    await Promise.all([loadDocuments(), loadSummary()]);
  };

  const openDocument = async (doc) => {
    setActionError('');
    setActionNotice('');
    setShowReject(false);
    setRejectReason('');
    setSignatureData(null);
    setSignedByName('');
    setSignedFile(null);
    try {
      const res = await API.get(`/bd/documents/${doc.id}`);
      setActiveDocument(res.data);
      setHistory(res.data.history || []);
    } catch (err) {
      setActiveDocument(doc);
      setHistory([]);
      setActionError(errorDetail(err, 'Could not open the document.'));
    }
  };

  const closeDocument = () => {
    setActiveDocument(null);
    setHistory([]);
    setShowReject(false);
    setSignatureData(null);
    setSignedFile(null);
  };

  const runAction = async (request, successMessage) => {
    setBusy(true);
    setActionError('');
    setActionNotice('');
    try {
      const res = await request();
      if (res?.data) {
        setActiveDocument(res.data);
        if (res.data.history) setHistory(res.data.history);
      }
      setActionNotice(successMessage);
      await refreshAll();
      if (activeDocument?.id) {
        const detail = await API.get(`/bd/documents/${activeDocument.id}`);
        setActiveDocument(detail.data);
        setHistory(detail.data.history || []);
      }
    } catch (err) {
      setActionError(errorDetail(err, 'The action could not be completed.'));
    } finally {
      setBusy(false);
    }
  };

  const handleSend = () =>
    runAction(() => API.post(`/bd/documents/${activeDocument.id}/send`), 'Document sent for signature.');

  const handleSign = () => {
    if (!signatureData && !signedFile && !activeDocument?.signed_file_url) {
      setActionError('Draw a signature or attach a signed document before signing.');
      return;
    }
    runAction(async () => {
      if (signedFile) {
        const formData = new FormData();
        formData.append('kind', 'signed');
        formData.append('file', signedFile);
        return API.post(`/bd/documents/${activeDocument.id}/upload`, formData, {
          headers: { 'Content-Type': 'multipart/form-data' },
        });
      }
      return API.post(`/bd/documents/${activeDocument.id}/sign`, {
        signature_data: signatureData,
        signed_by_name: signedByName || activeDocument?.customer_name || '',
      });
    }, 'Document signed.');
  };

  const handleReject = () =>
    runAction(
      () => API.post(`/bd/documents/${activeDocument.id}/reject`, { reason: rejectReason }),
      'Document rejected.',
    );

  const handleUploadSource = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    setBusy(true);
    setActionError('');
    setActionNotice('');
    try {
      const formData = new FormData();
      formData.append('kind', 'source');
      formData.append('file', file);
      await API.post(`/bd/documents/${activeDocument.id}/upload`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      setActionNotice('Source document uploaded.');
      await refreshAll();
      const detail = await API.get(`/bd/documents/${activeDocument.id}`);
      setActiveDocument(detail.data);
      setHistory(detail.data.history || []);
    } catch (err) {
      setActionError(errorDetail(err, 'The upload failed.'));
    } finally {
      setBusy(false);
    }
  };

  const handleCreate = async (event) => {
    event.preventDefault();
    if (!createForm.title.trim()) {
      setCreateError('A document title is required.');
      return;
    }
    if (!createForm.assigned_employee_id) {
      setCreateError('Select a BD employee to assign this document to.');
      return;
    }
    setBusy(true);
    setCreateError('');
    try {
      await API.post('/bd/documents', {
        ...createForm,
        assigned_employee_id: Number(createForm.assigned_employee_id),
      });
      setShowCreate(false);
      setCreateForm(emptyDocumentForm);
      await refreshAll();
    } catch (err) {
      setCreateError(errorDetail(err, 'Could not assign the document.'));
    } finally {
      setBusy(false);
    }
  };

  const canActOn = (doc) =>
    Boolean(doc) && (isAdmin || doc.assigned_user_id === user?.id);

  return (
    <div className="page-container bd-doc-page">
      <div className="bd-doc-header">
        <div>
          <h1 className="page-title">
            <FileSignature size={22} /> Document Sign
          </h1>
          <p className="page-subtitle">
            Business Development document approvals. View assigned documents, preview, sign,
            upload signed copies, and track signing history.
          </p>
        </div>
        <div className="bd-doc-header-actions">
          <button type="button" className="bd-doc-btn bd-doc-btn--ghost" onClick={refreshAll} disabled={busy}>
            <RefreshCw size={15} /> Refresh
          </button>
          {isAdmin && (
            <button type="button" className="bd-doc-btn bd-doc-btn--primary" onClick={() => setShowCreate(true)}>
              <Plus size={15} /> Assign Document
            </button>
          )}
        </div>
      </div>

      <div className="bd-doc-kpis">
        <div className="bd-doc-kpi">
          <span className="bd-doc-kpi-label">Total</span>
          <span className="bd-doc-kpi-value">{counts.total}</span>
        </div>
        <div className="bd-doc-kpi bd-doc-kpi--pending">
          <span className="bd-doc-kpi-label">Pending</span>
          <span className="bd-doc-kpi-value">{counts.pending}</span>
        </div>
        <div className="bd-doc-kpi bd-doc-kpi--sent">
          <span className="bd-doc-kpi-label">Sent</span>
          <span className="bd-doc-kpi-value">{counts.sent}</span>
        </div>
        <div className="bd-doc-kpi bd-doc-kpi--signed">
          <span className="bd-doc-kpi-label">Signed</span>
          <span className="bd-doc-kpi-value">{counts.signed}</span>
        </div>
        <div className="bd-doc-kpi bd-doc-kpi--rejected">
          <span className="bd-doc-kpi-label">Rejected</span>
          <span className="bd-doc-kpi-value">{counts.rejected}</span>
        </div>
      </div>

      <div className="bd-doc-filters">
        <div className="bd-doc-search">
          <Search size={15} />
          <input
            type="text"
            placeholder="Search title, customer or company"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
        <select value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}>
          {STATUS_FILTERS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
        {isAdmin && (
          <select value={assigneeFilter} onChange={(event) => setAssigneeFilter(event.target.value)}>
            <option value="">All BD employees</option>
            {employees.map((employee) => (
              <option key={employee.id} value={employee.id}>
                {employee.name}
              </option>
            ))}
          </select>
        )}
      </div>

      {loadError && (
        <div className="bd-doc-alert bd-doc-alert--error">
          <AlertCircle size={16} /> {loadError}
        </div>
      )}

      {loading ? (
        <div className="bd-doc-empty">Loading documents…</div>
      ) : documents.length === 0 ? (
        <div className="bd-doc-empty">
          <FileText size={28} />
          <p>No documents yet.</p>
        </div>
      ) : (
        <div className="bd-doc-table-wrap">
          <table className="bd-doc-table">
            <thead>
              <tr>
                <th>Document</th>
                <th>Customer</th>
                <th>Assigned to</th>
                <th>Status</th>
                <th>Updated</th>
                <th className="bd-doc-table-actions">Actions</th>
              </tr>
            </thead>
            <tbody>
              {documents.map((doc) => (
                <tr key={doc.id}>
                  <td>
                    <div className="bd-doc-cell-title">{doc.title}</div>
                    {doc.document_type && <div className="bd-doc-cell-sub">{doc.document_type}</div>}
                  </td>
                  <td>
                    <div>{doc.customer_name || '—'}</div>
                    {doc.company_name && <div className="bd-doc-cell-sub">{doc.company_name}</div>}
                  </td>
                  <td>{doc.assigned_to_name || '—'}</td>
                  <td>
                    <StatusBadge status={doc.status} />
                  </td>
                  <td>{formatLocalDateTime(doc.updated_at || doc.created_at)}</td>
                  <td className="bd-doc-table-actions">
                    <button type="button" className="bd-doc-btn bd-doc-btn--ghost" onClick={() => openDocument(doc)}>
                      <Eye size={14} /> Open
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Detail drawer */}
      {activeDocument && (
        <div className="bd-doc-drawer-backdrop" onClick={closeDocument}>
          <div className="bd-doc-drawer" onClick={(event) => event.stopPropagation()}>
            <div className="bd-doc-drawer-header">
              <div>
                <h2>{activeDocument.title}</h2>
                <StatusBadge status={activeDocument.status} />
              </div>
              <button type="button" className="bd-doc-icon-btn" onClick={closeDocument} aria-label="Close">
                <X size={18} />
              </button>
            </div>

            {actionError && (
              <div className="bd-doc-alert bd-doc-alert--error">
                <AlertCircle size={16} /> {actionError}
              </div>
            )}
            {actionNotice && (
              <div className="bd-doc-alert bd-doc-alert--success">
                <CheckCircle2 size={16} /> {actionNotice}
              </div>
            )}

            <div className="bd-doc-section">
              <h3>Customer information</h3>
              <div className="bd-doc-info-grid">
                <div>
                  <UserIcon size={14} /> {activeDocument.customer_name || '—'}
                </div>
                <div>
                  <Building2 size={14} /> {activeDocument.company_name || '—'}
                </div>
                <div>
                  <Phone size={14} /> {activeDocument.phone || '—'}
                </div>
                <div>
                  <Mail size={14} /> {activeDocument.email || '—'}
                </div>
              </div>
              {activeDocument.notes && <p className="bd-doc-notes">{activeDocument.notes}</p>}
            </div>

            <div className="bd-doc-section">
              <h3>Documents</h3>
              <div className="bd-doc-file-row">
                <FileText size={16} />
                <span className="bd-doc-file-name">
                  {activeDocument.source_file_name || 'Source document'}
                </span>
                {activeDocument.source_file_url ? (
                  <>
                    <a
                      className="bd-doc-btn bd-doc-btn--ghost"
                      href={activeDocument.source_file_url}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      <Eye size={14} /> Preview
                    </a>
                    <a
                      className="bd-doc-btn bd-doc-btn--ghost"
                      href={activeDocument.source_file_url}
                      download
                    >
                      <Download size={14} /> Download
                    </a>
                  </>
                ) : (
                  <span className="bd-doc-cell-sub">Not uploaded</span>
                )}
              </div>
              {activeDocument.signed_file_url && (
                <div className="bd-doc-file-row">
                  <FileSignature size={16} />
                  <span className="bd-doc-file-name">
                    {activeDocument.signed_file_name || 'Signed copy'}
                  </span>
                  <a
                    className="bd-doc-btn bd-doc-btn--ghost"
                    href={activeDocument.signed_file_url}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    <Eye size={14} /> Preview
                  </a>
                  <a className="bd-doc-btn bd-doc-btn--ghost" href={activeDocument.signed_file_url} download>
                    <Download size={14} /> Download signed
                  </a>
                </div>
              )}
              {canActOn(activeDocument) && (
                <label className="bd-doc-btn bd-doc-btn--ghost bd-doc-upload-label">
                  <Upload size={14} /> Upload / replace source
                  <input type="file" hidden onChange={handleUploadSource} accept=".pdf,.jpg,.jpeg,.png,.webp,.doc,.docx" />
                </label>
              )}
            </div>

            {canActOn(activeDocument) && (
              <div className="bd-doc-section">
                <h3>Actions</h3>
                <div className="bd-doc-actions">
                  <button
                    type="button"
                    className="bd-doc-btn bd-doc-btn--ghost"
                    onClick={handleSend}
                    disabled={busy || activeDocument.status === 'SIGNED'}
                  >
                    <Send size={14} /> Send for signature
                  </button>
                  <button
                    type="button"
                    className="bd-doc-btn bd-doc-btn--danger"
                    onClick={() => setShowReject((value) => !value)}
                    disabled={busy}
                  >
                    <XCircle size={14} /> Reject
                  </button>
                </div>

                {showReject && (
                  <div className="bd-doc-inline-form">
                    <textarea
                      placeholder="Reason for rejection (optional)"
                      value={rejectReason}
                      onChange={(event) => setRejectReason(event.target.value)}
                      rows={2}
                    />
                    <button type="button" className="bd-doc-btn bd-doc-btn--danger" onClick={handleReject} disabled={busy}>
                      Confirm rejection
                    </button>
                  </div>
                )}

                {activeDocument.status !== 'SIGNED' && (
                  <div className="bd-doc-sign-block">
                    <h4>Sign digitally</h4>
                    <SignaturePad onChange={setSignatureData} />
                    <input
                      type="text"
                      placeholder="Signed by (name)"
                      value={signedByName}
                      onChange={(event) => setSignedByName(event.target.value)}
                    />
                    <div className="bd-doc-or">or attach a signed copy</div>
                    <input
                      type="file"
                      accept=".pdf,.jpg,.jpeg,.png,.webp,.doc,.docx"
                      onChange={(event) => setSignedFile(event.target.files?.[0] || null)}
                    />
                    <button type="button" className="bd-doc-btn bd-doc-btn--primary" onClick={handleSign} disabled={busy}>
                      <PenLine size={14} /> Sign document
                    </button>
                  </div>
                )}
              </div>
            )}

            <div className="bd-doc-section">
              <h3>
                <Clock size={15} /> Signing history
              </h3>
              {history.length === 0 ? (
                <p className="bd-doc-cell-sub">No history recorded yet.</p>
              ) : (
                <ul className="bd-doc-timeline">
                  {history.map((event) => (
                    <li key={event.id}>
                      <div className="bd-doc-timeline-dot" />
                      <div>
                        <div className="bd-doc-timeline-title">
                          {event.action}
                          {event.to_status ? ` → ${(STATUS_META[event.to_status] || {}).label || event.to_status}` : ''}
                        </div>
                        <div className="bd-doc-timeline-meta">
                          {event.actor_name || 'System'} · {formatLocalDateTime(event.created_at)}
                        </div>
                        {event.note && <div className="bd-doc-timeline-note">{event.note}</div>}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Create modal (admin only) */}
      {showCreate && isAdmin && (
        <div className="bd-doc-modal-backdrop" onClick={() => setShowCreate(false)}>
          <form className="bd-doc-modal" onClick={(event) => event.stopPropagation()} onSubmit={handleCreate}>
            <div className="bd-doc-drawer-header">
              <h2>Assign Document</h2>
              <button type="button" className="bd-doc-icon-btn" onClick={() => setShowCreate(false)} aria-label="Close">
                <X size={18} />
              </button>
            </div>

            {createError && (
              <div className="bd-doc-alert bd-doc-alert--error">
                <AlertCircle size={16} /> {createError}
              </div>
            )}

            <div className="bd-doc-form-grid">
              <label>
                Document title *
                <input
                  type="text"
                  value={createForm.title}
                  onChange={(event) => setCreateForm({ ...createForm, title: event.target.value })}
                  required
                />
              </label>
              <label>
                Document type
                <input
                  type="text"
                  placeholder="e.g. Agreement, NDA, Contract"
                  value={createForm.document_type}
                  onChange={(event) => setCreateForm({ ...createForm, document_type: event.target.value })}
                />
              </label>
              <label>
                Customer name
                <input
                  type="text"
                  value={createForm.customer_name}
                  onChange={(event) => setCreateForm({ ...createForm, customer_name: event.target.value })}
                />
              </label>
              <label>
                Company name
                <input
                  type="text"
                  value={createForm.company_name}
                  onChange={(event) => setCreateForm({ ...createForm, company_name: event.target.value })}
                />
              </label>
              <label>
                Phone
                <input
                  type="text"
                  value={createForm.phone}
                  onChange={(event) => setCreateForm({ ...createForm, phone: event.target.value })}
                />
              </label>
              <label>
                Email
                <input
                  type="email"
                  value={createForm.email}
                  onChange={(event) => setCreateForm({ ...createForm, email: event.target.value })}
                />
              </label>
              <label className="bd-doc-form-full">
                Assign to BD employee *
                <select
                  value={createForm.assigned_employee_id}
                  onChange={(event) =>
                    setCreateForm({ ...createForm, assigned_employee_id: event.target.value })
                  }
                  required
                >
                  <option value="">Select a BD employee</option>
                  {employees.map((employee) => (
                    <option key={employee.id} value={employee.id}>
                      {employee.name} {employee.email ? `(${employee.email})` : ''}
                    </option>
                  ))}
                </select>
              </label>
              <label className="bd-doc-form-full">
                Notes
                <textarea
                  rows={3}
                  value={createForm.notes}
                  onChange={(event) => setCreateForm({ ...createForm, notes: event.target.value })}
                />
              </label>
            </div>

            <div className="bd-doc-modal-footer">
              <button type="button" className="bd-doc-btn bd-doc-btn--ghost" onClick={() => setShowCreate(false)}>
                Cancel
              </button>
              <button type="submit" className="bd-doc-btn bd-doc-btn--primary" disabled={busy}>
                Assign document
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
};

export default BdDocumentSignPage;
