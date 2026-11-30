import React from 'react';
import { Navigate } from 'react-router-dom';
import { useAuth } from '../../context/AuthContext';
import CreateLeadPage from '../Leads/CreateLeadPage';

const BdCreateLeadPage = () => {
  const { user } = useAuth();

  if (!user?.bd_access) {
    return <Navigate to="/dashboard" replace />;
  }

  return <CreateLeadPage bdMode />;
};

export default BdCreateLeadPage;
