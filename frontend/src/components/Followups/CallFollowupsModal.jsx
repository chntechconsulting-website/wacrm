import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  X,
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
import { formatDateDDMMYYYY, formatTime12Hour } from '../../utils/dateUtils';
import { formatPhoneDisplay } from '../../utils/phoneDisplay';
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

const FollowupRow = ({ item, busyId, onComplete, onCancel, onReschedule }) => {
  const Icon = TYPE_ICONS[String(item.followup_type || 'CALL').toUpperCase()] || CalendarClock;
  const pending = item.status === 'Pending';
  return (
    <div className={`ci-followup-row ${String(item.status || 'pending').toLowerCase()}`}>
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
            {item.status || 'Pending'}
          </span>
        </div>
        <div className="ci-followup-meta">
          {formatDateDDMMYYYY(item.followup_date)} at {formatTime12Hour(item.followup_time) || '10:00 AM'}
          {item.assigned_employee_name ? ` · ${item.assigned_employee_name}` : ''}
        </div>
        {item.notes && <div className="ci-followup-notes">{item.notes}</div>}
        {item.cancel_reason && (
          <div className="ci-followup-cancel-reason">Reason: {item.cancel_reason}</div>
        )}
      </div>
      {pending && (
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

const CallFollowupsModal = ({ open, call, onClose, onChanged }) => {
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [busyId, setBusyId] = useState(null);
  const [rescheduleTarget, setRescheduleTarget] = useState(null);

  const callId = call?.id;

  const load = useCallback(async () => {
    if (!callId) return;
    setLoading(true);
    setError('');
    try {
      const res = await API.get('/followups/', { params: { call_id: callId } });
      setItems(res.data || []);
    } catch (err) {
      setError(
        err.response?.data?.detail ||
          'Could not load follow-ups for this call. You may not have access.'
      );
    } finally {
      setLoading(false);
    }
  }, [callId]);

  useEffect(() => {
    if (!open) return;
    setRescheduleTarget(null);
    load();
  }, [open, load]);

  const grouped = useMemo(() => {
    const today = todayString();
    const pending = items.filter((item) => item.status === 'Pending');
    return {
      overdue: pending.filter((item) => String(item.followup_date).slice(0, 10) < today),
      upcoming: pending
        .filter((item) => String(item.followup_date).slice(0, 10) >= today)
        .sort((a, b) => String(a.followup_date).localeCompare(String(b.followup_date))),
      closed: items
        .filter((item) => item.status !== 'Pending')
        .sort((a, b) => String(b.created_at).localeCompare(String(a.created_at))),
    };
  }, [items]);

  if (!open || !call) return null;

  const handleComplete = async (item) => {
    if (!window.confirm(`Mark this ${item.followup_type || 'call'} follow-up as completed?`)) return;
    setBusyId(item.id);
    try {
      await API.post(`/followups/${item.id}/complete`);
      await load();
      onChanged?.();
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
      onChanged?.();
    } catch (err) {
      setError(err.response?.data?.detail || 'Could not cancel the follow-up.');
    } finally {
      setBusyId(null);
    }
  };

  const leadName = call.lead_name || `Call #${call.id}`;
  const phone = call.customer_phone || call.from_number || call.to_number;

  return (
    <>
      <div className="ci-modal-backdrop" role="dialog" aria-modal="true" onClick={onClose}>
        <div className="ci-modal ci-followups-modal" onClick={(event) => event.stopPropagation()}>
          <div className="ci-modal-header">
            <div>
              <h3>
                <CalendarClock size={18} /> Call Follow-ups
              </h3>
              <p className="ci-modal-subtitle">
                Every follow-up scheduled from this call. Updates here are recorded in its history.
              </p>
            </div>
            <button type="button" className="ci-icon-btn" onClick={onClose} aria-label="Close follow-ups">
              <X size={18} />
            </button>
          </div>

          <div className="ci-call-summary">
            <div className="ci-summary-main">
              <span className="ci-summary-name">{leadName}</span>
              <span className="ci-summary-phone">{formatPhoneDisplay(phone, '—')}</span>
            </div>
            <div className="ci-summary-meta">
              <span>
                <PhoneCall size={13} /> Linked to call #{call.id}
              </span>
            </div>
          </div>

          {error && <div className="ci-alert ci-alert-error">{error}</div>}

          {loading ? (
            <div className="ci-empty">
              <Loader2 size={15} className="ci-spin" /> Loading follow-ups…
            </div>
          ) : items.length === 0 ? (
            <div className="ci-empty">
              No follow-up scheduled from this call yet. Use Schedule Follow-up on the call row.
            </div>
          ) : (
            <div className="ci-lead-panel">
              <div className="ci-panel-section">
                <div className="ci-section-heading">
                  <span><CalendarClock size={15} /> Upcoming ({grouped.upcoming.length})</span>
                </div>
                {grouped.upcoming.length === 0 ? (
                  <div className="ci-empty">No upcoming follow-ups for this call.</div>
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
                    <span className="ci-overdue-title">
                      <CalendarClock size={15} /> Overdue ({grouped.overdue.length})
                    </span>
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
            </div>
          )}
        </div>
      </div>

      <CallFollowupModal
        open={Boolean(rescheduleTarget)}
        initialFollowup={rescheduleTarget}
        call={call}
        lead={{ id: rescheduleTarget?.lead_id || call.lead_id, name: leadName, phone }}
        onClose={() => setRescheduleTarget(null)}
        onSaved={() => {
          load();
          onChanged?.();
        }}
      />
    </>
  );
};

export default CallFollowupsModal;
