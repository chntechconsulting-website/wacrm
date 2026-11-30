import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  Building2,
  Layers,
  Lock,
  Puzzle,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldCheck,
  Sliders,
  X,
} from 'lucide-react';
import { getErrorMessage, platformApi } from '../api';
import {
  EmptyState,
  ErrorBanner,
  PageLoader,
  SectionCard,
  StatusBadge,
  SuccessBanner,
} from '../components/UI';

const ModuleManagement = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const companyFromQuery = searchParams.get('company') || '';

  const [companies, setCompanies] = useState([]);
  const [catalog, setCatalog] = useState([]);
  const [selectedCompanyId, setSelectedCompanyId] = useState(companyFromQuery);
  const [companyModules, setCompanyModules] = useState(null);
  const [loading, setLoading] = useState(true);
  const [modulesLoading, setModulesLoading] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [busyKey, setBusyKey] = useState('');
  const [resetting, setResetting] = useState(false);
  const [search, setSearch] = useState('');
  const [categoryFilter, setCategoryFilter] = useState('ALL');

  const loadCatalog = useCallback(async () => {
    try {
      const response = await platformApi.modules.catalog();
      setCatalog(response.data.items || []);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load the module catalog.'));
      setCatalog([]);
    }
  }, []);

  const loadCompanies = useCallback(async () => {
    try {
      const response = await platformApi.companies.list({ page_size: 100 });
      const items = response.data.items || [];
      setCompanies(items);
      if (!companyFromQuery && items.length) {
        setSelectedCompanyId(String(items[0].id));
      }
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load companies.'));
      setCompanies([]);
    }
  }, [companyFromQuery]);

  const loadCompanyModules = useCallback(async (companyId) => {
    if (!companyId) {
      setCompanyModules(null);
      return;
    }
    setModulesLoading(true);
    setError('');
    try {
      const response = await platformApi.modules.company(companyId);
      setCompanyModules(response.data);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load company module entitlements.'));
      setCompanyModules(null);
    } finally {
      setModulesLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    (async () => {
      setLoading(true);
      await Promise.all([loadCatalog(), loadCompanies()]);
      if (active) setLoading(false);
    })();
    return () => {
      active = false;
    };
  }, [loadCatalog, loadCompanies]);

  useEffect(() => {
    if (selectedCompanyId) {
      loadCompanyModules(selectedCompanyId);
    }
  }, [selectedCompanyId, loadCompanyModules]);

  useEffect(() => {
    if (!selectedCompanyId) return;
    if (searchParams.get('company') === String(selectedCompanyId)) return;
    const next = new URLSearchParams(searchParams);
    next.set('company', selectedCompanyId);
    setSearchParams(next, { replace: true });
  }, [selectedCompanyId, searchParams, setSearchParams]);

  const selectedCompany = useMemo(
    () => companies.find((company) => String(company.id) === String(selectedCompanyId)),
    [companies, selectedCompanyId],
  );

  const categories = useMemo(() => {
    const values = new Set();
    catalog.forEach((module) => {
      if (module.category) values.add(module.category);
    });
    (companyModules?.items || []).forEach((module) => {
      if (module.category) values.add(module.category);
    });
    return Array.from(values).sort();
  }, [catalog, companyModules]);

  const filteredCatalog = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return catalog.filter((module) => {
      const matchesCategory =
        categoryFilter === 'ALL' || module.category === categoryFilter;
      const matchesSearch =
        !needle ||
        String(module.label || module.name || module.key)
          .toLowerCase()
          .includes(needle) ||
        String(module.key).toLowerCase().includes(needle) ||
        String(module.description || '').toLowerCase().includes(needle);
      return matchesCategory && matchesSearch;
    });
  }, [catalog, categoryFilter, search]);

  const moduleStateMap = useMemo(() => {
    const map = {};
    (companyModules?.items || []).forEach((module) => {
      map[module.key] = module;
    });
    return map;
  }, [companyModules]);

  const handleToggle = async (moduleItem) => {
    if (!selectedCompanyId) return;
    setBusyKey(moduleItem.key);
    setError('');
    try {
      const response = await platformApi.modules.toggle(
        selectedCompanyId,
        moduleItem.key,
        !moduleItem.enabled,
      );
      setCompanyModules(response.data);
      setSuccess(
        `Module "${moduleItem.label || moduleItem.key}" ${
          moduleItem.enabled ? 'disabled' : 'enabled'
        } for ${selectedCompany?.name || 'the company'}.`,
      );
    } catch (err) {
      setError(getErrorMessage(err, 'Could not update the module entitlement.'));
    } finally {
      setBusyKey('');
    }
  };

  const handleReset = async (moduleItem) => {
    if (!selectedCompanyId) return;
    setBusyKey(moduleItem.key);
    setError('');
    try {
      const response = await platformApi.modules.reset(
        selectedCompanyId,
        moduleItem.key,
      );
      setCompanyModules(response.data);
      setSuccess(
        `Module "${moduleItem.label || moduleItem.key}" now inherits the plan again.`,
      );
    } catch (err) {
      setError(getErrorMessage(err, 'Could not reset the module override.'));
    } finally {
      setBusyKey('');
    }
  };

  const handleResetAll = async () => {
    if (!selectedCompanyId) return;
    setResetting(true);
    setError('');
    try {
      const response = await platformApi.modules.replace(selectedCompanyId, []);
      setCompanyModules(response.data);
      setSuccess(
        `All overrides removed for ${selectedCompany?.name || 'the company'}. Plan defaults now apply.`,
      );
    } catch (err) {
      setError(getErrorMessage(err, 'Could not reset module overrides.'));
    } finally {
      setResetting(false);
    }
  };

  if (loading) {
    return (
      <div className="sa-page">
        <PageLoader label="Loading module catalog and tenant entitlements…" />
      </div>
    );
  }

  return (
    <div className="sa-page">
      <div className="sa-page-intro">
        <div>
          <h2>Platform Module Management</h2>
          <p>
            Inspect the real module catalog and control per-company overrides.
            Disabled modules are blocked by the CRM API before router code runs.
          </p>
        </div>
        <div className="sa-intro-actions">
          <button
            type="button"
            className="sa-btn sa-btn-secondary"
            onClick={() => {
              loadCatalog();
              loadCompanies();
              if (selectedCompanyId) loadCompanyModules(selectedCompanyId);
            }}
            disabled={modulesLoading}
          >
            <RefreshCw size={15} /> Refresh
          </button>
          {selectedCompanyId ? (
            <button
              type="button"
              className="sa-btn sa-btn-primary"
              onClick={handleResetAll}
              disabled={resetting}
            >
              <RotateCcw size={15} />
              {resetting ? 'Resetting…' : 'Reset to Plan Defaults'}
            </button>
          ) : null}
        </div>
      </div>

      <ErrorBanner
        message={error}
        onRetry={() => {
          loadCatalog();
          loadCompanies();
          if (selectedCompanyId) loadCompanyModules(selectedCompanyId);
        }}
      />
      <SuccessBanner message={success} />

      {companies.length === 0 ? (
        <SectionCard>
          <EmptyState
            icon={Building2}
            title="No tenant companies yet"
            description="Create a company first, then configure its module entitlements."
            action={
              <Link to="/companies?onboard=1" className="sa-btn sa-btn-primary">
                Register Company
              </Link>
            }
          />
        </SectionCard>
      ) : (
        <>
          <SectionCard
            title="Tenant Module Entitlements"
            subtitle="Select a company to inspect plan inheritance and explicit overrides"
            icon={Sliders}
          >
            <div className="sa-company-matrix-control">
              <label className="sa-field-label">Tenant Company</label>
              <select
                className="sa-select"
                value={selectedCompanyId}
                onChange={(event) => setSelectedCompanyId(event.target.value)}
              >
                {companies.map((company) => (
                  <option key={company.id} value={company.id}>
                    {company.name} ({company.tenant_id})
                  </option>
                ))}
              </select>
            </div>

            {companyModules ? (
              <>
                <div className="sa-tenant-matrix-banner">
                  <div>
                    <strong>{selectedCompany?.name || 'Selected company'}</strong>
                    <span>
                      {companyModules.plan_name
                        ? `Plan: ${companyModules.plan_name}`
                        : 'No plan assigned'}
                      {companyModules.subscription_status
                        ? ` · Subscription: ${companyModules.subscription_status}`
                        : ''}
                      {companyModules.restricted
                        ? ' · Restricted module set'
                        : ' · Unrestricted module set'}
                    </span>
                  </div>
                  <StatusBadge status={companyModules.company_status} />
                </div>

                <div className="sa-tenant-module-table-wrap">
                  <table className="sa-table sa-tenant-matrix-table">
                    <thead>
                      <tr>
                        <th>Module</th>
                        <th>Category</th>
                        <th>Catalog</th>
                        <th>Plan</th>
                        <th>Override</th>
                        <th>Effective</th>
                        <th className="sa-text-right">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(companyModules.items || []).map((module) => (
                        <tr key={module.key}>
                          <td>
                            <div className="sa-table-primary">
                              <strong>{module.label || module.name || module.key}</strong>
                              <span>{module.key}</span>
                            </div>
                          </td>
                          <td>
                            <span className="sa-badge sa-badge-neutral">
                              {module.category || 'Uncategorised'}
                            </span>
                          </td>
                          <td>
                            <span
                              className={`sa-status-dot-label ${
                                module.catalog_active ? 'is-green' : 'is-red'
                              }`}
                            >
                              <span className="sa-badge-dot" />
                              {module.catalog_active ? 'Active' : 'Inactive'}
                            </span>
                          </td>
                          <td>
                            <span
                              className={`sa-badge ${
                                module.plan_enabled
                                  ? 'sa-badge-success'
                                  : 'sa-badge-neutral'
                              }`}
                            >
                              {module.plan_enabled ? 'Included' : 'Not included'}
                            </span>
                          </td>
                          <td>
                            {module.override === null ||
                            module.override === undefined ? (
                              <span className="sa-text-muted">None</span>
                            ) : (
                              <span
                                className={`sa-badge ${
                                  module.override
                                    ? 'sa-badge-success'
                                    : 'sa-badge-danger'
                                }`}
                              >
                                {module.override ? 'Force ON' : 'Force OFF'}
                              </span>
                            )}
                          </td>
                          <td>
                            <span
                              className={`sa-badge ${
                                module.enabled
                                  ? 'sa-badge-success'
                                  : 'sa-badge-neutral'
                              }`}
                            >
                              {module.enabled ? 'Enabled' : 'Disabled'}
                            </span>
                            <small className="sa-text-muted" style={{ display: 'block' }}>
                              {module.source}
                            </small>
                          </td>
                          <td className="sa-text-right">
                            <div className="sa-row-actions">
                              <label className="sa-switch" title="Toggle company override">
                                <input
                                  type="checkbox"
                                  checked={Boolean(module.enabled)}
                                  disabled={busyKey === module.key}
                                  onChange={() => handleToggle(module)}
                                />
                                <span className="sa-switch-slider" />
                              </label>
                              {module.override !== null &&
                              module.override !== undefined ? (
                                <button
                                  type="button"
                                  className="sa-btn sa-btn-ghost sa-btn-icon"
                                  title="Remove override and inherit the plan"
                                  disabled={busyKey === module.key}
                                  onClick={() => handleReset(module)}
                                >
                                  <RotateCcw size={15} />
                                </button>
                              ) : null}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            ) : modulesLoading ? (
              <PageLoader label="Loading company entitlements…" />
            ) : null}
          </SectionCard>

          <SectionCard
            title="Module Catalog"
            subtitle="System modules plus database-defined custom modules"
            icon={Puzzle}
            action={
              <span className="sa-badge sa-badge-neutral">
                {catalog.length} modules
              </span>
            }
          >
            <div className="sa-filter-bar">
              <div className="sa-search-wrap">
                <Search size={16} className="sa-search-icon" />
                <input
                  type="text"
                  className="sa-search-input"
                  placeholder="Search module name, key or description…"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
                {search ? (
                  <button
                    type="button"
                    className="sa-search-clear"
                    onClick={() => setSearch('')}
                    aria-label="Clear search"
                  >
                    <X size={14} />
                  </button>
                ) : null}
              </div>
              <div className="sa-filter-group">
                <select
                  className="sa-select"
                  value={categoryFilter}
                  onChange={(event) => setCategoryFilter(event.target.value)}
                >
                  <option value="ALL">All Categories</option>
                  {categories.map((category) => (
                    <option key={category} value={category}>
                      {category}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {filteredCatalog.length === 0 ? (
              <EmptyState
                icon={Puzzle}
                title="No modules match"
                description="Try a different search term or category."
              />
            ) : (
              <div className="sa-modules-grid">
                {filteredCatalog.map((module) => {
                  const state = moduleStateMap[module.key];
                  return (
                    <div
                      key={module.key}
                      className={`sa-module-card ${
                        module.is_active ? 'is-enabled' : 'is-disabled'
                      }`}
                    >
                      <div className="sa-module-head">
                        <div className="sa-module-icon-wrap">
                          {module.source === 'CUSTOM' ? (
                            <Layers size={22} />
                          ) : (
                            <Puzzle size={22} />
                          )}
                        </div>
                        <div className="sa-module-toggle-col">
                          <span
                            className={`sa-module-state ${
                              module.is_active ? 'is-on' : 'is-off'
                            }`}
                          >
                            {module.is_active ? 'Catalog Active' : 'Catalog Inactive'}
                          </span>
                        </div>
                      </div>

                      <div className="sa-module-body">
                        <div className="sa-module-title-row">
                          <h4>{module.label || module.name}</h4>
                          <span className="sa-badge sa-badge-neutral">
                            {module.source || 'SYSTEM'}
                          </span>
                        </div>
                        <p className="sa-module-desc">
                          {module.description || 'No description configured.'}
                        </p>
                      </div>

                      <div className="sa-module-meta-row">
                        <div className="sa-module-stat">
                          <span>Key</span>
                          <strong>{module.key}</strong>
                        </div>
                        <div className="sa-module-stat">
                          <span>Category</span>
                          <strong>{module.category || '—'}</strong>
                        </div>
                        <div className="sa-module-stat">
                          <span>Company</span>
                          <strong>
                            {state
                              ? state.enabled
                                ? 'Enabled'
                                : 'Disabled'
                              : 'Not loaded'}
                          </strong>
                        </div>
                      </div>

                      {state ? (
                        <div className="sa-module-footer">
                          <span className="sa-text-muted">
                            Source: {state.source}
                          </span>
                          <label className="sa-switch">
                            <input
                              type="checkbox"
                              checked={Boolean(state.enabled)}
                              disabled={busyKey === state.key}
                              onChange={() => handleToggle(state)}
                            />
                            <span className="sa-switch-slider" />
                          </label>
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            )}
          </SectionCard>

          <div className="sa-inline-note">
            <ShieldCheck size={14} />
            <span>
              Module gating is enforced server-side. A company with no plan, no
              current subscription or an empty plan module list remains
              unrestricted. <Lock size={12} /> Disabled modules return HTTP 403
              from the CRM API.
            </span>
          </div>
        </>
      )}
    </div>
  );
};

export default ModuleManagement;
