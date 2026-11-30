import React, { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  AlertCircle,
  Eye,
  EyeOff,
  Lock,
  LogOut,
  ShieldCheck,
} from 'lucide-react';
import { useAdminAuth } from '../AuthContext';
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

const ChangePassword = () => {
  const { user, logout, refreshMe } = useAdminAuth();
  const navigate = useNavigate();
  const forced = Boolean(user?.must_change_password);

  const [current, setCurrent] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [show, setShow] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  const checks = useMemo(() => passwordChecks(password), [password]);
  const classes = Object.values(checks).filter(Boolean).length;

  const onSubmit = async (event) => {
    event.preventDefault();
    setError('');
    if (password !== confirm) {
      setError('The two passwords do not match.');
      return;
    }
    setSubmitting(true);
    try {
      await api.post('/superadmin/auth/change-password', {
        current_password: current,
        new_password: password,
      });
      await refreshMe();
      navigate('/dashboard', { replace: true });
    } catch (err) {
      setError(getErrorMessage(err, 'Unable to change the password.'));
    } finally {
      setSubmitting(false);
    }
  };

  const handleSignOut = async () => {
    await logout();
    navigate('/login', { replace: true });
  };

  return (
    <AuthShell>
      <div className="sa-auth-head">
        <span className="sa-auth-icon">
          <ShieldCheck size={22} />
        </span>
        <h2>{forced ? 'Set a new password' : 'Change password'}</h2>
        <p>
          {forced
            ? 'Your account was created or reset by an administrator. Choose a private password before continuing.'
            : 'Update the password used to sign in to the platform console.'}
        </p>
      </div>

      {forced ? (
        <div className="sa-auth-notice">
          <Lock size={15} />
          Platform data stays locked until this password change is complete.
        </div>
      ) : null}

      {error ? (
        <div className="sa-auth-error" role="alert">
          <AlertCircle size={16} />
          <span>{error}</span>
        </div>
      ) : null}

      <form onSubmit={onSubmit} className="sa-form">
        <label className="sa-field">
          <span>Current password</span>
          <div className="sa-input-wrap">
            <Lock size={16} className="sa-input-icon" />
            <input
              type={show ? 'text' : 'password'}
              value={current}
              onChange={(event) => setCurrent(event.target.value)}
              autoComplete="current-password"
              required
              autoFocus
            />
            <button
              type="button"
              className="sa-input-action"
              onClick={() => setShow((visible) => !visible)}
              aria-label={show ? 'Hide passwords' : 'Show passwords'}
            >
              {show ? <EyeOff size={16} /> : <Eye size={16} />}
            </button>
          </div>
        </label>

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
            />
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
          <span>Confirm new password</span>
          <div className="sa-input-wrap">
            <Lock size={16} className="sa-input-icon" />
            <input
              type={show ? 'text' : 'password'}
              value={confirm}
              onChange={(event) => setConfirm(event.target.value)}
              autoComplete="new-password"
              required
            />
          </div>
        </label>

        <button
          type="submit"
          className="sa-btn sa-btn-primary sa-btn-block"
          disabled={submitting || classes < 3 || password.length < 12}
        >
          {submitting ? <Spinner size={17} /> : <ShieldCheck size={16} />}
          {submitting ? 'Updating…' : 'Update password'}
        </button>
      </form>

      <button type="button" className="sa-auth-back" onClick={handleSignOut}>
        <LogOut size={15} /> Sign out instead
      </button>
    </AuthShell>
  );
};

export default ChangePassword;
