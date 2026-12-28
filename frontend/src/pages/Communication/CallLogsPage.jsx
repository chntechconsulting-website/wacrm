import React, { useState, useEffect, useRef } from 'react';
import { Link, useLocation } from 'react-router-dom';
import API from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import IVRCallModal from '../../components/IVR/IVRCallModal';
import CallAISummaryModal from '../../components/IVR/CallAISummaryModal';
import CallNotesModal from '../../components/Followups/CallNotesModal';
import CallFollowupModal from '../../components/Followups/CallFollowupModal';
import CallFollowupsModal from '../../components/Followups/CallFollowupsModal';
import { 
  PhoneCall, 
  PhoneIncoming, 
  PhoneOutgoing, 
  Search, 
  Clock, 
  CheckCircle2, 
  AlertCircle,
  CalendarClock,
  MessageSquare,
  X,
  RefreshCw,
  Sparkles,
  Radio,
  Copy,
  Check,
  ChevronLeft,
  ChevronRight,
  Play,
  Pause,
  Database,
  UploadCloud,
  Volume2,
  Smartphone,
  Cloud
} from 'lucide-react';
import { formatLocalDateTime, formatDateDDMMYYYY } from '../../utils/dateUtils';
import { formatPhoneDisplay } from '../../utils/phoneDisplay.js';
import { isUsableDuration, probeAudioDuration, rewindAfterProbe } from '../../utils/audioUtils';
import { loadRecordingAudio, recordingUserKey } from '../../utils/recordingCache';
import {
  RECORDING_STATES,
  normalizeRecordingState,
  shouldContinueFastPolling,
  shouldPollCallLogs,
} from '../../utils/recordingState';
import {
  getDooctiReadiness,
  isDooctiCallable,
  openMobileDial,
  subscribeDialRegistry
} from '../../utils/dialHandlerRegistry';
import PingoEmptyState from '../../components/Common/PingoEmptyState';
import { startCrmCall } from '../../utils/callActions';
import './CallLogsPage.css';

// Only one call recording may play at a time. Every player listens for this
// event and pauses itself when a different row starts playing.
const RECORDING_PLAY_EVENT = 'wacrm:call-recording-play';

const normalizeRecordingSrc = (src) => {
  const value = String(src || '').trim();
  if (!value) return '';
  if (value.startsWith('//')) return `${window.location.protocol}${value}`;
  if (value.startsWith('/')) return `${window.location.origin}${value}`;
  return value;
};

const AudioRecordingPlayer = ({
  src,
  logId,
  recordingId,
  recordingVersion,
  recordingChecksum,
  userId,
  recordingDuration = 0,
  fallbackDuration = 0,
}) => {
  const [isPlaying, setIsPlaying] = useState(false);
  const [audioDuration, setAudioDuration] = useState(0);
  const [currentTime, setCurrentTime] = useState(0);
  const [audioObjectUrl, setAudioObjectUrl] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [isFailed, setIsFailed] = useState(false);

  const audioRef = useRef(null);
  const objectUrlRef = useRef('');
  const loadAttemptRef = useRef(0);
  const shouldAutoPlayRef = useRef(false);
  const probedDurationRef = useRef(false);
  const probePendingRef = useRef(false);
  const normalizedSrc = normalizeRecordingSrc(src);
  const stableSrcPath = normalizedSrc ? normalizedSrc.split('?')[0] : '';
  const recordingIdentity = [
    logId ?? '',
    recordingVersion || recordingChecksum || recordingId || stableSrcPath,
  ].join('|');

  const revokeObjectUrl = () => {
    if (!objectUrlRef.current) return;
    try {
      URL.revokeObjectURL(objectUrlRef.current);
    } catch {
      /* ignore */
    }
    objectUrlRef.current = '';
  };

  // Reset all audio state when this recording's stable identity/version
  // changes. A new recording must never inherit the previous file's object URL,
  // duration or cursor, while signed-token query rotation must not reset it.
  useEffect(() => {
    loadAttemptRef.current += 1;
    const element = audioRef.current;
    if (element) {
      try {
        element.pause();
      } catch {
        /* ignore */
      }
      try {
        element.currentTime = 0;
      } catch {
        /* ignore */
      }
      if (element.dataset) delete element.dataset.durationProbe;
    }
    revokeObjectUrl();

    setIsPlaying(false);
    setCurrentTime(0);
    setAudioDuration(0);
    setAudioObjectUrl('');
    setIsLoading(false);
    setIsFailed(false);
    shouldAutoPlayRef.current = false;
    probedDurationRef.current = false;
    probePendingRef.current = false;

    return () => {
      loadAttemptRef.current += 1;
      const el = audioRef.current;
      if (el) {
        try {
          el.pause();
        } catch {
          /* ignore */
        }
      }
      revokeObjectUrl();
    };
  }, [recordingIdentity]);

  // Pause when another row starts playing its own recording.
  useEffect(() => {
    const handleOtherPlay = (event) => {
      const element = audioRef.current;
      if (!element || event.detail?.audio === element) return;
      try {
        element.pause();
      } catch {
        /* ignore */
      }
      setIsPlaying(false);
    };
    window.addEventListener(RECORDING_PLAY_EVENT, handleOtherPlay);
    return () => window.removeEventListener(RECORDING_PLAY_EVENT, handleOtherPlay);
  }, []);

  const formatAudioTime = (seconds) => {
    if (!isUsableDuration(seconds)) return '0:00';
    const mins = Math.floor(seconds / 60);
    const secs = Math.floor(seconds % 60);
    return `${mins}:${secs < 10 ? '0' : ''}${secs}`;
  };

  const applyDuration = (dur) => {
    if (!isUsableDuration(dur)) return false;
    setAudioDuration(dur);
    setIsFailed(false);
    return true;
  };

  // Asterisk/Docti MP3s have no Xing header -> browsers report Infinity/NaN.
  // Force a scan to the end so the real duration is exposed (see audioUtils).
  const maybeProbeDuration = () => {
    const el = audioRef.current;
    if (!el || probedDurationRef.current) return;
    probedDurationRef.current = true;
    probePendingRef.current = true;
    probeAudioDuration(el);
  };

  // Once the probe finishes, rewind to the start and use the real duration.
  const finishProbeIfPossible = () => {
    const el = audioRef.current;
    if (!el || !probePendingRef.current) return false;
    if (!isUsableDuration(el.duration)) return false;
    probePendingRef.current = false;
    applyDuration(el.duration);
    try {
      el.currentTime = 0;
    } catch {
      /* ignore */
    }
    setCurrentTime(0);
    return true;
  };

  const handleLoadedMetadata = () => {
    if (!audioRef.current) return;
    if (!applyDuration(audioRef.current.duration)) {
      maybeProbeDuration();
    }
  };

  const handleDurationChange = () => {
    if (!audioRef.current) return;
    if (finishProbeIfPossible()) return;
    if (!applyDuration(audioRef.current.duration)) {
      maybeProbeDuration();
    }
  };

  const handleCanPlay = () => {
    if (!audioRef.current) return;
    setIsFailed(false);
    if (applyDuration(audioRef.current.duration)) {
      finishProbeIfPossible();
    } else {
      maybeProbeDuration();
    }
  };

  const handleError = () => {
    // Never leave a fake Play button active when the browser cannot decode or
    // load the fetched bytes.
    setIsPlaying(false);
    setIsLoading(false);
    setIsFailed(true);
    revokeObjectUrl();
    setAudioObjectUrl('');
  };

  const startPlayback = () => {
    const el = audioRef.current;
    if (!el) return;
    // If the duration probe left the cursor at the end, rewind first.
    rewindAfterProbe(el);
    // Cancel any in-flight probe so it cannot jump back to 0 mid-playback.
    probePendingRef.current = false;
    if (el.dataset) delete el.dataset.durationProbe;
    if (el.currentTime > 1e6) {
      try {
        el.currentTime = 0;
      } catch {
        /* ignore */
      }
    }
    // Tell every other row to pause before this recording starts.
    window.dispatchEvent(
      new CustomEvent(RECORDING_PLAY_EVENT, { detail: { audio: el, logId } })
    );
    let playPromise;
    try {
      playPromise = el.play();
    } catch (err) {
      console.warn('Audio playback error:', err);
      setIsPlaying(false);
      return;
    }
    if (playPromise && typeof playPromise.then === 'function') {
      playPromise
        .then(() => {
          setIsPlaying(true);
        })
        .catch((err) => {
          console.warn('Audio playback error:', err);
          setIsPlaying(false);
        });
    } else {
      setIsPlaying(true);
    }
  };

  // Once the fetched/cached blob URL has been committed to the audio element,
  // start playback for the user's click.
  useEffect(() => {
    if (!audioObjectUrl || !shouldAutoPlayRef.current) return;
    shouldAutoPlayRef.current = false;
    startPlayback();
  }, [audioObjectUrl]);

  const handlePlayClick = async () => {
    if (isLoading) return;
    const el = audioRef.current;

    if (isPlaying) {
      if (el) {
        try {
          el.pause();
        } catch {
          /* ignore */
        }
      }
      setIsPlaying(false);
      return;
    }

    if (audioObjectUrl) {
      startPlayback();
      return;
    }

    if (!normalizedSrc) {
      setIsFailed(true);
      return;
    }

    const attempt = ++loadAttemptRef.current;
    setIsLoading(true);
    setIsFailed(false);
    try {
      const loaded = await loadRecordingAudio({
        userId,
        callId: logId,
        src: normalizedSrc,
        recordingVersion: recordingVersion || undefined,
        recordingChecksum: recordingChecksum || undefined,
        recordingId,
      });
      if (attempt !== loadAttemptRef.current) return;
      const objectUrl = URL.createObjectURL(loaded.blob);
      revokeObjectUrl();
      objectUrlRef.current = objectUrl;
      shouldAutoPlayRef.current = true;
      setAudioObjectUrl(objectUrl);
      setIsLoading(false);
    } catch (err) {
      if (attempt !== loadAttemptRef.current) return;
      console.warn('Failed to load recording audio:', err);
      setIsLoading(false);
      setIsFailed(true);
    }
  };

  const handleTimeUpdate = () => {
    const el = audioRef.current;
    if (!el) return;
    // The duration probe temporarily seeks past the end; rewind as soon as the
    // browser finishes scanning and reports the real duration.
    rewindAfterProbe(el);
    if (finishProbeIfPossible()) return;
    setCurrentTime(el.currentTime);
  };

  const handleSeek = (e) => {
    const val = parseFloat(e.target.value);
    if (audioRef.current && audioObjectUrl && !isNaN(val)) {
      audioRef.current.currentTime = val;
      setCurrentTime(val);
    }
  };

  // Actual audio metadata always wins. The backend's recording duration is the
  // next-best value; the billed call duration is only a last-resort fallback
  // (ringing/connection time means the two are not expected to be identical).
  const callDuration = Number(fallbackDuration) || 0;
  const storedRecordingDuration = Number(recordingDuration) || 0;
  const effectiveDuration = isUsableDuration(audioDuration)
    ? audioDuration
    : (isUsableDuration(storedRecordingDuration)
      ? storedRecordingDuration
      : (isUsableDuration(callDuration) ? callDuration : 0));
  const durationTitle = `Call: ${formatAudioTime(callDuration)} · Recording: ${formatAudioTime(effectiveDuration)}`;

  if (!normalizedSrc || isFailed) {
    return <span className="no-recording-text">No recording available</span>;
  }

  return (
    <div className="audio-player-wrapper">
      <audio
        ref={audioRef}
        src={audioObjectUrl || undefined}
        data-call-id={logId}
        data-recording-id={recordingId || undefined}
        preload="none"
        onLoadedMetadata={handleLoadedMetadata}
        onDurationChange={handleDurationChange}
        onCanPlay={handleCanPlay}
        onTimeUpdate={handleTimeUpdate}
        onEnded={() => {
          setIsPlaying(false);
          setCurrentTime(0);
        }}
        onError={handleError}
      />

      {isLoading ? (
        <span
          className="recording-status-badge processing"
          title="Loading audio recording..."
        >
          <span className="recording-pulse-dot" />
          Loading Audio...
        </span>
      ) : (
        <div className="audio-recording-player">
          <button
            type="button"
            className={`audio-play-btn ${isPlaying ? 'playing' : ''}`}
            onClick={handlePlayClick}
            title={isPlaying ? "Pause Recording" : "Play Recording"}
          >
            {isPlaying ? <Pause size={13} /> : <Play size={13} style={{ marginLeft: '1.5px' }} />}
          </button>

          <div className="audio-seek-wrapper">
            <input
              type="range"
              min="0"
              max={effectiveDuration || 100}
              step="0.1"
              value={Math.min(currentTime, effectiveDuration || 100)}
              onChange={handleSeek}
              disabled={!audioObjectUrl}
              className="audio-seek-slider"
              style={{
                background: `linear-gradient(to right, #2563eb ${effectiveDuration > 0 ? Math.min(100, Math.max(0, (currentTime / effectiveDuration) * 100)) : 0}%, #e2e8f0 ${effectiveDuration > 0 ? Math.min(100, Math.max(0, (currentTime / effectiveDuration) * 100)) : 0}%)`
              }}
            />
          </div>

          <span className="audio-duration-text" title={durationTitle}>
            {formatAudioTime(currentTime)} / {formatAudioTime(effectiveDuration)}
          </span>
        </div>
      )}
    </div>
  );
};

const formatDuration = (sec) => {
  if (!sec || sec <= 0) return '0s';
  const mins = Math.floor(sec / 60);
  const remainingSec = sec % 60;
  if (mins === 0) return `${remainingSec}s`;
  return `${mins}m ${remainingSec}s`;
};

const getInitials = (name) => {
  if (!name) return 'LD';
  const parts = name.trim().split(' ').filter(Boolean);
  if (parts.length >= 2) {
    return `${parts[0][0]}${parts[1][0]}`.toUpperCase();
  }
  return name.slice(0, 2).toUpperCase();
};

const getAvatarColor = (name) => {
  const colors = [
    'linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%)',
    'linear-gradient(135deg, #0284c7 0%, #0369a1 100%)',
    'linear-gradient(135deg, #059669 0%, #047857 100%)',
    'linear-gradient(135deg, #7c3aed 0%, #6d28d9 100%)',
    'linear-gradient(135deg, #d97706 0%, #b45309 100%)',
    'linear-gradient(135deg, #e11d48 0%, #be123c 100%)'
  ];
  if (!name) return colors[0];
  let hash = 0;
  for (let i = 0; i < name.length; i++) {
    hash = name.charCodeAt(i) + ((hash << 5) - hash);
  }
  const index = Math.abs(hash) % colors.length;
  return colors[index];
};

const getStatusBadge = (status) => {
  const st = (status || '').toUpperCase();
  switch (st) {
    case 'COMPLETED':
    case 'CONNECTED':
    case 'ANSWERED':
      return (
        <span className="status-pill completed">
          <span className="status-dot-indicator" />
          COMPLETED
        </span>
      );
    case 'RINGING':
    case 'INITIATING':
    case 'INITIATED':
      return (
        <span className="status-pill ringing">
          <span className="status-dot-indicator" />
          RINGING
        </span>
      );
    case 'NO_ANSWER':
    case 'NO ANSWER':
    case 'NOT_ANSWERED':
    case 'NOT ANSWERED':
      return (
        <span className="status-pill no-answer">
          <span className="status-dot-indicator" />
          NO ANSWER
        </span>
      );
    case 'MISSED':
    case 'ABANDON':
    case 'ABANDONED':
    case 'BUSY':
    case 'FAILED':
      return (
        <span className="status-pill failed">
          <span className="status-dot-indicator" />
          {st === 'ABANDON' || st === 'ABANDONED' ? 'MISSED' : st}
        </span>
      );
    default:
      return (
        <span className="status-pill" style={{ background: '#f1f5f9', color: '#475569' }}>
          <span className="status-dot-indicator" />
          {st || 'UNKNOWN'}
        </span>
      );
  }
};

const CallLogsPage = () => {
  const { user } = useAuth();
  const location = useLocation();
  const queryParams = new URLSearchParams(location.search);
  const initialStatusFromUrl = queryParams.get('status') || queryParams.get('call_status') || '';
  const initialEmployeeFromUrl = queryParams.get('employee_id') || '';
  const initialDepartmentFromUrl = queryParams.get('department') || '';

  const [callLogs, setCallLogs] = useState([]);
  const [employees, setEmployees] = useState([]);
  const [employeesLoaded, setEmployeesLoaded] = useState(false);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [syncingRecordings, setSyncingRecordings] = useState(false);
  const [syncNotice, setSyncNotice] = useState(null);
  const [copiedId, setCopiedId] = useState(null);
  const fileInputRef = useRef(null);
  
  // Filters & Pagination
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState(initialStatusFromUrl);
  const [directionFilter, setDirectionFilter] = useState('');
  const [employeeFilter, setEmployeeFilter] = useState(initialEmployeeFromUrl);
  const [departmentFilter, setDepartmentFilter] = useState(initialDepartmentFromUrl);
  const [providerFilter, setProviderFilter] = useState('');
  const [startDateFilter, setStartDateFilter] = useState('');
  const [endDateFilter, setEndDateFilter] = useState('');
  const [currentPage, setCurrentPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [totalRecords, setTotalRecords] = useState(0);
  const [metrics, setMetrics] = useState(null);
  
  // Click-To-Call Modal
  const [showCallModal, setShowCallModal] = useState(false);
  const [selectedCallTarget, setSelectedCallTarget] = useState(null);
  // Calling method routing: DooCTI is only used when the signed-in user has a
  // mapped WebRTC extension + DID; everyone else gets the Mobile SIM dialer.
  const [dooctiReadiness, setDooctiReadinessState] = useState(() => getDooctiReadiness());
  const mobileSimOnlyCalling = dooctiReadiness.status === 'unavailable';
  useEffect(
    () => subscribeDialRegistry(() => setDooctiReadinessState(getDooctiReadiness())),
    []
  );

  // AI Call Summary Modal
  const [selectedCallLog, setSelectedCallLog] = useState(null);
  const [showAIModal, setShowAIModal] = useState(false);

  // Call Notes & Follow-up Modals
  const [notesCallLog, setNotesCallLog] = useState(null);
  const [followupCallLog, setFollowupCallLog] = useState(null);
  const [followupsCallLog, setFollowupsCallLog] = useState(null);

  const normalizedRole = String(user?.role || '').trim().toUpperCase();
  const normalizedDepartment = String(user?.department || '').trim().toUpperCase();
  const isSupportRole = normalizedRole.startsWith('SUPPORT');
  // Sales Manager / Sales Lead (including legacy Sales-department MANAGER)
  // receive their full hierarchy branch from GET /employees. Do not mirror
  // that traversal client-side: it would drop indirect reports under Leads.
  const isSalesHierarchyRole = (
    ['SALES_MANAGER', 'SALES_LEAD'].includes(normalizedRole) &&
    (!normalizedDepartment || normalizedDepartment === 'SALES')
  ) || (
    normalizedRole === 'MANAGER' &&
    !isSupportRole &&
    (!normalizedDepartment || normalizedDepartment === 'SALES')
  );
  const fallbackCallScope = normalizedRole === 'ADMIN'
    ? 'company'
    : (['MANAGER', 'SUPPORT_MANAGER', 'SALES_MANAGER', 'SALES_LEAD'].includes(normalizedRole) ? 'team' : 'own');
  const callScope = user?.permissions?.calls?.view_scope || fallbackCallScope;
  const canFilterEmployees = normalizedRole === 'ADMIN' || callScope === 'company' || callScope === 'team' || ['MANAGER', 'SUPPORT_MANAGER', 'SALES_MANAGER', 'SALES_LEAD'].includes(normalizedRole);
  // BD calls are isolated from the default call-log scope. Only admins with an
  // explicit BD grant may opt into that department through the bd_only scope.
  const canViewBdCalls = normalizedRole === 'ADMIN' && Boolean(user?.bd_access);

  const visibleEmployees = React.useMemo(() => {
    const seen = new Set();
    const deduped = [];
    for (const emp of employees || []) {
      if (!emp || emp.id === null || emp.id === undefined) continue;
      const key = String(emp.id);
      if (seen.has(key)) continue;
      seen.add(key);
      deduped.push(emp);
    }

    if (normalizedRole === 'ADMIN' || callScope === 'company' || isSalesHierarchyRole) {
      return deduped;
    }
    if (callScope === 'team' || ['MANAGER', 'SUPPORT_MANAGER'].includes(normalizedRole)) {
      return deduped.filter(emp => emp.manager_id === user?.employee_id || emp.id === user?.employee_id);
    }
    return [];
  }, [employees, user, callScope, normalizedRole, isSalesHierarchyRole]);

  const fetchEmployees = async () => {
    try {
      const res = await API.get('/employees/?status_filter=ACTIVE');
      setEmployees(Array.isArray(res.data) ? res.data : []);
      setEmployeesLoaded(true);
    } catch (e) {
      console.error('Failed to load employees for filter:', e);
    }
  };

  const fastPollTimerRef = useRef(null);
  const fastPollStartedAtRef = useRef(0);
  const latestCallLogsRequestIdRef = useRef(0);
  const callLogsInFlightCountRef = useRef(0);
  const isCallLogsInitialMount = useRef(true);
  const callLogsFiltersRef = useRef({});
  const callLogsRef = useRef([]);

  // Always keep polling refs synced with latest state so intervals make
  // decisions from the current rows without re-creating timers.
  callLogsRef.current = callLogs;
  callLogsFiltersRef.current = {
    statusFilter,
    directionFilter,
    employeeFilter,
    departmentFilter,
    providerFilter,
    startDateFilter,
    endDateFilter,
    search,
    currentPage,
    pageSize
  };

  const fetchCallLogs = async (silent = false) => {
    // Never stack background polls on top of each other. A slow /ivr/calls
    // request used to be superseded every 4s, so its response was always
    // discarded and the new call log never appeared until a manual refresh.
    if (silent && callLogsInFlightCountRef.current > 0) {
      return null;
    }
    callLogsInFlightCountRef.current += 1;
    const reqId = ++latestCallLogsRequestIdRef.current;
    try {
      if (!silent) setLoading(true);
      const cur = callLogsFiltersRef.current || {};
      const params = {
        page: cur.currentPage || 1,
        limit: cur.pageSize || 25,
        _t: Date.now()
      };
      if (cur.statusFilter) params.call_status = cur.statusFilter;
      if (cur.directionFilter) params.direction = cur.directionFilter;
      if (cur.employeeFilter) params.employee_id = cur.employeeFilter;
      if (cur.departmentFilter === 'BUSINESS_DEVELOPMENT') {
        // The generic department filter rejects BD; use the explicit scope.
        if (canViewBdCalls) params.bd_only = true;
      } else if (cur.departmentFilter) {
        params.department = cur.departmentFilter;
      }
      if (cur.providerFilter) params.provider = cur.providerFilter;
      if (cur.startDateFilter) params.start_date = cur.startDateFilter;
      if (cur.endDateFilter) params.end_date = cur.endDateFilter;
      if (cur.search && cur.search.trim()) params.search = cur.search.trim();
      
      const res = await API.get('/ivr/calls', { params });
      
      // Strict stale response guard against out-of-order background polling overwriting newer filter results
      if (reqId !== latestCallLogsRequestIdRef.current) {
        return [];
      }
      const items = res.data?.items || [];
      setCallLogs(items);
      setTotalRecords(res.data?.total ?? items.length);
      if (res.data?.metrics) {
        setMetrics(res.data.metrics);
      }
      return items;
    } catch (err) {
      if (reqId === latestCallLogsRequestIdRef.current) {
        console.error("Failed to load call logs:", err);
      }
      return [];
    } finally {
      callLogsInFlightCountRef.current = Math.max(0, callLogsInFlightCountRef.current - 1);
      if (reqId === latestCallLogsRequestIdRef.current) {
        if (!silent) setLoading(false);
      }
    }
  };

  // Refresh & Fetch All Data without filters
  const handleFetchAllData = async () => {
    setLoading(true);
    setSearch('');
    setStatusFilter('');
    setDirectionFilter('');
    setEmployeeFilter('');
    setDepartmentFilter('');
    setProviderFilter('');
    setStartDateFilter('');
    setEndDateFilter('');
    setCurrentPage(1);
    fetchEmployees();
    try {
      const res = await API.get('/ivr/calls', {
        params: {
          page: 1,
          limit: pageSize,
          _t: Date.now()
        }
      });
      const items = res.data?.items || [];
      setCallLogs(items);
      setTotalRecords(res.data?.total ?? items.length);
      if (res.data?.metrics) setMetrics(res.data.metrics);
      setSyncNotice({ type: 'success', message: `Refreshed all call records (${res.data?.total || items.length} total).` });
      setTimeout(() => setSyncNotice(null), 4000);
    } catch (err) {
      console.error('Failed to fetch all calls:', err);
      setSyncNotice({ type: 'error', message: 'Failed to retrieve call logs from server.' });
      setTimeout(() => setSyncNotice(null), 4000);
    } finally {
      setLoading(false);
    }
  };

  // Scan and auto-link missing call recordings from DooCTI Oracle Cloud Object Storage
  const handleSyncRecordings = async () => {
    try {
      setSyncingRecordings(true);
      const res = await API.post('/ivr/sync-recordings?days=14');
      const syncedCount = res.data?.synced_count || 0;
      if (syncedCount > 0) {
        setSyncNotice({
          type: 'success',
          message: `Successfully found and linked ${syncedCount} missing call recording${syncedCount > 1 ? 's' : ''}!`
        });
        await fetchCallLogs(true);
      } else {
        setSyncNotice({
          type: 'success',
          message: 'All completed call recordings are fully synchronized.'
        });
      }
      setTimeout(() => setSyncNotice(null), 5000);
    } catch (err) {
      console.error('Failed to sync recordings:', err);
      setSyncNotice({
        type: 'error',
        message: 'Could not sync recordings: ' + (err.response?.data?.detail || err.message)
      });
      setTimeout(() => setSyncNotice(null), 5000);
    } finally {
      setSyncingRecordings(false);
    }
  };

  // Import / Synchronize CDR dump data
  const handleFileUpload = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = async (evt) => {
      try {
        setSyncing(true);
        const text = evt.target.result;
        let records = [];

        if (file.name.endsWith('.json')) {
          const parsed = JSON.parse(text);
          records = Array.isArray(parsed) ? parsed : (parsed.calls || parsed.data || [parsed]);
        } else {
          // Parse CSV / TSV text
          const lines = text.split(/\r?\n/).filter(line => line.trim().length > 0);
          if (lines.length > 1) {
            const headers = lines[0].split(/[\t,]/).map(h => h.trim().toLowerCase().replace(/[^a-z0-9_]/g, ''));
            for (let i = 1; i < lines.length; i++) {
              const parts = lines[i].split(/[\t,]/).map(p => p.trim().replace(/^["']|["']$/g, ''));
              const obj = {};
              headers.forEach((h, idx) => {
                obj[h] = parts[idx] || '';
              });
              // Normalize common CDR column names
              const mapped = {
                uniqueid: obj.uniqueid || obj.callid || obj.id || `cdr_import_${Date.now()}_${i}`,
                phone_number: obj.phone_number || obj.number || obj.customer_number || obj.destination || obj.caller || obj.callee || '',
                caller: obj.caller || obj.from || '',
                callee: obj.callee || obj.to || '',
                station: obj.station || obj.extension || obj.agent_extension || '',
                agent: obj.agent || obj.employee || obj.agent_name || '',
                status: obj.status || obj.call_status || obj.disposition || 'COMPLETED',
                direction: (obj.direction || obj.call_direction || '').toUpperCase() || 'INBOUND',
                duration: parseInt(obj.duration || obj.billsec || obj.talk_time || 0, 10),
                start_time: obj.start_time || obj.started_at || obj.datetime || '',
                recording_url: obj.recording_url || obj.recording || ''
              };
              if (mapped.phone_number || mapped.caller || mapped.callee) {
                records.push(mapped);
              }
            }
          }
        }

        if (records.length === 0) {
          setSyncNotice({ type: 'error', message: 'No valid CDR records found in uploaded file.' });
          setTimeout(() => setSyncNotice(null), 4000);
          return;
        }

        // Post to /ivr/sync-cdr
        const res = await API.post('/ivr/sync-cdr', { calls: records });
        setSyncNotice({
          type: 'success',
          message: `Successfully synchronized ${res.data?.synced_count || records.length} CDR records!`
        });
        setTimeout(() => setSyncNotice(null), 5000);
        fetchCallLogs(false);
      } catch (err) {
        console.error('Failed to import CDR dump:', err);
        setSyncNotice({ type: 'error', message: `Import error: ${err.response?.data?.detail || err.message}` });
        setTimeout(() => setSyncNotice(null), 5000);
      } finally {
        setSyncing(false);
        if (fileInputRef.current) fileInputRef.current.value = '';
      }
    };
    reader.readAsText(file);
  };

  const stopFastPolling = () => {
    if (fastPollTimerRef.current) {
      clearInterval(fastPollTimerRef.current);
      fastPollTimerRef.current = null;
    }
  };

  const startFastPolling = () => {
    stopFastPolling();
    fastPollStartedAtRef.current = Date.now();

    // Immediately fetch once using active filters from ref
    fetchCallLogs(true);

    fastPollTimerRef.current = setInterval(async () => {
      const logs = await fetchCallLogs(true);

      // Request skipped because another fetch is still in flight - keep polling.
      if (!logs) return;

      // Keep the fast poll alive for a short minimum window so a call row that
      // has not been created yet gets picked up, then stop as soon as every
      // recent call/recording is resolved (bounded to three minutes).
      const elapsedMs = Date.now() - fastPollStartedAtRef.current;
      if (!shouldContinueFastPolling({ logs, elapsedMs })) {
        stopFastPolling();
      }
    }, 2000);
  };

  useEffect(() => {
    fetchEmployees();

    // Refresh the employee filter roster on focus, tab return, and
    // periodically so assignment/reassignment changes show up without a
    // full page reload.
    const refreshEmployees = () => fetchEmployees();
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') refreshEmployees();
    };
    window.addEventListener('focus', refreshEmployees);
    document.addEventListener('visibilitychange', handleVisibilityChange);
    const employeesTimer = setInterval(refreshEmployees, 60000);
    return () => {
      window.removeEventListener('focus', refreshEmployees);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      clearInterval(employeesTimer);
    };
  }, [user?.id]);

  // If a selected employee is reassigned out of the visible hierarchy or
  // deactivated, drop the stale selection instead of requesting an
  // unauthorized employee.
  useEffect(() => {
    if (!employeesLoaded || !canFilterEmployees || !employeeFilter) return;
    const stillVisible = visibleEmployees.some(emp => String(emp.id) === String(employeeFilter));
    if (!stillVisible) {
      setEmployeeFilter('');
      setCurrentPage(1);
    }
  }, [employeesLoaded, canFilterEmployees, visibleEmployees, employeeFilter]);

  // Sync filters if URL search params change
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const urlStatus = params.get('status') || params.get('call_status');
    const urlEmp = params.get('employee_id');
    const urlDept = params.get('department');
    if (urlStatus !== null && urlStatus !== '') setStatusFilter(urlStatus);
    if (urlEmp !== null && urlEmp !== '') setEmployeeFilter(urlEmp);
    if (urlDept !== null && urlDept !== '') setDepartmentFilter(urlDept);
    isCallLogsInitialMount.current = false;
  }, [location.search]);

  useEffect(() => {
    fetchCallLogs(false);

    // Instant real-time refresh when a call disconnects or completes
    const handleCallCompleted = (event) => {
      console.log('⚡ [CallLogsPage] Call completed event received. Starting 2-second fast poll for recording:', event.detail);
      startFastPolling();
    };

    window.addEventListener('crm-call-completed', handleCallCompleted);
    window.addEventListener('crm-doocti-call-logged', handleCallCompleted);

    // Background fallback poll every 4 seconds, but only while there is an
    // active call or a recent call whose recording is still pending/processing.
    // Verified Ready/Failed/Unavailable rows never trigger polling.
    const timer = setInterval(() => {
      // Fast polling already refreshes every 2s right after a call ends.
      if (fastPollTimerRef.current) return;
      if (!shouldPollCallLogs(callLogsRef.current)) return;
      fetchCallLogs(true);
    }, 4000);

    return () => {
      window.removeEventListener('crm-call-completed', handleCallCompleted);
      window.removeEventListener('crm-doocti-call-logged', handleCallCompleted);
      if (fastPollTimerRef.current) clearInterval(fastPollTimerRef.current);
      fastPollTimerRef.current = null;
      clearInterval(timer);
    };
  }, [statusFilter, directionFilter, employeeFilter, departmentFilter, providerFilter, startDateFilter, endDateFilter, search, currentPage, pageSize, user?.bd_access]);

  const handleInitiateNewCall = () => {
    if (isDooctiCallable() && window.expandDoocti) {
      window.expandDoocti();
      return;
    }
    if (openMobileDial()) {
      return;
    }
    if (window.crmDial) {
      window.crmDial();
      return;
    }
    setSelectedCallTarget({
      name: 'Direct Call Target',
      phone: '+919876543210'
    });
    setShowCallModal(true);
  };

  const handleCallBackTarget = (log) => {
    const phone = log.poc_phone || log.customer_phone || log.to_number || log.from_number;
    const displayName = log.lead_name
      ? (log.poc_name ? `${log.lead_name} — ${log.poc_name}` : log.lead_name)
      : (log.poc_name || 'Lead #' + (log.lead_id || ''));
    const contactPayload = {
      id: log.lead_id,
      lead_id: log.lead_id,
      name: displayName,
      phone: phone,
      customer_poc_id: log.customer_poc_id || null,
      entity_type: 'Leads'
    };
    if (startCrmCall(phone, contactPayload)) {
      return;
    }
    setSelectedCallTarget({
      id: log.lead_id,
      name: displayName,
      phone: phone
    });
    setShowCallModal(true);
  };

  const handleCopyText = (text, id) => {
    if (!text) return;
    navigator.clipboard?.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 1800);
  };

  // Metrics Calculations (authoritative across all matching records from server)
  const totalCalls = metrics?.total_calls ?? (totalRecords || callLogs.length);
  const connectedCalls = metrics?.connected_calls ?? callLogs.filter(c => ['COMPLETED', 'CONNECTED', 'ANSWERED'].includes((c.call_status || '').toUpperCase())).length;
  const missedCalls = metrics?.missed_calls ?? callLogs.filter(c => ['MISSED', 'BUSY', 'FAILED', 'NO_ANSWER', 'NO ANSWER'].includes((c.call_status || '').toUpperCase())).length;
  const totalSecs = metrics?.total_duration_seconds ?? callLogs.reduce((acc, c) => acc + (c.duration_seconds || 0), 0);
  const connectRate = metrics?.connect_rate ?? (totalCalls > 0 ? Math.round((connectedCalls / totalCalls) * 100) : 0);
  const avgDuration = metrics?.avg_duration_seconds ?? (connectedCalls > 0 ? Math.round(totalSecs / connectedCalls) : 0);

  return (
    <div className="call-logs-container">
      {/* -------------------------------------------------------------
          Page Header
      -------------------------------------------------------------- */}
      <div className="call-logs-header">
        <div>
          <div className="call-logs-breadcrumbs">
            <Link to="/dashboard">Dashboard</Link>
            <span>/</span>
            <span>Communication</span>
            <span>/</span>
            <span style={{ color: '#0f172a', fontWeight: 600 }}>Call Logs</span>
          </div>

          <div className="call-logs-title-area">
            <h1 className="call-logs-title">Telephony & Call Intelligence</h1>
            <div className="live-bridge-badge">
              <span className="live-bridge-dot" />
              <span>Doocti Live Bridge Active</span>
            </div>
          </div>

          <p className="call-logs-subtitle">
            Unified telephony ledger tracking inbound & outbound conversations, Doocti PBX recordings, agent productivity, and automated call dispositions.
          </p>
        </div>

        <div className="call-logs-actions">
          {/* Hidden file input for CDR Dump sync */}
          <input 
            type="file" 
            ref={fileInputRef} 
            onChange={handleFileUpload} 
            accept=".csv,.json,.txt,.tsv" 
            style={{ display: 'none' }} 
          />

          <button 
            onClick={handleFetchAllData} 
            className="btn-refresh-logs btn-get-all" 
            title="Reset filters and fetch all telephony call data"
            disabled={loading || syncing}
          >
            <Database size={15} />
            <span>Get All Data</span>
          </button>

          <button 
            onClick={() => fileInputRef.current && fileInputRef.current.click()} 
            className="btn-refresh-logs" 
            title="Upload raw CDR dump file (CSV/JSON/TSV) to sync missing call logs"
            disabled={syncing}
          >
            <UploadCloud size={15} className={syncing ? 'spin' : ''} />
            <span>{syncing ? 'Syncing...' : 'Sync CDR Dump'}</span>
          </button>

          <button 
            onClick={handleSyncRecordings} 
            className="btn-refresh-logs" 
            title="Scan and auto-link missing call recordings from DooCTI cloud storage"
            disabled={loading || syncingRecordings}
            style={{ backgroundColor: '#f0fdf4', color: '#166534', borderColor: '#bbf7d0' }}
          >
            <Volume2 size={15} className={syncingRecordings ? 'spin' : ''} />
            <span>{syncingRecordings ? 'Finding...' : 'Sync Recordings'}</span>
          </button>

          <button 
            onClick={() => fetchCallLogs(false)} 
            className="btn-refresh-logs" 
            title="Refresh Call Logs from Server"
            disabled={loading || syncing}
          >
            <RefreshCw size={15} className={loading ? 'spin' : ''} />
            <span>Refresh</span>
          </button>

          <button 
            onClick={handleInitiateNewCall} 
            className="btn-primary-dial"
            title={
              dooctiReadiness.status === 'checking'
                ? 'Open dialer'
                : mobileSimOnlyCalling
                  ? 'Call via Mobile SIM'
                  : 'Open In-App Doocti Dialer'
            }
          >
            {mobileSimOnlyCalling ? <Smartphone size={16} /> : <PhoneCall size={16} />}
            <span>{mobileSimOnlyCalling ? 'Call via Mobile SIM' : 'Click-to-Call'}</span>
          </button>
        </div>
      </div>

      {syncNotice && (
        <div style={{
          marginBottom: '20px',
          padding: '12px 18px',
          borderRadius: '9px',
          background: syncNotice.type === 'success' ? '#f0fdf4' : '#fef2f2',
          border: `1px solid ${syncNotice.type === 'success' ? '#bbf7d0' : '#fecaca'}`,
          color: syncNotice.type === 'success' ? '#166534' : '#991b1b',
          display: 'flex',
          alignItems: 'center',
          gap: '10px',
          fontSize: '0.88rem',
          fontWeight: 600
        }}>
          {syncNotice.type === 'success' ? <CheckCircle2 size={18} color="#16a34a" /> : <AlertCircle size={18} color="#dc2626" />}
          <span>{syncNotice.message}</span>
        </div>
      )}

      {/* -------------------------------------------------------------
          Executive KPI Cards
      -------------------------------------------------------------- */}
      <div className="call-kpi-grid">
        {/* Card 1: Total Calls */}
        <div className="call-kpi-card kpi-blue">
          <div className="call-kpi-top">
            <span className="call-kpi-label">Total Calls Logged</span>
            <div className="call-kpi-icon-badge">
              <Radio size={18} />
            </div>
          </div>
          <div className="call-kpi-value">{totalCalls}</div>
          <div className="call-kpi-footer">
            <span className="call-kpi-pill neutral">All Channels</span>
            <span>Inbound & Outbound</span>
          </div>
        </div>

        {/* Card 2: Connected / Completed */}
        <div className="call-kpi-card kpi-green">
          <div className="call-kpi-top">
            <span className="call-kpi-label">Connected / Completed</span>
            <div className="call-kpi-icon-badge">
              <CheckCircle2 size={18} />
            </div>
          </div>
          <div className="call-kpi-value">{connectedCalls}</div>
          <div className="call-kpi-footer">
            <span className="call-kpi-pill positive">{connectRate}% Connect Rate</span>
            <span>Conversations held</span>
          </div>
        </div>

        {/* Card 3: Missed / No Answer */}
        <div 
          className={`call-kpi-card kpi-amber ${statusFilter === 'Missed' ? 'active-filter-card' : ''}`}
          onClick={() => setStatusFilter(prev => prev === 'Missed' ? '' : 'Missed')}
          style={{ cursor: 'pointer' }}
          title="Click to filter by Missed calls"
        >
          <div className="call-kpi-top">
            <span className="call-kpi-label">Missed / No Answer</span>
            <div className="call-kpi-icon-badge">
              <AlertCircle size={18} />
            </div>
          </div>
          <div className="call-kpi-value">{missedCalls}</div>
          <div className="call-kpi-footer">
            <span className="call-kpi-pill warning">{missedCalls > 0 ? `${missedCalls} Missed` : '0 Missed'}</span>
            <span>Requires follow-up outreach</span>
          </div>
        </div>

        {/* Card 4: Total Talk Time */}
        <div className="call-kpi-card kpi-indigo">
          <div className="call-kpi-top">
            <span className="call-kpi-label">Total Talk Time</span>
            <div className="call-kpi-icon-badge">
              <Clock size={18} />
            </div>
          </div>
          <div className="call-kpi-value">{formatDuration(totalSecs)}</div>
          <div className="call-kpi-footer">
            <span className="call-kpi-pill neutral">Avg: {formatDuration(avgDuration)}/call</span>
            <span>Across connected</span>
          </div>
        </div>
      </div>

      {/* -------------------------------------------------------------
          Filter & Search Toolbar
      -------------------------------------------------------------- */}
      <div className="call-toolbar">
        <div className="call-search-box">
          <Search size={16} className="call-search-icon" />
          <input 
            type="text" 
            placeholder="Search by customer phone, lead name, agent, or call ID..." 
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="call-search-input"
          />
          {search && (
            <button 
              type="button" 
              className="call-search-clear-btn"
              onClick={() => setSearch('')}
              title="Clear search"
            >
              <X size={14} />
            </button>
          )}
        </div>

        <div className="call-filters-group">
          {/* Admin Department Filter */}
          {user?.role === 'ADMIN' && (
            <div className="select-wrapper">
              <select
                value={departmentFilter}
                onChange={(e) => {
                  setDepartmentFilter(e.target.value);
                  setCurrentPage(1);
                }}
                className="call-select"
                title="Admin department filter"
              >
                <option value="">All Departments</option>
                <option value="SALES">Sales Department</option>
                <option value="SUPPORT">Support Department</option>
                {canViewBdCalls && (
                  <option value="BUSINESS_DEVELOPMENT">Business Development</option>
                )}
              </select>
            </div>
          )}

          {/* Call Date Range */}
          <div className="call-date-range" title="Filter calls by call date (IST)">
            <input
              type="date"
              aria-label="Call date from"
              className="call-date-input"
              value={startDateFilter}
              max={endDateFilter || undefined}
              onChange={(e) => {
                const value = e.target.value;
                setStartDateFilter(value);
                if (value && endDateFilter && value > endDateFilter) setEndDateFilter(value);
                setCurrentPage(1);
              }}
            />
            <span className="call-date-separator">to</span>
            <input
              type="date"
              aria-label="Call date to"
              className="call-date-input"
              value={endDateFilter}
              min={startDateFilter || undefined}
              onChange={(e) => {
                const value = e.target.value;
                setEndDateFilter(value);
                if (value && startDateFilter && value < startDateFilter) setStartDateFilter(value);
                setCurrentPage(1);
              }}
            />
          </div>

          {/* Direction Filter */}
          <div className="select-wrapper">
            <select 
              value={directionFilter} 
              onChange={(e) => setDirectionFilter(e.target.value)}
              className="call-select"
            >
              <option value="">All Directions</option>
              <option value="INBOUND">Inbound Calls</option>
              <option value="OUTBOUND">Outbound Calls</option>
            </select>
          </div>

          {/* Status Filter */}
          <div className="select-wrapper">
            <select 
              value={statusFilter} 
              onChange={(e) => setStatusFilter(e.target.value)}
              className="call-select"
            >
              <option value="">All Statuses</option>
              <option value="Completed">Completed</option>
              <option value="No_Answer">No Answer</option>
              <option value="Missed">Missed</option>
              <option value="Busy">Busy</option>
              <option value="Failed">Failed</option>
              <option value="Initiating">Initiating / Ringing</option>
            </select>
          </div>

          {/* Employee Filter */}
          {canFilterEmployees && visibleEmployees.length > 0 && (
            <div className="select-wrapper">
              <select 
                value={employeeFilter} 
                onChange={(e) => setEmployeeFilter(e.target.value)}
                className="call-select"
              >
                <option value="">{normalizedRole === 'ADMIN' ? 'All Employees' : 'All Team Members'}</option>
                {visibleEmployees.map(emp => (
                  <option key={emp.id} value={emp.id}>{emp.name} ({emp.phone || 'Ext ' + emp.id})</option>
                ))}
              </select>
            </div>
          )}

          {/* Provider Filter */}
          <div className="select-wrapper">
            <select 
              value={providerFilter} 
              onChange={(e) => setProviderFilter(e.target.value)}
              className="call-select"
            >
              <option value="">All Call Sources</option>
              <option value="DOOCTI">Doocti / WebRTC</option>
              <option value="MOBILE">Mobile SIM (Device Dialer)</option>
              <option value="Smartflo">Tata Smartflo</option>
              <option value="CloudShope">CloudShope</option>
              <option value="TWILIO">Twilio</option>
              <option value="EXOTEL">Exotel</option>
            </select>
          </div>

          {/* Clear Filters */}
          {(search || statusFilter || directionFilter || employeeFilter || departmentFilter || providerFilter || startDateFilter || endDateFilter) && (
            <button
              type="button"
              onClick={() => {
                setSearch('');
                setStatusFilter('');
                setDirectionFilter('');
                setEmployeeFilter('');
                setDepartmentFilter('');
                setProviderFilter('');
                setStartDateFilter('');
                setEndDateFilter('');
                setCurrentPage(1);
              }}
              className="btn-clear-filters"
              title="Reset all active filters"
            >
              <X size={14} /> Clear
            </button>
          )}
        </div>
      </div>

      {/* -------------------------------------------------------------
          Enterprise Call Logs Table
      -------------------------------------------------------------- */}
      <div className="call-table-card">
        <div className="call-table-responsive">
          <table className="enterprise-table">
            <thead>
              <tr>
                <th style={{ width: '110px' }}>Direction</th>
                <th style={{ width: '100px' }}>Source</th>
                <th style={{ minWidth: '220px' }}>Lead / Customer Phone</th>
                <th style={{ minWidth: '180px' }}>Agent & Extension</th>
                <th style={{ minWidth: '150px' }}>Timestamp</th>
                <th style={{ width: '90px' }}>Duration</th>
                <th style={{ width: '130px' }}>Call Status</th>
                <th style={{ width: '130px' }}>Product Category</th>
                <th style={{ width: '150px' }}>Notes & Follow-ups</th>
                <th style={{ minWidth: '220px' }}>Recording</th>
                <th style={{ width: '230px', textAlign: 'right' }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {loading && callLogs.length === 0 ? (
                <tr>
                  <td colSpan={11}>
                    <div className="table-empty-state">
                      <RefreshCw size={28} className="spin" style={{ margin: '0 auto', color: '#2563eb' }} />
                      <div className="table-empty-title">Loading IVR telephony logs...</div>
                      <div className="table-empty-desc">Fetching latest synchronized records from MySQL and Doocti PBX.</div>
                    </div>
                  </td>
                </tr>
              ) : callLogs.length === 0 ? (
                <tr>
                  <td colSpan={11} style={{ padding: '36px 16px', background: '#f8fafc' }}>
                    <PingoEmptyState
                      pose="inspect"
                      height={120}
                      title="No Call Logs Found"
                      description={(search || statusFilter || employeeFilter || departmentFilter || providerFilter || startDateFilter || endDateFilter) ? "No call records match your current telephony filters." : "No outbound or inbound calls have been logged yet."}
                      secondaryActionLabel={(search || statusFilter || employeeFilter || departmentFilter || providerFilter || startDateFilter || endDateFilter) ? "Clear Filters" : null}
                      onSecondaryAction={() => {
                        setSearch('');
                        setStatusFilter('');
                        setEmployeeFilter('');
                        setDepartmentFilter('');
                        setProviderFilter('');
                        setStartDateFilter('');
                        setEndDateFilter('');
                        setCurrentPage(1);
                      }}
                    />
                  </td>
                </tr>
              ) : (
                callLogs.map(log => {
                  const direction = String(log.call_direction || '').toUpperCase();
                  const isInbound = direction === 'INBOUND';
                  const isOutbound = direction === 'OUTBOUND';
                  const isExt = (num) => num && String(num).replace(/[^0-9]/g, '').length <= 5;
                  const rawCust = log.customer_phone || '';
                  const rawEmp = log.employee_phone || '';
                  const customerNum = (!isExt(rawCust) && rawCust) ? rawCust : (!isExt(log.to_number) && log.to_number) ? log.to_number : (!isExt(log.from_number) && log.from_number) ? log.from_number : (rawCust || log.to_number || log.from_number || '');
                  const agentExt = log.employee_extension || ((isExt(rawEmp) && rawEmp) ? rawEmp : (isExt(log.from_number) && log.from_number) ? log.from_number : (isExt(log.to_number) && log.to_number) ? log.to_number : '—');
                  const leadName = log.lead_name || (log.lead_id ? `Prospect #${log.lead_id}` : (customerNum ? 'Direct Caller' : 'Call'));
                  const targetPhone = customerNum || '—';
                  const targetPhoneDisplay = formatPhoneDisplay(customerNum, '—');
                  const providerName = (log.provider || 'DOOCTI').toUpperCase();
                  const callSource = String(
                    log.call_source ||
                      ((providerName.includes('MOBILE') ||
                        providerName.includes('DIRECT'))
                        ? 'MOBILE'
                        : 'DOOCTI')
                  ).toUpperCase();
                  const isMobileSource = callSource === 'MOBILE';
                  const notesCount = Number(log.notes_count) || 0;
                  const pendingFollowups = Number(log.pending_followup_count) || 0;
                  const totalFollowups = Number(log.followup_count) || 0;
                  const nextFollowupDate = log.next_followup_date
                    ? String(log.next_followup_date).slice(0, 10)
                    : null;
                  const todayIso = new Date(
                    new Date().getTime() - new Date().getTimezoneOffset() * 60000
                  )
                    .toISOString()
                    .slice(0, 10);
                  const nextFollowupOverdue = Boolean(
                    nextFollowupDate && nextFollowupDate < todayIso
                  );
                  const followupTooltip = pendingFollowups > 0
                    ? `Next ${log.next_followup_type || 'call'} follow-up: ${formatDateDDMMYYYY(nextFollowupDate)} ${
                        log.next_followup_time || ''
                      }`.trim()
                    : totalFollowups > 0
                      ? `${totalFollowups} follow-up${totalFollowups === 1 ? '' : 's'} recorded`
                      : 'Schedule a follow-up for this call';

                  return (
                    <tr key={log.id}>
                      {/* Direction */}
                      <td>
                        {isInbound ? (
                          <span className="direction-pill inbound">
                            <PhoneIncoming size={12} />
                            INBOUND
                          </span>
                        ) : isOutbound ? (
                          <span className="direction-pill outbound">
                            <PhoneOutgoing size={12} />
                            OUTBOUND
                          </span>
                        ) : (
                          <span className="direction-pill unknown">
                            <PhoneCall size={12} />
                            UNKNOWN
                          </span>
                        )}
                      </td>

                      {/* Call Source */}
                      <td>
                        <span
                          style={{
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: '5px',
                            padding: '3px 8px',
                            borderRadius: '12px',
                            fontSize: '0.72rem',
                            fontWeight: 800,
                            letterSpacing: '0.02em',
                            backgroundColor: isMobileSource ? '#ecfdf5' : '#eff6ff',
                            color: isMobileSource ? '#047857' : '#1d4ed8',
                            border: `1px solid ${isMobileSource ? '#a7f3d0' : '#bfdbfe'}`,
                          }}
                          title={
                            isMobileSource
                              ? 'Call placed or received on the employee mobile SIM'
                              : 'Call handled through DooCTI / WebRTC'
                          }
                        >
                          {isMobileSource ? <Smartphone size={11} /> : <Cloud size={11} />}
                          {callSource}
                        </span>
                      </td>

                      {/* Lead / Customer Phone */}
                      <td>
                        <div className="lead-cell">
                          <div 
                            className="lead-avatar" 
                            style={{ background: getAvatarColor(leadName) }}
                          >
                            {getInitials(leadName)}
                          </div>
                          <div>
                            <div className="lead-info-title">{leadName}</div>
                            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                              <span className="lead-phone-number">{targetPhoneDisplay}</span>
                              <button
                                type="button"
                                onClick={() => handleCopyText(targetPhone, `phone-${log.id}`)}
                                style={{ background: 'transparent', border: 'none', cursor: 'pointer', padding: 0, color: '#94a3b8' }}
                                title="Copy Phone Number"
                              >
                                {copiedId === `phone-${log.id}` ? (
                                  <Check size={11} color="#10b981" />
                                ) : (
                                  <Copy size={11} />
                                )}
                              </button>
                            </div>
                            {log.poc_name && (
                              <div
                                className="call-log-poc-line"
                                title={`POC linked to this call: ${log.poc_name}${log.poc_phone ? ` (${log.poc_phone})` : ''}`}
                              >
                                <span className="call-log-poc-tag">POC</span>
                                <span className="call-log-poc-name">{log.poc_name}</span>
                                {log.poc_phone && (
                                  <span className="call-log-poc-phone">· {formatPhoneDisplay(log.poc_phone)}</span>
                                )}
                                {log.poc_is_primary && (
                                  <span className="call-log-poc-primary">Primary</span>
                                )}
                              </div>
                            )}
                          </div>
                        </div>
                      </td>

                      {/* Agent & Extension */}
                      <td>
                        <div className="agent-cell">
                          <div>
                            <div className="agent-name-text">
                              {log.employee_name || (agentExt !== '—' ? `Extension ${agentExt}` : 'Unassigned')}
                            </div>
                            <span className="agent-ext-tag">
                              Ext: {agentExt}
                            </span>
                          </div>
                        </div>
                      </td>

                      {/* Timestamp */}
                      <td>
                        <div style={{ fontSize: '0.82rem', color: '#0f172a', fontWeight: 600 }}>
                          {formatLocalDateTime(log.started_at || log.created_at)}
                        </div>
                      </td>

                      {/* Duration */}
                      <td>
                        <div style={{ fontWeight: 700, color: (log.duration_seconds || 0) > 0 ? '#0f172a' : '#94a3b8' }}>
                          {formatDuration(log.duration_seconds)}
                        </div>
                      </td>

                      {/* Status */}
                      <td>
                        {getStatusBadge(log.call_status)}
                      </td>

                      {/* Product Category */}
                      <td>
                        {(() => {
                          const cat = (log.product_category || 'UNCLASSIFIED').toUpperCase();
                          const isBio = cat === 'BIOMETRIC';
                          const isWahrms = cat === 'WAHRMS';
                          const bg = isBio ? '#eff6ff' : isWahrms ? '#f0fdf4' : '#f1f5f9';
                          const color = isBio ? '#1d4ed8' : isWahrms ? '#15803d' : '#64748b';
                          const border = isBio ? '#bfdbfe' : isWahrms ? '#bbf7d0' : '#cbd5e1';
                          return (
                            <span style={{
                              display: 'inline-block',
                              padding: '3px 8px',
                              borderRadius: '12px',
                              fontSize: '0.74rem',
                              fontWeight: 700,
                              backgroundColor: bg,
                              color: color,
                              border: '1px solid ' + border
                            }}>
                              {cat}
                            </span>
                          );
                        })()}
                      </td>

                      {/* Notes & Follow-up indicators */}
                      <td>
                        <div className="call-ix-cell">
                          <div className="call-ix-row">
                            <button
                              type="button"
                              className={`call-ix-chip ${notesCount > 0 ? 'has-notes' : 'is-empty'}`}
                              onClick={() => setNotesCallLog(log)}
                              title={
                                log.latest_note
                                  ? `Latest note: ${log.latest_note}`
                                  : 'Add a note to this call'
                              }
                            >
                              <MessageSquare size={12} />
                              {notesCount > 0 ? notesCount : 'Add'}
                            </button>
                            <button
                              type="button"
                              className={`call-ix-chip ${
                                pendingFollowups > 0
                                  ? nextFollowupOverdue
                                    ? 'overdue'
                                    : 'has-followup'
                                  : totalFollowups > 0
                                    ? 'has-followup'
                                    : 'is-empty'
                              }`}
                              onClick={() => setFollowupsCallLog(log)}
                              title={followupTooltip}
                            >
                              <CalendarClock size={12} />
                              {pendingFollowups > 0
                                ? pendingFollowups
                                : totalFollowups > 0
                                  ? totalFollowups
                                  : 'Add'}
                            </button>
                          </div>
                          {nextFollowupDate && (
                            <span
                              className={`call-ix-next ${nextFollowupOverdue ? 'overdue' : ''}`}
                              title={followupTooltip}
                            >
                              <CalendarClock size={10} />
                              {nextFollowupOverdue ? 'Overdue · ' : ''}
                              {formatDateDDMMYYYY(nextFollowupDate)}
                            </span>
                          )}
                        </div>
                      </td>

                      {/* Audio Recording */}
                      <td>
                        {(() => {
                          const recordingState = normalizeRecordingState(log);
                          const recStatus = String(log.recording_status || '').toUpperCase();
                          const recDetail = String(log.recording_status_detail || '').trim();
                          const recordingVersion =
                            log.recording_version || log.recording_checksum || log.recording_id || '';

                          if (recordingState === RECORDING_STATES.READY && log.recording_url) {
                            return (
                              <AudioRecordingPlayer
                                key={`${log.id}:${recordingVersion}`}
                                src={log.recording_url}
                                logId={log.id}
                                recordingId={log.recording_id}
                                recordingVersion={log.recording_version}
                                recordingChecksum={log.recording_checksum}
                                userId={recordingUserKey(user)}
                                recordingDuration={log.recording_duration_seconds}
                                fallbackDuration={log.duration_seconds}
                              />
                            );
                          }
                          if (
                            recordingState === RECORDING_STATES.PENDING ||
                            recordingState === RECORDING_STATES.PROCESSING
                          ) {
                            const isProcessingState = recordingState === RECORDING_STATES.PROCESSING;
                            return (
                              <div className="recording-status-cell">
                                <span
                                  className="recording-status-badge processing"
                                  title={
                                    recDetail ||
                                    (isProcessingState
                                      ? 'Recording is being processed and synchronized.'
                                      : 'Waiting for the device/OEM recording to be imported and synced.')
                                  }
                                >
                                  <span className="recording-pulse-dot" />
                                  {isProcessingState ? 'Processing' : 'Pending Sync'}
                                </span>
                                {recDetail && (
                                  <span className="recording-status-detail" title={recDetail}>{recDetail}</span>
                                )}
                              </div>
                            );
                          }
                          if (recordingState === RECORDING_STATES.FAILED) {
                            const isVerificationFailed = recStatus === 'VERIFICATION_FAILED';
                            return (
                              <div className="recording-status-cell">
                                <span
                                  className={`recording-status-badge ${isVerificationFailed ? 'verification' : 'failed'}`}
                                  title={
                                    recDetail ||
                                    (isVerificationFailed
                                      ? 'The imported file did not match this call and was not attached.'
                                      : 'The recording upload failed. Retry from the mobile app.')
                                  }
                                >
                                  {isVerificationFailed ? 'Verification Failed' : 'Upload Failed'}
                                </span>
                                {recDetail && (
                                  <span className="recording-status-detail" title={recDetail}>{recDetail}</span>
                                )}
                              </div>
                            );
                          }
                          return (
                            <div className="recording-status-cell">
                              <span className="no-recording-text" title={recDetail || 'No recording is available for this call.'}>Recording Unavailable</span>
                              {recDetail && (
                                <span className="recording-status-detail" title={recDetail}>{recDetail}</span>
                              )}
                            </div>
                          );
                        })()}
                      </td>

                      {/* Actions */}
                      <td style={{ textAlign: 'right' }}>
                        <div className="action-buttons-group">
                          <button
                            type="button"
                            onClick={() => setNotesCallLog(log)}
                            className="btn-table-action btn-table-notes"
                            title="Add or view notes for this call"
                          >
                            <MessageSquare size={12} />
                            <span>Notes</span>
                          </button>

                          <button
                            type="button"
                            onClick={() => setFollowupCallLog(log)}
                            className="btn-table-action btn-table-followup"
                            title="Schedule a follow-up from this call"
                          >
                            <CalendarClock size={12} />
                            <span>Follow-up</span>
                          </button>

                          <button
                            type="button"
                            onClick={() => {
                              setSelectedCallLog(log);
                              setShowAIModal(true);
                            }}
                            className="btn-table-action btn-table-ai"
                            title="Generate or view AI Transcript & Discussion Summary"
                          >
                            <Sparkles size={12} />
                            <span>AI Review</span>
                          </button>

                          <button 
                            type="button"
                            onClick={() => handleCallBackTarget(log)} 
                            className="btn-table-action btn-table-call"
                            title="Call this contact back"
                          >
                            <PhoneCall size={12} />
                            <span>Call Back</span>
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {/* Enterprise Pagination Toolbar */}
        <div className="call-logs-pagination">
          <div className="pagination-count-summary">
            Showing <span className="highlight-text">{callLogs.length > 0 ? (currentPage - 1) * pageSize + 1 : 0}</span> to <span className="highlight-text">{Math.min(currentPage * pageSize, totalRecords)}</span> of <span className="highlight-text">{totalRecords}</span> calls
          </div>

          <div className="pagination-actions-group">
            <div className="pagination-page-size-wrap">
              <span className="page-size-label">Rows per page:</span>
              <select
                value={pageSize}
                onChange={(e) => {
                  setPageSize(Number(e.target.value));
                  setCurrentPage(1);
                }}
                className="pagination-select"
              >
                <option value={20}>20</option>
                <option value={50}>50</option>
                <option value={100}>100</option>
                <option value={250}>250</option>
              </select>
            </div>

            <div className="pagination-nav-buttons">
              <button
                type="button"
                className="btn-pagination-nav"
                disabled={currentPage <= 1 || loading}
                onClick={() => setCurrentPage(prev => Math.max(1, prev - 1))}
                title="Previous Page"
              >
                <ChevronLeft size={16} />
                <span>Prev</span>
              </button>

              <div className="pagination-page-indicator">
                Page <strong>{currentPage}</strong> of <strong>{Math.max(1, Math.ceil(totalRecords / pageSize))}</strong>
              </div>

              <button
                type="button"
                className="btn-pagination-nav"
                disabled={currentPage >= Math.ceil(totalRecords / pageSize) || loading}
                onClick={() => setCurrentPage(prev => prev + 1)}
                title="Next Page"
              >
                <span>Next</span>
                <ChevronRight size={16} />
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* -------------------------------------------------------------
          Modals
      -------------------------------------------------------------- */}
      <IVRCallModal 
        isOpen={showCallModal}
        lead={selectedCallTarget?.id ? { id: selectedCallTarget.id, name: selectedCallTarget.name, phone: selectedCallTarget.phone } : null}
        customerPhone={selectedCallTarget?.phone}
        onClose={() => setShowCallModal(false)}
        onCallComplete={() => fetchCallLogs(false)}
      />

      <CallAISummaryModal
        isOpen={showAIModal}
        onClose={() => setShowAIModal(false)}
        callLog={selectedCallLog}
        onSummaryGenerated={(updatedLog) => {
          setSelectedCallLog(updatedLog);
          setCallLogs(prev => prev.map(c => c.id === updatedLog.id ? updatedLog : c));
        }}
      />

      <CallNotesModal
        open={Boolean(notesCallLog)}
        call={notesCallLog}
        onClose={() => setNotesCallLog(null)}
        onSaved={() => fetchCallLogs(true)}
      />

      <CallFollowupModal
        open={Boolean(followupCallLog)}
        call={followupCallLog}
        lead={
          followupCallLog?.lead_id
            ? { id: followupCallLog.lead_id, name: followupCallLog.lead_name }
            : null
        }
        onClose={() => setFollowupCallLog(null)}
        onSaved={() => fetchCallLogs(true)}
      />

      <CallFollowupsModal
        open={Boolean(followupsCallLog)}
        call={followupsCallLog}
        onClose={() => setFollowupsCallLog(null)}
        onChanged={() => fetchCallLogs(true)}
      />
    </div>
  );
};

export default CallLogsPage;
