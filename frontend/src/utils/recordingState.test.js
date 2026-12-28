import test from 'node:test';
import assert from 'node:assert/strict';

import {
  FAST_POLL_MAX_MS,
  FAST_POLL_MIN_MS,
  RECORDING_POLL_WINDOW_MS,
  RECORDING_STATES,
  hasPlayableRecording,
  isActiveCallLog,
  normalizeRecordingState,
  shouldContinueFastPolling,
  shouldPollCallLogs
} from './recordingState.js';

const NOW = Date.parse('2026-12-26T12:00:00Z');

test('normalizeRecordingState honors explicit backend state values', () => {
  assert.equal(normalizeRecordingState(null), RECORDING_STATES.UNAVAILABLE);
  assert.equal(
    normalizeRecordingState({
      recording_state: 'Ready',
      recording_url: '/api/ivr/media/recordings/1/call.mp3?sig=x'
    }),
    RECORDING_STATES.READY
  );
  assert.equal(
    normalizeRecordingState({ recording_state: 'Ready', recording_url: '' }),
    RECORDING_STATES.UNAVAILABLE
  );
  assert.equal(normalizeRecordingState({ recording_state: 'Pending' }), RECORDING_STATES.PENDING);
  assert.equal(
    normalizeRecordingState({ recording_state: 'Processing' }),
    RECORDING_STATES.PROCESSING
  );
  assert.equal(normalizeRecordingState({ recording_state: 'Failed' }), RECORDING_STATES.FAILED);
  assert.equal(
    normalizeRecordingState({ recording_state: 'Unavailable' }),
    RECORDING_STATES.UNAVAILABLE
  );
});

test('normalizeRecordingState maps legacy recording_status values safely', () => {
  assert.equal(
    normalizeRecordingState({
      recording_status: 'AVAILABLE',
      recording_url: '/api/ivr/media/recordings/1/call.mp3'
    }),
    RECORDING_STATES.READY
  );
  // AVAILABLE without an actual URL must never fake a playable recording.
  assert.equal(
    normalizeRecordingState({ recording_status: 'AVAILABLE', recording_url: '' }),
    RECORDING_STATES.UNAVAILABLE
  );
  assert.equal(
    normalizeRecordingState({
      recording_status: 'RECORDING_AVAILABLE',
      recording_available: true,
      recording_url: '/api/ivr/media/recordings/1/call.mp3'
    }),
    RECORDING_STATES.READY
  );
  assert.equal(
    normalizeRecordingState({ recording_status: 'PENDING_SYNC' }),
    RECORDING_STATES.PENDING
  );
  assert.equal(
    normalizeRecordingState({ recording_status: 'DOOCTI_PROCESSING' }),
    RECORDING_STATES.PROCESSING
  );
  assert.equal(
    normalizeRecordingState({ recording_status: 'UPLOAD_FAILED' }),
    RECORDING_STATES.FAILED
  );
  assert.equal(
    normalizeRecordingState({ recording_status: 'VERIFICATION_FAILED' }),
    RECORDING_STATES.FAILED
  );
  assert.equal(
    normalizeRecordingState({ recording_status: 'RECORDING_UNAVAILABLE' }),
    RECORDING_STATES.UNAVAILABLE
  );
  // Explicit pending/failed state wins even if a stale URL is present.
  assert.equal(
    normalizeRecordingState({
      recording_state: 'Pending',
      recording_url: '/api/ivr/media/recordings/1/call.mp3'
    }),
    RECORDING_STATES.PENDING
  );
  assert.equal(
    normalizeRecordingState({
      recording_status: 'UPLOAD_FAILED',
      recording_url: '/api/ivr/media/recordings/1/call.mp3'
    }),
    RECORDING_STATES.FAILED
  );
  // Legacy rows without any status metadata are playable when they have a URL.
  assert.equal(
    normalizeRecordingState({ recording_url: '/api/ivr/media/recordings/1/call.mp3' }),
    RECORDING_STATES.READY
  );
  assert.equal(hasPlayableRecording({ recording_url: ' /api/x ' }), true);
  assert.equal(hasPlayableRecording({ recording_url: '   ' }), false);
});

test('isActiveCallLog only treats non-terminal call statuses as active', () => {
  assert.equal(isActiveCallLog({ call_status: 'RINGING' }), true);
  assert.equal(isActiveCallLog({ call_status: 'INITIATING' }), true);
  assert.equal(isActiveCallLog({ call_status: 'CONNECTED' }), true);
  assert.equal(isActiveCallLog({ call_status: 'COMPLETED' }), false);
  assert.equal(isActiveCallLog({ call_status: 'MISSED' }), false);
  assert.equal(isActiveCallLog({ call_status: 'NO_ANSWER' }), false);
  assert.equal(isActiveCallLog({ call_status: 'FAILED' }), false);
  assert.equal(isActiveCallLog({}), false);
});

test('shouldPollCallLogs polls active calls and recent pending/processing rows only', () => {
  assert.equal(shouldPollCallLogs([], { now: NOW }), false);
  assert.equal(shouldPollCallLogs(null, { now: NOW }), false);

  const readyLog = {
    call_status: 'COMPLETED',
    recording_state: 'Ready',
    recording_url: '/api/ivr/media/recordings/1/call.mp3',
    ended_at: new Date(NOW - 1000).toISOString()
  };
  assert.equal(shouldPollCallLogs([readyLog], { now: NOW }), false);

  const recentPending = {
    call_status: 'COMPLETED',
    recording_state: 'Pending',
    ended_at: new Date(NOW - 60 * 1000).toISOString()
  };
  assert.equal(shouldPollCallLogs([recentPending], { now: NOW }), true);

  const recentProcessing = {
    call_status: 'COMPLETED',
    recording_status: 'PENDING_SYNC',
    started_at: new Date(NOW - 60 * 1000).toISOString()
  };
  assert.equal(shouldPollCallLogs([recentProcessing], { now: NOW }), true);

  const stalePending = {
    call_status: 'COMPLETED',
    recording_state: 'Pending',
    ended_at: new Date(NOW - RECORDING_POLL_WINDOW_MS - 1000).toISOString()
  };
  assert.equal(shouldPollCallLogs([stalePending], { now: NOW }), false);

  const activeCall = {
    call_status: 'RINGING',
    created_at: new Date(NOW - 60 * 60 * 1000).toISOString()
  };
  assert.equal(shouldPollCallLogs([activeCall], { now: NOW }), true);
  assert.equal(shouldPollCallLogs([activeCall], { now: () => NOW }), true);

  // Failed/Unavailable rows are terminal and never keep polling alive.
  assert.equal(
    shouldPollCallLogs(
      [
        {
          call_status: 'COMPLETED',
          recording_state: 'Failed',
          ended_at: new Date(NOW - 1000).toISOString()
        },
        {
          call_status: 'COMPLETED',
          recording_state: 'Unavailable',
          ended_at: new Date(NOW - 1000).toISOString()
        }
      ],
      { now: NOW }
    ),
    false
  );
});

test('shouldContinueFastPolling enforces minimum and maximum bounds', () => {
  assert.equal(FAST_POLL_MIN_MS, 20 * 1000);
  assert.equal(FAST_POLL_MAX_MS, 3 * 60 * 1000);

  const readyLogs = [
    {
      call_status: 'COMPLETED',
      recording_state: 'Ready',
      recording_url: '/api/ivr/media/recordings/1/call.mp3',
      ended_at: new Date(NOW - 1000).toISOString()
    }
  ];
  const pendingLogs = [
    {
      call_status: 'COMPLETED',
      recording_state: 'Processing',
      ended_at: new Date(NOW - 1000).toISOString()
    }
  ];

  // Always keep the minimum window alive while the call row may still appear.
  assert.equal(shouldContinueFastPolling({ logs: readyLogs, elapsedMs: 0 }), true);
  assert.equal(
    shouldContinueFastPolling({ logs: readyLogs, elapsedMs: FAST_POLL_MIN_MS - 1 }),
    true
  );
  // Once the minimum has passed, stop as soon as nothing is pending.
  assert.equal(
    shouldContinueFastPolling({ logs: readyLogs, elapsedMs: FAST_POLL_MIN_MS, now: NOW }),
    false
  );
  // Keep going while a recent recording is still processing...
  assert.equal(
    shouldContinueFastPolling({ logs: pendingLogs, elapsedMs: 60 * 1000, now: NOW }),
    true
  );
  // ...but never beyond the hard three-minute ceiling.
  assert.equal(
    shouldContinueFastPolling({
      logs: pendingLogs,
      elapsedMs: FAST_POLL_MAX_MS,
      now: NOW
    }),
    false
  );
  assert.equal(
    shouldContinueFastPolling({
      logs: pendingLogs,
      elapsedMs: FAST_POLL_MAX_MS + 1,
      now: NOW
    }),
    false
  );
  // Custom bounds are supported for tests/callers.
  assert.equal(
    shouldContinueFastPolling({
      logs: pendingLogs,
      elapsedMs: 500,
      minMs: 100,
      maxMs: 1000,
      now: NOW
    }),
    true
  );
  assert.equal(
    shouldContinueFastPolling({
      logs: readyLogs,
      elapsedMs: 500,
      minMs: 100,
      maxMs: 1000,
      now: NOW
    }),
    false
  );
});
