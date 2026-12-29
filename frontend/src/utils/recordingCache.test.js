import test from 'node:test';
import assert from 'node:assert/strict';

import {
  RECORDING_CACHE_PREFIX,
  buildRecordingCacheKey,
  clearAllRecordingCaches,
  clearRecordingCacheForUser,
  clearRecordingCachesExceptUser,
  isPlayableRecordingContentType,
  loadRecordingAudio,
  recordingCacheName,
  recordingUserKey,
  resolveSameOriginRecordingUrl
} from './recordingCache.js';

const ORIGIN = 'https://crm.example.test';

const makeAudio = (size = 128, fill = 0x41) =>
  new Uint8Array(size).fill(fill);

const audioResponse = (bytes = makeAudio(), contentType = 'audio/mpeg') =>
  new Response(bytes, {
    status: 200,
    headers: { 'Content-Type': contentType }
  });

class FakeCache {
  constructor() {
    this.entries = new Map();
  }

  keyOf(request) {
    if (typeof request === 'string') return request;
    return request?.url || String(request);
  }

  async match(request) {
    const stored = this.entries.get(this.keyOf(request));
    return stored ? stored.clone() : undefined;
  }

  async put(request, response) {
    this.entries.set(this.keyOf(request), response.clone());
  }

  async delete(request) {
    return this.entries.delete(this.keyOf(request));
  }
}

class FakeCacheStorage {
  constructor() {
    this.caches = new Map();
  }

  async open(name) {
    if (!this.caches.has(name)) this.caches.set(name, new FakeCache());
    return this.caches.get(name);
  }

  async keys() {
    return [...this.caches.keys()];
  }

  async delete(name) {
    return this.caches.delete(name);
  }
}

const baseOptions = (overrides = {}) => ({
  origin: ORIGIN,
  userId: 'user-base',
  callId: 1,
  src: '/api/ivr/media/recordings/9/call.mp3?sig=one',
  recordingVersion: 'version-1',
  recordingId: 'rec-1',
  ...overrides
});

test('same-origin URL and content-type validation is fail-closed', () => {
  assert.equal(
    resolveSameOriginRecordingUrl('/api/ivr/media/recordings/1/call.mp3?sig=a', ORIGIN),
    `${ORIGIN}/api/ivr/media/recordings/1/call.mp3?sig=a`
  );
  assert.throws(
    () => resolveSameOriginRecordingUrl('https://evil.example/call.mp3', ORIGIN),
    /same-origin/i
  );
  assert.throws(
    () => resolveSameOriginRecordingUrl('//evil.example/call.mp3', ORIGIN),
    /same-origin/i
  );
  assert.throws(
    () => resolveSameOriginRecordingUrl('https://u:p@crm.example.test/call.mp3', ORIGIN),
    /credentials/i
  );
  assert.throws(() => resolveSameOriginRecordingUrl('javascript:alert(1)', ORIGIN), /HTTP\(S\)/i);
  assert.throws(() => resolveSameOriginRecordingUrl('', ORIGIN), /missing/i);

  // PUBLIC_BASE_URL may emit the www. host while the app runs on the bare
  // domain; that is the same first-party site and must be fetched first-party.
  assert.equal(
    resolveSameOriginRecordingUrl(
      'https://www.crm.example.test/api/ivr/media/external/12?sig=a',
      ORIGIN
    ),
    `${ORIGIN}/api/ivr/media/external/12?sig=a`
  );
  assert.equal(
    resolveSameOriginRecordingUrl(
      'https://crm.example.test/api/ivr/media/external/12?sig=a',
      'https://www.crm.example.test'
    ),
    'https://www.crm.example.test/api/ivr/media/external/12?sig=a'
  );
  assert.throws(
    () => resolveSameOriginRecordingUrl('https://www.evil.example/call.mp3', ORIGIN),
    /same-origin/i
  );
  assert.throws(
    () => resolveSameOriginRecordingUrl('https://www.crm.example.test:8443/call.mp3', ORIGIN),
    /same-origin/i
  );
  assert.throws(
    () => resolveSameOriginRecordingUrl('https://u:p@www.crm.example.test/call.mp3', ORIGIN),
    /credentials/i
  );

  assert.equal(isPlayableRecordingContentType('audio/mpeg'), true);
  assert.equal(isPlayableRecordingContentType('audio/mp4; codecs="mp4a"'), true);
  assert.equal(isPlayableRecordingContentType('application/octet-stream'), true);
  assert.equal(isPlayableRecordingContentType('text/html'), false);
  assert.equal(isPlayableRecordingContentType('application/json'), false);
  assert.equal(isPlayableRecordingContentType(''), false);
});

test('recording cache keys are stable across signed URL rotation and isolated per user', () => {
  assert.equal(recordingUserKey({ id: 7 }), '7');
  assert.equal(recordingUserKey(''), 'anonymous');
  assert.equal(recordingCacheName('a/b c'), `${RECORDING_CACHE_PREFIX}a%2Fb%20c`);

  const keyOne = buildRecordingCacheKey({
    origin: ORIGIN,
    userId: '7',
    callId: 42,
    recordingVersion: 'v1',
    src: '/api/ivr/media/recordings/42/call.mp3?sig=first'
  });
  const keyTwo = buildRecordingCacheKey({
    origin: ORIGIN,
    userId: '7',
    callId: 42,
    recordingVersion: 'v1',
    src: '/api/ivr/media/recordings/42/call.mp3?sig=second'
  });
  const otherUserKey = buildRecordingCacheKey({
    origin: ORIGIN,
    userId: '8',
    callId: 42,
    recordingVersion: 'v1'
  });
  const newVersionKey = buildRecordingCacheKey({
    origin: ORIGIN,
    userId: '7',
    callId: 42,
    recordingVersion: 'v2'
  });
  assert.equal(keyOne, keyTwo);
  assert.notEqual(keyOne, otherUserKey);
  assert.notEqual(keyOne, newVersionKey);
  assert.ok(keyOne.startsWith(`${ORIGIN}/__wacrm_recording_cache__/`));
  assert.ok(!keyOne.includes('sig='));
});

test('first playback downloads once, persists to Cache Storage, and later playbacks reuse it', async () => {
  const storage = new FakeCacheStorage();
  const bytes = makeAudio(256);
  let fetchCalls = 0;
  const fetchImpl = async (url, options) => {
    fetchCalls += 1;
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.cache, 'no-store');
    assert.ok(url.includes('sig=first'));
    return audioResponse(bytes);
  };
  const options = baseOptions({
    userId: 'persist-user',
    callId: 101,
    src: '/api/ivr/media/recordings/101/call.mp3?sig=first',
    cacheStorage: storage,
    fetchImpl,
    now: 1000
  });

  const first = await loadRecordingAudio(options);
  assert.equal(first.fromCache, false);
  assert.equal(first.source, 'network');
  assert.equal(fetchCalls, 1);
  assert.equal(first.blob.size, bytes.length);
  assert.equal(storage.caches.size, 1);
  const [cacheName] = [...storage.caches.keys()];
  assert.equal(cacheName, recordingCacheName('persist-user'));

  // Rotating the signed token must not invalidate the stable cache entry or
  // trigger another network request.
  const second = await loadRecordingAudio({
    ...options,
    src: '/api/ivr/media/recordings/101/call.mp3?sig=rotated',
    now: 2000
  });
  assert.equal(second.fromCache, true);
  assert.equal(second.source, 'cache-storage');
  assert.equal(second.cacheKey, first.cacheKey);
  assert.equal(fetchCalls, 1);
  assert.equal(second.blob.size, bytes.length);
});

test('concurrent loads for the same recording share one in-flight request', async () => {
  const storage = new FakeCacheStorage();
  let fetchCalls = 0;
  let releaseFetch;
  const fetchImpl = () => {
    fetchCalls += 1;
    return new Promise((resolve) => {
      releaseFetch = () => resolve(audioResponse(makeAudio(192)));
    });
  };
  const options = baseOptions({
    userId: 'dedupe-user',
    callId: 102,
    cacheStorage: storage,
    fetchImpl,
    now: 1000
  });
  const firstPromise = loadRecordingAudio(options);
  const secondPromise = loadRecordingAudio({
    ...options,
    src: `${options.src}-other-signature`
  });
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(fetchCalls, 1);
  releaseFetch();
  const [first, second] = await Promise.all([firstPromise, secondPromise]);
  assert.equal(first.blob.size, 192);
  assert.equal(second.blob.size, 192);
  assert.equal(fetchCalls, 1);
});

test('rejects non-audio, empty, failed, and off-origin responses without caching', async () => {
  const storage = new FakeCacheStorage();
  const run = async (responseFactory, pattern) => {
    let calls = 0;
    const fetchImpl = async () => {
      calls += 1;
      return responseFactory();
    };
    await assert.rejects(
      loadRecordingAudio(
        baseOptions({
          userId: 'reject-user',
          callId: 103,
          cacheStorage: storage,
          fetchImpl
        })
      ),
      pattern
    );
    assert.equal(calls, 1);
    const cache = storage.caches.get(recordingCacheName('reject-user'));
    if (cache) {
      const recordingKeys = [...cache.entries.keys()].filter((key) =>
        key.includes('/__wacrm_recording_cache__/')
      );
      assert.deepEqual(recordingKeys, []);
    }
  };

  await run(
    () =>
      new Response('<html>login</html>', {
        status: 200,
        headers: { 'Content-Type': 'text/html' }
      }),
    /not playable audio/i
  );
  await run(
    () => new Response(null, { status: 404, headers: { 'Content-Type': 'application/json' } }),
    /HTTP 404/i
  );
  await run(() => audioResponse(new Uint8Array(0)), /empty/i);
  await run(
    () => ({
      status: 200,
      ok: true,
      headers: {
        get: (name) => (name.toLowerCase() === 'content-type' ? 'audio/mpeg' : null)
      },
      url: 'https://evil.example/redirected.mp3',
      blob: async () => new Blob([makeAudio()], { type: 'audio/mpeg' })
    }),
    /off the CRM origin/i
  );

  let fetchCalls = 0;
  await assert.rejects(
    loadRecordingAudio(
      baseOptions({
        userId: 'reject-user',
        cacheStorage: storage,
        fetchImpl: async () => {
          fetchCalls += 1;
          return audioResponse();
        },
        src: 'https://evil.example/call.mp3'
      })
    ),
    /same-origin/i
  );
  assert.equal(fetchCalls, 0);
});

test('a new recording version invalidates the old cached blob for the same call', async () => {
  const storage = new FakeCacheStorage();
  const fetchImpl = async () => audioResponse(makeAudio(160, 0x42));
  const base = baseOptions({
    userId: 'version-user',
    callId: 104,
    cacheStorage: storage,
    fetchImpl,
    now: 1000
  });

  const first = await loadRecordingAudio({ ...base, recordingVersion: 'v1' });
  assert.equal(first.fromCache, false);
  const oldKey = buildRecordingCacheKey({
    origin: ORIGIN,
    userId: 'version-user',
    callId: 104,
    recordingVersion: 'v1',
    recordingId: 'rec-1'
  });
  const cache = await storage.open(recordingCacheName('version-user'));
  assert.ok(await cache.match(oldKey));

  const second = await loadRecordingAudio({
    ...base,
    recordingVersion: 'v2',
    now: 2000
  });
  assert.equal(second.fromCache, false);
  const newKey = buildRecordingCacheKey({
    origin: ORIGIN,
    userId: 'version-user',
    callId: 104,
    recordingVersion: 'v2',
    recordingId: 'rec-1'
  });
  assert.notEqual(oldKey, newKey);
  assert.equal(await cache.match(oldKey), undefined);
  assert.ok(await cache.match(newKey));
});

test('cache retention evicts least-recently-used entries by count, bytes, and age', async () => {
  // Entry count + LRU refresh.
  const countStorage = new FakeCacheStorage();
  let countFetches = 0;
  const countFetch = async () => {
    countFetches += 1;
    return audioResponse(makeAudio(100));
  };
  const loadCount = (callId, now) =>
    loadRecordingAudio(
      baseOptions({
        userId: 'retention-count-user',
        callId,
        src: `/api/ivr/media/recordings/${callId}/call.mp3`,
        cacheStorage: countStorage,
        fetchImpl: countFetch,
        maxEntries: 2,
        maxBytes: 100000,
        maxAgeMs: 100000,
        now
      })
    );
  await loadCount(1, 1000);
  await loadCount(2, 2000);
  await loadCount(3, 3000);
  assert.equal(countFetches, 3);
  const countCache = await countStorage.open(recordingCacheName('retention-count-user'));
  const countKey = (callId) =>
    buildRecordingCacheKey({
      origin: ORIGIN,
      userId: 'retention-count-user',
      callId,
      recordingVersion: 'version-1'
    });
  assert.equal(await countCache.match(countKey(1)), undefined);
  assert.ok(await countCache.match(countKey(2)));
  assert.ok(await countCache.match(countKey(3)));

  const hit = await loadCount(2, 4000);
  assert.equal(hit.fromCache, true);
  assert.equal(countFetches, 3);
  await loadCount(4, 5000);
  assert.equal(countFetches, 4);
  assert.ok(await countCache.match(countKey(2)));
  assert.equal(await countCache.match(countKey(3)), undefined);
  assert.ok(await countCache.match(countKey(4)));

  // Total byte budget.
  const bytesStorage = new FakeCacheStorage();
  let byteFetches = 0;
  const byteFetch = async () => {
    byteFetches += 1;
    return audioResponse(makeAudio(120));
  };
  const loadBytes = (callId, now) =>
    loadRecordingAudio(
      baseOptions({
        userId: 'retention-bytes-user',
        callId,
        src: `/api/ivr/media/recordings/${callId}/call.mp3`,
        cacheStorage: bytesStorage,
        fetchImpl: byteFetch,
        maxEntries: 10,
        maxBytes: 250,
        maxAgeMs: 100000,
        now
      })
    );
  await loadBytes(1, 1000);
  await loadBytes(2, 2000);
  await loadBytes(3, 3000);
  assert.equal(byteFetches, 3);
  const bytesCache = await bytesStorage.open(recordingCacheName('retention-bytes-user'));
  const bytesKey = (callId) =>
    buildRecordingCacheKey({
      origin: ORIGIN,
      userId: 'retention-bytes-user',
      callId,
      recordingVersion: 'version-1'
    });
  assert.equal(await bytesCache.match(bytesKey(1)), undefined);
  assert.ok(await bytesCache.match(bytesKey(2)));
  assert.ok(await bytesCache.match(bytesKey(3)));

  // Age expiry re-downloads once and then reuses the refreshed entry.
  const ageStorage = new FakeCacheStorage();
  let ageFetches = 0;
  const ageFetch = async () => {
    ageFetches += 1;
    return audioResponse(makeAudio(140));
  };
  const loadAge = (now) =>
    loadRecordingAudio(
      baseOptions({
        userId: 'retention-age-user',
        callId: 5,
        src: '/api/ivr/media/recordings/5/call.mp3',
        cacheStorage: ageStorage,
        fetchImpl: ageFetch,
        maxEntries: 10,
        maxBytes: 100000,
        maxAgeMs: 1000,
        now
      })
    );
  assert.equal((await loadAge(1000)).fromCache, false);
  const expired = await loadAge(2500);
  assert.equal(expired.fromCache, false);
  assert.equal(ageFetches, 2);
  const fresh = await loadAge(2600);
  assert.equal(fresh.fromCache, true);
  assert.equal(ageFetches, 2);
});

test('401/403 purges all user recording caches while leaving unrelated caches intact', async () => {
  const storage = new FakeCacheStorage();
  const unrelated = await storage.open('unrelated-app-cache');
  await unrelated.put(`${ORIGIN}/unrelated`, new Response('keep me'));

  const ok = await loadRecordingAudio(
    baseOptions({
      userId: 'purge-user',
      callId: 105,
      cacheStorage: storage,
      fetchImpl: async () => audioResponse()
    })
  );
  assert.equal(ok.fromCache, false);
  assert.equal(storage.caches.has(recordingCacheName('purge-user')), true);

  await assert.rejects(
    loadRecordingAudio(
      baseOptions({
        userId: 'purge-user',
        callId: 106,
        cacheStorage: storage,
        fetchImpl: async () =>
          new Response('denied', {
            status: 403,
            headers: { 'Content-Type': 'text/plain' }
          })
      })
    ),
    /access was denied/i
  );
  assert.equal(storage.caches.has(recordingCacheName('purge-user')), false);
  assert.equal(storage.caches.has('unrelated-app-cache'), true);
});

test('memory fallback works when Cache Storage is unavailable or a write fails', async () => {
  // Cache Storage unavailable.
  let nullFetches = 0;
  const nullFetch = async () => {
    nullFetches += 1;
    return audioResponse(makeAudio(150));
  };
  const nullOptions = baseOptions({
    userId: 'memory-null-user',
    callId: 107,
    cacheStorage: null,
    fetchImpl: nullFetch
  });
  const first = await loadRecordingAudio(nullOptions);
  assert.equal(first.fromCache, false);
  assert.equal(first.source, 'network-memory');
  const second = await loadRecordingAudio(nullOptions);
  assert.equal(second.fromCache, true);
  assert.equal(second.source, 'memory');
  assert.equal(nullFetches, 1);

  await clearRecordingCacheForUser('memory-null-user', { cacheStorage: null });
  const third = await loadRecordingAudio(nullOptions);
  assert.equal(third.fromCache, false);
  assert.equal(nullFetches, 2);

  // Opening Cache Storage succeeds, but writing the blob fails.
  let writeFetches = 0;
  const failingStorage = {
    async open() {
      return {
        async match() {
          return undefined;
        },
        async put() {
          throw new Error('quota exceeded');
        },
        async delete() {
          return true;
        }
      };
    },
    async keys() {
      return [];
    },
    async delete() {
      return true;
    }
  };
  const writeOptions = baseOptions({
    userId: 'memory-write-user',
    callId: 108,
    cacheStorage: failingStorage,
    fetchImpl: async () => {
      writeFetches += 1;
      return audioResponse(makeAudio(150));
    }
  });
  const storedInMemory = await loadRecordingAudio(writeOptions);
  assert.equal(storedInMemory.source, 'network-memory');
  const reused = await loadRecordingAudio(writeOptions);
  assert.equal(reused.fromCache, true);
  assert.equal(reused.source, 'memory');
  assert.equal(writeFetches, 1);

  // Failing to open Cache Storage also falls back to memory.
  let openFetches = 0;
  const throwingStorage = {
    async open() {
      throw new Error('storage unavailable');
    },
    async keys() {
      return [];
    },
    async delete() {
      return true;
    }
  };
  const openOptions = baseOptions({
    userId: 'memory-open-user',
    callId: 109,
    cacheStorage: throwingStorage,
    fetchImpl: async () => {
      openFetches += 1;
      return audioResponse(makeAudio(150));
    }
  });
  assert.equal((await loadRecordingAudio(openOptions)).source, 'network-memory');
  assert.equal((await loadRecordingAudio(openOptions)).source, 'memory');
  assert.equal(openFetches, 1);
});

test('logout and account-change helpers clear only the intended user caches', async () => {
  const storage = new FakeCacheStorage();
  let aFetches = 0;
  let bFetches = 0;
  const loadFor = (userId, callId, fetchImpl) =>
    loadRecordingAudio(
      baseOptions({
        userId,
        callId,
        src: `/api/ivr/media/recordings/${callId}/call.mp3`,
        cacheStorage: storage,
        fetchImpl
      })
    );
  const fetchA = async () => {
    aFetches += 1;
    return audioResponse();
  };
  const fetchB = async () => {
    bFetches += 1;
    return audioResponse();
  };

  await loadFor('clear-user-a', 201, fetchA);
  await loadFor('clear-user-b', 202, fetchB);
  assert.equal(storage.caches.has(recordingCacheName('clear-user-a')), true);
  assert.equal(storage.caches.has(recordingCacheName('clear-user-b')), true);

  await clearRecordingCacheForUser('clear-user-a', { cacheStorage: storage });
  assert.equal(storage.caches.has(recordingCacheName('clear-user-a')), false);
  assert.equal(storage.caches.has(recordingCacheName('clear-user-b')), true);
  await loadFor('clear-user-a', 201, fetchA);
  assert.equal(aFetches, 2);

  // Clearing other users on account change keeps the active user's cache.
  await clearRecordingCachesExceptUser('clear-user-b', { cacheStorage: storage });
  assert.equal(storage.caches.has(recordingCacheName('clear-user-a')), false);
  assert.equal(storage.caches.has(recordingCacheName('clear-user-b')), true);

  // Full logout cleanup removes every recording cache but no unrelated cache.
  await storage.open('unrelated-cache');
  await clearAllRecordingCaches({ cacheStorage: storage });
  const remainingNames = await storage.keys();
  assert.deepEqual(remainingNames, ['unrelated-cache']);
});
