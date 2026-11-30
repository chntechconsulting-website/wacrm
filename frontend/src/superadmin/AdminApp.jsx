import React from 'react';
import { Navigate, Route, Routes, useLocation } from 'react-router-dom';
import AdminLayout from './components/AdminLayout';
import ProtectedRoute from './components/ProtectedRoute';
import Login from './pages/Login';
import ForgotPassword from './pages/ForgotPassword';
import ResetPassword from './pages/ResetPassword';
import ChangePassword from './pages/ChangePassword';
import Dashboard from './pages/Dashboard';
import Companies from './pages/Companies';
import Subscriptions from './pages/Subscriptions';
import Plans from './pages/Plans';
import ModuleManagement from './pages/ModuleManagement';
import Users from './pages/Users';
import BillingPayments from './pages/BillingPayments';
import UsageMonitoring from './pages/UsageMonitoring';
import DomainsBranding from './pages/DomainsBranding';
import Integrations from './pages/Integrations';
import Notifications from './pages/Notifications';
import SupportManagement from './pages/SupportManagement';
import AuditLogs from './pages/AuditLogs';
import SystemHealth from './pages/SystemHealth';
import PlatformSettings from './pages/PlatformSettings';

const RedirectWithState = () => {
  const location = useLocation();
  return <Navigate to="/dashboard" replace state={location.state} />;
};

const AdminApp = () => (
  <Routes>
    {/* Public Authentication Screens */}
    <Route path="/login" element={<Login />} />
    <Route path="/forgot-password" element={<ForgotPassword />} />
    <Route path="/reset-password" element={<ResetPassword />} />

    {/* Protected Super Admin Platform Screens */}
    <Route element={<ProtectedRoute />}>
      <Route path="/change-password" element={<ChangePassword />} />
      <Route element={<AdminLayout />}>
        {/* 15 Sidebar Pages */}
        <Route path="/dashboard" element={<Dashboard />} />
        <Route path="/companies" element={<Companies />} />
        <Route path="/subscriptions" element={<Subscriptions />} />
        <Route path="/plans" element={<Plans />} />
        <Route path="/modules" element={<ModuleManagement />} />
        <Route path="/users" element={<Users />} />
        <Route path="/billing" element={<BillingPayments />} />
        <Route path="/usage" element={<UsageMonitoring />} />
        <Route path="/domains" element={<DomainsBranding />} />
        <Route path="/integrations" element={<Integrations />} />
        <Route path="/notifications" element={<Notifications />} />
        <Route path="/support" element={<SupportManagement />} />
        <Route path="/audit-logs" element={<AuditLogs />} />
        <Route path="/system-health" element={<SystemHealth />} />
        <Route path="/settings" element={<PlatformSettings />} />

        {/* Catch-all and index redirects */}
        <Route path="/" element={<RedirectWithState />} />
        <Route path="*" element={<RedirectWithState />} />
      </Route>
    </Route>
  </Routes>
);

export default AdminApp;
