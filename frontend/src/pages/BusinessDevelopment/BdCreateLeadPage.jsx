import React from 'react';
import { useAuth } from '../../context/AuthContext';
import CreateLeadPage from '../Leads/CreateLeadPage';
import BdNoAccess from './BdNoAccess';

const BdCreateLeadPage = () => {
  const { user } = useAuth();

  if (!user?.bd_access) {
    return <BdNoAccess pageName="Business Development lead creation" />;
  }

  return <CreateLeadPage bdMode />;
};

export default BdCreateLeadPage;
