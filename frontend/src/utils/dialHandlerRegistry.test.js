import test from 'node:test';
import assert from 'node:assert/strict';

import {
  dialViaDooctiDirect,
  getDooctiReadiness,
  isDooctiCallable,
  openMobileDial,
  registerCallMethodChooser,
  registerCrmDialFallback,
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

test('call icons open the call-method chooser before DooCTI or the CRM dialer', () => {
  const previousWindow = globalThis.window;
  globalThis.window = {};
  const calls = { chooser: [], doocti: [], fallback: [] };
  const unregisterDoocti = registerDooctiDialHandler((phone, contact) => {
    calls.doocti.push({ phone, contact });
  });
  const unregisterFallback = registerCrmDialFallback((phone, contact) => {
    calls.fallback.push({ phone, contact });
  });
  const unregisterChooser = registerCallMethodChooser((phone, contact) => {
    calls.chooser.push({ phone, contact });
  });
  try {
    setDooctiReadiness(true);
    assert.equal(typeof globalThis.window.crmDial, 'function');
    assert.equal(typeof globalThis.window.dooctiDial, 'function');

    globalThis.window.crmDial('9344640682', { id: 7 });
    globalThis.window.dooctiDial(9876543210, { id: 8 });

    assert.deepEqual(calls.chooser, [
      { phone: '9344640682', contact: { id: 7 } },
      { phone: '9876543210', contact: { id: 8 } }
    ]);
    assert.equal(calls.doocti.length, 0);
    assert.equal(calls.fallback.length, 0);
  } finally {
    unregisterChooser();
    unregisterDoocti();
    unregisterFallback();
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('calls fall back to the CRM dialer when no chooser is mounted and DooCTI is unavailable', () => {
  const previousWindow = globalThis.window;
  globalThis.window = {};
  const calls = { doocti: [], fallback: [] };
  const unregisterDoocti = registerDooctiDialHandler((phone, contact) => {
    calls.doocti.push({ phone, contact });
  });
  const unregisterFallback = registerCrmDialFallback((phone, contact) => {
    calls.fallback.push({ phone, contact });
  });
  try {
    setDooctiWidgetMounted(false);
    setDooctiReadiness(false, 'No WebRTC extension is assigned to your user account.');

    globalThis.window.crmDial('9344640682', { id: 9 });
    globalThis.window.dooctiDial('9876543210', { id: 10 });
    globalThis.window.crmDial();

    assert.equal(calls.doocti.length, 0);
    assert.equal(calls.fallback.length, 3);
    assert.equal(calls.fallback[0].phone, '9344640682');
    assert.deepEqual(calls.fallback[0].contact, { id: 9 });
    assert.equal(calls.fallback[1].phone, '9876543210');
    assert.equal(calls.fallback[2].phone, undefined);
    assert.equal(calls.fallback[2].contact, undefined);
  } finally {
    unregisterDoocti();
    unregisterFallback();
    setDooctiWidgetMounted(false);
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('DooCTI keeps handling calls when its widget is mounted even if it cannot dial', () => {
  const previousWindow = globalThis.window;
  globalThis.window = {};
  const calls = { doocti: [], fallback: [] };
  const unregisterDoocti = registerDooctiDialHandler((phone, contact) => {
    calls.doocti.push({ phone, contact });
  });
  const unregisterFallback = registerCrmDialFallback((phone, contact) => {
    calls.fallback.push({ phone, contact });
  });
  try {
    setDooctiWidgetMounted(true);
    setDooctiReadiness(false, 'Extension is active but no outbound DID is assigned.');

    globalThis.window.crmDial('9344640682', { id: 11 });

    assert.equal(calls.doocti.length, 1);
    assert.equal(calls.doocti[0].phone, '9344640682');
    assert.equal(calls.fallback.length, 0);
  } finally {
    unregisterDoocti();
    unregisterFallback();
    setDooctiWidgetMounted(false);
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});
