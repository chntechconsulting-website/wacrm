import React, { useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  Eye,
  EyeOff,
  KeyRound,
  Lock,
  ShieldCheck,
} from 'lucide-react';
import api, { getErrorMessage } from '../api';
import { Spinner } from '../components/UI';
import AuthShell from '../components/AuthShell';

const passwordChecks = (value) => ({
  length: value.length >= 12,
  lower: /[a-z]/.test(value),
  upper: /[A-Z]/.test(value),
  digit: /\d/.test(value),
  special: /[^A-Za-z0-9]/.test(value),
});

const ResetPassword = () => {
  const [params] = useSearchParams();
  const token = params.get('token') || '';
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [show, setShow] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [done, setDone] = useState(false);

  const checks = useMemo(() => passwordChecks(password), [password]);
  const classes = Object.values(checks).filter(Boolean).length;
  const strengthOk = checks.length && classes >= 3;

  const onSubmit = async (event) => {
    event.preventDefault();
    setError('');
    if (password !== confirm) {
      setError('The two passwords do not match.');
      return;
    }
    if (!strengthOk) {
      setError('Choose a stronger password that meets the requirements below.');
      return;
    }
    setSubmitting(true);
    try {
      await api.post('/superadmin/auth/reset-password', {
        token,
        new_password: password,
      });
      setDone(true);
    } catch (err) {
      setError(getErrorMessage(err, 'Unable to reset the password.'));
    } finally {
      setSubmitting(false);
    }
  };

  if (!token) {
    return (
      <AuthShell>
        <div className="sa-auth-head">
          <span className="sa-auth-icon is-danger">
            <AlertCircle size={22} />
          </span>
          <h2>Reset link is missing</h2>
          <p>Open the link from your reset email again, or request a new one.</p>
        </div>
        <Link to="/forgot-password" className="sa-btn sa-btn-primary sa-btn-block">
          Request a new link
        </Link>
        <Link to="/login" className="sa-auth-back">
          <ArrowLeft size={15} /> Back to sign in
        </Link>
      </AuthShell>
    );
  }

  return (
    <AuthShell>
      {done ? (
        <>
          <div className="sa-auth-head">
            <span className="sa-auth-icon is-success">
              <CheckCircle2 size={22} />
            </span>
            <h2>Password updated</h2>
            <p>
              Your password was reset and every existing Super Admin session was
              revoked. Sign in with the new password.
            </p>
          </div>
          <Link to="/login" className="sa-btn sa-btn-primary sa-btn-block">
            <ShieldCheck size={16} /> Go to sign in
          </Link>
        </>
      ) : (
        <>
          <div className="sa-auth-head">
            <span className="sa-auth-icon">
              <KeyRound size={22} />
            </span>
            <h2>Choose a new password</h2>
            <p>This link can be used once. All sessions will be signed out.</p>
          </div>

          {error ? (
            <div className="sa-auth-error" role="alert">
              <AlertCircle size={16} />
              <span>{error}</span>
            </div>
          ) : null}

          <form onSubmit={onSubmit} className="sa-form">
            <label className="sa-field">
              <span>New password</span>
              <div className="sa-input-wrap">
                <Lock size={16} className="sa-input-icon" />
                <input
                  type={show ? 'text' : 'password'}
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder="At least 12 characters"
                  autoComplete="new-password"
                  required
                  autoFocus
                />
                <button
                  type="button"
                  className="sa-input-action"
                  onClick={() => setShow((visible) => !visible)}
                  aria-label={show ? 'Hide password' : 'Show password'}
                >
                  {show ? <EyeOff size={16} /> : <Eye size={16} />}
                </button>
              </div>
            </label>

            <div className="sa-password-meter">
              <div className={`sa-password-bar strength-${Math.min(classes, 5)}`}>
                <span />
              </div>
              <div className="sa-password-rules">
                <span className={checks.length ? 'is-ok' : ''}>12+ characters</span>
                <span className={checks.lower && checks.upper ? 'is-ok' : ''}>
                  Upper &amp; lowercase
                </span>
                <span className={checks.digit ? 'is-ok' : ''}>Number</span>
                <span className={checks.special ? 'is-ok' : ''}>Special character</span>
              </div>
            </div>

            <label className="sa-field">
              <span>Confirm password</span>
              <div className="sa-input-wrap">
                <Lock size={16} className="sa-input-icon" />
                <input
                  type={show ? 'text' : 'password'}
                  value={confirm}
                  onChange={(event) => setConfirm(event.target.value)}
                  placeholder="Repeat the new password"
                  autoComplete="new-password"
                  required
                />
              </div>
            </label>

            <button type="submit" className="sa-btn sa-btn-primary sa-btn-block" disabled={submitting}>
              {submitting ? <Spinner size={17} /> : <ShieldCheck size={16} />}
              {submitting ? 'Updating…' : 'Reset password'}
            </button>
          </form>

          <Link to="/login" className="sa-auth-back">
            <ArrowLeft size={15} /> Back to sign in
          </Link>
        </>
      )}
    </AuthShell>
  );
};

export default ResetPassword;
