const normalizeRole = (user) => String(user?.role || '').toUpperCase();

const normalizeDepartment = (user) =>
  String(user?.department || '')
    .trim()
    .toUpperCase()
    .replace(/[-\s]+/g, '_');

/**
 * Business Development employees and managers work in the dedicated BD
 * workspace. A BD-granted Admin keeps the full CRM navigation.
 */
export const isBdOnlyUser = (user) =>
  Boolean(user?.bd_access) && normalizeRole(user) !== 'ADMIN';

/**
 * The WhatsApp Business Inbox is an internal sales workspace. Support,
 * Finance and Business Development may still send a one-off WhatsApp message
 * from their existing lead/ticket surfaces, but they must not browse the
 * inbox. META_REVIEWER is kept because its backend scope is limited to its own
 * assigned test conversation.
 */
export const canAccessWhatsAppInbox = (user) => {
  const role = normalizeRole(user);
  if (role === 'ADMIN' || role === 'META_REVIEWER') return true;
  const department = normalizeDepartment(user);
  if (department) return department === 'SALES';
  // Legacy accounts may have no department. Only sales roles qualify.
  return ['SALES_MANAGER', 'SALES_LEAD', 'MANAGER', 'SALES_EXECUTIVE', 'SALES', 'EMPLOYEE'].includes(role);
};

/**
 * Resolves the landing page for a signed-in user.
 */
export const homePathForUser = (user) => {
  if (normalizeRole(user) === 'META_REVIEWER') {
    return '/communication/whatsapp';
  }
  if (isBdOnlyUser(user)) {
    return '/business-development';
  }
  return '/dashboard';
};
