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

  users: {
    list: (params = {}) => api.get('/superadmin/users', { params }),
    get: (userId) => api.get(`/superadmin/users/${userId}`),
    create: (payload) => api.post('/superadmin/users', payload),
    update: (userId, payload) =>
      api.patch(`/superadmin/users/${userId}`, payload),
    resetPassword: (userId, payload = {}) =>
      api.post(`/superadmin/users/${userId}/reset-password`, payload),
    unlock: (userId) => api.post(`/superadmin/users/${userId}/unlock`),
    sessions: (userId) => api.get(`/superadmin/users/${userId}/sessions`),
    revokeSessions: (userId) =>
      api.post(`/superadmin/users/${userId}/sessions/revoke`),
  },

  billing: {
    metrics: () => api.get('/superadmin/billing/metrics'),
    recentPayments: (limit = 10) =>
      api.get('/superadmin/billing/recent-payments', { params: { limit } }),
    invoices: {
      list: (params = {}) => api.get('/superadmin/billing/invoices', { params }),
      get: (invoiceId) => api.get(`/superadmin/billing/invoices/${invoiceId}`),
      create: (payload) => api.post('/superadmin/billing/invoices', payload),
      update: (invoiceId, payload) =>
        api.patch(`/superadmin/billing/invoices/${invoiceId}`, payload),
      void: (invoiceId, reason) =>
        api.post(`/superadmin/billing/invoices/${invoiceId}/void`, null, {
          params: reason ? { reason } : {},
        }),
    },
    payments: {
      list: (params = {}) => api.get('/superadmin/billing/payments', { params }),
      get: (paymentId) => api.get(`/superadmin/billing/payments/${paymentId}`),
      create: (payload) => api.post('/superadmin/billing/payments', payload),
      updateStatus: (paymentId, payload) =>
        api.patch(`/superadmin/billing/payments/${paymentId}/status`, payload),
    },
    subscriptionHistory: (subscriptionId) =>
      api.get(`/superadmin/billing/subscriptions/${subscriptionId}/history`),
  },

  branding: {
    list: (params = {}) => api.get('/superadmin/branding', { params }),
    get: (companyId) =>
      api.get(`/superadmin/branding/companies/${companyId}`),
    update: (companyId, payload) =>
      api.patch(`/superadmin/branding/companies/${companyId}`, payload),
    checkDomain: (companyId) =>
      api.post(`/superadmin/branding/companies/${companyId}/check-domain`),
  },

  integrations: {
    company: (companyId) =>
      api.get(`/superadmin/integrations/companies/${companyId}`),
    get: (companyId, integrationType) =>
      api.get(
        `/superadmin/integrations/companies/${companyId}/${integrationType}`,
      ),
    update: (companyId, integrationType, payload) =>
      api.patch(
        `/superadmin/integrations/companies/${companyId}/${integrationType}`,
        payload,
      ),
    test: (companyId, integrationType) =>
      api.post(
        `/superadmin/integrations/companies/${companyId}/${integrationType}/test`,
      ),
  },

  notifications: {
    list: (params = {}) => api.get('/superadmin/notifications', { params }),
    metrics: () => api.get('/superadmin/notifications/metrics'),
    get: (notificationId) =>
      api.get(`/superadmin/notifications/${notificationId}`),
    create: (payload) => api.post('/superadmin/notifications', payload),
    update: (notificationId, payload) =>
      api.patch(`/superadmin/notifications/${notificationId}`, payload),
    preview: (payload) =>
      api.post('/superadmin/notifications/preview', payload),
    publish: (notificationId) =>
      api.post(`/superadmin/notifications/${notificationId}/publish`),
    archive: (notificationId) =>
      api.post(`/superadmin/notifications/${notificationId}/archive`),
    deliveries: (notificationId) =>
      api.get(`/superadmin/notifications/${notificationId}/deliveries`),
    updateDelivery: (deliveryId, status) =>
      api.patch(`/superadmin/notifications/deliveries/${deliveryId}`, {
        status,
      }),
  },

  support: {
    metrics: () => api.get('/superadmin/support/metrics'),
    requests: {
      list: (params = {}) =>
        api.get('/superadmin/support/requests', { params }),
      create: (payload) => api.post('/superadmin/support/requests', payload),
      get: (requestId) =>
        api.get(`/superadmin/support/requests/${requestId}`),
      update: (requestId, payload) =>
        api.patch(`/superadmin/support/requests/${requestId}`, payload),
      message: (requestId, payload) =>
        api.post(`/superadmin/support/requests/${requestId}/messages`, payload),
      grantAccess: (requestId, payload) =>
        api.post(`/superadmin/support/requests/${requestId}/access`, payload),
    },
    access: {
      list: (params = {}) => api.get('/superadmin/support/access', { params }),
      revoke: (accessId, reason) =>
        api.post(`/superadmin/support/access/${accessId}/revoke`, {
          reason: reason || null,
        }),
    },
    diagnostics: (companyId) =>
      api.get(`/superadmin/support/companies/${companyId}/diagnostics`),
  },

  audit: {
    list: (params = {}) => api.get('/superadmin/audit-logs', { params }),
    actions: () => api.get('/superadmin/audit-logs/actions'),
    summary: () => api.get('/superadmin/audit-logs/summary'),
  },

  systemHealth: {
    overview: () => api.get('/superadmin/system-health'),
    storage: () => api.get('/superadmin/system-health/storage'),
    database: () => api.get('/superadmin/system-health/database'),
    platformData: () => api.get('/superadmin/system-health/platform-data'),
    integrations: () => api.get('/superadmin/system-health/integrations'),
  },

  usage: {
    list: (params = {}) => api.get('/superadmin/usage', { params }),
    company: (companyId) =>
      api.get(`/superadmin/usage/companies/${companyId}`),
    companyStorage: (companyId) =>
      api.get(`/superadmin/usage/companies/${companyId}/storage`),
  },

  settings: {
    list: () => api.get('/superadmin/settings'),
    update: (key, value) =>
      api.patch(`/superadmin/settings/${encodeURIComponent(key)}`, { value }),
    reset: (key) =>
      api.post(`/superadmin/settings/${encodeURIComponent(key)}/reset`),
  },
};

export default api;
