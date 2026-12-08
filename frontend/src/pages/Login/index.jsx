import React, { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '../../context/AuthContext';
import { homePathForUser } from '../../utils/roleHome';
import { 
  Mail, 
  Lock, 
  Eye, 
  EyeOff, 
  Moon, 
  Sun, 
  ArrowRight, 
  Users, 
  PhoneCall, 
  BarChart3, 
  AlertCircle,
  X,
  ShieldCheck,
  ChevronRight
} from 'lucide-react';
import './Login.css';

// WhatsApp SVG Icon
const WhatsAppIcon = ({ size = 20, color = 'currentColor' }) => (
  <svg 
    width={size} 
    height={size} 
    viewBox="0 0 24 24" 
    fill="none" 
    stroke={color} 
    strokeWidth="2" 
    strokeLinecap="round" 
    strokeLinejoin="round"
  >
    <path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z" />
  </svg>
);

const Login = () => {
  const [username, setUsername] = useState(() => {
    try {
      const saved = localStorage.getItem('crm_remember_user');
      // Purge any legacy 'admin' value from localStorage
      if (saved === 'admin') {
        localStorage.removeItem('crm_remember_user');
        return '';
      }
      return saved || '';
    } catch (_) {
      return '';
    }
  });
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [rememberMe, setRememberMe] = useState(() => {
    try {
      const saved = localStorage.getItem('crm_remember_user');
      return !!(saved && saved !== 'admin');
    } catch (_) {
      return false;
    }
  });
  const [error, setError] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [activeModal, setActiveModal] = useState(null); // 'forgot' | 'admin'
  const [twoFactorChallenge, setTwoFactorChallenge] = useState('');
  const [twoFactorCode, setTwoFactorCode] = useState('');

  // Dark Mode State
  const [isDarkMode, setIsDarkMode] = useState(() => {
    return localStorage.getItem('crm_login_theme') === 'dark';
  });

  const { login, verifyTwoFactor, user } = useAuth();
  const navigate = useNavigate();

  useEffect(() => {
    // If user is already authenticated, redirect immediately without showing
    // the login form. Reviewers never land on the real CRM dashboard.
    if (user) {
      navigate(homePathForUser(user), { replace: true });
    }
  }, [user, navigate]);

  useEffect(() => {
    localStorage.setItem('crm_login_theme', isDarkMode ? 'dark' : 'light');
  }, [isDarkMode]);

  const toggleTheme = () => {
    setIsDarkMode((prev) => !prev);
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');

    if (!username.trim() || !password) {
      setError('Please enter both your email/username and password.');
      return;
    }

    try {
      setIsSubmitting(true);
      const result = await login(username.trim(), password);

      if (result.twoFactorRequired) {
        setTwoFactorChallenge(result.challengeToken);
        setTwoFactorCode('');
        return;
      }

      // Handle Remember Me
      if (rememberMe) {
        localStorage.setItem('crm_remember_user', username.trim());
      } else {
        localStorage.removeItem('crm_remember_user');
      }

      navigate(homePathForUser(result.user));
    } catch (err) {
      console.error('Login error:', err);
      if (!err.response) {
        setError('Network Error: Unable to connect to CRM API server. Please ensure the backend service is running.');
      } else {
        const detail = err.response?.data?.detail;
        if (err.response.status === 401) {
          setError(detail || 'Incorrect username/email or password.');
        } else if (err.response.status === 403) {
          setError(detail || 'Your account is disabled or access is denied. Please contact your administrator.');
        } else if (err.response.status === 429) {
          setError(detail || 'Too many failed sign-in attempts. Please try again later.');
        } else {
          setError(detail || `Login failed because the server returned an error (${err.response.status}). Please try again or contact your administrator.`);
        }
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleTwoFactorSubmit = async (e) => {
    e.preventDefault();
    setError('');

    const code = twoFactorCode.replace(/[\s-]/g, '').toUpperCase();
    const isTotpCode = /^\d{6}$/.test(code);
    const isRecoveryCode = /^[0-9A-F]{16}$/.test(code);
    if (!isTotpCode && !isRecoveryCode) {
      setError(
        'Enter the 6-digit code from your authenticator app, or a 16-character recovery code.'
      );
      return;
    }

    try {
      setIsSubmitting(true);
      const loggedInUser = await verifyTwoFactor(twoFactorChallenge, code);

      if (rememberMe) {
        localStorage.setItem('crm_remember_user', username.trim());
      } else {
        localStorage.removeItem('crm_remember_user');
      }

      navigate(homePathForUser(loggedInUser));
    } catch (err) {
      const detail = err.response?.data?.detail;
      if (err.response?.status === 429) {
        setError(detail || 'Too many invalid codes. Please wait before trying again.');
      } else if (err.response?.status === 401 || err.response?.status === 400) {
        setError(detail || 'That authentication code is not valid. Try the current code.');
      } else if (!err.response) {
        setError('Network Error: Unable to reach the CRM API server.');
      } else {
        setError(detail || 'Unable to verify the authentication code. Please try again.');
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleBackToPassword = () => {
    setTwoFactorChallenge('');
    setTwoFactorCode('');
    setError('');
  };

  return (
    <div className={`wa-login-viewport ${isDarkMode ? 'dark-theme' : ''}`}>
      {/* Decorative Dot Matrix Background Patterns */}
      <div className="wa-dot-pattern-top" />
      <div className="wa-dot-pattern-bottom" />
      <div className="wa-dot-pattern-right" />

      <div className="wa-login-container">
        
        {/* ================= LEFT HERO SHOWCASE PANEL ================= */}
        <div className="wa-hero-panel">
          {/* Top Section: Brand + Headline + Description */}
          <div className="wa-hero-top-group">
            <div className="wa-brand-wrapper">
              <img 
                src={isDarkMode ? "/wa-crm-logo-dark.png" : "/wa-crm-logo-transparent.png"} 
                alt="WA! CRM Logo" 
                className="wa-brand-image-logo" 
              />
              <div className="wa-brand-tagline">CONNECT &middot; CONVERT &middot; GROW</div>
            </div>

            {/* Headline */}
            <h1 className="wa-hero-title">
              Turn Conversations <br />
              into <span className="wa-highlight-opportunity">
                Opportunities
                <svg className="wa-opportunity-swoosh" viewBox="0 0 258 14" fill="none" preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">
                  <path d="M2 4Q130 14 258 3Q130 9 2 4Z" fill="#ff1e38" />
                </svg>
              </span>
            </h1>

            {/* Description */}
            <p className="wa-hero-desc">
              Manage leads, track calls, automate follow-ups and grow your business &mdash; all in one powerful CRM platform.
            </p>
          </div>

          {/* 4 Feature Badges with Arrows */}
          <div className="wa-features-grid">
            <div className="wa-feature-pill">
              <div className="wa-feature-icon-box red">
                <Users size={20} />
              </div>
              <span className="wa-feature-text">
                Lead<br />Management
              </span>
              <ChevronRight size={16} className="wa-feature-arrow" />
            </div>

            <div className="wa-feature-pill">
              <div className="wa-feature-icon-box blue">
                <PhoneCall size={20} />
              </div>
              <span className="wa-feature-text">
                Call Tracking &amp;<br />Recording
              </span>
              <ChevronRight size={16} className="wa-feature-arrow" />
            </div>

            <div className="wa-feature-pill">
              <div className="wa-feature-icon-box green">
                <WhatsAppIcon size={20} color="#16a34a" />
              </div>
              <span className="wa-feature-text">
                WhatsApp<br />Integration
              </span>
              <ChevronRight size={16} className="wa-feature-arrow" />
            </div>

            <div className="wa-feature-pill">
              <div className="wa-feature-icon-box amber">
                <BarChart3 size={20} />
              </div>
              <span className="wa-feature-text">
                Sales<br />Analytics
              </span>
              <ChevronRight size={16} className="wa-feature-arrow" />
            </div>
          </div>

          {/* Bottom Statistics Bar */}
          <div className="wa-hero-stats">
            <div className="wa-stat-item">
              <div className="wa-stat-bar" />
              <div className="wa-stat-number">10K+</div>
              <div className="wa-stat-label">Leads<br />Managed</div>
            </div>

            <div className="wa-stat-item">
              <div className="wa-stat-bar" />
              <div className="wa-stat-number">99%</div>
              <div className="wa-stat-label">Customer<br />Satisfaction</div>
            </div>

            <div className="wa-stat-item">
              <div className="wa-stat-bar" />
              <div className="wa-stat-number">3X</div>
              <div className="wa-stat-label">Faster<br />Conversions</div>
            </div>
          </div>
        </div>

        {/* ================= CENTER: 3D BRAND MASCOT (PINNGO) ================= */}
        <div className="wa-center-mascot-section">
          <div className="wa-mascot-floor-shadow" />
          <img 
            src="/crm-mascot.png" 
            alt="WA! CRM Mascot Pinngo" 
            className="wa-center-mascot-img"
          />
        </div>

        {/* ================= RIGHT: AUTHENTICATION CARD ================= */}
        <div className="wa-auth-section">
          <div className="wa-login-card">
            {/* Ambient Fluid Waves inside Card */}
            <div className="wa-card-fluid-blob-top" />
            <div className="wa-card-fluid-blob-bottom" />

            {/* Top Bar: Theme Switcher */}
            <div className="wa-card-top-bar">
              <button 
                type="button" 
                className="wa-theme-toggle" 
                onClick={toggleTheme}
                aria-label="Toggle theme"
              >
                {isDarkMode ? (
                  <>
                    <Sun size={14} color="#f59e0b" />
                    <span>Light Mode</span>
                  </>
                ) : (
                  <>
                    <Moon size={14} color="#64748b" />
                    <span>Dark Mode</span>
                  </>
                )}
              </button>
            </div>

            {/* Card Header */}
            <div className="wa-card-header">
              <div className="wa-card-logo-container">
                <img 
                  src={isDarkMode ? "/wa-crm-logo-dark.png" : "/wa-crm-logo-transparent.png"} 
                  alt="WA! CRM Logo" 
                  className="wa-card-image-logo" 
                />
              </div>
              <h2 className="wa-card-title">Welcome Back</h2>
              <p className="wa-card-subtitle">Sign in to access your CRM dashboard</p>
            </div>

            {/* Error Message */}
            {error && (
              <div className="wa-login-error">
                <AlertCircle size={18} style={{ flexShrink: 0, marginTop: '2px' }} />
                <span>{error}</span>
              </div>
            )}

            {/* Login Form, or the second factor when 2FA is enabled */}
            {twoFactorChallenge ? (
              <form onSubmit={handleTwoFactorSubmit}>
                <div className="wa-2fa-notice">
                  <ShieldCheck size={20} />
                  <div>
                    <strong>Two-factor authentication</strong>
                    <span>
                      Enter the 6-digit code from your authenticator app. You can
                      also use one of your saved recovery codes.
                    </span>
                  </div>
                </div>

                <div className="wa-form-group">
                  <div className="wa-input-wrapper">
                    <ShieldCheck size={18} className="wa-input-icon" />
                    <input
                      id="two-factor-code"
                      type="text"
                      className="wa-input wa-otp-input"
                      placeholder="000000"
                      value={twoFactorCode}
                      onChange={(e) =>
                        setTwoFactorCode(
                          e.target.value.replace(/[^0-9A-Za-z-]/g, '').slice(0, 19)
                        )
                      }
                      disabled={isSubmitting}
                      autoComplete="one-time-code"
                      inputMode="text"
                      maxLength={19}
                      autoFocus
                    />
                  </div>
                </div>

                <button
                  type="submit"
                  className="wa-submit-btn"
                  disabled={isSubmitting}
                >
                  {isSubmitting ? (
                    <>
                      <span className="spinner-sm"></span> Verifying...
                    </>
                  ) : (
                    <>
                      Verify &amp; Sign In <ArrowRight size={18} />
                    </>
                  )}
                </button>

                <button
                  type="button"
                  className="wa-back-link"
                  onClick={handleBackToPassword}
                  disabled={isSubmitting}
                >
                  Back to password sign-in
                </button>
              </form>
            ) : (
              <form onSubmit={handleSubmit}>
                {/* Email / Username Field */}
                <div className="wa-form-group">
                  <div className="wa-input-wrapper">
                    <Mail size={18} className="wa-input-icon" />
                    <input
                      id="username"
                      type="text"
                      className="wa-input"
                      placeholder="Email Address / Username"
                      value={username}
                      onChange={(e) => setUsername(e.target.value)}
                      disabled={isSubmitting}
                      autoComplete="username"
                    />
                  </div>
                </div>

                {/* Password Field */}
                <div className="wa-form-group">
                  <div className="wa-input-wrapper">
                    <Lock size={18} className="wa-input-icon" />
                    <input
                      id="password"
                      type={showPassword ? 'text' : 'password'}
                      className="wa-input"
                      placeholder="Password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      disabled={isSubmitting}
                      autoComplete="current-password"
                    />
                    <button
                      type="button"
                      className="wa-password-toggle"
                      onClick={() => setShowPassword(!showPassword)}
                      tabIndex="-1"
                      aria-label={showPassword ? 'Hide password' : 'Show password'}
                    >
                      {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
                    </button>
                  </div>
                </div>

                {/* Options Row: Remember Me & Forgot Password */}
                <div className="wa-options-row">
                  <label className="wa-remember-me">
                    <input
                      type="checkbox"
                      className="wa-checkbox"
                      checked={rememberMe}
                      onChange={(e) => setRememberMe(e.target.checked)}
                    />
                    <span>Remember me</span>
                  </label>

                  <button
                    type="button"
                    className="wa-forgot-link"
                    onClick={() => setActiveModal('forgot')}
                  >
                    Forgot password?
                  </button>
                </div>

                {/* Sign In Primary Button */}
                <button
                  type="submit"
                  className="wa-submit-btn"
                  disabled={isSubmitting}
                >
                  {isSubmitting ? (
                    <>
                      <span className="spinner-sm"></span> Signing In...
                    </>
                  ) : (
                    <>
                      Sign In <ArrowRight size={18} />
                    </>
                  )}
                </button>
              </form>
            )}

            {/* Footer */}
            <div className="wa-card-footer">
              <span>Don't have an account? </span>
              <button
                type="button"
                className="wa-admin-link"
                onClick={() => setActiveModal('admin')}
              >
                Contact your administrator
              </button>
            </div>
          </div>
        </div>

      </div>

      {/* ================= MODAL DIALOGS ================= */}
      {activeModal && (
        <div className="wa-modal-overlay" onClick={() => setActiveModal(null)}>
          <div className="wa-modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="wa-modal-header">
              <h3 className="wa-modal-title">
                {activeModal === 'forgot' && 'Password Assistance'}
                {activeModal === 'admin' && 'Contact Administrator'}
              </h3>
              <button 
                type="button" 
                className="wa-modal-close" 
                onClick={() => setActiveModal(null)}
              >
                <X size={20} />
              </button>
            </div>

            <div className="wa-modal-body">
              {activeModal === 'forgot' && (
                <>
                  <p>
                    To reset your WA! CRM account password, please reach out to your organizational CRM administrator or IT helpdesk.
                  </p>
                  <div className="wa-modal-info-box">
                    <strong>Admin Email:</strong> Contact your CRM administrator<br />
                    <strong>Support Desk:</strong> Use your company IT helpdesk
                  </div>
                </>
              )}

              {activeModal === 'admin' && (
                <>
                  <p>
                    New employee onboarding and CRM user accounts are provisioned directly by your company administrator.
                  </p>
                  <div className="wa-modal-info-box">
                    <strong>IT Department:</strong> Contact your company IT helpdesk<br />
                    <strong>Admin Portal:</strong> Settings &gt; User Management
                  </div>
                </>
              )}
            </div>

            <button 
              type="button" 
              className="wa-modal-btn" 
              onClick={() => setActiveModal(null)}
            >
              Close
            </button>
          </div>
        </div>
      )}
    </div>
  );
};

export default Login;
