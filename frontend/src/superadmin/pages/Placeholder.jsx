import React from 'react';
import { ArrowLeft, Construction, LockKeyhole } from 'lucide-react';
import { Link } from 'react-router-dom';

const Placeholder = ({ title, phase, description, capabilities = [] }) => (
  <div className="sa-page">
    <div className="sa-placeholder">
      <div className="sa-placeholder-orb">
        <Construction size={28} />
      </div>
      <span className="sa-phase-pill">Planned · Phase {phase}</span>
      <h2>{title}</h2>
      <p>{description}</p>

      {capabilities.length ? (
        <div className="sa-placeholder-list">
          {capabilities.map((capability) => (
            <div key={capability} className="sa-placeholder-item">
              <LockKeyhole size={15} />
              <span>{capability}</span>
            </div>
          ))}
        </div>
      ) : null}

      <div className="sa-placeholder-foot">
        <Link to="/dashboard" className="sa-btn sa-btn-primary">
          <ArrowLeft size={15} /> Back to dashboard
        </Link>
        <span className="sa-muted">
          This page is intentionally empty. Phase 1 does not fabricate data for
          modules that do not exist yet.
        </span>
      </div>
    </div>
  </div>
);

export default Placeholder;
