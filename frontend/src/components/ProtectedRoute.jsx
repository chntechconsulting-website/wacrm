import React from 'react';
import { Navigate, Outlet } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { isBdOnlyUser, canAccessWhatsAppInbox } from '../utils/roleHome';
import { RefreshCw, AlertCircle, LogOut } from 'lucide-react';

const ProtectedRoute = ({ allowedRoles = [], requiredModule = null, requiredAction = 'view', blockBd = false, whatsappInboxOnly = false }) => {
  const { user, loading, authError, retryAuth, logout } = useAuth();

  if (loading) {
    return (
      <div className="loading-screen" style={{
        minHeight: '100vh',
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        backgroundColor: '#0f172a',
        color: '#94a3b8',
        gap: '16px',
        padding: '24px',
        textAlign: 'center'
      }}>
        <div className="spinner" style={{
          width: '42px',
          height: '42px',
          border: '3px solid rgba(56, 189, 248, 0.2)',
          borderTopColor: '#38bdf8',
          borderRadius: '50%',
          animation: 'spin 0.8s linear infinite'
        }}></div>
        <p style={{ margin: 0, fontSize: '0.95rem', fontWeight: 600, color: '#f8fafc' }}>
          Loading application...
        </p>
      </div>
    );
  }

  // If there was an unrecoverable connection failure during startup and no cached session:
  if (authError && !user) {
    return (
      <div className="loading-screen" style={{
        minHeight: '100vh',
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        backgroundColor: '#0f172a',
        color: '#cbd5e1',
        gap: '18px',
        padding: '24px',
        textAlign: 'center'
      }}>
        <div style={{
          width: '54px',
          height: '54px',
          borderRadius: '16px',
          backgroundColor: 'rgba(239, 68, 68, 0.15)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          color: '#f87171'
        }}>
          <AlertCircle size={28} />
        </div>
        <div style={{ maxWidth: '420px' }}>
          <h3 style={{ margin: '0 0 8px', color: '#ffffff', fontSize: '1.15rem', fontWeight: 700 }}>
            Unable to Connect to Server
          </h3>
          <p style={{ margin: 0, fontSize: '0.85rem', color: '#94a3b8', lineHeight: 1.5 }}>
            {authError.includes('timeout') 
              ? 'The server took too long to respond. Please verify your connection or retry.'
              : 'The CRM backend service is temporarily restarting or unreachable. Please try again in a moment.'}
          </p>
        </div>
        <div style={{ display: 'flex', gap: '12px', marginTop: '6px' }}>
          <button
            type="button"
            onClick={retryAuth}
            style={{
              padding: '10px 18px',
              borderRadius: '8px',
              border: 'none',
              backgroundColor: '#2563eb',
              color: '#ffffff',
              fontSize: '0.85rem',
              fontWeight: 700,
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px'
            }}
          >
            <RefreshCw size={15} />
            <span>Retry Connection</span>
          </button>
          <button
            type="button"
            onClick={() => {
              logout();
              window.location.href = '/login';
            }}
            style={{
              padding: '10px 16px',
              borderRadius: '8px',
              border: '1px solid #334155',
              backgroundColor: 'transparent',
              color: '#94a3b8',
              fontSize: '0.85rem',
              fontWeight: 600,
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px'
            }}
          >
            <LogOut size={15} />
            <span>Go to Login</span>
          </button>
        </div>
      </div>
    );
  }

  if (!user) {
    return <Navigate to="/login" replace />;
  }

  // BD employees and managers have a dedicated dashboard. Never render the
  // generic CRM dashboard for them or send them back after a direct URL hit.
  if (requiredModule === 'dashboard' && isBdOnlyUser(user)) {
    return <Navigate to="/business-development" replace />;
  }

  // System Administrator has super-access across every module
  if (user.role === 'ADMIN') {
    return <Outlet />;
  }

  // Business Development is an independent department with no Quotation
  // access. This mirrors the backend 403 so a direct URL cannot render the
  // quotation workspace even though the sidebar never links to it.
  if (
    blockBd &&
    (user.bd_access === true || ['BD_EXECUTIVE', 'BD', 'BD_MANAGER'].includes((user.role || '').toUpperCase()))
  ) {
    return (
      <div className="unauthorized-container" style={{ padding: '60px 20px', textAlign: 'center' }}>
        <h2 style={{ color: 'var(--danger)', marginBottom: '12px' }}>Access Denied (403 Forbidden)</h2>
        <p style={{ color: 'var(--text-muted)', fontSize: '1rem' }}>
          The Quotation module is not available to the Business Development department.
          Use the Document Sign module instead.
        </p>
      </div>
    );
  }

  // The Meta App Review account has no dashboard. Send it straight to the
  // only data surface it is allowed to use.
  if (user.role === 'META_REVIEWER' && requiredModule === 'dashboard') {
    return <Navigate to="/communication/whatsapp" replace />;
  }

  // The WhatsApp Business Inbox is a sales workspace. The shared send and
  // lead-chat APIs stay available to other departments; this guard only blocks
  // the inbox page itself.
  if (whatsappInboxOnly && !canAccessWhatsAppInbox(user)) {
    return (
      <div className="unauthorized-container" style={{ padding: '60px 20px', textAlign: 'center' }}>
        <h2 style={{ color: 'var(--danger)', marginBottom: '12px' }}>Access Denied (403 Forbidden)</h2>
        <p style={{ color: 'var(--text-muted)', fontSize: '1rem' }}>
          The WhatsApp Business Inbox is available only to the Sales team and administrators.
        </p>
      </div>
    );
  }

  // Dynamic Module Permission Check with resilient role fallback
  if (requiredModule) {
    const normRole = (user.role || '').toUpperCase();
    const normDept = String(user?.department || '').trim().toUpperCase().replace(/[-\s]+/g, '_');
    const isSalesManager = normRole === 'SALES_MANAGER' || normRole === 'MANAGER';
    const isSalesExec = normRole === 'SALES_EXECUTIVE' || normRole === 'SALES' || normRole === 'EMPLOYEE';
    // SALES_LEAD only falls back to sales modules when it is a Sales-department
    // account; the backend still enforces the authoritative scope.
    const isSalesLead = normRole === 'SALES_LEAD' && (!normDept || normDept === 'SALES');
    const isSalesRole = isSalesManager || isSalesExec || isSalesLead;
    const isSupportRole = ['SUPPORT_MANAGER', 'SUPPORT_EXECUTIVE', 'SUPPORT'].includes(normRole);
    const isFinance = normRole === 'FINANCE' || (user?.department || '').toUpperCase() === 'FINANCE';
    // Business Development is an independent department. Its only data surface
    // is the Document Sign module; it has no access to quotations.
    const isBdRole = ['BD_EXECUTIVE', 'BD', 'BD_MANAGER'].includes(normRole) || user?.bd_access === true;

    const isCoreSalesModule = isSalesRole && ['dashboard', 'leads', 'brochure_downloads', 'customers', 'contacts', 'quotations', 'calls', 'whatsapp', 'followups', 'activities'].includes(requiredModule);
    const isSalesManagerModule = isSalesManager && ['invoices', 'reports', 'analytics', 'employees'].includes(requiredModule);
    const isCoreSupportModule = isSupportRole && ['dashboard', 'customers', 'contacts', 'support_tickets', 'calls', 'whatsapp', 'activities'].includes(requiredModule);
    const isFinanceModule = isFinance && ['dashboard', 'finance', 'payments', 'invoices', 'customers', 'subscriptions', 'refunds', 'reports'].includes(requiredModule);
    const isBdModule = isBdRole && requiredModule === 'document_sign';

    const modPerm = user.permissions?.[requiredModule];
    const hasAccess = modPerm?.has_access === true || isCoreSalesModule || isSalesManagerModule || isCoreSupportModule || isFinanceModule || isBdModule;

    if (!hasAccess) {
      return (
        <div className="unauthorized-container" style={{ padding: '60px 20px', textAlign: 'center' }}>
          <h2 style={{ color: 'var(--danger)', marginBottom: '12px' }}>Access Denied (403 Forbidden)</h2>
          <p style={{ color: 'var(--text-muted)', fontSize: '1rem' }}>
            Your assigned role does not have access permissions for module: <strong>{requiredModule}</strong>.
          </p>
        </div>
      );
    }

    if (modPerm && requiredAction && modPerm[`can_${requiredAction}`] === false) {
      return (
        <div className="unauthorized-container" style={{ padding: '60px 20px', textAlign: 'center' }}>
          <h2 style={{ color: 'var(--danger)', marginBottom: '12px' }}>Access Denied (403 Forbidden)</h2>
          <p style={{ color: 'var(--text-muted)', fontSize: '1rem' }}>
            Your assigned role does not have permission to <strong>{requiredAction}</strong> in module: <strong>{requiredModule}</strong>.
          </p>
        </div>
      );
    }
  }

  // Fallback role-based check
  if (allowedRoles.length > 0 && !allowedRoles.includes(user.role)) {
    return (
      <div className="unauthorized-container" style={{ padding: '60px 20px', textAlign: 'center' }}>
        <h2 style={{ color: 'var(--danger)', marginBottom: '12px' }}>Access Denied</h2>
        <p style={{ color: 'var(--text-muted)' }}>You do not have permission to view this page.</p>
      </div>
    );
  }

  return <Outlet />;
};

export default ProtectedRoute;
