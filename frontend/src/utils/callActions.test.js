import test from 'node:test';
import assert from 'node:assert/strict';

import {
  dialViaTelUri,
  handlePhoneLinkClick,
  hasCallHandler,
  startCrmCall
} from './callActions.js';

const withMockWindow = (fn) => {
  const previousWindow = globalThis.window;
  const mockWindow = {
    location: { href: '' },
    crmDial: null,
    dooctiDial: null
  };
  globalThis.window = mockWindow;
  try {
    fn(mockWindow);
  } finally {
    if (previousWindow === undefined) {
      delete globalThis.window;
    } else {
      globalThis.window = previousWindow;
    }
  }
};

test('startCrmCall opens the shared CRM dialer and prefers it over DooCTI', () => {
  withMockWindow((mockWindow) => {
    const calls = [];
    mockWindow.crmDial = (phone, contact) => calls.push({ via: 'crm', phone, contact });
    mockWindow.dooctiDial = (phone, contact) => calls.push({ via: 'doocti', phone, contact });

    assert.equal(hasCallHandler(), true);
    assert.equal(startCrmCall(' 9344640682 ', { id: 5 }), true);
    assert.deepEqual(calls, [
      { via: 'crm', phone: '9344640682', contact: { id: 5 } }
    ]);
  });
});

test('startCrmCall falls back to dooctiDial when crmDial is absent', () => {
  withMockWindow((mockWindow) => {
    const calls = [];
    mockWindow.dooctiDial = (phone, contact) => calls.push({ phone, contact });

    assert.equal(startCrmCall('9876543210', { id: 6 }), true);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].phone, '9876543210');
  });
});

test('startCrmCall reports failure for empty numbers or missing dialers', () => {
  withMockWindow(() => {
    assert.equal(hasCallHandler(), false);
    assert.equal(startCrmCall('', { id: 1 }), false);
    assert.equal(startCrmCall('   ', { id: 1 }), false);
    assert.equal(startCrmCall('9876543210', { id: 1 }), false);
  });
});

test('phone links use the CRM dialer on normal clicks and keep modified clicks native', () => {
  withMockWindow((mockWindow) => {
    const calls = [];
    mockWindow.crmDial = (phone, contact) => calls.push({ phone, contact });

    let prevented = false;
    handlePhoneLinkClick(
      {
        defaultPrevented: false,
        button: 0,
        metaKey: false,
        ctrlKey: false,
        shiftKey: false,
        altKey: false,
        preventDefault: () => {
          prevented = true;
        }
      },
      '9344640682',
      { id: 9 }
    );
    assert.equal(prevented, true);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].phone, '9344640682');
    assert.deepEqual(calls[0].contact, { id: 9 });
    assert.equal(mockWindow.location.href, '');

    // Ctrl/Cmd-click keeps the native tel: anchor behaviour.
    prevented = false;
    handlePhoneLinkClick(
      {
        defaultPrevented: false,
        button: 0,
        metaKey: false,
        ctrlKey: true,
        shiftKey: false,
        altKey: false,
        preventDefault: () => {
          prevented = true;
        }
      },
      '9344640682',
      { id: 9 }
    );
    assert.equal(prevented, false);
    assert.equal(calls.length, 1);
  });
});

test('phone links fall back to a tel: handoff only when no CRM dialer is mounted', () => {
  withMockWindow((mockWindow) => {
    let prevented = false;
    handlePhoneLinkClick(
      {
        defaultPrevented: false,
        button: 0,
        metaKey: false,
        ctrlKey: false,
        shiftKey: false,
        altKey: false,
        preventDefault: () => {
          prevented = true;
        }
      },
      '+91 93446 40682',
      {}
    );
    assert.equal(prevented, true);
    assert.equal(mockWindow.location.href, 'tel:+91 93446 40682');
    assert.equal(dialViaTelUri(''), false);
  });
});
