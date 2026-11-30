import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertCircle,
  CheckCircle2,
  Fingerprint,
  KeyRound,
  Laptop,
  Loader2,
  Lock,
  LogOut,
  MonitorSmartphone,
  ShieldCheck,
  ShieldOff,
  Smartphone,
  Trash2,
  UserRound,
} from 'lucide-react';
import api, { getErrorMessage } from '../api';
import { useAdminAuth } from '../AuthContext';
import {
  CopyButton,
  ErrorBanner,
  SectionCard,
  Spinner,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';
import { formatDateTime, initials, timeAgo } from '../format';

const TwoFactorSection = () => {
  const { user, refreshMe } = useAdminAuth();
  const [setup, setSetup] = useState(null);
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [disableCode, setDisableCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  const startSetup = async () => {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const response = await api.post('/superadmin/auth/2fa/setup');
      setSetup(response.data);
    } catch (err) {
      setError(getErrorMessage(err, 'Unable to start two-factor setup.'));
    } finally {
      setBusy(false);
    }
  };

  const enable = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      await api.post('/superadmin/auth/2fa/enable', { code: code.trim() });
      await refreshMe();
      setSetup(null);
      setCode('');
      setMessage('Two-factor authentication is now enabled.');
    } catch (err) {
      setError(getErrorMessage(err, 'Invalid verification code.'));
    } finally {
      setBusy(false);
    }
  };

  const disable = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError('');
    setMessage('');
    try {
      await api.post('/superadmin/auth/2fa/disable', {
        password,
        code: disableCode.trim(),
      });
      await refreshMe();
      setPassword('');
      setDisableCode('');
      setMessage('Two-factor authentication has been disabled.');
    } catch (err) {
      setError(getErrorMessage(err, 'Unable to disable two-factor authentication.'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <SectionCard
      title="Two-factor authentication"
      subtitle="Time-based one-time passwords (TOTP)"
      icon={Fingerprint}
      action={
        <StatusBadge
          status={user?.totp_enabled ? 'ACTIVE' : 'DEACTIVATED'}
          label={user?.totp_enabled ? 'Enabled' : 'Disabled'}
        />
      }
    >
      <ErrorBanner message={error} />
      <SuccessBanner message={message} />

      {user?.totp_enabled ? (
        <form onSubmit={disable} className="sa-form sa-form-compact">
          <p className="sa-muted">
            Authenticator codes are required at every sign-in. To disable 2FA,
            confirm your password and a current 6-digit code.
          </p>
          <div className="sa-form-grid">
            <label className="sa-field">
              <span>Password</span>
              <div className="sa-input-wrap">
                <Lock size={15} className="sa-input-icon" />
                <input
                  type="password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  autoComplete="current-password"
                  required
                />
              </div>
            </label>
            <label className="sa-field">
              <span>Authenticator code</span>
              <div className="sa-input-wrap">
                <KeyRound size={15} className="sa-input-icon" />
                <input
                  type="text"
                  inputMode="numeric"
                  value={disableCode}
                  onChange={(event) =>
                    setDisableCode(event.target.value.replace(/\s/g, '').slice(0, 6))
                  }
                  placeholder="000000"
                  maxLength={6}
                  required
                />
              </div>
            </label>
          </div>
          <button type="submit" className="sa-btn sa-btn-danger-soft" disabled={busy}>
            {busy ? <Spinner size={15} /> : <ShieldOff size={15} />}
            Disable two-factor authentication
          </button>
        </form>
      ) : setup ? (
        <div className="sa-2fa-setup">
          <ol className="sa-setup-steps">
            <li>
              <strong>Add this account to your authenticator app.</strong>
              <p>Enter the secret manually or paste the provisioning URI.</p>
              <div className="sa-secret-box">
                <code>{setup.secret}</code>
                <CopyButton value={setup.secret} label="Copy secret" />
              </div>
              <div className="sa-uri-box">
                <code>{setup.otpauth_uri}</code>
                <CopyButton value={setup.otpauth_uri} label="Copy URI" />
              </div>
            </li>
            <li>
              <strong>Confirm with a 6-digit code.</strong>
              <form onSubmit={enable} className="sa-inline-form">
                <div className="sa-input-wrap">
                  <KeyRound size={15} className="sa-input-icon" />
                  <input
                    type="text"
                    inputMode="numeric"
                    value={code}
                    onChange={(event) =>
                      setCode(event.target.value.replace(/\s/g, '').slice(0, 6))
                    }
                    placeholder="000000"
                    maxLength={6}
                    className="sa-code-input"
                    autoFocus
                    required
                  />
                </div>
                <button type="submit" className="sa-btn sa-btn-primary" disabled={busy}>
                  {busy ? <Spinner size={15} /> : <CheckCircle2 size={15} />}
                  Enable 2FA
                </button>
              </form>
            </li>
          </ol>
          <button
            type="button"
            className="sa-btn sa-btn-ghost sa-btn-sm"
            onClick={() => {
              setSetup(null);
              setCode('');
            }}
          >
            Cancel setup
          </button>
        </div>
      ) : (
        <div className="sa-2fa-cta">
          <div>
            <strong>Add a second factor to this account</strong>
            <p>
              A TOTP code from Google Authenticator, Microsoft Authenticator,
              1Password or a compatible app protects the console even if the
              password is exposed.
            </p>
          </div>
          <button type="button" className="sa-btn sa-btn-primary" onClick={startSetup} disabled={busy}>
            {busy ? <Spinner size={15} /> : <ShieldCheck size={15} />}
            Set up 2FA
          </button>
        </div>
      )}
    </SectionCard>
  );
};

const SessionsSection = () => {
  const [sessions, setSessions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [revoking, setRevoking] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const response = await api.get('/superadmin/auth/sessions');
      setSessions(response.data?.items || []);
    } catch (err) {
      setError(getErrorMessage(err, 'Unable to load sessions.'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const revoke = async (sessionId) => {
    setRevoking(sessionId);
    setError('');
    try {
      await api.delete(`/superadmin/auth/sessions/${sessionId}`);
      await load();
    } catch (err) {
      setError(getErrorMessage(err, 'Unable to revoke the session.'));
    } finally {
      setRevoking(null);
    }
  };

  const handleLogoutAll = async () => {
    setRevoking('all');
    try {
      await api.post('/superadmin/auth/logout-all');
      window.location.assign(`${window.location.pathname.startsWith('/superadmin') ? '/superadmin' : ''}/login`);
    } catch (err) {
      setError(getErrorMessage(err, 'Unable to sign out all sessions.'));
      setRevoking(null);
    }
  };

  return (
    <SectionCard
      title="Active sessions"
      subtitle="Every Super Admin token is backed by a revocable server session"
      icon={MonitorSmartphone}
      action={
        <button
          type="button"
          className="sa-btn sa-btn-danger-soft sa-btn-sm"
          onClick={handleLogoutAll}
          disabled={revoking === 'all'}
        >
          <LogOut size={14} /> Sign out all
        </button>
      }
    >
      <ErrorBanner message={error} onRetry={load} />
      {loading ? (
        <div className="sa-inline-loader">
          <Loader2 size={16} className="sa-spin" /> Loading sessions…
        </div>
      ) : sessions.length ? (
        <div className="sa-session-list">
          {sessions.map((session) => (
            <div className={`sa-session ${session.is_current ? 'is-current' : ''}`} key={session.id}>
              <span className="sa-session-icon">
                {session.user_agent?.toLowerCase().includes('mobile') ? (
                  <Smartphone size={17} />
                ) : (
                  <Laptop size={17} />
                )}
              </span>
              <div className="sa-session-main">
                <div className="sa-session-title">
                  <strong>{session.is_current ? 'This device' : session.ip_address || 'Unknown device'}</strong>
                  {session.is_current ? <span className="sa-badge sa-badge-success">Current</span> : null}
                </div>
                <span className="sa-session-agent">{session.user_agent || 'No user agent recorded'}</span>
                <span className="sa-session-meta">
                  Started {formatDateTime(session.created_at)} · Last seen{' '}
                  {session.last_seen_at ? timeAgo(session.last_seen_at) : '—'} · Expires{' '}
                  {formatDateTime(session.expires_at)}
                </span>
              </div>
              {!session.is_current ? (
                <button
                  type="button"
                  className="sa-btn sa-btn-ghost sa-btn-sm"
                  onClick={() => revoke(session.id)}
                  disabled={revoking === session.id}
                >
                  {revoking === session.id ? <Spinner size={14} /> : <Trash2 size={14} />}
                  Revoke
                </button>
              ) : null}
            </div>
          ))}
        </div>
      ) : (
        <p className="sa-muted">No active sessions.</p>
      )}
    </SectionCard>
  );
};

const LoginHistorySection = () => {
  const [history, setHistory] = useState([]);
  const [error, setError] = useState('');

  useEffect(() => {
    api
      .get('/superadmin/auth/login-history', { params: { limit: 20 } })
      .then((response) => setHistory(response.data?.items || []))
      .catch((err) => setError(getErrorMessage(err, 'Unable to load login history.')));
  }, []);

  return (
    <SectionCard title="Recent sign-in attempts" subtitle="Password and 2FA outcomes">
      <ErrorBanner message={error} />
      {history.length ? (
        <div className="sa-table-wrap">
          <table className="sa-table">
            <thead>
              <tr>
                <th>Result</th>
                <th>Username</th>
                <th>Reason</th>
                <th>IP</th>
                <th>When</th>
              </tr>
            </thead>
            <tbody>
              {history.map((attempt) => (
                <tr key={attempt.id}>
                  <td>
                    <span className={`sa-badge ${attempt.success ? 'sa-badge-success' : 'sa-badge-danger'}`}>
                      {attempt.success ? 'Success' : 'Failed'}
                    </span>
                  </td>
                  <td>{attempt.username}</td>
                  <td className="sa-muted">{attempt.failure_reason || '—'}</td>
                  <td className="sa-muted">
                    <code className="sa-code">{attempt.ip_address || '—'}</code>
                  </td>
                  <td className="sa-muted">{formatDateTime(attempt.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="sa-muted">No sign-in attempts recorded.</p>
      )}
    </SectionCard>
  );
};

const Security = () => {
  const { user } = useAdminAuth();

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Account security</h2>
          <p>
            Manage the credentials, second factor and sessions attached to your
            Super Admin identity. These controls do not affect company CRM users.
          </p>
        </div>
        <Link to="/change-password" className="sa-btn sa-btn-secondary">
          <Lock size={15} /> Change password
        </Link>
      </div>

      <div className="sa-security-grid">
        <SectionCard title="Identity" subtitle="Platform account" icon={UserRound}>
          <div className="sa-identity">
            <span className="sa-avatar sa-avatar-xl">{initials(user?.full_name || user?.username)}</span>
            <div>
              <strong>{user?.full_name || user?.username}</strong>
              <span>{user?.email}</span>
              <span className="sa-badge sa-badge-info">Super Admin</span>
            </div>
          </div>
          <div className="sa-health-row">
            <span>Username</span>
            <code className="sa-code">{user?.username}</code>
          </div>
          <div className="sa-health-row">
            <span>Last sign-in</span>
            <strong>{formatDateTime(user?.last_login)}</strong>
          </div>
          <div className="sa-health-row">
            <span>Password changed</span>
            <strong>{formatDateTime(user?.password_changed_at)}</strong>
          </div>
          <div className="sa-health-row">
            <span>Account created</span>
            <strong>{formatDateTime(user?.created_at)}</strong>
          </div>
          {user?.must_change_password ? (
            <div className="sa-auth-notice">
              <AlertCircle size={15} /> A password change is required.
            </div>
          ) : null}
        </SectionCard>

        <TwoFactorSection />
      </div>

      <SessionsSection />
      <LoginHistorySection />
    </div>
  );
};

export default Security;
