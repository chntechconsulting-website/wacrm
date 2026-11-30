import React from 'react';
import {
  Activity,
  Building2,
  Fingerprint,
  ShieldCheck,
  Sparkles,
  Users,
} from 'lucide-react';

const FEATURES = [
  {
    icon: Building2,
    title: 'Every company, one console',
    text: 'Tenant registry, lifecycle status and commercial controls in a single platform view.',
  },
  {
    icon: ShieldCheck,
    title: 'Isolated by design',
    text: 'Super Admin identity, signing key, sessions and audit trail are separate from the company CRM.',
  },
  {
    icon: Activity,
    title: 'Operational clarity',
    text: 'Real system health, database latency, storage and platform activity — no fabricated metrics.',
  },
];

const AuthShell = ({ children, wide = false }) => (
  <div className="sa-auth">
    <div className="sa-auth-visual">
      <div className="sa-auth-grid" aria-hidden="true" />
      <div className="sa-orb sa-orb-one" aria-hidden="true" />
      <div className="sa-orb sa-orb-two" aria-hidden="true" />

      <div className="sa-auth-brand">
        <div className="sa-brand-mark sa-brand-mark-lg">
          <span>WA</span>
          <i>!</i>
        </div>
        <div>
          <strong>WA!CRM</strong>
          <span>Platform Console</span>
        </div>
      </div>

      <div className="sa-auth-copy">
        <span className="sa-auth-eyebrow">
          <Sparkles size={14} /> SaaS control plane
        </span>
        <h1>
          Run the platform
          <br />
          behind every workspace.
        </h1>
        <p>
          The Super Admin portal is the operating layer for companies,
          subscriptions and platform health. Company CRM users never see it.
        </p>

        <div className="sa-auth-features">
          {FEATURES.map((feature) => {
            const Icon = feature.icon;
            return (
              <div className="sa-auth-feature" key={feature.title}>
                <span className="sa-auth-feature-icon">
                  <Icon size={17} />
                </span>
                <div>
                  <strong>{feature.title}</strong>
                  <span>{feature.text}</span>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      <div className="sa-auth-foot">
        <span>
          <Fingerprint size={14} /> Session-only access token
        </span>
        <span>
          <Users size={14} /> Separate from CRM logins
        </span>
      </div>
    </div>

    <div className={`sa-auth-panel ${wide ? 'is-wide' : ''}`}>
      <div className="sa-auth-mobile-brand">
        <div className="sa-brand-mark">
          <span>WA</span>
          <i>!</i>
        </div>
        <div>
          <strong>WA!CRM</strong>
          <span>Platform Console</span>
        </div>
      </div>
      <div className="sa-auth-card">{children}</div>
      <p className="sa-auth-legal">
        Restricted access. Platform activity is recorded in the Super Admin audit log.
      </p>
    </div>
  </div>
);

export default AuthShell;
