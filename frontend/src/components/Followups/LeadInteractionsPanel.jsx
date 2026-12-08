import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  MessageSquare,
  CalendarClock,
  Loader2,
  CheckCircle2,
  XCircle,
  RotateCcw,
  PhoneCall,
  MessageCircle,
  Mail,
  Users,
} from 'lucide-react';
import API from '../../services/api';
import { formatLocalDateTime } from '../../utils/dateUtils';
import CallFollowupModal from './CallFollowupModal';
import './CallInteractions.css';

const TYPE_ICONS = {
  CALL: PhoneCall,
  WHATSAPP: MessageCircle,
  EMAIL: Mail,
  MEETING: Users,
};

const todayString = () => {
  const now = new Date();
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 10);
};

const formatDate = (value) => {
  if (!value) return '—';
  try {
    return new Date(`${String(value).slice(0, 10)}T00:00:00`).toLocaleDateString('en-IN', {
      day: '2-digit',
      month: 'short',
      year: 'numeric',
    });
  } catch {
    return String(value);
  }
};

const formatNoteTime = (value) => {
  if (!value) return '—';
  try {
    return formatLocalDateTime(value);
  } catch {
    return String(value);
  }
};

const FollowupRow = ({ item, onComplete, onCancel, onReschedule, busyId }) => {
  const Icon = TYPE_ICONS[String(item.followup_type || 'CALL').toUpperCase()] || CalendarClock;
  const isPending = item.status === 'Pending';
  return (
    <div className={`ci-followup-row ${item.status?.toLowerCase()}`}>
      <div className={`ci-followup-icon type-${String(item.followup_type || 'CALL').toLowerCase()}`}>
        <Icon size={15} />
      </div>
      <div className="ci-followup-body">
        <div className="ci-followup-title">
          <strong>{item.followup_type || 'Call'} follow-up</strong>
          <span className={`ci-pill priority-${String(item.priority || 'MEDIUM').toLowerCase()}`}>
            {item.priority || 'Medium'}
          </span>
          <span className={`ci-pill status-${String(item.status || 'Pending').toLowerCase()}`}>
            {item.status}
          </span>
        </div>
        <div className="ci-followup-meta">
          {formatDate(item.followup_date)} · {item.followup_time || '10:00 AM'}
          {item.assigned_employee_name ? ` · ${item.assigned_employee_name}` : ''}
        </div>
        {item.notes && <div className="ci-followup-notes">{item.notes}</div>}
        {item.cancel_reason && (
          <div className="ci-followup-cancel-reason">Reason: {item.cancel_reason}</div>
        )}
      </div>
      {isPending && (
        <div className="ci-followup-actions">
          <button
            type="button"
            className="ci-mini-btn success"
            disabled={busyId === item.id}
            onClick={() => onComplete(item)}
            title="Mark completed"
          >
            <CheckCircle2 size={13} /> Complete
          </button>
          <button
            type="button"
            className="ci-mini-btn"
            disabled={busyId === item.id}
            onClick={() => onReschedule(item)}
            title="Reschedule"
          >
            <RotateCcw size={13} /> Reschedule
          </button>
          <button
            type="button"
            className="ci-mini-btn danger"
            disabled={busyId === item.id}
            onClick={() => onCancel(item)}
            title="Cancel follow-up"
          >
            <XCircle size={13} /> Cancel
          </button>
        </div>
      )}
    </div>
  );
};

export const LeadLatestNotesCard = ({ leadId, onViewAll }) => {
  const [notes, setNotes] = useState([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let active = true;
    if (!leadId) return undefined;
    setLoading(true);
    API.get(`/call-notes/lead/${leadId}`)
      .then((res) => {
        if (active) setNotes((res.data?.items || []).slice(0, 3));
      })
      .catch(() => {
        if (active) setNotes([]);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [leadId]);

  if (loading) {
    return (
      <div className="ci-card ci-latest-notes-card">
        <div className="ci-empty"><Loader2 size={14} className="ci-spin" /> Loading latest call notes…</div>
      </div>
    );
  }

  if (!notes.length) return null;

  return (
    <div className="ci-card ci-latest-notes-card">
      <div className="ci-card-head">
        <h4><MessageSquare size={15} /> Latest Call Notes</h4>
        {onViewAll && (
          <button type="button" className="ci-link-btn" onClick={onViewAll}>
            View all
          </button>
        )}
      </div>
      {notes.map((note) => (
        <div className="ci-latest-note" key={note.id}>
          <div className="ci-latest-note-head">
            <strong>{note.created_by_name}</strong>
            <span>{formatNoteTime(note.created_at)}</span>
          </div>
          <div className="ci-latest-note-text">{note.note}</div>
          <div className="ci-latest-note-call">
            Call #{note.call_id}
            {note.call_direction ? ` · ${String(note.call_direction).toLowerCase()}` : ''}
            {note.call_date ? ` · ${formatNoteTime(note.call_date)}` : ''}
          </div>
        </div>
      ))}
    </div>
  );
};

const LeadInteractionsPanel = ({ leadId }) => {
  const [notes, setNotes] = useState([]);
  const [followups, setFollowups] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [busyId, setBusyId] = useState(null);
  const [rescheduleTarget, setRescheduleTarget] = useState(null);

  const load = useCallback(async () => {
    if (!leadId) return;
    setLoading(true);
    setError('');
    try {
      const [notesRes, followupsRes] = await Promise.all([
        API.get(`/call-notes/lead/${leadId}`),
        API.get('/followups/', { params: { lead_id: leadId } }),
      ]);
      setNotes(notesRes.data?.items || []);
      setFollowups(followupsRes.data || []);
    } catch (err) {
      setError(err.response?.data?.detail || 'Could not load notes and follow-ups.');
    } finally {
      setLoading(false);
    }
  }, [leadId]);

  useEffect(() => {
    load();
  }, [load]);

  const grouped = useMemo(() => {
    const today = todayString();
    const pending = followups.filter((item) => item.status === 'Pending');
    return {
      overdue: pending.filter((item) => String(item.followup_date).slice(0, 10) < today),
      upcoming: pending
        .filter((item) => String(item.followup_date).slice(0, 10) >= today)
        .sort((a, b) => String(a.followup_date).localeCompare(String(b.followup_date))),
      closed: followups
        .filter((item) => item.status !== 'Pending')
        .sort((a, b) => String(b.created_at).localeCompare(String(a.created_at))),
    };
  }, [followups]);

  const handleComplete = async (item) => {
    if (!window.confirm(`Mark this ${item.followup_type || 'call'} follow-up as completed?`)) return;
    setBusyId(item.id);
    try {
      await API.post(`/followups/${item.id}/complete`);
      await load();
    } catch (err) {
      setError(err.response?.data?.detail || 'Could not complete the follow-up.');
    } finally {
      setBusyId(null);
    }
  };

  const handleCancel = async (item) => {
    const reason = window.prompt('Why is this follow-up being cancelled? (optional)');
    if (reason === null) return;
    setBusyId(item.id);
    try {
      await API.post(`/followups/${item.id}/cancel`, { reason });
      await load();
    } catch (err) {
      setError(err.response?.data?.detail || 'Could not cancel the follow-up.');
    } finally {
      setBusyId(null);
    }
  };

  if (loading) {
    return <div className="ci-empty"><Loader2 size={16} className="ci-spin" /> Loading notes and follow-ups…</div>;
  }

  return (
    <div className="ci-lead-panel">
      {error && <div className="ci-alert ci-alert-error">{error}</div>}

      <div className="ci-panel-section">
        <div className="ci-section-heading">
          <span><CalendarClock size={15} /> Upcoming Follow-ups ({grouped.upcoming.length})</span>
        </div>
        {grouped.upcoming.length === 0 ? (
          <div className="ci-empty">No upcoming follow-ups for this lead.</div>
        ) : (
          grouped.upcoming.map((item) => (
            <FollowupRow
              key={item.id}
              item={item}
              busyId={busyId}
              onComplete={handleComplete}
              onCancel={handleCancel}
              onReschedule={setRescheduleTarget}
            />
          ))
        )}
      </div>

      {grouped.overdue.length > 0 && (
        <div className="ci-panel-section">
          <div className="ci-section-heading">
            <span className="ci-overdue-title"><CalendarClock size={15} /> Overdue Follow-ups ({grouped.overdue.length})</span>
          </div>
          {grouped.overdue.map((item) => (
            <FollowupRow
              key={item.id}
              item={item}
              busyId={busyId}
              onComplete={handleComplete}
              onCancel={handleCancel}
              onReschedule={setRescheduleTarget}
            />
          ))}
        </div>
      )}

      <div className="ci-panel-section">
        <div className="ci-section-heading">
          <span><MessageSquare size={15} /> Call Notes ({notes.length})</span>
        </div>
        {notes.length === 0 ? (
          <div className="ci-empty">No call notes recorded for this lead.</div>
        ) : (
          notes.map((note) => (
            <div className="ci-lead-note" key={note.id}>
              <div className="ci-note-head">
                <div>
                  <strong>{note.created_by_name}</strong>
                  <span className="ci-note-time">{formatNoteTime(note.created_at)}</span>
                </div>
                <span className="ci-call-ref">
                  Call #{note.call_id}
                  {note.call_direction ? ` · ${String(note.call_direction).toLowerCase()}` : ''}
                </span>
              </div>
              <div className="ci-note-text">{note.note}</div>
              {note.last_edited_by_name && (
                <div className="ci-note-edited">Last edited by {note.last_edited_by_name}</div>
              )}
            </div>
          ))
        )}
      </div>

      {grouped.closed.length > 0 && (
        <div className="ci-panel-section">
          <div className="ci-section-heading">
            <span><CheckCircle2 size={15} /> Follow-up History ({grouped.closed.length})</span>
          </div>
          {grouped.closed.map((item) => (
            <FollowupRow
              key={item.id}
              item={item}
              busyId={busyId}
              onComplete={handleComplete}
              onCancel={handleCancel}
              onReschedule={setRescheduleTarget}
            />
          ))}
        </div>
      )}

      <CallFollowupModal
        open={Boolean(rescheduleTarget)}
        initialFollowup={rescheduleTarget}
        lead={{ id: leadId }}
        onClose={() => setRescheduleTarget(null)}
        onSaved={load}
      />
    </div>
  );
};

export default LeadInteractionsPanel;
