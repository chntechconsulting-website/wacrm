import React, { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import API from '../../services/api';
import { EmployeeDetailView, ErrorState, LoadingState, PeriodFilter } from './SalesLeadShared';
import { apiErrorMessage, buildPeriodParams, createDefaultPeriod } from './salesLeadUtils';

const MyTeamEmployeePage = () => {
  const { employeeId } = useParams();
  const [period, setPeriod] = useState(() => createDefaultPeriod('monthly'));
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');

  const fetchEmployee = async (silent = false) => {
    if (!employeeId) return;
    if (silent) setRefreshing(true);
    else setLoading(true);
    try {
      const res = await API.get(`/sales-lead/team/${employeeId}`, {
        params: { ...buildPeriodParams(period), limit: 100 },
        skipCache: true
      });
      setData(res.data);
      setError('');
    } catch (err) {
      console.error('Failed to load employee detail:', err);
      setError(apiErrorMessage(err, 'Unable to load this employee.'));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    fetchEmployee();
  }, [
    employeeId,
    period.period_type,
    period.period_year,
    period.period_month,
    period.start_date,
    period.end_date
  ]);

  return (
    <div className="sl-page">
      <PeriodFilter
        period={period}
        onChange={setPeriod}
        onRefresh={() => fetchEmployee(true)}
        refreshing={refreshing}
      />

      {loading && !data ? (
        <LoadingState label="Loading employee performance..." />
      ) : error && !data ? (
        <ErrorState message={error} onRetry={() => fetchEmployee()} />
      ) : data ? (
        <>
          {error && (
            <div className="sl-inline-error" role="alert">
              {error}
            </div>
          )}
          <EmployeeDetailView data={data} backTo="/my-team" backLabel="Back to My Team" />
        </>
      ) : null}
    </div>
  );
};

export default MyTeamEmployeePage;
