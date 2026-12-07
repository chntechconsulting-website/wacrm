import React, { useState } from 'react';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import {
  AlertCircle,
  ArrowRight,
  Check,
  CheckCircle2,
  Eye,
  EyeOff,
  Fingerprint,
  Globe,
  KeyRound,
  Lock,
  Mail,
  ShieldCheck,
  Sparkles,
  User,
} from 'lucide-react';
import { useAdminAuth } from '../AuthContext';
import api, { getErrorMessage } from '../api';
import { Modal } from '../components/UI';
import './Login.css';

const Login = () => {
  const {
    user,
    login,
    verifyTwoFactor,
    twoFactorChallenge,
    cancelTwoFactor,
  } = useAdminAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const from = location.state?.from || '/dashboard';

  const [loginId, setLoginId] = useState('');
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [rememberMe, setRememberMe] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [challengeExpiresIn, setChallengeExpiresIn] = useState(null);

  const [forgotModalOpen, setForgotModalOpen] = useState(false);
  const [forgotLogin, setForgotLogin] = useState('');
  const [forgotSending, setForgotSending] = useState(false);
  const [forgotSent, setForgotSent] = useState(false);
  const [forgotMessage, setForgotMessage] = useState('');
  const [forgotError, setForgotError] = useState('');

  if (user && !twoFactorChallenge) {
    return <Navigate to="/dashboard" replace />;
  }

  const handleSubmit = async (event) => {
    event.preventDefault();
    setError('');
    setSubmitting(true);
    try {
      const result = await login(loginId.trim(), password);
      if (result?.twoFactorRequired) {
        setChallengeExpiresIn(result.challengeExpiresIn || null);
        setCode('');
        return;
      }
      navigate(from, { replace: true });
    } catch (err) {
      setError(getErrorMessage(err, 'Unable to sign in. Please try again.'));
    } finally {
      setSubmitting(false);
    }
  };

  const handleVerify = async (event) => {
    event.preventDefault();
    setError('');
    setSubmitting(true);
    try {
      await verifyTwoFactor(code.trim());
      navigate(from, { replace: true });
    } catch (err) {
      setError(getErrorMessage(err, 'Invalid verification code.'));
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancelTwoFactor = () => {
    cancelTwoFactor();
    setCode('');
    setError('');
    setChallengeExpiresIn(null);
  };

  const openForgotModal = () => {
    setForgotLogin(loginId);
    setForgotSent(false);
    setForgotMessage('');
    setForgotError('');
    setForgotModalOpen(true);
  };

  const handleSendReset = async (event) => {
    event.preventDefault();
    setForgotSending(true);
    setForgotError('');
    try {
      const response = await api.post('/superadmin/auth/forgot-password', {
        login: forgotLogin.trim(),
      });
      setForgotMessage(
        response.data?.message ||
          'If the account exists, a password reset link has been sent.',
      );
      setForgotSent(true);
    } catch (err) {
      setForgotError(
        getErrorMessage(err, 'Unable to start a password reset.'),
      );
    } finally {
      setForgotSending(false);
    }
  };

  return (
    <div className="sa-login-page">
      <div className="sa-login-backdrop-grid" aria-hidden="true" />

      <div className="sa-login-container">
        {/* Left Side: Brand & Showcase */}
        <aside className="sa-login-showcase">
          <div className="sa-showcase-bg-pattern" aria-hidden="true" />
          <div className="sa-showcase-glow" aria-hidden="true" />

          <div className="sa-showcase-content">
            <div className="sa-showcase-topbar">
              <div className="sa-brand sa-brand-login">
                <div className="sa-brand-mark sa-brand-mark-lg">
                  <span>WA</span>
                  <i className="sa-brand-bang">!</i>
                </div>
                <div className="sa-brand-text">
                  <strong>WA!CRM</strong>
                  <span className="sa-brand-sub">Platform Console</span>
                </div>
              </div>

              <span className="sa-showcase-status">
                <span className="sa-showcase-status-dot" aria-hidden="true" />
                Control Plane
              </span>
            </div>

            <div className="sa-showcase-hero">
              <span className="sa-showcase-pill">
                <Sparkles size={13} />
                <span>Super Admin Portal</span>
              </span>
              <h1>
                Enterprise Multi-Tenant
                <br />
                Administration
              </h1>
              <p>
                Centralized control plane for provisioning companies, managing
                subscriptions, monitoring platform resource limits, and inspecting
                system health.
              </p>
            </div>

            <div className="sa-showcase-features">
              <div className="sa-showcase-feature-item">
                <div className="sa-feature-icon">
                  <ShieldCheck size={18} />
                </div>
                <div>
                  <strong>Strict Architecture Isolation</strong>
                  <span>
                    Completely separated from tenant company CRM workflows and
                    databases.
                  </span>
                </div>
              </div>
              <div className="sa-showcase-feature-item">
                <div className="sa-feature-icon">
                  <Fingerprint size={18} />
                </div>
                <div>
                  <strong>Granular Privilege &amp; Audit Trail</strong>
                  <span>
                    Immutable audit logging across all company and subscription
                    events.
                  </span>
                </div>
              </div>
            </div>

            <div className="sa-showcase-target">
              <div className="sa-showcase-domain-wrap">
                <Globe size={13} aria-hidden="true" />
                <span>Target Domain</span>
                <code>admin.wapluscrm.in</code>
              </div>
              <span className="sa-showcase-env-tag">Zero-Trust Auth</span>
            </div>
          </div>
        </aside>

        {/* Right Side: Login Form */}
        <main className="sa-login-form-pane">
          <div className="sa-login-card">
            {/* Mobile Brand */}
            <div className="sa-mobile-brand">
              <div className="sa-brand-mark">
                <span>WA</span>
                <i className="sa-brand-bang">!</i>
              </div>
              <div className="sa-brand-text">
                <strong>WA!CRM</strong>
                <span className="sa-brand-sub">Super Admin</span>
              </div>
            </div>

            <div className="sa-login-header">
              <h2>
                {twoFactorChallenge
                  ? 'Two-factor verification'
                  : 'Super Admin Sign In'}
              </h2>
              <p>
                {twoFactorChallenge
                  ? 'Enter the 6-digit code from your authenticator app.'
                  : 'Enter your platform administrator credentials to continue.'}
              </p>
            </div>

            {!twoFactorChallenge ? (
              <div className="sa-security-callout">
                <div className="sa-security-callout-icon" aria-hidden="true">
                  <ShieldCheck size={18} />
                </div>
                <div className="sa-security-callout-text">
                  <strong>Protected platform console</strong>
                  <span>
                    Sign-in attempts, sessions and platform actions are audited.
                  </span>
                </div>
              </div>
            ) : null}

            {error ? (
              <div className="sa-auth-error" role="alert">
                <AlertCircle size={16} />
                <span>{error}</span>
              </div>
            ) : null}

            {!twoFactorChallenge ? (
              <form onSubmit={handleSubmit} className="sa-form">
                <div className="sa-field">
                  <label htmlFor="sa-login">Username or email</label>
                  <div className="sa-input-wrap">
                    <span className="sa-input-icon" aria-hidden="true">
                      <User size={16} />
                    </span>
                    <input
                      id="sa-login"
                      type="text"
                      required
                      value={loginId}
                      onChange={(e) => setLoginId(e.target.value)}
                      placeholder="platform.admin"
                      autoComplete="username"
                      autoFocus
                    />
                  </div>
                </div>

                <div className="sa-field">
                  <div className="sa-field-row">
                    <label htmlFor="sa-password">Password</label>
                    <button
                      type="button"
                      className="sa-forgot-link"
                      onClick={openForgotModal}
                    >
                      Forgot password?
                    </button>
                  </div>
                  <div className="sa-input-wrap">
                    <span className="sa-input-icon" aria-hidden="true">
                      <Lock size={16} />
                    </span>
                    <input
                      id="sa-password"
                      type={showPassword ? 'text' : 'password'}
                      required
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="Enter platform password"
                      autoComplete="current-password"
                    />
                    <button
                      type="button"
                      className="sa-input-action"
                      onClick={() => setShowPassword(!showPassword)}
                      aria-label={showPassword ? 'Hide password' : 'Show password'}
                    >
                      {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                    </button>
                  </div>
                </div>

                <div className="sa-login-options">
                  <label className="sa-checkbox-label">
                    <input
                      type="checkbox"
                      className="sa-checkbox-input"
                      checked={rememberMe}
                      onChange={(e) => setRememberMe(e.target.checked)}
                    />
                    <span className="sa-checkbox-box" aria-hidden="true">
                      {rememberMe ? <Check size={11} strokeWidth={3} /> : null}
                    </span>
                    <span>Remember this device for 30 days</span>
                  </label>
                </div>

                <button
                  type="submit"
                  className="sa-btn sa-btn-block sa-login-submit"
                  disabled={submitting}
                >
                  {submitting ? (
                    <span>Signing in…</span>
                  ) : (
                    <>
                      <span>Sign In to Super Admin</span>
                      <ArrowRight size={16} className="sa-login-submit-arrow" />
                    </>
                  )}
                </button>
              </form>
            ) : (
              <form onSubmit={handleVerify} className="sa-form">
                {challengeExpiresIn ? (
                  <p className="sa-2fa-expiry">
                    This challenge expires in {challengeExpiresIn} minute
                    {challengeExpiresIn === 1 ? '' : 's'}.
                  </p>
                ) : null}
                <div className="sa-field">
                  <label htmlFor="sa-2fa-code">Authenticator code</label>
                  <div className="sa-input-wrap">
                    <span className="sa-input-icon" aria-hidden="true">
                      <KeyRound size={16} />
                    </span>
                    <input
                      id="sa-2fa-code"
                      className="sa-code-input"
                      type="text"
                      inputMode="numeric"
                      pattern="[0-9]*"
                      maxLength={10}
                      required
                      value={code}
                      onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
                      placeholder="123456"
                      autoComplete="one-time-code"
                      autoFocus
                    />
                  </div>
                </div>
                <button
                  type="submit"
                  className="sa-btn sa-btn-block sa-login-submit"
                  disabled={submitting || code.length < 6}
                >
                  {submitting ? (
                    <span>Verifying…</span>
                  ) : (
                    <>
                      <span>Verify and continue</span>
                      <ArrowRight size={16} className="sa-login-submit-arrow" />
                    </>
                  )}
                </button>
                <button
                  type="button"
                  className="sa-btn sa-btn-secondary sa-btn-block"
                  onClick={handleCancelTwoFactor}
                  disabled={submitting}
                >
                  Use a different account
                </button>
              </form>
            )}

            <div className="sa-login-footer">
              <div className="sa-login-security-badges">
                <span title="TLS encrypted session">
                  <ShieldCheck size={13} /> TLS
                </span>
                <span title="Separate Super Admin identity">
                  <KeyRound size={13} /> Isolated identity
                </span>
                <span title="Append-only audit trail">
                  <CheckCircle2 size={13} /> Audited
                </span>
              </div>
              <p>© 2026 WA!CRM Enterprise Platform · All Rights Reserved.</p>
              <small>
                Restricted console for authorized platform super administrators
                only.
              </small>
            </div>
          </div>
        </main>
      </div>

      <Modal
        isOpen={forgotModalOpen}
        onClose={() => setForgotModalOpen(false)}
        title="Reset Super Admin Password"
        subtitle="Request a secure one-time password reset link"
      >
        {!forgotSent ? (
          <form onSubmit={handleSendReset} className="sa-form">
            <p className="sa-modal-text">
              Enter your Super Admin username or email. A reset link is sent only
              when the account exists.
            </p>
            {forgotError ? (
              <div className="sa-auth-error" role="alert">
                <AlertCircle size={16} />
                <span>{forgotError}</span>
              </div>
            ) : null}
            <div className="sa-field">
              <label htmlFor="sa-forgot-login">Username or email</label>
              <div className="sa-input-wrap">
                <span className="sa-input-icon" aria-hidden="true">
                  <Mail size={16} />
                </span>
                <input
                  id="sa-forgot-login"
                  type="text"
                  required
                  value={forgotLogin}
                  onChange={(e) => setForgotLogin(e.target.value)}
                  placeholder="platform.admin"
                  autoComplete="username"
                />
              </div>
            </div>
            <div className="sa-modal-actions">
              <button
                type="button"
                className="sa-btn sa-btn-secondary"
                onClick={() => setForgotModalOpen(false)}
              >
                Cancel
              </button>
              <button
                type="submit"
                className="sa-btn sa-btn-primary"
                disabled={forgotSending}
              >
                {forgotSending ? 'Sending…' : 'Send reset link'}
              </button>
            </div>
          </form>
        ) : (
          <div className="sa-reset-success">
            <div className="sa-success-icon-wrap">
              <CheckCircle2 size={32} />
            </div>
            <h4>Reset request received</h4>
            <p>{forgotMessage}</p>
            <button
              type="button"
              className="sa-btn sa-btn-primary"
              onClick={() => setForgotModalOpen(false)}
            >
              Return to Sign In
            </button>
          </div>
        )}
      </Modal>
    </div>
  );
};

export default Login;
