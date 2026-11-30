import axios from 'axios';

export const TOKEN_KEY = 'sa_token';

// Same-origin /api in production (Nginx proxies it to FastAPI) and via the
// Vite proxy in local development.
const api = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || '/api',
  timeout: 25000,
  headers: { 'Content-Type': 'application/json' },
});

api.interceptors.request.use((config) => {
  const token = sessionStorage.getItem(TOKEN_KEY);
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

const PUBLIC_AUTH_PATHS = [
  '/superadmin/auth/login',
  '/superadmin/auth/2fa/verify',
  '/superadmin/auth/forgot-password',
  '/superadmin/auth/reset-password',
];

api.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error?.response?.status;
    const url = error?.config?.url || '';
    const isPublicAuth = PUBLIC_AUTH_PATHS.some((path) => url.includes(path));

    // A forced password change returns 403 from the backend. It must route the
    // user to the change-password screen, not sign them out.
    const needsPasswordChange =
      error?.response?.headers?.['x-superadmin-password-change'] === 'required' ||
      String(error?.response?.data?.detail || '')
        .toLowerCase()
        .includes('password change required');

    if (status === 401 && !isPublicAuth) {
      sessionStorage.removeItem(TOKEN_KEY);
      window.dispatchEvent(new CustomEvent('sa:session-expired'));
    }

    if (needsPasswordChange) {
      window.dispatchEvent(new CustomEvent('sa:password-change-required'));
    }

    return Promise.reject(error);
  },
);

export const getErrorMessage = (error, fallback = 'Something went wrong. Please try again.') => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail
      .map((item) => item?.msg || item?.message || String(item))
      .join(' ');
  }
  if (error?.code === 'ECONNABORTED') {
    return 'The request timed out. Please check the backend and try again.';
  }
  if (!error?.response) {
    return 'Cannot reach the platform API. Check that the backend is running.';
  }
  return fallback;
};

// Phase 4 platform endpoints. Keeping every call in one place makes it easy to
// see exactly which real backend operations each Super Admin screen performs.
export const platformApi = {
  dashboard: () => api.get('/superadmin/dashboard'),

  companies: {
    list: (params = {}) => api.get('/superadmin/companies', { params }),
    summary: () => api.get('/superadmin/companies/summary'),
    get: (companyId) => api.get(`/superadmin/companies/${companyId}`),
    create: (payload) => api.post('/superadmin/companies', payload),
    update: (companyId, payload) =>
      api.patch(`/superadmin/companies/${companyId}`, payload),
    updateStatus: (companyId, payload) =>
      api.post(`/superadmin/companies/${companyId}/status`, payload),
    deactivate: (companyId) =>
      api.delete(`/superadmin/companies/${companyId}`),
    subscription: (companyId) =>
      api.get(`/superadmin/companies/${companyId}/subscription`),
  },

  plans: {
    list: (params = {}) => api.get('/superadmin/plans', { params }),
    get: (planId) => api.get(`/superadmin/plans/${planId}`),
    create: (payload) => api.post('/superadmin/plans', payload),
    update: (planId, payload) =>
      api.patch(`/superadmin/plans/${planId}`, payload),
    archive: (planId) => api.delete(`/superadmin/plans/${planId}`),
  },

  subscriptions: {
    list: (params = {}) => api.get('/superadmin/subscriptions', { params }),
    summary: () => api.get('/superadmin/subscriptions/summary'),
    get: (subscriptionId) =>
      api.get(`/superadmin/subscriptions/${subscriptionId}`),
    create: (payload) => api.post('/superadmin/subscriptions', payload),
    update: (subscriptionId, payload) =>
      api.patch(`/superadmin/subscriptions/${subscriptionId}`, payload),
    cancel: (subscriptionId, payload = {}) =>
      api.post(`/superadmin/subscriptions/${subscriptionId}/cancel`, payload),
  },

  modules: {
    catalog: () => api.get('/superadmin/modules'),
    company: (companyId) =>
      api.get(`/superadmin/companies/${companyId}/modules`),
    replace: (companyId, modules) =>
      api.put(`/superadmin/companies/${companyId}/modules`, { modules }),
    toggle: (companyId, moduleKey, isEnabled) =>
      api.patch(`/superadmin/companies/${companyId}/modules/${moduleKey}`, {
        is_enabled: isEnabled,
      }),
    reset: (companyId, moduleKey) =>
      api.delete(`/superadmin/companies/${companyId}/modules/${moduleKey}`),
  },
};

export default api;
