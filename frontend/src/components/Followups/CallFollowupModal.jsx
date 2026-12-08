import React, { useEffect, useMemo, useState } from 'react';
import {
  X,
  CalendarClock,
  Loader2,
  Save,
  PhoneCall,
  MessageCircle,
  Mail,
  Users,
} from 'lucide-react';
import API from '../../services/api';
import './CallInteractions.css';

const TYPE_OPTIONS = [
  { value: 'CALL', label: 'Call', icon: PhoneCall },
  { value: 'WHATSAPP', label: 'WhatsApp', icon: MessageCircle },
  { value: 'EMAIL', label: 'Email', icon: Mail },
  { value: 'MEETING', label: 'Meeting', icon: Users },
];

const PRIORITY_OPTIONS = [
  { value: 'HIGH', label: 'High' },
  { value: 'MEDIUM', label: 'Medium' },
  { value: 'LOW', label: 'Low' },
];

const toDateInput = (value) => {
  if (!value) return '';
  return String(value).slice(0, 10);
};

const toTimeInput = (value) => {
  const raw = String(value || '').trim().toUpperCase();
  if (!raw) return '10:00';
  const match = raw.match(/^(\d{1,2}):(\d{2})\s*(AM|PM)?$/);
  if (!match) return '10:00';
  let hours = Number(match[1]);
  const minutes = match[2];
  const meridiem = match[3];
  if (meridiem === 'PM' && hours < 12) hours += 12;
  if (meridiem === 'AM' && hours === 12) hours = 0;
  return `${String(hours).padStart(2, '0')}:${minutes}`;
};

const toApiTime = (value) => {
  const raw = String(value || '').trim();
  if (!raw) return '10:00 AM';
  const [hourStr, minuteStr] = raw.split(':');
  let hours = Number(hourStr);
  const meridiem = hours >= 12 ? 'PM' : 'AM';
  hours = hours % 12 || 12;
  return `${String(hours).padStart(2, '0')}:${minuteStr || '00'} ${meridiem}`;
};

const CallFollowupModal = ({
  open,
  call,
  lead,
  initialFollowup = null,
  onClose,
  onSaved,
}) => {
  const isReschedule = Boolean(initialFollowup?.id);
  const [date, setDate] = useState('');
  const [time, setTime] = useState('10:00');
  const [type, setType] = useState('CALL');
  const [priority, setPriority] = useState('MEDIUM');
  const [notes, setNotes] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const leadId = initialFollowup?.lead_id || call?.lead_id || lead?.id || null;
  const leadName = initialFollowup?.lead_name || call?.lead_name || lead?.name || 'Lead';
  const leadPhone =
    initialFollowup?.lead_phone || call?.customer_phone || call?.from_number || lead?.phone || '';

  useEffect(() => {
    if (!open) return;
    setError('');
    setSuccess('');
    if (isReschedule) {
      setDate(toDateInput(initialFollowup.followup_date));
      setTime(toTimeInput(initialFollowup.followup_time));
      setType(String(initialFollowup.followup_type || 'CALL').toUpperCase());
      setPriority(String(initialFollowup.priority || 'MEDIUM').toUpperCase());
      setNotes(initialFollowup.notes || '');
    } else {
      const tomorrow = new Date();
      tomorrow.setDate(tomorrow.getDate() + 1);
      setDate(tomorrow.toISOString().split('T')[0]);
      setTime('10:00');
      setType('CALL');
      setPriority('MEDIUM');
      setNotes('');
    }
  }, [open, isReschedule, initialFollowup]);

  const selectedType = useMemo(
    () => TYPE_OPTIONS.find((option) => option.value === type) || TYPE_OPTIONS[0],
    [type]
  );

  if (!open) return null;

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!leadId) {
      setError('This call is not linked to a lead yet. Link the call to a lead before scheduling a follow-up.');
      return;
    }
    setSaving(true);
    setError('');
    setSuccess('');
    const payload = {
      followup_date: date,
      followup_time: toApiTime(time),
      followup_type: type,
      priority,
      notes: notes.trim() || null,
    };
    try {
      if (isReschedule) {
        await API.post(`/followups/${initialFollowup.id}/reschedule`, payload);
      } else {
        await API.post('/followups/', {
          ...payload,
          lead_id: leadId,
          call_id: call?.id || null,
          status: 'Pending',
        });
      }
      setSuccess(isReschedule ? 'Follow-up rescheduled.' : 'Follow-up scheduled.');
      onSaved?.();
      setTimeout(() => onClose?.(), 500);
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to save the follow-up.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="ci-modal-backdrop" role="dialog" aria-modal="true" onClick={onClose}>
      <div className="ci-modal ci-followup-modal" onClick={(event) => event.stopPropagation()}>
        <div className="ci-modal-header">
          <div>
            <h3>
              <CalendarClock size={18} />
              {isReschedule ? 'Reschedule Follow-up' : 'Schedule Follow-up'}
            </h3>
            <p className="ci-modal-subtitle">
              {isReschedule
                ? 'Update the date and time of this follow-up. The change is recorded in its history.'
                : 'Create a reminder for this lead. It appears in the Follow-ups module and dashboard.'}
            </p>
          </div>
          <button type="button" className="ci-icon-btn" onClick={onClose} aria-label="Close follow-up">
            <X size={18} />
          </button>
        </div>

        <div className="ci-call-summary">
          <div className="ci-summary-main">
            <span className="ci-summary-name">{leadName}</span>
            <span className="ci-summary-phone">{leadPhone || '—'}</span>
          </div>
          {call?.id && (
            <div className="ci-summary-meta">
              <span>
                <PhoneCall size={13} /> Linked to call #{call.id}
              </span>
            </div>
          )}
        </div>

        {error && <div className="ci-alert ci-alert-error">{error}</div>}
        {success && <div className="ci-alert ci-alert-success">{success}</div>}

        <form className="ci-followup-form" onSubmit={handleSubmit}>
          <div className="ci-form-row">
            <label>
              Date
              <input
                type="date"
                value={date}
                required
                onChange={(event) => setDate(event.target.value)}
              />
            </label>
            <label>
              Time
              <input
                type="time"
                value={time}
                required
                onChange={(event) => setTime(event.target.value)}
              />
            </label>
          </div>

          <div className="ci-form-row ci-form-row-type">
            <label>
              Follow-up Type
              <div className="ci-type-grid">
                {TYPE_OPTIONS.map((option) => {
                  const Icon = option.icon;
                  return (
                    <button
                      type="button"
                      key={option.value}
                      className={`ci-type-btn ${type === option.value ? 'active' : ''}`}
                      onClick={() => setType(option.value)}
                      aria-pressed={type === option.value}
                      title={option.label}
                    >
                      <Icon size={14} /> {option.label}
                    </button>
                  );
                })}
              </div>
            </label>
            <label>
              Priority
              <select value={priority} onChange={(event) => setPriority(event.target.value)}>
                {PRIORITY_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <label className="ci-block-label">
            Reason / Description
            <textarea
              rows={3}
              maxLength={4000}
              placeholder={`Why is this ${selectedType.label.toLowerCase()} follow-up needed?`}
              value={notes}
              onChange={(event) => setNotes(event.target.value)}
            />
          </label>

          <div className="ci-modal-footer">
            <button type="button" className="ci-btn ci-btn-ghost" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="ci-btn ci-btn-primary" disabled={saving || !date}>
              {saving ? <Loader2 size={14} className="ci-spin" /> : <Save size={14} />}
              {isReschedule ? 'Save Reschedule' : 'Save Follow-up'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};

export default CallFollowupModal;
