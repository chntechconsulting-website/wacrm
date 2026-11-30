import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertCircle, ArrowLeft, KeyRound, Mail, Send } from 'lucide-react';
import api, { getErrorMessage } from '../api';
import { Spinner, SuccessBanner } from '../components/UI';
import AuthShell from '../components/AuthShell';

const ForgotPassword = () => {
  const [login, setLogin] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  const onSubmit = async (event) => {
    event.preventDefault();
    setError('');
    setMessage('');
    setSubmitting(true);
    try {
      const response = await api.post('/superadmin/auth/forgot-password', {
        login: login.trim(),
      });
      setMessage(
        response.data?.message ||
          'If the account exists, a password reset link has been sent.',
      );
    } catch (err) {
      setError(getErrorMessage(err, 'Unable to start a password reset.'));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AuthShell>
      <div className="sa-auth-head">
        <span className="sa-auth-icon">
          <KeyRound size={22} />
        </span>
        <h2>Reset your password</h2>
        <p>
          Enter your Super Admin username or email. A single-use reset link is
          sent only when the account exists.
        </p>
      </div>

      {error ? (
        <div className="sa-auth-error" role="alert">
          <AlertCircle size={16} />
          <span>{error}</span>
        </div>
      ) : null}
      <SuccessBanner message={message} />

      <form onSubmit={onSubmit} className="sa-form">
        <label className="sa-field">
          <span>Username or email</span>
          <div className="sa-input-wrap">
            <Mail size={16} className="sa-input-icon" />
            <input
              type="text"
              value={login}
              onChange={(event) => setLogin(event.target.value)}
              placeholder="platform.admin"
              autoComplete="username"
              required
              autoFocus
            />
          </div>
        </label>

        <button type="submit" className="sa-btn sa-btn-primary sa-btn-block" disabled={submitting}>
          {submitting ? <Spinner size={17} /> : <Send size={16} />}
          {submitting ? 'Sending…' : 'Send reset link'}
        </button>
      </form>

      <p className="sa-auth-help">
        Reset links expire automatically and can be used once. If SMTP is not
        configured on the server, use the documented CLI recovery procedure.
      </p>

      <Link to="/login" className="sa-auth-back">
        <ArrowLeft size={15} /> Back to sign in
      </Link>
    </AuthShell>
  );
};

export default ForgotPassword;
