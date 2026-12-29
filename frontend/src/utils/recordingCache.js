/**
 * Persistent, authenticated call-recording audio cache.
 *
 * Recordings are stored in the browser Cache Storage API using a stable
 * per-user namespace and a virtual same-origin cache key derived from the call
 * id plus the recording's server-issued version/checksum. The signed media URL
 * is only used to fetch the bytes, so a rotated query signature does not
 * invalidate the cache while a changed recording version does.
 *
 * Security / lifecycle rules:
 *  - Only same-origin media URLs are fetched or cached (credentials included).
 *  - Non-audio responses (HTML/JSON error pages) are rejected and never stored.
 *  - Caches are namespaced per user and cleared on logout / 401 / account change.
 *  - Concurrent loads for the same cache key share one in-flight request.
 *  - Entry count, total byte size and age are bounded with oldest-used eviction.
 *  - When Cache Storage is unavailable (or a write fails), a small in-memory
 *    fallback keeps playback working for the current session only.
 */

export const RECORDING_CACHE_PREFIX = 'wacrm-recording-cache-v1-';
export const DEFAULT_MAX_RECORDING_CACHE_ENTRIES = 40;
export const DEFAULT_MAX_RECORDING_CACHE_BYTES = 150 * 1024 * 1024;
export const DEFAULT_RECORDING_CACHE_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;

const CACHE_PATH_MARKER = '/__wacrm_recording_cache__/';
const CACHE_META_PATH_MARKER = '/__wacrm_recording_cache_meta__/';
const CACHED_AT_HEADER = 'X-Wacrm-Cached-At';

const inFlightLoads = new Map();
const memoryCaches = new Map();
const cacheQueues = new Map();
let cacheEpoch = 0;

const readNow = (nowOption) => {
  if (typeof nowOption === 'function') {
    const value = Number(nowOption());
    return Number.isFinite(value) ? value : Date.now();
  }
  if (typeof nowOption === 'number' && Number.isFinite(nowOption)) {
    return nowOption;
  }
  return Date.now();
};

const positiveNumber = (value, fallback, { integer = false } = {}) => {
  const numeric = Number(value);
  if (!Number.isFinite(numeric) || numeric <= 0) return fallback;
  return integer ? Math.max(1, Math.floor(numeric)) : numeric;
};

export const recordingUserKey = (userOrId) => {
  const raw =
    userOrId && typeof userOrId === 'object'
      ? (userOrId.id ?? userOrId.username ?? userOrId.email ?? '')
      : userOrId;
  const value = raw === null || raw === undefined ? '' : String(raw).trim();
  return value || 'anonymous';
};

export const recordingCacheName = (userOrId) => {
  const key = recordingUserKey(userOrId);
  return `${RECORDING_CACHE_PREFIX}${encodeURIComponent(key)}`;
};

const normalizeOrigin = (origin) => {
  let raw = origin;
  if (!raw && typeof globalThis !== 'undefined') {
    if (globalThis.location && globalThis.location.origin) {
      raw = globalThis.location.origin;
    } else if (
      globalThis.window &&
      globalThis.window.location &&
      globalThis.window.location.origin
    ) {
      raw = globalThis.window.location.origin;
    }
  }
  const value = String(raw || '').trim();
  if (!value) {
    throw new Error('Recording playback requires a same-origin context.');
  }
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    throw new Error('Recording playback requires a valid same-origin URL.');
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('Recording playback requires an HTTP(S) origin.');
  }
  return parsed.origin;
};

const normalizeSiteHostname = (hostname) =>
  String(hostname || '')
    .trim()
    .toLowerCase()
    .replace(/\.$/, '')
    .replace(/^www\./, '');

export const resolveSameOriginRecordingUrl = (src, origin) => {
  const raw = String(src || '').trim();
  if (!raw) {
    throw new Error('Recording URL is missing.');
  }
  const baseOrigin = normalizeOrigin(origin);
  const baseUrl = new URL(`${baseOrigin}/`);
  let parsed;
  try {
    parsed = new URL(raw, `${baseOrigin}/`);
  } catch {
    throw new Error('Recording URL is invalid.');
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('Recording URL must use HTTP(S).');
  }
  if (parsed.username || parsed.password) {
    throw new Error('Recording URL must not include credentials.');
  }
  if (parsed.origin === baseOrigin) {
    return parsed.href;
  }
  // The backend builds absolute media URLs from PUBLIC_BASE_URL, which may
  // point at the www. host while the CRM is opened on the bare domain (or
  // vice versa). Those are the same first-party site; rewrite them onto the
  // current origin before fetching so playback works from either hostname.
  const urlSiteHost = normalizeSiteHostname(parsed.hostname);
  const baseSiteHost = normalizeSiteHostname(baseUrl.hostname);
  const sameSiteWwwVariant =
    Boolean(urlSiteHost) &&
    urlSiteHost === baseSiteHost &&
    parsed.protocol === baseUrl.protocol &&
    parsed.port === baseUrl.port;
  if (!sameSiteWwwVariant) {
    throw new Error('Recording URL must be same-origin.');
  }
  return `${baseOrigin}${parsed.pathname}${parsed.search}${parsed.hash}`;
};

export const isPlayableRecordingContentType = (value) => {
  const clean = String(value || '').split(';')[0].trim().toLowerCase();
  if (!clean) return false;
  if (
    clean.startsWith('text/') ||
    clean.includes('html') ||
    clean.includes('json') ||
    clean.includes('xml')
  ) {
    return false;
  }
  return (
    clean.startsWith('audio/') ||
    clean.startsWith('video/') ||
    clean.includes('octet-stream') ||
    clean === 'application/ogg' ||
    clean === 'application/amr'
  );
};

export const buildRecordingCacheKey = ({
  origin,
  userId,
  callId,
  recordingVersion,
  recordingChecksum,
  recordingId,
  src,
} = {}) => {
  const baseOrigin = normalizeOrigin(origin);
  const userScope = recordingUserKey(userId);
  const version = String(recordingVersion || recordingChecksum || '').trim();
  let versionToken;
  if (version) {
    versionToken = `v-${encodeURIComponent(version)}`;
  } else if (recordingId) {
    versionToken = `r-${encodeURIComponent(String(recordingId).trim())}`;
  } else {
    let pathPart = '';
    try {
      if (src) pathPart = new URL(String(src), `${baseOrigin}/`).pathname;
    } catch {
      pathPart = '';
    }
    versionToken = `u-${encodeURIComponent(pathPart || 'unknown')}`;
  }
  const callPart = encodeURIComponent(String(callId ?? 'unknown'));
  return `${baseOrigin}${CACHE_PATH_MARKER}${encodeURIComponent(
    userScope
  )}/${callPart}/${versionToken}`;
};

const buildCacheMetaKey = (origin, userScope) =>
  `${origin}${CACHE_META_PATH_MARKER}${encodeURIComponent(userScope)}`;

const resolveCacheStorage = (cacheStorage) => {
  if (cacheStorage !== undefined) {
    return cacheStorage || null;
  }
  try {
    const storage = globalThis.caches;
    if (
      storage &&
      typeof storage.open === 'function' &&
      typeof storage.keys === 'function' &&
      typeof storage.delete === 'function'
    ) {
      return storage;
    }
  } catch {
    /* Cache Storage unavailable */
  }
  return null;
};

const resolveFetch = (fetchImpl) => {
  if (fetchImpl !== undefined) return fetchImpl;
  if (typeof globalThis.fetch === 'function') {
    return globalThis.fetch.bind(globalThis);
  }
  return null;
};

const runCacheTask = (cacheName, task) => {
  const previous = cacheQueues.get(cacheName) || Promise.resolve();
  const next = previous.catch(() => {}).then(task);
  const tracked = next.finally(() => {
    if (cacheQueues.get(cacheName) === tracked) {
      cacheQueues.delete(cacheName);
    }
  });
  cacheQueues.set(cacheName, tracked);
  return next;
};

const getMemoryMap = (cacheName) => {
  let map = memoryCaches.get(cacheName);
  if (!map) {
    map = new Map();
    memoryCaches.set(cacheName, map);
  }
  return map;
};

const pruneMemoryMap = (map, { maxEntries, maxBytes, maxAgeMs, nowMs, keepKey }) => {
  for (const [key, entry] of [...map.entries()]) {
    if (nowMs - entry.lastUsed > maxAgeMs) {
      map.delete(key);
    }
  }
  if (keepKey != null) {
    const keepEntry = map.get(keepKey);
    if (keepEntry && keepEntry.callId) {
      for (const [key, entry] of [...map.entries()]) {
        if (key !== keepKey && entry.callId === keepEntry.callId) {
          map.delete(key);
        }
      }
    }
  }
  let totalBytes = 0;
  for (const entry of map.values()) totalBytes += entry.size || 0;
  const byAge = () => [...map.entries()].sort((a, b) => a[1].lastUsed - b[1].lastUsed);
  while (map.size > maxEntries || totalBytes > maxBytes) {
    const oldest = byAge()[0];
    if (!oldest) break;
    map.delete(oldest[0]);
    totalBytes -= oldest[1].size || 0;
  }
};

const readCacheMeta = async (cache, metaKey) => {
  try {
    const response = await cache.match(metaKey);
    if (!response) return { entries: {} };
    const data = await response.json();
    if (data && typeof data === 'object' && data.entries && typeof data.entries === 'object') {
      return data;
    }
  } catch {
    /* corrupt or missing metadata is rebuilt */
  }
  return { entries: {} };
};

const writeCacheMeta = async (cache, metaKey, meta) => {
  await cache.put(
    metaKey,
    new Response(JSON.stringify(meta), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  );
};

const updatePersistentMeta = async ({
  cache,
  cacheName,
  metaKey,
  cacheKey,
  callId,
  version,
  size,
  contentType,
  nowMs,
  maxEntries,
  maxBytes,
  maxAgeMs,
}) => {
  await runCacheTask(cacheName, async () => {
    const meta = await readCacheMeta(cache, metaKey);
    const callIdText = callId === null || callId === undefined ? '' : String(callId);
    const entries = meta.entries;

    for (const [key, entry] of [...Object.entries(entries)]) {
      const lastUsed = Number(entry?.lastUsed);
      if (Number.isFinite(lastUsed) && nowMs - lastUsed > maxAgeMs) {
        try {
          await cache.delete(key);
        } catch {
          /* ignore */
        }
        delete entries[key];
      }
    }
    if (callIdText) {
      for (const [key, entry] of [...Object.entries(entries)]) {
        if (key !== cacheKey && String(entry?.callId ?? '') === callIdText) {
          try {
            await cache.delete(key);
          } catch {
            /* ignore */
          }
          delete entries[key];
        }
      }
    }

    entries[cacheKey] = {
      size: Number(size) || 0,
      lastUsed: nowMs,
      callId: callIdText,
      version: String(version || ''),
      contentType: String(contentType || ''),
    };

    let totalBytes = 0;
    for (const entry of Object.values(entries)) totalBytes += Number(entry?.size) || 0;
    const ordered = () =>
      Object.entries(entries).sort(
        (a, b) => (Number(a[1]?.lastUsed) || 0) - (Number(b[1]?.lastUsed) || 0)
      );
    while (Object.keys(entries).length > maxEntries || totalBytes > maxBytes) {
      const oldest = ordered()[0];
      if (!oldest) break;
      const [oldKey, oldEntry] = oldest;
      try {
        await cache.delete(oldKey);
      } catch {
        /* ignore */
      }
      delete entries[oldKey];
      totalBytes -= Number(oldEntry?.size) || 0;
    }
    await writeCacheMeta(cache, metaKey, meta);
  });
};

const removePersistentEntry = async (cache, cacheName, metaKey, cacheKey) => {
  try {
    await cache.delete(cacheKey);
  } catch {
    /* ignore */
  }
  try {
    await runCacheTask(cacheName, async () => {
      const meta = await readCacheMeta(cache, metaKey);
      if (meta.entries && meta.entries[cacheKey]) {
        delete meta.entries[cacheKey];
        await writeCacheMeta(cache, metaKey, meta);
      }
    });
  } catch {
    /* ignore */
  }
};

const readCachedAudioResponse = async (response) => {
  if (!response || !response.ok) return null;
  const contentType = response.headers?.get?.('content-type') || '';
  if (!isPlayableRecordingContentType(contentType)) return null;
  let blob;
  try {
    blob = await response.blob();
  } catch {
    return null;
  }
  if (!blob || !(blob.size > 0)) return null;
  return { blob, contentType };
};

const buildCachedResponse = (blob, contentType, nowMs) =>
  new Response(blob, {
    status: 200,
    headers: {
      'Content-Type': contentType,
      [CACHED_AT_HEADER]: String(nowMs),
    },
  });

export const loadRecordingAudio = async (options = {}) => {
  const {
    userId,
    callId,
    src,
    recordingVersion,
    recordingChecksum,
    recordingId,
    cacheStorage,
    fetchImpl,
    maxEntries: rawMaxEntries,
    maxBytes: rawMaxBytes,
    maxAgeMs: rawMaxAgeMs,
    now: nowOption,
  } = options;

  const origin = normalizeOrigin(options.origin);
  const mediaUrl = resolveSameOriginRecordingUrl(src, origin);
  const userScope = recordingUserKey(userId);
  const cacheName = recordingCacheName(userScope);
  const cacheKey = buildRecordingCacheKey({
    origin,
    userId: userScope,
    callId,
    recordingVersion,
    recordingChecksum,
    recordingId,
    src: mediaUrl,
  });
  const metaKey = buildCacheMetaKey(origin, userScope);
  const maxEntries = positiveNumber(
    rawMaxEntries,
    DEFAULT_MAX_RECORDING_CACHE_ENTRIES,
    { integer: true }
  );
  const maxBytes = positiveNumber(rawMaxBytes, DEFAULT_MAX_RECORDING_CACHE_BYTES);
  const maxAgeMs = positiveNumber(rawMaxAgeMs, DEFAULT_RECORDING_CACHE_MAX_AGE_MS);
  const dedupeKey = `${cacheName}|${cacheKey}`;

  const existingInflight = inFlightLoads.get(dedupeKey);
  if (existingInflight) return existingInflight;

  const loadPromise = (async () => {
    const nowMs = readNow(nowOption);
    const versionText = String(recordingVersion || recordingChecksum || '').trim();
    const startedEpoch = cacheEpoch;
    const storage = resolveCacheStorage(cacheStorage);
    let cache = null;
    if (storage) {
      try {
        cache = await storage.open(cacheName);
      } catch {
        cache = null;
      }
    }

    if (cache) {
      let storedResponse = null;
      try {
        storedResponse = await cache.match(cacheKey);
      } catch {
        cache = null;
      }
      if (cache && storedResponse) {
        const meta = await readCacheMeta(cache, metaKey);
        const metaEntry = meta.entries?.[cacheKey];
        const lastUsed = Number(
          metaEntry ? metaEntry.lastUsed : storedResponse.headers?.get?.(CACHED_AT_HEADER)
        );
        if (Number.isFinite(lastUsed) && nowMs - lastUsed > maxAgeMs) {
          await removePersistentEntry(cache, cacheName, metaKey, cacheKey);
          storedResponse = null;
        } else {
          const cachedAudio = await readCachedAudioResponse(storedResponse);
          if (cachedAudio) {
            try {
              await updatePersistentMeta({
                cache,
                cacheName,
                metaKey,
                cacheKey,
                callId,
                version: versionText,
                size: cachedAudio.blob.size,
                contentType: cachedAudio.contentType,
                nowMs,
                maxEntries,
                maxBytes,
                maxAgeMs,
              });
            } catch {
              /* metadata refresh is best-effort */
            }
            return {
              blob: cachedAudio.blob,
              contentType: cachedAudio.contentType,
              fromCache: true,
              cacheKey,
              cacheName,
              source: 'cache-storage',
            };
          }
          await removePersistentEntry(cache, cacheName, metaKey, cacheKey);
        }
      }
    }

    const memoryMap = getMemoryMap(cacheName);
    const memoryHit = memoryMap.get(cacheKey);
    if (memoryHit) {
      if (nowMs - memoryHit.lastUsed > maxAgeMs) {
        memoryMap.delete(cacheKey);
      } else {
        memoryHit.lastUsed = nowMs;
        pruneMemoryMap(memoryMap, {
          maxEntries,
          maxBytes,
          maxAgeMs,
          nowMs,
          keepKey: cacheKey,
        });
        return {
          blob: memoryHit.blob,
          contentType: memoryHit.contentType,
          fromCache: true,
          cacheKey,
          cacheName,
          source: 'memory',
        };
      }
    }

    const fetchFn = resolveFetch(fetchImpl);
    if (!fetchFn) {
      throw new Error('Recording download is unavailable in this environment.');
    }

    let response;
    try {
      response = await fetchFn(mediaUrl, {
        method: 'GET',
        credentials: 'same-origin',
        headers: {
          Accept: 'audio/*,video/*,application/octet-stream;q=0.9,*/*;q=0.1',
        },
        redirect: 'follow',
        cache: 'no-store',
      });
    } catch (error) {
      throw new Error(`Recording download failed: ${error?.message || 'network error'}`);
    }

    if (!response) {
      throw new Error('Recording download failed.');
    }
    if (response.status === 401 || response.status === 403) {
      await clearAllRecordingCaches({ cacheStorage: storage });
      throw new Error('Recording access was denied.');
    }
    if (response.status !== 200) {
      throw new Error(`Recording download failed (HTTP ${response.status}).`);
    }
    if (response.url) {
      try {
        const finalUrl = new URL(response.url);
        if (
          (finalUrl.protocol === 'http:' || finalUrl.protocol === 'https:') &&
          finalUrl.origin !== origin
        ) {
          throw new Error('Recording URL redirected off the CRM origin.');
        }
      } catch (error) {
        if (error?.message?.includes('off the CRM origin')) throw error;
      }
    }
    const contentTypeHeader = response.headers?.get?.('content-type') || '';
    if (!isPlayableRecordingContentType(contentTypeHeader)) {
      throw new Error('Recording response is not playable audio.');
    }
    let blob;
    try {
      blob = await response.blob();
    } catch {
      throw new Error('Recording download could not be read.');
    }
    if (!blob || !(blob.size > 0)) {
      throw new Error('Recording file is empty.');
    }
    const contentType =
      contentTypeHeader.split(';')[0].trim().toLowerCase() ||
      blob.type ||
      'audio/mpeg';

    let storedPersistently = false;
    const epochUnchanged = cacheEpoch === startedEpoch;
    if (cache && epochUnchanged && blob.size <= maxBytes) {
      try {
        await cache.put(cacheKey, buildCachedResponse(blob, contentType, nowMs));
        await updatePersistentMeta({
          cache,
          cacheName,
          metaKey,
          cacheKey,
          callId,
          version: versionText,
          size: blob.size,
          contentType,
          nowMs,
          maxEntries,
          maxBytes,
          maxAgeMs,
        });
        storedPersistently = true;
      } catch {
        storedPersistently = false;
      }
    }

    if (!storedPersistently && epochUnchanged && blob.size <= maxBytes) {
      const map = getMemoryMap(cacheName);
      map.set(cacheKey, {
        blob,
        contentType,
        size: blob.size,
        lastUsed: nowMs,
        callId: callId === null || callId === undefined ? '' : String(callId),
        version: versionText,
      });
      pruneMemoryMap(map, {
        maxEntries,
        maxBytes,
        maxAgeMs,
        nowMs,
        keepKey: cacheKey,
      });
    }

    return {
      blob,
      contentType,
      fromCache: false,
      cacheKey,
      cacheName,
      source: storedPersistently ? 'network' : 'network-memory',
    };
  })();

  inFlightLoads.set(dedupeKey, loadPromise);
  try {
    return await loadPromise;
  } finally {
    if (inFlightLoads.get(dedupeKey) === loadPromise) {
      inFlightLoads.delete(dedupeKey);
    }
  }
};

export const clearAllRecordingCaches = async (options = {}) => {
  cacheEpoch += 1;
  inFlightLoads.clear();
  memoryCaches.clear();
  const storage = resolveCacheStorage(options.cacheStorage);
  if (!storage) return;
  try {
    const names = await storage.keys();
    await Promise.all(
      (names || [])
        .filter((name) => String(name).startsWith(RECORDING_CACHE_PREFIX))
        .map((name) => Promise.resolve(storage.delete(name)).catch(() => {}))
    );
  } catch {
    /* Cache Storage unavailable; memory cache already cleared */
  }
};

export const clearRecordingCacheForUser = async (userOrId, options = {}) => {
  cacheEpoch += 1;
  inFlightLoads.clear();
  const cacheName = recordingCacheName(userOrId);
  memoryCaches.delete(cacheName);
  const storage = resolveCacheStorage(options.cacheStorage);
  if (!storage) return;
  try {
    await storage.delete(cacheName);
  } catch {
    /* ignore */
  }
};

export const clearRecordingCachesExceptUser = async (userOrId, options = {}) => {
  cacheEpoch += 1;
  inFlightLoads.clear();
  const keepName = recordingCacheName(userOrId);
  for (const cacheName of [...memoryCaches.keys()]) {
    if (cacheName !== keepName) memoryCaches.delete(cacheName);
  }
  const storage = resolveCacheStorage(options.cacheStorage);
  if (!storage) return;
  try {
    const names = await storage.keys();
    await Promise.all(
      (names || [])
        .filter(
          (name) =>
            String(name).startsWith(RECORDING_CACHE_PREFIX) && String(name) !== keepName
        )
        .map((name) => Promise.resolve(storage.delete(name)).catch(() => {}))
    );
  } catch {
    /* ignore */
  }
};
