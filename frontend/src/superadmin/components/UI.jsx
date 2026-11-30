import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  Check,
  ChevronLeft,
  ChevronRight,
  Inbox,
  Info,
  Loader2,
  RefreshCw,
  X,
} from 'lucide-react';
import { statusTone } from '../format';

export const Spinner = ({ size = 18 }) => (
  <Loader2 size={size} className="sa-spin" aria-hidden="true" />
);

export const PageLoader = ({ label = 'Loading platform data…' }) => (
  <div className="sa-page-loader">
    <div className="sa-loader-mark">
      <Spinner size={26} />
    </div>
    <p>{label}</p>
  </div>
);

export const InlineLoader = ({ label = 'Loading…' }) => (
  <div className="sa-inline-loader">
    <Spinner size={16} />
    <span>{label}</span>
  </div>
);

export const ErrorBanner = ({ message, onRetry }) => {
  if (!message) return null;
  return (
    <div className="sa-error-banner" role="alert">
      <AlertCircle size={18} />
      <span>{message}</span>
      {onRetry ? (
        <button type="button" className="sa-btn sa-btn-ghost sa-btn-sm" onClick={onRetry}>
          <RefreshCw size={14} /> Retry
        </button>
      ) : null}
    </div>
  );
};

export const SuccessBanner = ({ message }) => {
  if (!message) return null;
  return (
    <div className="sa-success-banner" role="status">
      <Check size={17} />
      <span>{message}</span>
    </div>
  );
};

export const EmptyState = ({ icon: Icon = Inbox, title, description, action }) => (
  <div className="sa-empty">
    <div className="sa-empty-icon">
      <Icon size={22} />
    </div>
    <h3>{title}</h3>
    {description ? <p>{description}</p> : null}
    {action || null}
  </div>
);

export const StatusBadge = ({ status, label }) => {
  const tone = statusTone(status);
  return (
    <span className={`sa-badge sa-badge-${tone}`}>
      <span className="sa-badge-dot" />
      {label || status || '—'}
    </span>
  );
};

export const SectionCard = ({
  title,
  subtitle,
  action,
  icon: Icon,
  children,
  className = '',
  padded = true,
}) => (
  <section className={`sa-card ${className}`.trim()}>
    {title || action ? (
      <header className="sa-card-head">
        <div className="sa-card-heading">
          {Icon ? (
            <span className="sa-card-icon">
              <Icon size={17} />
            </span>
          ) : null}
          <div>
            <h2>{title}</h2>
            {subtitle ? <p>{subtitle}</p> : null}
          </div>
        </div>
        {action ? <div className="sa-card-action">{action}</div> : null}
      </header>
    ) : null}
    <div className={padded ? 'sa-card-body' : ''}>{children}</div>
  </section>
);

export const StatCard = ({
  label,
  value,
  hint,
  icon: Icon,
  tone = 'indigo',
  footer,
  trend,
  trendPositive,
}) => (
  <article className={`sa-stat sa-stat-${tone}`}>
    <div className="sa-stat-top">
      <span className="sa-stat-label">{label}</span>
      {Icon ? (
        <span className="sa-stat-icon">
          <Icon size={18} />
        </span>
      ) : null}
    </div>
    <div className="sa-stat-value">{value}</div>
    {trend ? (
      <div className={`sa-stat-trend ${trendPositive ? 'is-up' : 'is-neutral'}`}>
        <span>{trend}</span>
      </div>
    ) : null}
    {hint ? <div className="sa-stat-hint">{hint}</div> : null}
    {footer ? <div className="sa-stat-footer">{footer}</div> : null}
  </article>
);

export const KeyValue = ({ label, children }) => (
  <div className="sa-key-value">
    <dt>{label}</dt>
    <dd>{children || '—'}</dd>
  </div>
);

export const Pagination = ({ page, pageSize, total, onChange }) => {
  const pages = Math.max(1, Math.ceil((Number(total) || 0) / Math.max(1, pageSize)));
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const to = Math.min(total, page * pageSize);
  return (
    <div className="sa-pagination">
      <span>
        {total === 0 ? 'No results' : `${from}–${to} of ${total}`}
      </span>
      <div className="sa-pagination-controls">
        <button
          type="button"
          className="sa-btn sa-btn-ghost sa-btn-icon"
          disabled={page <= 1}
          onClick={() => onChange(page - 1)}
          aria-label="Previous page"
        >
          <ChevronLeft size={16} />
        </button>
        <span className="sa-pagination-page">
          Page {page} / {pages}
        </span>
        <button
          type="button"
          className="sa-btn sa-btn-ghost sa-btn-icon"
          disabled={page >= pages}
          onClick={() => onChange(page + 1)}
          aria-label="Next page"
        >
          <ChevronRight size={16} />
        </button>
      </div>
    </div>
  );
};

export const Modal = ({ isOpen, onClose, title, subtitle, children, footer, maxWidth = '540px' }) => {
  useEffect(() => {
    const handleKey = (e) => {
      if (e.key === 'Escape' && isOpen) onClose();
    };
    if (isOpen) {
      document.body.style.overflow = 'hidden';
      window.addEventListener('keydown', handleKey);
    }
    return () => {
      document.body.style.overflow = '';
      window.removeEventListener('keydown', handleKey);
    };
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  return (
    <div className="sa-modal-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <div
        className="sa-modal-box"
        style={{ maxWidth }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="sa-modal-head">
          <div>
            <h3>{title}</h3>
            {subtitle ? <p className="sa-modal-subtitle">{subtitle}</p> : null}
          </div>
          <button
            type="button"
            className="sa-btn sa-btn-ghost sa-btn-icon"
            onClick={onClose}
            aria-label="Close dialog"
          >
            <X size={18} />
          </button>
        </div>
        <div className="sa-modal-body">{children}</div>
        {footer ? <div className="sa-modal-foot">{footer}</div> : null}
      </div>
    </div>
  );
};

export const Drawer = ({ isOpen, onClose, title, subtitle, children, footer, width = '520px' }) => {
  useEffect(() => {
    const handleKey = (e) => {
      if (e.key === 'Escape' && isOpen) onClose();
    };
    if (isOpen) {
      document.body.style.overflow = 'hidden';
      window.addEventListener('keydown', handleKey);
    }
    return () => {
      document.body.style.overflow = '';
      window.removeEventListener('keydown', handleKey);
    };
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  return (
    <div className="sa-drawer-backdrop" onClick={onClose}>
      <aside
        className="sa-drawer"
        style={{ width }}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
      >
        <div className="sa-drawer-head">
          <div>
            <h3>{title}</h3>
            {subtitle ? <p className="sa-drawer-subtitle">{subtitle}</p> : null}
          </div>
          <button
            type="button"
            className="sa-btn sa-btn-ghost sa-btn-icon"
            onClick={onClose}
            aria-label="Close drawer"
          >
            <X size={18} />
          </button>
        </div>
        <div className="sa-drawer-body">{children}</div>
        {footer ? <div className="sa-drawer-foot">{footer}</div> : null}
      </aside>
    </div>
  );
};

export const DemoToast = ({ message, visible, onClose }) => {
  useEffect(() => {
    if (!visible) return;
    const timer = setTimeout(() => onClose(), 3500);
    return () => clearTimeout(timer);
  }, [visible, onClose]);

  if (!visible) return null;

  return (
    <div className="sa-toast" role="status">
      <div className="sa-toast-content">
        <Info size={16} className="sa-toast-icon" />
        <span>{message}</span>
      </div>
      <button type="button" className="sa-toast-close" onClick={onClose} aria-label="Dismiss">
        <X size={14} />
      </button>
    </div>
  );
};
