import React, { useEffect, useId, useRef, useState } from 'react';
import { AlertCircle, Check, Copy, Loader2, X } from 'lucide-react';
import { copyTextToClipboard, getApiErrorMessage } from './utils';

export const ModalShell = ({ title, subtitle, onClose, children }) => {
  const titleId = useId();

  useEffect(() => {
    const handleKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        onClose?.();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [onClose]);

  return (
    <div className="modal-backdrop" role="presentation">
      <div
        className="modal-content admin-modal vgw-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div className="admin-modal-head">
          <div>
            <h3 id={titleId}>{title}</h3>
            {subtitle ? <p>{subtitle}</p> : null}
          </div>
          <button
            type="button"
            className="admin-icon-btn"
            onClick={onClose}
            title="Close"
            aria-label="Close dialog"
          >
            <X size={18} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
};

export const CopyButton = ({
  value,
  label = 'Copy',
  copiedLabel = 'Copied',
  title = 'Copy to clipboard',
  className = 'admin-btn ghost small',
  iconSize = 13,
  disabled = false,
}) => {
  const [state, setState] = useState('idle');
  const timerRef = useRef(null);

  useEffect(
    () => () => {
      if (timerRef.current) window.clearTimeout(timerRef.current);
    },
    []
  );

  const handleCopy = async () => {
    if (disabled) return;
    const ok = await copyTextToClipboard(value);
    setState(ok ? 'copied' : 'failed');
    if (timerRef.current) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => setState('idle'), 1800);
  };

  return (
    <button
      type="button"
      className={className}
      onClick={handleCopy}
      title={state === 'failed' ? 'Copy failed; select and copy manually' : title}
      disabled={disabled}
      aria-live="polite"
    >
      {state === 'copied' ? (
        <Check size={iconSize} />
      ) : (
        <Copy size={iconSize} />
      )}
      {state === 'copied' ? copiedLabel : state === 'failed' ? 'Copy failed' : label}
    </button>
  );
};

export const ConfirmModal = ({
  title,
  message,
  detail,
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  tone = 'primary',
  onClose,
  onConfirm,
}) => {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const mountedRef = useRef(true);

  useEffect(
    () => () => {
      mountedRef.current = false;
    },
    []
  );

  const handleClose = () => {
    if (saving) return;
    onClose();
  };

  const handleConfirm = async () => {
    if (saving) return;
    setSaving(true);
    setError('');
    try {
      await onConfirm();
      if (mountedRef.current) {
        setSaving(false);
        onClose();
      }
    } catch (err) {
      if (mountedRef.current) {
        setError(getApiErrorMessage(err, 'The action could not be completed.'));
        setSaving(false);
      }
    }
  };

  return (
    <ModalShell title={title} onClose={handleClose}>
      <p className="vgw-confirm-message">{message}</p>
      {detail ? <div className="admin-warning">{detail}</div> : null}
      {error ? (
        <div className="admin-error" role="alert">
          <AlertCircle size={16} /> {error}
        </div>
      ) : null}
      <div className="admin-modal-actions">
        <button
          type="button"
          className="admin-btn ghost"
          onClick={handleClose}
          disabled={saving}
        >
          {cancelLabel}
        </button>
        <button
          type="button"
          className={`admin-btn ${tone === 'danger' ? 'danger' : 'primary'}`}
          onClick={handleConfirm}
          disabled={saving}
        >
          {saving ? <Loader2 size={14} className="spin" /> : null}
          {saving ? 'Working...' : confirmLabel}
        </button>
      </div>
    </ModalShell>
  );
};
