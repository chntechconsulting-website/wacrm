import React from 'react';
import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { useAdminAuth } from '../AuthContext';
import { PageLoader } from './UI';

const ProtectedRoute = () => {
  const { user, loading, sessionExpired } = useAdminAuth();
  const location = useLocation();

  if (loading) {
    return (
      <div className="sa-boot-screen">
        <PageLoader label="Verifying Super Admin session…" />
      </div>
    );
  }

  if (!user) {
    return (
      <Navigate
        to="/login"
        replace
        state={{
          from: location.pathname + location.search,
          sessionExpired,
        }}
      />
    );
  }

  if (user.must_change_password && location.pathname !== '/change-password') {
    return <Navigate to="/change-password" replace />;
  }

  return <Outlet />;
};

export default ProtectedRoute;
