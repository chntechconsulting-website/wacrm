import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useNavigate } from 'react-router-dom';
import { AtSign, X } from 'lucide-react';
import API from '../services/api';
import { useAuth } from './AuthContext';
import { buildChatSocketUrl, initialsOf } from '../pages/InternalChat/chatUtils';
import './InternalChatToast.css';

const InternalChatContext = createContext(null);

export const useInternalChat = () => useContext(InternalChatContext);

const sortChannels = (items) =>
  [...items].sort((left, right) => {
    const leftTime = left.last_message_at || '';
    const rightTime = right.last_message_at || '';
    if (leftTime === rightTime) return Number(right.id) - Number(left.id);
    return rightTime.localeCompare(leftTime);
  });

const applyChannelUpdate = (items, channelId, updater) =>
  sortChannels(
    items.map((channel) =>
      Number(channel.id) === Number(channelId) ? updater(channel) : channel
    )
  );

export const InternalChatProvider = ({ children }) => {
  const { user } = useAuth();
  const navigate = useNavigate();
  const userId = user?.id;
  const userRole = String(user?.role || '').toUpperCase();

  const [employee, setEmployee] = useState(null);
  const [channels, setChannels] = useState([]);
  const [contacts, setContacts] = useState([]);
  const [notifications, setNotifications] = useState([]);
  const [onlineIds, setOnlineIds] = useState(() => new Set());
  const [typing, setTyping] = useState({});
  const [eligible, setEligible] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [socketState, setSocketState] = useState('idle');
  const [toasts, setToasts] = useState([]);

  const mountedRef = useRef(true);
  const socketRef = useRef(null);
  const activeChannelRef = useRef(null);
  const channelsRef = useRef([]);
  const employeeRef = useRef(null);
  const typingTimersRef = useRef(new Map());
  const toastTimersRef = useRef(new Map());
  const toastSequenceRef = useRef(0);
  const overviewRequestRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    channelsRef.current = channels;
  }, [channels]);

  useEffect(() => {
    employeeRef.current = employee;
  }, [employee]);

  const fetchOverview = useCallback(
    async ({ showLoading = false } = {}) => {
      if (!userId || userRole === 'META_REVIEWER') {
        setLoading(false);
        setEligible(false);
        return null;
      }
      const requestId = overviewRequestRef.current + 1;
      overviewRequestRef.current = requestId;
      if (showLoading) setLoading(true);
      try {
        const response = await API.get('/internal-chat/overview', { skipCache: true });
        if (!mountedRef.current || overviewRequestRef.current !== requestId) return null;
        const data = response.data || {};
        setEmployee(data.employee || null);
        setChannels(sortChannels(Array.isArray(data.channels) ? data.channels : []));
        setContacts(Array.isArray(data.contacts) ? data.contacts : []);
        setNotifications(Array.isArray(data.notifications) ? data.notifications : []);
        setOnlineIds(new Set((data.online_employee_ids || []).map(Number)));
        setEligible(true);
        setError('');
        return data;
      } catch (err) {
        if (!mountedRef.current || overviewRequestRef.current !== requestId) return null;
        if (err?.response?.status === 403) {
          setEligible(false);
          setEmployee(null);
          setChannels([]);
          setContacts([]);
          setNotifications([]);
          setError('');
          return null;
        }
        if (err?.response?.status !== 401) {
          setError(
            err?.response?.data?.detail ||
              'Could not load Internal Chat. Check your connection and try again.'
          );
        }
        return null;
      } finally {
        if (mountedRef.current && overviewRequestRef.current === requestId) {
          setLoading(false);
        }
      }
    },
    [userId, userRole]
  );

  useEffect(() => {
    fetchOverview({ showLoading: true });
  }, [fetchOverview]);

  const dismissToast = useCallback((toastKey) => {
    const timer = toastTimersRef.current.get(toastKey);
    if (timer) {
      clearTimeout(timer);
      toastTimersRef.current.delete(toastKey);
    }
    setToasts((previous) => previous.filter((toast) => toast.key !== toastKey));
  }, []);

  const pushToast = useCallback(
    (toast) => {
      toastSequenceRef.current += 1;
      const key = toast.key || `chat-toast-${toastSequenceRef.current}`;
      setToasts((previous) => {
        const filtered = previous.filter(
          (item) =>
            !(
              item.channel_id === toast.channel_id &&
              item.message_id === toast.message_id
            )
        );
        return [...filtered, { ...toast, key }].slice(-3);
      });
      const timer = setTimeout(() => dismissToast(key), 7000);
      toastTimersRef.current.set(key, timer);
    },
    [dismissToast]
  );

  const markNotificationLocallyRead = useCallback((notificationId) => {
    setNotifications((previous) =>
      previous.map((notification) =>
        Number(notification.id) === Number(notificationId)
          ? { ...notification, is_read: true }
          : notification
      )
    );
  }, []);

  const markNotificationRead = useCallback(
    async (notificationId) => {
      if (!notificationId) return;
      markNotificationLocallyRead(notificationId);
      try {
        await API.post(`/internal-chat/notifications/${notificationId}/read`);
      } catch {
        // The unread dot is cosmetic; authorization is enforced by the API.
      }
    },
    [markNotificationLocallyRead]
  );

  const markAllNotificationsRead = useCallback(async () => {
    setNotifications((previous) =>
      previous.map((notification) => ({ ...notification, is_read: true }))
    );
    try {
      await API.post('/internal-chat/notifications/read-all');
    } catch {
      // Reloading the page restores the authoritative state.
    }
  }, []);

  const handleSocketEvent = useCallback(
    (data) => {
      if (!data || !data.type) return;

      if (typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('internal-chat:event', { detail: data }));
      }

      if (data.type === 'connected') {
        setOnlineIds(new Set((data.online_employee_ids || []).map(Number)));
        return;
      }

      if (data.type === 'presence') {
        const employeeId = Number(data.employee_id);
        if (!employeeId) return;
        setOnlineIds((previous) => {
          const next = new Set(previous);
          if (data.online) next.add(employeeId);
          else next.delete(employeeId);
          return next;
        });
        return;
      }

      if (data.type === 'channel_added' && data.channel) {
        setChannels((previous) => {
          if (previous.some((channel) => Number(channel.id) === Number(data.channel.id))) {
            return applyChannelUpdate(previous, data.channel.id, () => data.channel);
          }
          return sortChannels([...previous, data.channel]);
        });
        return;
      }

      if (data.type === 'message' && data.message) {
        const channelId = Number(data.channel_id || data.message.channel_id);
        const message = data.message;
        const isActive =
          Number(activeChannelRef.current) === channelId &&
          document.visibilityState === 'visible';
        const isMine = Boolean(message.is_mine);
        setChannels((previous) =>
          applyChannelUpdate(previous, channelId, (channel) => ({
            ...channel,
            last_message: {
              id: message.id,
              body: message.body || '',
              sender_name: message.sender?.name || 'System',
              created_at: message.created_at,
              has_attachment: Boolean(message.attachments?.length),
            },
            last_message_at: message.created_at || channel.last_message_at,
            pinned_count: message.is_pinned
              ? Number(channel.pinned_count || 0) + 1
              : channel.pinned_count,
            unread_count:
              isMine || isActive ? 0 : Number(channel.unread_count || 0) + 1,
          }))
        );
        return;
      }

      if (data.type === 'message_updated' && data.message) {
        const channelId = Number(data.channel_id || data.message.channel_id);
        setChannels((previous) =>
          applyChannelUpdate(previous, channelId, (channel) => {
            if (Number(channel.last_message?.id) !== Number(data.message.id)) return channel;
            return {
              ...channel,
              last_message: {
                ...channel.last_message,
                body: data.message.body || '',
                sender_name: data.message.sender?.name || 'System',
              },
            };
          })
        );
        return;
      }

      if (data.type === 'message_deleted') {
        const channelId = Number(data.channel_id);
        setChannels((previous) =>
          applyChannelUpdate(previous, channelId, (channel) => {
            if (Number(channel.last_message?.id) !== Number(data.message_id)) return channel;
            return {
              ...channel,
              last_message: {
                ...channel.last_message,
                body: '',
                has_attachment: false,
              },
            };
          })
        );
        return;
      }

      if (data.type === 'pin_updated') {
        const channelId = Number(data.channel_id);
        setChannels((previous) =>
          applyChannelUpdate(previous, channelId, (channel) => ({
            ...channel,
            pinned_count: Number(data.pinned_count) || 0,
          }))
        );
        return;
      }

      if (data.type === 'read_updated') {
        const channelId = Number(data.channel_id);
        if (Number(data.employee_id) === Number(employeeRef.current?.id)) {
          setChannels((previous) =>
            applyChannelUpdate(previous, channelId, (channel) => ({
              ...channel,
              unread_count: 0,
              last_read_message_id: Math.max(
                Number(channel.last_read_message_id || 0),
                Number(data.last_read_message_id || 0)
              ),
            }))
          );
        }
        return;
      }

      if (data.type === 'typing') {
        const channelId = Number(data.channel_id);
        const employeeId = Number(data.employee_id);
        if (!channelId || !employeeId) return;
        const timerKey = `${channelId}:${employeeId}`;
        const existingTimer = typingTimersRef.current.get(timerKey);
        if (existingTimer) {
          clearTimeout(existingTimer);
          typingTimersRef.current.delete(timerKey);
        }
        setTyping((previous) => {
          const channelTyping = { ...(previous[channelId] || {}) };
          if (data.is_typing) {
            channelTyping[employeeId] = {
              employee_id: employeeId,
              name: data.employee_name || 'Teammate',
              at: Date.now(),
            };
          } else {
            delete channelTyping[employeeId];
          }
          return { ...previous, [channelId]: channelTyping };
        });
        if (data.is_typing) {
          const timer = setTimeout(() => {
            typingTimersRef.current.delete(timerKey);
            setTyping((previous) => {
              const channelTyping = { ...(previous[channelId] || {}) };
              delete channelTyping[employeeId];
              return { ...previous, [channelId]: channelTyping };
            });
          }, 6000);
          typingTimersRef.current.set(timerKey, timer);
        }
        return;
      }

      if (data.type === 'notification' && data.notification) {
        const notification = data.notification;
        setNotifications((previous) => {
          if (previous.some((item) => Number(item.id) === Number(notification.id))) {
            return previous;
          }
          return [notification, ...previous].slice(0, 60);
        });

        const isActive =
          Number(activeChannelRef.current) === Number(notification.channel_id) &&
          document.visibilityState === 'visible';
        if (!isActive) {
          pushToast({
            key: `chat-notification-${notification.id}`,
            notification_id: notification.id,
            channel_id: notification.channel_id,
            message_id: notification.message_id,
            sender: notification.sender_name || 'Teammate',
            channel_name: notification.team_name || 'Team chat',
            preview: notification.preview || 'Sent a message',
            mention: String(notification.type || '').toUpperCase() === 'MENTION',
          });
        }
      }
    },
    [pushToast]
  );

  const handleSocketEventRef = useRef(handleSocketEvent);
  useEffect(() => {
    handleSocketEventRef.current = handleSocketEvent;
  }, [handleSocketEvent]);

  // One authenticated socket for the whole CRM session. The server resolves
  // recipients from the database, so the client never subscribes to a channel.
  useEffect(() => {
    if (!userId || userRole === 'META_REVIEWER') {
      return undefined;
    }
    if (eligible === false) return undefined;

    let disposed = false;
    let reconnectTimer = null;
    let heartbeatTimer = null;
    let attempt = 0;

    const clearHeartbeat = () => {
      if (heartbeatTimer) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      const delay = Math.min(30000, 1500 * Math.pow(1.6, attempt));
      attempt += 1;
      reconnectTimer = setTimeout(connect, delay);
    };

    function connect() {
      if (disposed) return;
      setSocketState((previous) => (previous === 'open' ? previous : 'connecting'));
      let socket;
      try {
        socket = new WebSocket(buildChatSocketUrl());
      } catch {
        setSocketState('closed');
        scheduleReconnect();
        return;
      }
      socketRef.current = socket;

      socket.onopen = () => {
        if (disposed) {
          socket.close();
          return;
        }
        attempt = 0;
        setSocketState('open');
        clearHeartbeat();
        heartbeatTimer = setInterval(() => {
          if (socket.readyState === WebSocket.OPEN) {
            try {
              socket.send(JSON.stringify({ type: 'ping' }));
            } catch {
              // The close handler owns reconnects.
            }
          }
        }, 25000);
      };

      socket.onmessage = (event) => {
        let payload;
        try {
          payload = JSON.parse(event.data);
        } catch {
          return;
        }
        if (!payload || payload.type === 'pong') return;
        handleSocketEventRef.current(payload);
      };

      socket.onerror = () => {
        // onclose performs the retry; logging socket errors adds noise.
      };

      socket.onclose = (event) => {
        clearHeartbeat();
        if (socketRef.current === socket) socketRef.current = null;
        setSocketState('closed');
        if (disposed) return;
        if (event.code === 1008) {
          // Not an authorised member (or session expired). The overview call
          // remains the source of truth for hiding the navigation entry.
          setEligible(false);
          return;
        }
        scheduleReconnect();
      };
    }

    connect();

    return () => {
      disposed = true;
      clearTimeout(reconnectTimer);
      clearHeartbeat();
      const socket = socketRef.current;
      socketRef.current = null;
      if (socket) {
        socket.onclose = null;
        try {
          socket.close(1000, 'page closed');
        } catch {
          // Ignore transport races during unmount.
        }
      }
      setSocketState('idle');
    };
  }, [userId, userRole, eligible]);

  useEffect(() => {
    const handleRefresh = () => fetchOverview({ showLoading: false });
    window.addEventListener('internal-chat:refresh', handleRefresh);
    return () => window.removeEventListener('internal-chat:refresh', handleRefresh);
  }, [fetchOverview]);

  useEffect(
    () => () => {
      typingTimersRef.current.forEach((timer) => clearTimeout(timer));
      typingTimersRef.current.clear();
      toastTimersRef.current.forEach((timer) => clearTimeout(timer));
      toastTimersRef.current.clear();
    },
    []
  );

  const setActiveChatChannel = useCallback((channelId) => {
    activeChannelRef.current = channelId ? Number(channelId) : null;
  }, []);

  const markChannelRead = useCallback(async (channelId, messageId) => {
    if (!channelId) return;
    setChannels((previous) =>
      applyChannelUpdate(previous, channelId, (channel) => ({
        ...channel,
        unread_count: 0,
        last_read_message_id: Math.max(
          Number(channel.last_read_message_id || 0),
          Number(messageId || 0)
        ),
      }))
    );
    try {
      await API.post(`/internal-chat/channels/${channelId}/read`, {
        message_id: messageId || null,
      });
    } catch {
      // A failed read receipt must never block messaging.
    }
  }, []);

  const muteChannel = useCallback(async (channelId, muted) => {
    const response = await API.patch(`/internal-chat/channels/${channelId}/mute`, {
      muted: Boolean(muted),
    });
    const updated = response.data?.channel;
    if (updated) {
      setChannels((previous) =>
        applyChannelUpdate(previous, channelId, (channel) => ({
          ...channel,
          is_muted: Boolean(updated.is_muted),
        }))
      );
    }
    return updated;
  }, []);

  const sendTyping = useCallback((channelId, isTyping) => {
    const socket = socketRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN || !channelId) return;
    try {
      socket.send(
        JSON.stringify({
          type: 'typing',
          channel_id: Number(channelId),
          is_typing: Boolean(isTyping),
        })
      );
    } catch {
      // Typing is best-effort.
    }
  }, []);

  const openChat = useCallback(
    (channelId, messageId) => {
      if (!channelId) return;
      const query = new URLSearchParams();
      query.set('channel', String(channelId));
      if (messageId) query.set('message', String(messageId));
      navigate(`/internal-chat?${query.toString()}`);
    },
    [navigate]
  );

  const handleToastOpen = useCallback(
    (toast) => {
      if (toast.notification_id) {
        markNotificationRead(toast.notification_id);
      }
      dismissToast(toast.key);
      openChat(toast.channel_id, toast.message_id);
    },
    [dismissToast, markNotificationRead, openChat]
  );

  const totalUnread = useMemo(
    () =>
      channels.reduce(
        (total, channel) => total + Number(channel.unread_count || 0),
        0
      ),
    [channels]
  );

  const notificationsUnread = useMemo(
    () => notifications.filter((notification) => !notification.is_read).length,
    [notifications]
  );

  const value = useMemo(
    () => ({
      employee,
      channels,
      contacts,
      notifications,
      notificationsUnread,
      onlineIds,
      typing,
      eligible,
      loading,
      error,
      socketState,
      totalUnread,
      refresh: fetchOverview,
      setActiveChatChannel,
      markChannelRead,
      muteChannel,
      sendTyping,
      markNotificationRead,
      markAllNotificationsRead,
      openChat,
    }),
    [
      employee,
      channels,
      contacts,
      notifications,
      notificationsUnread,
      onlineIds,
      typing,
      eligible,
      loading,
      error,
      socketState,
      totalUnread,
      fetchOverview,
      setActiveChatChannel,
      markChannelRead,
      muteChannel,
      sendTyping,
      markNotificationRead,
      markAllNotificationsRead,
      openChat,
    ]
  );

  return (
    <InternalChatContext.Provider value={value}>
      {children}
      {toasts.length > 0 && (
        <div className="ic-toast-stack" aria-live="polite" aria-atomic="false">
          {toasts.map((toast) => (
            <div
              key={toast.key}
              className={`ic-toast ${toast.mention ? 'is-mention' : ''}`}
              role="button"
              tabIndex={0}
              onClick={() => handleToastOpen(toast)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' || event.key === ' ') {
                  event.preventDefault();
                  handleToastOpen(toast);
                }
              }}
            >
              <span
                className="ic-toast-avatar"
                style={{
                  background: toast.mention
                    ? 'linear-gradient(135deg, #991b1b, #ef4444)'
                    : 'linear-gradient(135deg, #0f2a4d, #1d4ed8)',
                }}
              >
                {toast.mention ? <AtSign size={16} /> : initialsOf(toast.sender)}
              </span>
              <span className="ic-toast-content">
                <span className="ic-toast-head">
                  <strong>{toast.sender}</strong>
                  <span className="ic-toast-channel">{toast.channel_name}</span>
                  {toast.mention && <em>mentioned you</em>}
                </span>
                <span className="ic-toast-preview">{toast.preview}</span>
              </span>
              <button
                type="button"
                className="ic-toast-dismiss"
                aria-label="Dismiss notification"
                onClick={(event) => {
                  event.stopPropagation();
                  dismissToast(toast.key);
                }}
              >
                <X size={14} />
              </button>
            </div>
          ))}
        </div>
      )}
    </InternalChatContext.Provider>
  );
};
