/**
 * Incoming-call ownership helpers.
 *
 * A DooCTI call row has exactly one owning employee. Call-log visibility is
 * intentionally broader for managers (team) and for unassigned inbound calls,
 * so a popup must never be driven by visibility alone.
 */

export const toEmployeeId = (value) => {
  if (value === null || value === undefined || value === '') return null;
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed <= 0) return null;
  return Math.trunc(parsed);
};

/**
 * The authenticated employee identity. Never fall back to the User row id:
 * User.id and Employee.id are different identities even when they happen to
 * share a numeric value in the current database.
 */
export const getCurrentEmployeeId = (user) => toEmployeeId(user?.employee_id);

export const callBelongsToEmployee = (call, employeeId) => {
  const ownerId = toEmployeeId(call?.employee_id);
  const currentId = toEmployeeId(employeeId);
  return ownerId !== null && currentId !== null && ownerId === currentId;
};

export const isIncomingRingForEmployee = (call, employeeId) => {
  const direction = String(call?.call_direction || '').toUpperCase();
  const status = String(call?.call_status || '').toUpperCase();
  return direction === 'INBOUND' && status === 'RINGING' && callBelongsToEmployee(call, employeeId);
};

/**
 * Match a terminal/answered DOM event to the call currently shown in the
 * popup. Missing identifiers are tolerated for the local dialer event, but a
 * present identifier must match.
 */
export const callEventMatchesAlert = (detail, alert) => {
  if (!detail || !alert) return false;
  const detailIds = [detail.dbCallId, detail.id, detail.callId, detail.provider_call_id]
    .filter((value) => value !== null && value !== undefined && value !== '')
    .map(String);
  if (detailIds.length === 0) return true;
  const alertIds = [alert.id, alert.provider_call_id]
    .filter((value) => value !== null && value !== undefined && value !== '')
    .map(String);
  if (alertIds.length === 0) return false;
  return detailIds.some((value) => alertIds.includes(value));
};
