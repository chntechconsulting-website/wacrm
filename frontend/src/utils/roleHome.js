const normalizeRole = (user) => String(user?.role || '').toUpperCase();

/**
 * Business Development employees and managers work in the dedicated BD
 * workspace. A BD-granted Admin keeps the full CRM navigation.
 */
export const isBdOnlyUser = (user) =>
  Boolean(user?.bd_access) && normalizeRole(user) !== 'ADMIN';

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
