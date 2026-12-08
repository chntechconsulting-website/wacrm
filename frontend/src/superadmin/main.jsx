import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { AdminAuthProvider } from './AuthContext';
import AdminApp from './AdminApp';
import './superadmin.css';

// The Super Admin portal is a separate frontend entry (admin.html), not a
// route inside the company CRM. It is served at the root of
// admin.wapluscrm.in in production and at /superadmin in the Vite dev server.
const ALLOWED_HOSTS = new Set([
  'admin.wapluscrm.in',
  'localhost',
  '127.0.0.1',
]);

const isLocalhost = (hostname) =>
  hostname === 'localhost' || hostname === '127.0.0.1' || hostname === '[::1]';

// Mutual route isolation: even if admin.html is reachable on the company CRM
// domain (for example a misconfigured static host), the platform console must
// refuse to boot there. The API itself enforces authentication separately.
const hostAllowed =
  ALLOWED_HOSTS.has(window.location.hostname) || isLocalhost(window.location.hostname);

const basename = window.location.pathname.startsWith('/superadmin')
  ? '/superadmin'
  : '/';

const root = ReactDOM.createRoot(document.getElementById('superadmin-root'));

if (!hostAllowed) {
  root.render(
    <div className="sa-domain-guard">
      <div className="sa-domain-guard-card">
        <img
          className="sa-domain-guard-mascot"
          src="/mascot/pingo-error.png"
          alt="Pingo holding an unplugged cable"
        />
        <div className="sa-domain-guard-code">404</div>
        <h1>Page not found</h1>
        <p>
          The platform console is only available on the Super Admin domain.
        </p>
        <a href="https://wapluscrm.in">Go to WA!CRM</a>
      </div>
    </div>,
  );
} else {
  root.render(
    <React.StrictMode>
      <BrowserRouter basename={basename}>
        <AdminAuthProvider>
          <AdminApp />
        </AdminAuthProvider>
      </BrowserRouter>
    </React.StrictMode>,
  );
}
