import React, { useEffect, useState } from 'react';
import { QRCodeSVG } from 'qrcode.react';
import {
  Check,
  Copy,
  KeyRound,
  Loader2,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from 'lucide-react';
import API from '../services/api';
import './TwoFactorSettings.css';

const normalizeCode = (value) =>
  (value || '').replace(/\s/g, '').replace(/-/g, '').toUpperCase();

const TwoFactorSettings = () => {
  const [status, setStatus] = useState(null);
  const [mode, setMode] = useState('idle'); // idle | setup | recovery | disable
  const [setup, setSetup] = useState(null);
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [recoveryCodes, setRecoveryCodes] = useState([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let cancelled = false;
    API.get('/auth/2fa/status', { skipCache: true })
      .then((response) => {
        if (!cancelled) {
          setStatus(response.data);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(
            err.response?.data?.detail ||
              'Unable to load the two-factor authentication status.'
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const resetForm = () => {
    setMode('idle');
    setSetup(null);
    setCode('');
    setPassword('');
    setRecoveryCodes([]);
    setError('');
    setCopied(false);
  };

  const startSetup = async () => {
    setBusy(true);
    setError('');
    try {
      const response = await API.post('/auth/2fa/setup');
      setSetup(response.data);
      setMode('setup');
      setCode('');
    } catch (err) {
      setError(
        err.response?.data?.detail ||
          'Unable to start two-factor authentication setup.'
      );
    } finally {
      setBusy(false);
    }
  };

  const enable = async (event) => {
    event.preventDefault();
    const normalized = normalizeCode(code);
    if (normalized.length !== 6) {
      setError('Enter the 6-digit code from your authenticator app.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const response = await API.post('/auth/2fa/enable', {
        code: normalized,
      });
      setRecoveryCodes(response.data.recovery_codes || []);
      setStatus({ enabled: true });
      setMode('recovery');
      setCode('');
    } catch (err) {
      setError(
        err.response?.data?.detail ||
          'That code was not accepted. Check the time on your phone and try again.'
      );
    } finally {
      setBusy(false);
    }
  };

  const disable = async (event) => {
    event.preventDefault();
    if (!password) {
      setError('Enter your current password.');
      return;
    }
    if (normalizeCode(code).length < 6) {
      setError('Enter a current authenticator code or a recovery code.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      await API.post('/auth/2fa/disable', {
        password,
        code: normalizeCode(code),
      });
      setStatus({ enabled: false });
      resetForm();
    } catch (err) {
      setError(
        err.response?.data?.detail ||
          'Unable to disable two-factor authentication.'
      );
    } finally {
      setBusy(false);
    }
  };

  const copyRecoveryCodes = async () => {
    try {
      await navigator.clipboard.writeText(recoveryCodes.join('\n'));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setError('Copy failed. Select the codes and save them manually.');
    }
  };

  const enabled = Boolean(status?.enabled);

  return (
    <div className="two-factor-panel">
      <div className="two-factor-head">
        <span className={`two-factor-icon ${enabled ? 'on' : 'off'}`}>
          {enabled ? <ShieldCheck size={18} /> : <ShieldAlert size={18} />}
        </span>
        <div className="two-factor-copy">
          <h4>Two-factor authentication</h4>
          <p>
            Protect your account with a 6-digit code from an authenticator app
            in addition to your password.
          </p>
        </div>
        <span className={`two-factor-state ${enabled ? 'on' : 'off'}`}>
          {status === null ? 'Checking…' : enabled ? 'Enabled' : 'Not enabled'}
        </span>
      </div>

      {error && (
        <div className="two-factor-error" role="alert">
          <XCircle size={16} />
          <span>{error}</span>
        </div>
      )}

      {mode === 'idle' && status !== null && (
        <div className="two-factor-actions">
          {enabled ? (
            <>
              <span className="two-factor-hint">
                Authenticator sign-in is active. Keep your recovery codes in a
                safe place.
              </span>
              <button
                type="button"
                className="two-factor-btn danger"
                onClick={() => {
                  setMode('disable');
                  setError('');
                  setCode('');
                  setPassword('');
                }}
              >
                Disable 2FA
              </button>
            </>
          ) : (
            <>
              <span className="two-factor-hint">
                Recommended for Admin and Manager accounts that can see
                customer data.
              </span>
              <button
                type="button"
                className="two-factor-btn primary"
                onClick={startSetup}
                disabled={busy}
              >
                {busy ? (
                  <Loader2 size={15} className="two-factor-spin" />
                ) : (
                  <KeyRound size={15} />
                )}
                Set up 2FA
              </button>
            </>
          )}
        </div>
      )}

      {mode === 'setup' && setup && (
        <div className="two-factor-setup">
          <div className="two-factor-qr">
            <QRCodeSVG
              value={setup.otpauth_uri}
              size={168}
              level="M"
              includeMargin
              bgColor="#ffffff"
              fgColor="#0f172a"
            />
          </div>
          <div className="two-factor-setup-copy">
            <p>
              Scan this QR code with Google Authenticator, Microsoft
              Authenticator, Authy or another TOTP app.
            </p>
            <p className="two-factor-secret-label">
              Can&apos;t scan? Enter this key manually:
            </p>
            <code className="two-factor-secret">{setup.secret}</code>
            <form onSubmit={enable} className="two-factor-form">
              <label htmlFor="two-factor-enable-code">
                Enter the 6-digit code shown by the app
              </label>
              <input
                id="two-factor-enable-code"
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                value={code}
                onChange={(event) =>
                  setCode(event.target.value.replace(/[^0-9]/g, '').slice(0, 6))
                }
                placeholder="000000"
                disabled={busy}
                autoFocus
              />
              <div className="two-factor-form-actions">
                <button
                  type="button"
                  className="two-factor-btn ghost"
                  onClick={resetForm}
                  disabled={busy}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="two-factor-btn primary"
                  disabled={busy}
                >
                  {busy && (
                    <Loader2 size={15} className="two-factor-spin" />
                  )}
                  Verify &amp; enable
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {mode === 'recovery' && (
        <div className="two-factor-recovery">
          <div className="two-factor-recovery-head">
            <ShieldCheck size={18} />
            <div>
              <strong>2FA is enabled. Save your recovery codes.</strong>
              <p>
                Each code works once if you lose access to your authenticator.
                They will not be shown again.
              </p>
            </div>
          </div>
          <div className="two-factor-code-grid">
            {recoveryCodes.map((recoveryCode) => (
              <code key={recoveryCode}>{recoveryCode}</code>
            ))}
          </div>
          <div className="two-factor-form-actions">
            <button
              type="button"
              className="two-factor-btn ghost"
              onClick={copyRecoveryCodes}
            >
              {copied ? <Check size={15} /> : <Copy size={15} />}
              {copied ? 'Copied' : 'Copy codes'}
            </button>
            <button
              type="button"
              className="two-factor-btn primary"
              onClick={resetForm}
            >
              I&apos;ve saved them
            </button>
          </div>
        </div>
      )}

      {mode === 'disable' && (
        <form className="two-factor-form two-factor-disable" onSubmit={disable}>
          <p>
            Confirm with your password and a current authenticator code (or a
            recovery code) to turn off 2FA.
          </p>
          <label htmlFor="two-factor-disable-password">Current password</label>
          <input
            id="two-factor-disable-password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            disabled={busy}
          />
          <label htmlFor="two-factor-disable-code">
            Authenticator or recovery code
          </label>
          <input
            id="two-factor-disable-code"
            type="text"
            autoComplete="one-time-code"
            value={code}
            onChange={(event) => setCode(event.target.value.slice(0, 19))}
            disabled={busy}
            placeholder="000000 or XXXX-XXXX-XXXX-XXXX"
          />
          <div className="two-factor-form-actions">
            <button
              type="button"
              className="two-factor-btn ghost"
              onClick={resetForm}
              disabled={busy}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="two-factor-btn danger"
              disabled={busy}
            >
              {busy && <Loader2 size={15} className="two-factor-spin" />}
              Disable 2FA
            </button>
          </div>
        </form>
      )}
    </div>
  );
};

export default TwoFactorSettings;
