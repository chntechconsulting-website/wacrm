import React from 'react';
import { useAuth } from '../../context/AuthContext';
import Leads from '../Leads';
import BdNoAccess from './BdNoAccess';

const BdLeadsPage = () => {
  const { user } = useAuth();

  if (!user?.bd_access) {
    return <BdNoAccess pageName="Business Development leads" />;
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
