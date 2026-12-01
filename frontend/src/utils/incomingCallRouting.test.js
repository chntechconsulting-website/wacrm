import test from 'node:test';
import assert from 'node:assert/strict';

import {
  callBelongsToEmployee,
  callEventMatchesAlert,
  getCurrentEmployeeId,
  isIncomingRingForEmployee,
  toEmployeeId
} from './incomingCallRouting.js';

test('toEmployeeId accepts numeric identities and rejects invalid ones', () => {
  assert.equal(toEmployeeId(6), 6);
  assert.equal(toEmployeeId('6'), 6);
  assert.equal(toEmployeeId(' 6 '), 6);
  assert.equal(toEmployeeId(4.9), 4);
  assert.equal(toEmployeeId(null), null);
  assert.equal(toEmployeeId(undefined), null);
  assert.equal(toEmployeeId(''), null);
  assert.equal(toEmployeeId(0), null);
  assert.equal(toEmployeeId(-3), null);
  assert.equal(toEmployeeId('not-a-number'), null);
});

test('getCurrentEmployeeId never falls back to the User row id', () => {
  assert.equal(getCurrentEmployeeId({ id: 6, employee_id: 6 }), 6);
  assert.equal(getCurrentEmployeeId({ id: 6 }), null);
  assert.equal(getCurrentEmployeeId(null), null);
});

test('callBelongsToEmployee requires an exact employee_id match', () => {
  const call = { employee_id: 6 };
  assert.equal(callBelongsToEmployee(call, 6), true);
  assert.equal(callBelongsToEmployee(call, '6'), true);
  assert.equal(callBelongsToEmployee(call, 4), false);
  assert.equal(callBelongsToEmployee({ employee_id: null }, 6), false);
  assert.equal(callBelongsToEmployee(null, 6), false);
});

test('isIncomingRingForEmployee only matches that employee incoming ringing call', () => {
  const ring = {
    employee_id: 6,
    call_direction: 'INBOUND',
    call_status: 'RINGING'
  };
  assert.equal(isIncomingRingForEmployee(ring, 6), true);
  assert.equal(isIncomingRingForEmployee(ring, 4), false);
  assert.equal(isIncomingRingForEmployee({ ...ring, call_status: 'ANSWERED' }, 6), false);
  assert.equal(isIncomingRingForEmployee({ ...ring, call_direction: 'OUTBOUND' }, 6), false);
});

test('callEventMatchesAlert matches by database id or provider call id', () => {
  const alert = { id: 1986, provider_call_id: '1796101016.7118171' };
  assert.equal(callEventMatchesAlert({ dbCallId: 1986 }, alert), true);
  assert.equal(callEventMatchesAlert({ id: '1986' }, alert), true);
  assert.equal(callEventMatchesAlert({ provider_call_id: '1796101016.7118171' }, alert), true);
  assert.equal(callEventMatchesAlert({ dbCallId: 1987 }, alert), false);
  assert.equal(callEventMatchesAlert({ provider_call_id: 'other' }, alert), false);
});

test('callEventMatchesAlert tolerates an unidentified local event but not a missing alert', () => {
  assert.equal(callEventMatchesAlert({ status: 'COMPLETED' }, { id: 1 }), true);
  assert.equal(callEventMatchesAlert({ dbCallId: 1 }, null), false);
  assert.equal(callEventMatchesAlert(null, { id: 1 }), false);
});
