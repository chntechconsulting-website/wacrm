import React from 'react';
import { useAuth } from '../../context/AuthContext';
import BdDashboard from './BdDashboard';
import BdNoAccess from './BdNoAccess';

const BdDashboardPage = () => {
  const { user } = useAuth();

  if (!user?.bd_access) {
    return <BdNoAccess pageName="Business Development dashboard" />;
  }

  return (
    <div className="page-container" style={{ paddingBottom: '40px' }}>
      <div className="page-header" style={{ marginBottom: '20px' }}>
        <div>
          <h1 className="page-title">Business Development Dashboard</h1>
          <p className="page-subtitle">
            Independent BD pipeline, employee performance, pending follow-ups, and activity history.
          </p>
        </div>
      </div>
      <BdDashboard />
    </div>
  );
};

export default BdDashboardPage;
