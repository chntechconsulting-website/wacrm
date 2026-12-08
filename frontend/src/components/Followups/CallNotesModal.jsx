import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  X,
  MessageSquare,
  Clock,
  Edit3,
  Save,
  History,
  Loader2,
  PhoneIncoming,
  PhoneOutgoing,
  User,
} from 'lucide-react';
import API from '../../services/api';
import { formatLocalDateTime } from '../../utils/dateUtils';
import { formatPhoneDisplay } from '../../utils/phoneDisplay';
import './CallInteractions.css';

const formatDateTime = (value) => {
  if (!value) return '—';
  try {
    return formatLocalDateTime(value);
  } catch {
    return String(value);
  }
};

const CallNotesModal = ({ open, call, onClose, onSaved }) => {
  const [notes, setNotes] = useState([]);
  const [meta, setMeta] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [newNote, setNewNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [editingText, setEditingText] = useState('');
  const [historyFor, setHistoryFor] = useState(null);
  const [historyItems, setHistoryItems] = useState([]);
  const [historyLoading, setHistoryLoading] = useState(false);

  const callId = call?.id;

  const loadNotes = useCallback(async () => {
    if (!callId) return;
    setLoading(true);
    setError('');
    try {
      const res = await API.get(`/call-notes/call/${callId}`);
      setNotes(res.data?.items || []);
      setMeta(res.data || null);
    } catch (err) {
      setError(
        err.response?.data?.detail ||
          'Could not load notes for this call. You may not have access.'
      );
    } finally {
      setLoading(false);
    }
  }, [callId]);

  useEffect(() => {
    if (!open) return;
    setNewNote('');
    setEditingId(null);
    setEditingText('');
    setHistoryFor(null);
    setHistoryItems([]);
    loadNotes();
  }, [open, loadNotes]);

  const direction = useMemo(() => {
    const value = String(meta?.call_direction || call?.call_direction || '').toUpperCase();
    return value === 'INBOUND' ? 'Incoming' : value === 'OUTBOUND' ? 'Outgoing' : '—';
  }, [meta, call]);

  if (!open || !call) return null;

  const handleAdd = async (event) => {
    event.preventDefault();
    const value = newNote.trim();
    if (!value || saving) return;
    setSaving(true);
    setError('');
    try {
      await API.post(`/call-notes/call/${callId}`, { note: value });
      setNewNote('');
      await loadNotes();
      onSaved?.();
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to save the note.');
    } finally {
      setSaving(false);
    }
  };

  const startEdit = (note) => {
    setEditingId(note.id);
    setEditingText(note.note || '');
    setHistoryFor(null);
  };

  const handleUpdate = async (noteId) => {
    const value = editingText.trim();
    if (!value) return;
    setSaving(true);
    setError('');
    try {
      await API.put(`/call-notes/${noteId}`, { note: value });
      setEditingId(null);
      setEditingText('');
      await loadNotes();
      onSaved?.();
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to update the note.');
    } finally {
      setSaving(false);
    }
  };

  const toggleHistory = async (noteId) => {
    if (historyFor === noteId) {
      setHistoryFor(null);
      return;
    }
    setHistoryFor(noteId);
    setHistoryLoading(true);
    setHistoryItems([]);
    try {
      const res = await API.get(`/call-notes/${noteId}/history`);
      setHistoryItems(res.data || []);
    } catch (err) {
      setError(err.response?.data?.detail || 'Could not load note history.');
    } finally {
      setHistoryLoading(false);
    }
  };

  const leadName = meta?.lead_name || call.lead_name || 'Call';

  return (
    <div className="ci-modal-backdrop" role="dialog" aria-modal="true" onClick={onClose}>
      <div className="ci-modal ci-notes-modal" onClick={(event) => event.stopPropagation()}>
        <div className="ci-modal-header">
          <div>
            <h3>
              <MessageSquare size={18} /> Call Notes
            </h3>
            <p className="ci-modal-subtitle">
              Notes are permanently linked to this call and visible on the lead timeline.
            </p>
          </div>
          <button type="button" className="ci-icon-btn" onClick={onClose} aria-label="Close notes">
            <X size={18} />
          </button>
        </div>

        <div className="ci-call-summary">
          <div className="ci-summary-main">
            <span className="ci-summary-name">{leadName}</span>
            <span className="ci-summary-phone">
              {formatPhoneDisplay(meta?.lead_phone || call.customer_phone || call.from_number, '—')}
            </span>
          </div>
          <div className="ci-summary-meta">
            <span>
              {direction === 'Incoming' ? <PhoneIncoming size={13} /> : <PhoneOutgoing size={13} />}
              {direction}
            </span>
            <span>
              <Clock size={13} />
              {formatDateTime(meta?.call_date || call.started_at || call.created_at)}
            </span>
            <span>
              <User size={13} />
              {call.employee_name || 'Agent'}
            </span>
          </div>
        </div>

        {error && <div className="ci-alert ci-alert-error">{error}</div>}

        <form className="ci-note-form" onSubmit={handleAdd}>
          <label htmlFor="ci-new-note">Add Note</label>
          <textarea
            id="ci-new-note"
            rows={3}
            maxLength={10000}
            placeholder="What was discussed on this call?"
            value={newNote}
            onChange={(event) => setNewNote(event.target.value)}
          />
          <div className="ci-form-footer">
            <span>{newNote.trim().length}/10000</span>
            <button type="submit" className="ci-btn ci-btn-primary" disabled={!newNote.trim() || saving}>
              {saving ? <Loader2 size={14} className="ci-spin" /> : <Save size={14} />}
              Save Notes
            </button>
          </div>
        </form>

        <div className="ci-notes-list">
          <div className="ci-section-heading">
            <span>Note History ({notes.length})</span>
            {loading && <Loader2 size={14} className="ci-spin" />}
          </div>

          {!loading && notes.length === 0 && (
            <div className="ci-empty">No notes yet. Add the first note for this call.</div>
          )}

          {notes.map((note) => (
            <div className="ci-note-item" key={note.id}>
              <div className="ci-note-head">
                <div>
                  <strong>{note.created_by_name || 'Employee'}</strong>
                  <span className="ci-note-time">{formatDateTime(note.created_at)}</span>
                </div>
                <div className="ci-note-actions">
                  {note.can_edit && editingId !== note.id && (
                    <button type="button" onClick={() => startEdit(note)}>
                      <Edit3 size={13} /> Edit
                    </button>
                  )}
                  {(note.edit_count > 0 || note.last_edited_by_name) && (
                    <button type="button" onClick={() => toggleHistory(note.id)}>
                      <History size={13} /> History
                    </button>
                  )}
                </div>
              </div>

              {editingId === note.id ? (
                <div className="ci-note-edit">
                  <textarea
                    rows={3}
                    value={editingText}
                    maxLength={10000}
                    onChange={(event) => setEditingText(event.target.value)}
                  />
                  <div className="ci-form-footer">
                    <button
                      type="button"
                      className="ci-btn ci-btn-ghost"
                      onClick={() => { setEditingId(null); setEditingText(''); }}
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      className="ci-btn ci-btn-primary"
                      disabled={!editingText.trim() || saving}
                      onClick={() => handleUpdate(note.id)}
                    >
                      {saving ? <Loader2 size={14} className="ci-spin" /> : <Save size={14} />}
                      Save Changes
                    </button>
                  </div>
                </div>
              ) : (
                <div className="ci-note-text">{note.note}</div>
              )}

              {note.last_edited_by_name && editingId !== note.id && (
                <div className="ci-note-edited">
                  Last edited by {note.last_edited_by_name}
                  {note.edit_count ? ` · ${note.edit_count} edit${note.edit_count === 1 ? '' : 's'}` : ''}
                </div>
              )}

              {historyFor === note.id && (
                <div className="ci-history">
                  {historyLoading ? (
                    <div className="ci-empty"><Loader2 size={14} className="ci-spin" /> Loading history…</div>
                  ) : historyItems.length === 0 ? (
                    <div className="ci-empty">No edit history yet.</div>
                  ) : (
                    historyItems.map((entry) => (
                      <div className="ci-history-row" key={entry.id}>
                        <div className="ci-history-head">
                          <strong>{entry.action === 'CREATED' ? 'Created' : 'Edited'}</strong>
                          <span>{entry.edited_by_name} · {formatDateTime(entry.edited_at)}</span>
                        </div>
                        {entry.previous_note && entry.action !== 'CREATED' && (
                          <div className="ci-history-old">{entry.previous_note}</div>
                        )}
                        <div className="ci-history-new">{entry.new_note}</div>
                      </div>
                    ))
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};

export default CallNotesModal;
