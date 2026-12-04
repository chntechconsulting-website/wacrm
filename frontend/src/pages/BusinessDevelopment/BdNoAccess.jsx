import React from 'react';
import { Link } from 'react-router-dom';
import { ShieldAlert } from 'lucide-react';

/**
 * Explicit no-access state for the Business Development workspace.
 *
 * A normal Admin does not automatically own the BD department. Redirecting the
 * URL to /dashboard made a typed or bookmarked link look broken, so show the
 * access boundary instead of silently moving the user.
 */
const BdNoAccess = ({ pageName = 'Business Development' }) => (
  <div className="page-container" style={{ paddingBottom: '40px' }}>
    <div
      style={{
        maxWidth: '620px',
        margin: '48px auto',
        padding: '28px',
        background: '#ffffff',
        border: '1px solid var(--border-color)',
        borderRadius: '14px',
        boxShadow: 'var(--shadow-sm)',
        textAlign: 'center'
      }}
    >
      <div
        style={{
          width: '52px',
          height: '52px',
          margin: '0 auto 14px',
          borderRadius: '50%',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          backgroundColor: '#fff7ed',
          color: '#c2410c'
        }}
      >
        <ShieldAlert size={26} />
      </div>
      <h1 style={{ fontSize: '1.25rem', fontWeight: '800', margin: '0 0 8px', color: 'var(--text-main)' }}>
        Business Development access required
      </h1>
      <p style={{ margin: '0 0 18px', color: 'var(--text-muted)', lineHeight: 1.6 }}>
        Your account does not have access to the {pageName} workspace. Business
        Development is a separate department and is not granted automatically to
        Sales or Admin users.
      </p>
      <Link
        to="/dashboard"
        className="btn btn-primary"
        style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}
      >
        Back to my dashboard
      </Link>
    </div>
  </div>
);

export default BdNoAccess;
