import test from 'node:test';
import assert from 'node:assert/strict';

import {
  dialViaDooctiDirect,
  getDooctiReadiness,
  isDooctiCallable,
  openMobileDial,
  registerDooctiDialHandler,
  registerMobileDialOpener,
  setDooctiReadiness,
  setDooctiWidgetMounted,
  subscribeDialRegistry
} from './dialHandlerRegistry.js';

test('DooCTI is not callable until an active extension + DID is confirmed', () => {
  const calls = [];
  const unregister = registerDooctiDialHandler((phone, contact) => {
    calls.push({ phone, contact });
  });
  try {
    assert.equal(isDooctiCallable(), false);
    assert.equal(getDooctiReadiness().status, 'checking');
    assert.equal(dialViaDooctiDirect('9876543210', { id: 1 }), false);
    assert.equal(calls.length, 0);

    setDooctiReadiness(false, 'No WebRTC extension is assigned.');
    const readiness = getDooctiReadiness();
    assert.equal(readiness.status, 'unavailable');
    assert.equal(readiness.ready, false);
    assert.equal(readiness.reason, 'No WebRTC extension is assigned.');
    assert.equal(dialViaDooctiDirect('9876543210', { id: 1 }), false);
    assert.equal(calls.length, 0);
  } finally {
    unregister();
  }
});

test('DooCTI invokes the handler only after readiness is confirmed', () => {
  const calls = [];
  const unregister = registerDooctiDialHandler((phone, contact) => {
    calls.push({ phone, contact });
  });
  try {
    setDooctiReadiness(true);
    assert.equal(isDooctiCallable(), true);
    assert.equal(getDooctiReadiness().ready, true);
    assert.equal(dialViaDooctiDirect(9876543210, { id: 2 }), true);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].phone, '9876543210');
    assert.deepEqual(calls[0].contact, { id: 2 });
  } finally {
    unregister();
  }
  assert.equal(isDooctiCallable(), false);
  assert.equal(getDooctiReadiness().status, 'unavailable');
});

test('Mobile SIM manual dial opener registers and unregisters cleanly', () => {
  assert.equal(openMobileDial(), false);
  let opened = 0;
  const unregister = registerMobileDialOpener(() => {
    opened += 1;
  });
  assert.equal(openMobileDial(), true);
  assert.equal(opened, 1);
  unregister();
  assert.equal(openMobileDial(), false);
  assert.equal(opened, 1);
});

test('DooCTI widget-mounted state is published to readiness subscribers', () => {
  const snapshots = [];
  const unsubscribe = subscribeDialRegistry((snapshot) => snapshots.push(snapshot));
  try {
    setDooctiWidgetMounted(false);
    assert.equal(getDooctiReadiness().widgetMounted, false);

    setDooctiWidgetMounted(true);
    assert.equal(getDooctiReadiness().widgetMounted, true);
    assert.equal(snapshots.length, 1);
    assert.equal(snapshots[0].dooctiWidgetMounted, true);

    // Repeating the same state must not spam subscribers.
    setDooctiWidgetMounted(true);
    assert.equal(snapshots.length, 1);

    setDooctiWidgetMounted(false);
    assert.equal(getDooctiReadiness().widgetMounted, false);
    assert.equal(snapshots.length, 2);
    assert.equal(snapshots[1].dooctiWidgetMounted, false);
  } finally {
    setDooctiWidgetMounted(false);
    unsubscribe();
  }
});

test('readiness changes notify dial registry subscribers', () => {
  const snapshots = [];
  const unsubscribe = subscribeDialRegistry((snapshot) => snapshots.push(snapshot));
  let unregister = () => {};
  try {
    unregister = registerDooctiDialHandler(() => {});
    setDooctiReadiness(false, 'Extension is not assigned to this account.');
    assert.ok(snapshots.length > 0);
    const latest = snapshots[snapshots.length - 1];
    assert.equal(latest.dooctiStatus, 'unavailable');
    assert.equal(latest.dooctiReason, 'Extension is not assigned to this account.');
    assert.equal(latest.dooctiWidgetMounted, false);
  } finally {
    unregister();
    unsubscribe();
  }
});
