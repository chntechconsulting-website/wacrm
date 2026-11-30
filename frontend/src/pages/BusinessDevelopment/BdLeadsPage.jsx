import React from 'react';
import { Navigate } from 'react-router-dom';
import { useAuth } from '../../context/AuthContext';
import Leads from '../Leads';

const BdLeadsPage = () => {
  const { user } = useAuth();

  if (!user?.bd_access) {
    return <Navigate to="/dashboard" replace />;
  }

  return (
    <Leads
      bdMode
      pageTitle="Business Development Leads"
      pageSubtitle="Create, assign, and work only Business Development leads. Sales, Support, and other department leads are excluded."
    />
  );
};

export default BdLeadsPage;
