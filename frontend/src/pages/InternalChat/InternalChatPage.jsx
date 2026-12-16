import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  AlertCircle,
  ArrowLeft,
  Bell,
  CheckCheck,
  File as FileIcon,
  Hash,
  Lock,
  MessageSquare,
  Paperclip,
  Pin,
  RefreshCw,
  Search,
  Send,
  Smile,
  Users,
  Volume2,
  VolumeX,
  X,
} from 'lucide-react';
import API from '../../services/api';
import { useInternalChat } from '../../context/InternalChatContext';
import ChatChannelList from './ChatChannelList';
import ChatMessageList from './ChatMessageList';
import ChatDetailsPanel from './ChatDetailsPanel';
import {
  avatarGradient,
  formatFileSize,
  initialsOf,
  mergeMessages,
  messagePreview,
} from './chatUtils';
import './InternalChat.css';

const EMOJIS = [
  '😀', '😄', '😊', '🙂', '😉', '😍', '🤩', '😎',
  '🤝', '👍', '👏', '🙌', '💪', '🙏', '👌', '✌️',
  '🔥', '✨', '🎉', '🚀', '💡', '✅', '⚡', '💯',
  '❤️', '🧡', '💛', '💚', '💙', '💜', '🖤', '🤍',
  '😢', '😅', '😂', '🤔', '😮', '😴', '🥳', '😇',
  '📌', '📎', '📝', '📊', '💰', '📞', '📅', '⏰',
];

const apiError = (err, fallback) =>
  err?.response?.data?.detail || err?.message || fallback;

const ThreadChannelAvatar = ({ channel, online }) => {
  if (!channel) return null;
  if (channel.type === 'DIRECT') {
    return (
      <span className="ic-avatar-wrap">
        <span
          className="ic-avatar"
          style={{ background: avatarGradient(channel.other_employee?.id || channel.id) }}
        >
          {initialsOf(channel.other_employee?.name || channel.name)}
        </span>
        <span className={`ic-presence-dot ${online ? 'is-online' : ''}`} />
      </span>
    );
  }
  return (
    <span className={`ic-thread-avatar ${channel.type === 'TEAM' ? 'is-team' : ''}`}>
      {channel.type === 'TEAM' ? <Users size={19} /> : <Hash size={19} />}
      <Lock size={9} />
    </span>
  );
};

const InternalChatPage = () => {
  const {
    employee,
    channels,
    contacts,
    notifications,
    notificationsUnread,
    onlineIds,
    typing,
    eligible,
    loading: overviewLoading,
    error: overviewError,
    socketState,
    refresh,
    setActiveChatChannel,
    markChannelRead,
    muteChannel,
    sendTyping,
    markNotificationRead,
    markAllNotificationsRead,
  } = useInternalChat();

  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const urlChannelId = Number(searchParams.get('channel') || 0) || null;
  const urlMessageId = Number(searchParams.get('message') || 0) || null;

  const [activeChannelId, setActiveChannelId] = useState(null);
  const [channelInfo, setChannelInfo] = useState(null);
  const [members, setMembers] = useState([]);
  const [messages, setMessages] = useState([]);
  const [pins, setPins] = useState([]);
  const [files, setFiles] = useState([]);
  const [hasMoreBefore, setHasMoreBefore] = useState(false);
  const [hasMoreAfter, setHasMoreAfter] = useState(false);
  const [threadLoading, setThreadLoading] = useState(false);
  const [threadError, setThreadError] = useState('');
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [highlightId, setHighlightId] = useState(null);

  const [draft, setDraft] = useState('');
  const [replyTo, setReplyTo] = useState(null);
  const [pendingAttachments, setPendingAttachments] = useState([]);
  const [uploading, setUploading] = useState(false);
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState('');
  const [actionError, setActionError] = useState('');
  const [emojiOpen, setEmojiOpen] = useState(false);
  const [mentionQuery, setMentionQuery] = useState(null);
  const [mentionStart, setMentionStart] = useState(0);
  const [mentionCaret, setMentionCaret] = useState(0);

  const [detailsOpen, setDetailsOpen] = useState(
    () => typeof window !== 'undefined' && window.innerWidth >= 1280
  );
  const [detailTab, setDetailTab] = useState('pins');
  const [channelListOpen, setChannelListOpen] = useState(
    () => typeof window !== 'undefined' && window.innerWidth <= 900
  );

  const [searchQuery, setSearchQuery] = useState('');
  const [searchScope, setSearchScope] = useState('channel');
  const [searchResults, setSearchResults] = useState([]);
  const [searching, setSearching] = useState(false);

  const scrollRef = useRef(null);
  const composerRef = useRef(null);
  const fileInputRef = useRef(null);
  const activeChannelIdRef = useRef(null);
  const employeeRef = useRef(null);
  const messagesRef = useRef([]);
  const loadedChannelRef = useRef(null);
  const autoSelectedRef = useRef(false);
  const readTimerRef = useRef(null);
  const pendingReadRef = useRef(0);
  const highlightTimerRef = useRef(null);
  const pinRefreshTimerRef = useRef(null);
  const typingSentAtRef = useRef(0);
  const typingStopTimerRef = useRef(null);

  useEffect(() => {
    employeeRef.current = employee;
  }, [employee]);

  useEffect(() => {
    messagesRef.current = messages;
  }, [messages]);

  useEffect(() => {
    activeChannelIdRef.current = activeChannelId;
    setActiveChatChannel(activeChannelId);
  }, [activeChannelId, setActiveChatChannel]);

  useEffect(
    () => () => {
      setActiveChatChannel(null);
    },
    [setActiveChatChannel]
  );

  useEffect(() => {
    refresh({ showLoading: false });
    // Only reload the overview when the page itself mounts; the provider owns
    // all later real-time updates.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (typeof window !== 'undefined' && window.innerWidth <= 900 && !activeChannelId) {
      setChannelListOpen(true);
    }
  }, [activeChannelId]);

  const openChannel = useCallback(
    (channelId, messageId = null) => {
      const numericId = Number(channelId);
      if (!numericId) return;
      setActiveChannelId(numericId);
      setSearchParams((previous) => {
        const next = new URLSearchParams(previous);
        next.set('channel', String(numericId));
        if (messageId) next.set('message', String(messageId));
        else next.delete('message');
        return next;
      });
      setChannelListOpen(false);
    },
    [setSearchParams]
  );

  // A toast, notification or direct link can change the URL while the chat
  // page is already mounted.
  useEffect(() => {
    if (!urlChannelId) return;
    if (!channels.some((channel) => Number(channel.id) === Number(urlChannelId))) {
      return;
    }
    if (Number(activeChannelId) !== Number(urlChannelId)) {
      setActiveChannelId(Number(urlChannelId));
    }
  }, [urlChannelId, channels, activeChannelId]);

  useEffect(() => {
    if (autoSelectedRef.current) return;
    if (urlChannelId || activeChannelId || channels.length === 0) return;
    if (typeof window !== 'undefined' && window.innerWidth < 960) return;
    autoSelectedRef.current = true;
    openChannel(channels[0].id);
  }, [channels, activeChannelId, urlChannelId, openChannel]);

  const loadPins = useCallback(async (channelId) => {
    if (!channelId) return;
    try {
      const response = await API.get(`/internal-chat/channels/${channelId}/pins`, {
        skipCache: true,
      });
      if (Number(activeChannelIdRef.current) === Number(channelId)) {
        setPins(response.data?.pins || []);
      }
    } catch {
      // Pins are a secondary panel; the access check still protects the API.
    }
  }, []);

  const loadFiles = useCallback(async (channelId) => {
    if (!channelId) return;
    try {
      const response = await API.get(`/internal-chat/channels/${channelId}/files`, {
        skipCache: true,
      });
      if (Number(activeChannelIdRef.current) === Number(channelId)) {
        setFiles(response.data?.files || []);
      }
    } catch {
      // Files panel stays empty if the optional request fails.
    }
  }, []);

  // Load the selected conversation. A ?message= deep link centers the thread
  // on that message instead of the latest page.
  useEffect(() => {
    if (!activeChannelId) return undefined;
    let cancelled = false;
    const channelId = Number(activeChannelId);
    const channelChanged = Number(loadedChannelRef.current) !== channelId;

    if (channelChanged) {
      loadedChannelRef.current = channelId;
      setChannelInfo(null);
      setMembers([]);
      setMessages([]);
      setPins([]);
      setFiles([]);
      setHasMoreBefore(false);
      setHasMoreAfter(false);
      setHighlightId(null);
      setThreadError('');
      setReplyTo(null);
      setDraft('');
      setPendingAttachments([]);
      setSendError('');
      setActionError('');
      setEmojiOpen(false);
      setMentionQuery(null);
      setSearchQuery('');
      setSearchResults([]);
    }

    setThreadLoading(true);
    setThreadError('');

    const run = async () => {
      // Only honor ?message= once the URL channel is the conversation being
      // loaded. A toast can change both params in one navigation while the
      // previous channel is still active, which would otherwise request the
      // target message id against the wrong channel.
      const requestedMessageId =
        Number(urlChannelId) === channelId ? urlMessageId : null;
      const messageParams = requestedMessageId
        ? { around_id: requestedMessageId, limit: 41 }
        : { limit: 40 };
      const results = await Promise.allSettled([
        API.get(`/internal-chat/channels/${channelId}`, { skipCache: true }),
        API.get(`/internal-chat/channels/${channelId}/messages`, {
          params: messageParams,
          skipCache: true,
        }),
        API.get(`/internal-chat/channels/${channelId}/pins`, { skipCache: true }),
        API.get(`/internal-chat/channels/${channelId}/files`, { skipCache: true }),
      ]);
      if (cancelled) return;

      const [detailResult, messagesResult, pinsResult, filesResult] = results;
      if (detailResult.status === 'rejected' || messagesResult.status === 'rejected') {
        const failure =
          detailResult.status === 'rejected' ? detailResult.reason : messagesResult.reason;
        setThreadError(
          apiError(
            failure,
            'You may no longer have access to this conversation.'
          )
        );
        setThreadLoading(false);
        if (failure?.response?.status === 403 || failure?.response?.status === 404) {
          window.dispatchEvent(new CustomEvent('internal-chat:refresh'));
        }
        return;
      }

      const detail = detailResult.value.data || {};
      const messageData = messagesResult.value.data || {};
      const fetched = Array.isArray(messageData.messages) ? messageData.messages : [];

      setChannelInfo(detail.channel || null);
      setMembers(Array.isArray(detail.members) ? detail.members : []);
      setMessages((previous) => {
        if (channelChanged) return mergeMessages(fetched, []);
        const loadedIds = new Set(fetched.map((message) => Number(message.id)));
        const extra = previous.filter(
          (message) =>
            Number(message.channel_id) === channelId &&
            !loadedIds.has(Number(message.id))
        );
        return mergeMessages(fetched, extra);
      });
      setHasMoreBefore(Boolean(messageData.has_more_before));
      setHasMoreAfter(Boolean(messageData.has_more_after));
      setPins(
        pinsResult.status === 'fulfilled' ? pinsResult.value.data?.pins || [] : []
      );
      setFiles(
        filesResult.status === 'fulfilled' ? filesResult.value.data?.files || [] : []
      );
      setThreadLoading(false);

      const latest = fetched[fetched.length - 1];
      if (latest) markChannelRead(channelId, latest.id);
      if (requestedMessageId) {
        setHighlightId(Number(requestedMessageId));
        if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current);
        highlightTimerRef.current = setTimeout(() => setHighlightId(null), 3200);
      }
    };

    run();
    return () => {
      cancelled = true;
    };
  }, [activeChannelId, urlChannelId, urlMessageId, reloadNonce, markChannelRead]);

  const scheduleRead = useCallback(
    (channelId, messageId) => {
      if (!channelId || !messageId) return;
      if (document.visibilityState !== 'visible') return;
      if (Number(activeChannelIdRef.current) !== Number(channelId)) return;
      pendingReadRef.current = Math.max(
        Number(pendingReadRef.current || 0),
        Number(messageId)
      );
      if (readTimerRef.current) clearTimeout(readTimerRef.current);
      readTimerRef.current = setTimeout(() => {
        const latestId = Number(pendingReadRef.current || 0);
        pendingReadRef.current = 0;
        if (latestId) markChannelRead(channelId, latestId);
      }, 350);
    },
    [markChannelRead]
  );

  const highlightMessage = useCallback((messageId) => {
    if (!messageId) return;
    setHighlightId(Number(messageId));
    if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current);
    highlightTimerRef.current = setTimeout(() => setHighlightId(null), 3200);
  }, []);

  // Real-time page updates. The global provider owns unread counts and toasts;
  // this listener applies events to the open thread.
  useEffect(() => {
    const handleEvent = (event) => {
      const data = event.detail;
      if (!data) return;
      const eventChannelId = Number(
        data.channel_id || data.message?.channel_id || 0
      );
      const activeId = Number(activeChannelIdRef.current || 0);

      if (data.type === 'message' && data.message) {
        if (eventChannelId !== activeId) return;
        setMessages((previous) => mergeMessages(previous, [data.message]));
        if (!data.message.is_mine) {
          scheduleRead(eventChannelId, data.message.id);
        }
        return;
      }

      if (data.type === 'message_updated' && data.message) {
        if (eventChannelId !== activeId) return;
        setMessages((previous) => mergeMessages(previous, [data.message]));
        return;
      }

      if (data.type === 'message_deleted') {
        if (eventChannelId !== activeId) return;
        const deletedId = Number(data.message_id);
        setMessages((previous) =>
          previous.map((message) =>
            Number(message.id) === deletedId
              ? { ...message, is_deleted: true, body: '', is_pinned: false }
              : message
          )
        );
        setPins((previous) =>
          previous.filter((pin) => Number(pin.id) !== deletedId)
        );
        setFiles((previous) =>
          previous.filter((file) => Number(file.message_id) !== deletedId)
        );
        return;
      }

      if (data.type === 'pin_updated') {
        if (eventChannelId !== activeId) return;
        const messageId = Number(data.message_id);
        setMessages((previous) =>
          previous.map((message) =>
            Number(message.id) === messageId
              ? {
                  ...message,
                  is_pinned: Boolean(data.pinned),
                  pinned_at: data.pinned_at || null,
                  pinned_by: data.pinned_by
                    ? { ...data.pinned_by, pinned_at: data.pinned_at || null }
                    : null,
                }
              : message
          )
        );
        if (!data.pinned) {
          setPins((previous) =>
            previous.filter((pin) => Number(pin.id) !== messageId)
          );
        }
        if (pinRefreshTimerRef.current) clearTimeout(pinRefreshTimerRef.current);
        pinRefreshTimerRef.current = setTimeout(() => {
          if (Number(activeChannelIdRef.current) === eventChannelId) {
            loadPins(eventChannelId);
          }
        }, 300);
        return;
      }

      if (data.type === 'read_updated') {
        if (eventChannelId !== activeId) return;
        const myEmployeeId = Number(employeeRef.current?.id || 0);
        const readerEmployeeId = Number(data.employee_id);
        if (!myEmployeeId || readerEmployeeId === myEmployeeId) return;
        const lastRead = Number(data.last_read_message_id || 0);
        setMessages((previous) =>
          previous.map((message) => {
            if (Number(message.sender?.id) !== myEmployeeId) return message;
            if (Number(message.id) > lastRead) return message;
            const readBy = Array.isArray(message.read_by) ? message.read_by : [];
            if (
              readBy.some(
                (reader) => Number(reader.employee_id) === readerEmployeeId
              )
            ) {
              return message;
            }
            const nextReadBy = [
              ...readBy,
              {
                employee_id: readerEmployeeId,
                name: data.employee_name,
                read_at: data.read_at,
              },
            ];
            return {
              ...message,
              read_by: nextReadBy,
              read_by_count: nextReadBy.length,
            };
          })
        );
      }
    };

    window.addEventListener('internal-chat:event', handleEvent);
    return () => window.removeEventListener('internal-chat:event', handleEvent);
  }, [scheduleRead, highlightMessage, loadPins]);

  useEffect(() => {
    const handleVisibility = () => {
      if (document.visibilityState !== 'visible') return;
      const latest = messagesRef.current[messagesRef.current.length - 1];
      if (latest && activeChannelIdRef.current) {
        scheduleRead(activeChannelIdRef.current, latest.id);
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);
    return () => document.removeEventListener('visibilitychange', handleVisibility);
  }, [scheduleRead]);

  useEffect(
    () => () => {
      if (readTimerRef.current) clearTimeout(readTimerRef.current);
      if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current);
      if (pinRefreshTimerRef.current) clearTimeout(pinRefreshTimerRef.current);
      if (typingStopTimerRef.current) clearTimeout(typingStopTimerRef.current);
    },
    []
  );

  useEffect(() => {
    if (detailTab !== 'search') return undefined;
    const term = searchQuery.trim();
    if (term.length < 2) {
      setSearchResults([]);
      setSearching(false);
      return undefined;
    }
    let cancelled = false;
    setSearching(true);
    const timer = setTimeout(async () => {
      try {
        const params = { q: term, limit: 50 };
        if (searchScope === 'channel' && activeChannelId) {
          params.channel_id = activeChannelId;
        }
        const response = await API.get('/internal-chat/search', {
          params,
          skipCache: true,
        });
        if (!cancelled) setSearchResults(response.data?.results || []);
      } catch {
        if (!cancelled) setSearchResults([]);
      } finally {
        if (!cancelled) setSearching(false);
      }
    }, 320);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [detailTab, searchQuery, searchScope, activeChannelId]);

  useEffect(() => {
    if (!emojiOpen) return undefined;
    const close = (event) => {
      if (
        !event.target.closest('.ic-emoji-popover') &&
        !event.target.closest('[data-emoji-toggle="true"]')
      ) {
        setEmojiOpen(false);
      }
    };
    document.addEventListener('mousedown', close);
    return () => document.removeEventListener('mousedown', close);
  }, [emojiOpen]);

  useEffect(() => {
    const textarea = composerRef.current;
    if (!textarea) return;
    textarea.style.height = 'auto';
    textarea.style.height = `${Math.min(textarea.scrollHeight, 150)}px`;
  }, [draft]);

  useEffect(() => {
    if (!activeChannelId) return undefined;
    const hasText = draft.trim().length > 0;
    if (typingStopTimerRef.current) {
      clearTimeout(typingStopTimerRef.current);
      typingStopTimerRef.current = null;
    }
    if (hasText) {
      const now = Date.now();
      if (now - typingSentAtRef.current > 2500) {
        sendTyping(activeChannelId, true);
        typingSentAtRef.current = now;
      }
      typingStopTimerRef.current = setTimeout(() => {
        sendTyping(activeChannelId, false);
        typingSentAtRef.current = 0;
      }, 3500);
    } else {
      sendTyping(activeChannelId, false);
      typingSentAtRef.current = 0;
    }
    return () => {
      if (typingStopTimerRef.current) {
        clearTimeout(typingStopTimerRef.current);
        typingStopTimerRef.current = null;
      }
    };
  }, [draft, activeChannelId, sendTyping]);

  const activeChannel = useMemo(() => {
    const summary = channels.find(
      (channel) => Number(channel.id) === Number(activeChannelId)
    );
    if (channelInfo) return { ...(summary || {}), ...channelInfo };
    return summary;
  }, [channels, activeChannelId, channelInfo]);

  const directOnline =
    activeChannel?.type === 'DIRECT' &&
    onlineIds.has(Number(activeChannel.other_employee?.id));

  const onlineMemberCount = members.filter((member) =>
    onlineIds.has(Number(member.id))
  ).length;

  const typingNames = useMemo(() => {
    const channelTyping = typing[activeChannelId] || {};
    return Object.values(channelTyping)
      .filter((item) => Number(item.employee_id) !== Number(employee?.id))
      .map((item) => item.name);
  }, [typing, activeChannelId, employee?.id]);

  const mentionSuggestions = useMemo(() => {
    if (mentionQuery === null) return [];
    const term = mentionQuery.toLowerCase();
    return members
      .filter((member) => Number(member.id) !== Number(employee?.id))
      .filter((member) => {
        if (!term) return true;
        return `${member.name || ''} ${member.username || ''}`
          .toLowerCase()
          .includes(term);
      })
      .slice(0, 6);
  }, [mentionQuery, members, employee?.id]);

  const openDetails = (tab) => {
    setDetailTab(tab);
    setDetailsOpen(true);
    if (tab === 'search' && !activeChannelId) setSearchScope('all');
  };

  const handleReply = (message) => {
    setReplyTo({
      id: message.id,
      sender_name: message.sender?.name || 'Teammate',
      body: message.body || '',
      attachments: message.attachments || [],
    });
    requestAnimationFrame(() => composerRef.current?.focus());
  };

  const handleEdit = async (message, body) => {
    const response = await API.patch(
      `/internal-chat/channels/${activeChannelId}/messages/${message.id}`,
      { body }
    );
    if (response.data?.message) {
      setMessages((previous) => mergeMessages(previous, [response.data.message]));
    }
  };

  const handleDelete = async (message) => {
    if (
      !window.confirm(
        'Delete this message? It will be removed for everyone in the conversation.'
      )
    ) {
      return;
    }
    setActionError('');
    try {
      await API.delete(
        `/internal-chat/channels/${activeChannelId}/messages/${message.id}`
      );
      setMessages((previous) =>
        previous.map((item) =>
          Number(item.id) === Number(message.id)
            ? { ...item, is_deleted: true, body: '', is_pinned: false }
            : item
        )
      );
      setPins((previous) =>
        previous.filter((pin) => Number(pin.id) !== Number(message.id))
      );
      setFiles((previous) =>
        previous.filter(
          (file) => Number(file.message_id) !== Number(message.id)
        )
      );
    } catch (err) {
      setActionError(apiError(err, 'Could not delete this message.'));
    }
  };

  const handlePinToggle = async (message) => {
    if (!activeChannelId || !message?.id) return;
    setActionError('');
    try {
      if (message.is_pinned) {
        await API.delete(
          `/internal-chat/channels/${activeChannelId}/messages/${message.id}/pin`
        );
      } else {
        await API.post(
          `/internal-chat/channels/${activeChannelId}/messages/${message.id}/pin`
        );
      }
      setMessages((previous) =>
        previous.map((item) =>
          Number(item.id) === Number(message.id)
            ? { ...item, is_pinned: !message.is_pinned }
            : item
        )
      );
      await loadPins(activeChannelId);
    } catch (err) {
      setActionError(apiError(err, 'Could not update the pin.'));
    }
  };

  const handleJumpToMessage = useCallback(
    async (messageId, channelId = activeChannelIdRef.current) => {
      if (!messageId) return;
      const targetChannelId = Number(channelId || activeChannelIdRef.current);
      if (!targetChannelId) return;
      if (targetChannelId !== Number(activeChannelIdRef.current)) {
        openChannel(targetChannelId, messageId);
        return;
      }
      const loaded = messagesRef.current.find(
        (message) => Number(message.id) === Number(messageId)
      );
      if (loaded) {
        highlightMessage(messageId);
        return;
      }
      setActionError('');
      try {
        const response = await API.get(
          `/internal-chat/channels/${targetChannelId}/messages`,
          { params: { around_id: messageId, limit: 41 }, skipCache: true }
        );
        setMessages(response.data?.messages || []);
        setHasMoreBefore(Boolean(response.data?.has_more_before));
        setHasMoreAfter(Boolean(response.data?.has_more_after));
        highlightMessage(messageId);
      } catch (err) {
        setActionError(
          apiError(err, 'That message is no longer available in this conversation.')
        );
      }
    },
    [openChannel, highlightMessage]
  );

  const handleLoadOlder = async () => {
    const oldest = messages[0];
    const channelId = activeChannelIdRef.current;
    if (!oldest || !channelId || loadingOlder) return;
    setLoadingOlder(true);
    const container = scrollRef.current;
    const previousHeight = container?.scrollHeight || 0;
    try {
      const response = await API.get(
        `/internal-chat/channels/${channelId}/messages`,
        {
          params: { before_id: oldest.id, limit: 40 },
          skipCache: true,
        }
      );
      setMessages((previous) =>
        mergeMessages(response.data?.messages || [], previous)
      );
      setHasMoreBefore(Boolean(response.data?.has_more_before));
      requestAnimationFrame(() => {
        if (container) {
          container.scrollTop =
            container.scrollHeight - previousHeight + container.scrollTop;
        }
      });
    } catch (err) {
      setSendError(apiError(err, 'Could not load earlier messages.'));
    } finally {
      setLoadingOlder(false);
    }
  };

  const handleSend = async () => {
    const body = draft.trim();
    if (!activeChannelId || sending) return;
    if (!body && pendingAttachments.length === 0) return;
    setSending(true);
    setSendError('');
    setActionError('');
    try {
      const response = await API.post(
        `/internal-chat/channels/${activeChannelId}/messages`,
        {
          body: body || null,
          reply_to_message_id: replyTo?.id || null,
          attachment_ids: pendingAttachments.map((attachment) => attachment.id),
        }
      );
      const message = response.data?.message;
      if (message) {
        setMessages((previous) => mergeMessages(previous, [message]));
        markChannelRead(activeChannelId, message.id);
      }
      const hadAttachments = pendingAttachments.length > 0;
      setDraft('');
      setReplyTo(null);
      setPendingAttachments([]);
      setEmojiOpen(false);
      setMentionQuery(null);
      sendTyping(activeChannelId, false);
      typingSentAtRef.current = 0;
      requestAnimationFrame(() => {
        const container = scrollRef.current;
        if (container) {
          container.scrollTo({ top: container.scrollHeight, behavior: 'smooth' });
        }
        composerRef.current?.focus();
      });
      if (hadAttachments) loadFiles(activeChannelId);
    } catch (err) {
      setSendError(apiError(err, 'Message could not be sent. Please try again.'));
    } finally {
      setSending(false);
    }
  };

  const handleFilesSelected = async (fileList) => {
    const selected = Array.from(fileList || []);
    if (!activeChannelId || selected.length === 0) return;
    setUploading(true);
    setSendError('');
    for (const file of selected) {
      if (file.size > 10 * 1024 * 1024) {
        setSendError(`${file.name} is larger than the 10 MB limit.`);
        continue;
      }
      const formData = new FormData();
      formData.append('file', file);
      try {
        const response = await API.post(
          `/internal-chat/channels/${activeChannelId}/attachments`,
          formData,
          {
            headers: { 'Content-Type': 'multipart/form-data' },
            timeout: 60000,
          }
        );
        const attachment = response.data?.attachment;
        if (attachment) {
          setPendingAttachments((previous) => [...previous, attachment]);
        }
      } catch (err) {
        setSendError(
          apiError(err, `Could not upload ${file.name}. Please try again.`)
        );
      }
    }
    setUploading(false);
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  const updateMentionState = (value, caret) => {
    const beforeCaret = value.slice(0, caret);
    const match = beforeCaret.match(/(?:^|\s)@([A-Za-z0-9_.-]*)$/);
    if (match) {
      setMentionQuery(match[1]);
      setMentionStart(caret - match[1].length - 1);
      setMentionCaret(caret);
    } else {
      setMentionQuery(null);
    }
  };

  const handleComposerChange = (event) => {
    const value = event.target.value;
    setDraft(value);
    const caret = event.target.selectionStart ?? value.length;
    updateMentionState(value, caret);
  };

  const insertMention = (member) => {
    const token = member.username
      ? `@${member.username} `
      : `@"${member.name}" `;
    const nextValue = `${draft.slice(0, mentionStart)}${token}${draft.slice(
      mentionCaret
    )}`;
    setDraft(nextValue);
    setMentionQuery(null);
    requestAnimationFrame(() => {
      const textarea = composerRef.current;
      if (!textarea) return;
      const caret = mentionStart + token.length;
      textarea.focus();
      textarea.setSelectionRange(caret, caret);
    });
  };

  const insertEmoji = (emoji) => {
    const textarea = composerRef.current;
    const start = textarea?.selectionStart ?? draft.length;
    const end = textarea?.selectionEnd ?? draft.length;
    const nextValue = `${draft.slice(0, start)}${emoji}${draft.slice(end)}`;
    setDraft(nextValue);
    setEmojiOpen(false);
    requestAnimationFrame(() => {
      if (!textarea) return;
      const caret = start + emoji.length;
      textarea.focus();
      textarea.setSelectionRange(caret, caret);
    });
  };

  const handleMuteToggle = async (channel) => {
    if (!channel?.id) return;
    const nextMuted = !channel.is_muted;
    try {
      await muteChannel(channel.id, nextMuted);
      setChannelInfo((previous) =>
        previous ? { ...previous, is_muted: nextMuted } : previous
      );
    } catch (err) {
      setActionError(apiError(err, 'Could not update notification settings.'));
    }
  };

  const handleOpenDirect = async (person) => {
    if (!person?.id) return;
    setActionError('');
    try {
      const response = await API.post('/internal-chat/channels/direct', {
        employee_id: Number(person.id),
      });
      const channel = response.data?.channel;
      if (!channel) return;
      window.dispatchEvent(new CustomEvent('internal-chat:refresh'));
      openChannel(channel.id);
      setChannelListOpen(false);
    } catch (err) {
      setActionError(apiError(err, 'Could not open this direct message.'));
    }
  };

  const handleOpenNotification = (notification) => {
    if (!notification) return;
    markNotificationRead(notification.id);
    if (notification.channel_id) {
      handleJumpToMessage(notification.message_id, notification.channel_id);
    }
  };

  const selectChannel = (channelId) => {
    openChannel(channelId);
  };

  if (overviewLoading && eligible === null && !overviewError) {
    return (
      <div className="ic-page ic-page-state">
        <div className="ic-boot-card">
          <span className="ic-brand-mark is-large">
            <MessageSquare size={26} />
          </span>
          <strong>Opening your private workspace</strong>
          <p>Checking team channels and secure connections…</p>
          <span className="ic-boot-bar">
            <i />
          </span>
        </div>
      </div>
    );
  }

  if (eligible === false) {
    return (
      <div className="ic-page ic-page-state">
        <div className="ic-locked-card">
          <span className="ic-locked-icon">
            <Lock size={28} />
          </span>
          <span className="ic-eyebrow">Private workspace</span>
          <h1>Internal Chat isn’t available for this account</h1>
          <p>
            Team Chat is restricted to active members of a private department or
            registered team. Ask your manager if you believe your team membership
            is missing.
          </p>
          <button
            type="button"
            className="ic-secondary-button"
            onClick={() => navigate('/dashboard')}
          >
            Back to dashboard
          </button>
        </div>
      </div>
    );
  }

  if (overviewError && channels.length === 0) {
    return (
      <div className="ic-page ic-page-state">
        <div className="ic-locked-card">
          <span className="ic-locked-icon is-error">
            <AlertCircle size={28} />
          </span>
          <span className="ic-eyebrow">Team Chat</span>
          <h1>We couldn’t load your conversations</h1>
          <p>{overviewError}</p>
          <button
            type="button"
            className="ic-primary-button"
            onClick={() => refresh({ showLoading: true })}
          >
            <RefreshCw size={15} />
            Try again
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className={`ic-page ${detailsOpen ? 'has-detail' : ''}`}>
      {channelListOpen && (
        <button
          type="button"
          className="ic-mobile-backdrop"
          aria-label="Close conversation list"
          onClick={() => setChannelListOpen(false)}
        />
      )}

      <ChatChannelList
        channels={channels}
        contacts={contacts}
        activeChannelId={activeChannelId}
        employee={employee}
        onlineEmployeeIds={onlineIds}
        loading={overviewLoading}
        socketState={socketState}
        onSelectChannel={selectChannel}
        onOpenDirect={handleOpenDirect}
        mobileOpen={channelListOpen}
      />

      <section className="ic-thread-panel" aria-label="Conversation">
        <header className="ic-thread-head">
          <button
            type="button"
            className="ic-icon-button ic-back-button"
            aria-label="Open conversation list"
            title="Conversations"
            onClick={() => setChannelListOpen(true)}
          >
            <ArrowLeft size={18} />
          </button>

          {activeChannel ? (
            <>
              <ThreadChannelAvatar channel={activeChannel} online={directOnline} />
              <div className="ic-thread-title">
                <strong>{activeChannel.name}</strong>
                <small>
                  {activeChannel.type === 'DIRECT'
                    ? directOnline
                      ? 'Online now'
                      : 'Direct message · private'
                    : `${activeChannel.type === 'TEAM' ? 'Team' : 'Department'} channel · ${
                        members.length || activeChannel.member_count || 0
                      } members${
                        onlineMemberCount ? ` · ${onlineMemberCount} online` : ''
                      }`}
                </small>
              </div>
              <div className="ic-thread-actions">
                <button
                  type="button"
                  className="ic-icon-button"
                  title="Search messages"
                  aria-label="Search messages"
                  onClick={() => openDetails('search')}
                >
                  <Search size={17} />
                </button>
                <button
                  type="button"
                  className="ic-icon-button"
                  title="Pinned messages"
                  aria-label="Pinned messages"
                  onClick={() => openDetails('pins')}
                >
                  <Pin size={17} />
                  {pins.length > 0 && <span className="ic-action-badge">{pins.length}</span>}
                </button>
                <button
                  type="button"
                  className="ic-icon-button"
                  title="Shared files"
                  aria-label="Shared files"
                  onClick={() => openDetails('files')}
                >
                  <Paperclip size={17} />
                </button>
                <button
                  type="button"
                  className="ic-icon-button is-desktop-only"
                  title="Members"
                  aria-label="Members"
                  onClick={() => openDetails('members')}
                >
                  <Users size={17} />
                </button>
                <button
                  type="button"
                  className="ic-icon-button"
                  title={
                    activeChannel.is_muted
                      ? 'Unmute notifications'
                      : 'Mute notifications'
                  }
                  aria-label={
                    activeChannel.is_muted
                      ? 'Unmute notifications'
                      : 'Mute notifications'
                  }
                  onClick={() => handleMuteToggle(activeChannel)}
                >
                  {activeChannel.is_muted ? (
                    <VolumeX size={17} />
                  ) : (
                    <Volume2 size={17} />
                  )}
                </button>
                <button
                  type="button"
                  className="ic-icon-button"
                  title="Chat notifications"
                  aria-label="Chat notifications"
                  onClick={() => openDetails('alerts')}
                >
                  <Bell size={17} />
                  {notificationsUnread > 0 && (
                    <span className="ic-action-badge is-alert">
                      {notificationsUnread > 9 ? '9+' : notificationsUnread}
                    </span>
                  )}
                </button>
                <button
                  type="button"
                  className={`ic-icon-button is-detail-toggle ${
                    detailsOpen ? 'is-active' : ''
                  }`}
                  title="Conversation details"
                  aria-label="Conversation details"
                  onClick={() => setDetailsOpen((previous) => !previous)}
                >
                  <Hash size={17} />
                </button>
              </div>
            </>
          ) : (
            <div className="ic-thread-title">
              <strong>Internal Chat</strong>
              <small>Private team workspace</small>
            </div>
          )}
        </header>

        {activeChannel ? (
          <>
            {pins.length > 0 && (
              <button
                type="button"
                className="ic-pin-banner"
                onClick={() => openDetails('pins')}
              >
                <Pin size={14} />
                <span className="ic-pin-banner-copy">
                  <strong>
                    {pins.length} pinned {pins.length === 1 ? 'message' : 'messages'}
                  </strong>
                  <small>{messagePreview(pins[0])}</small>
                </span>
                <span className="ic-pin-banner-more">View all</span>
              </button>
            )}

            {hasMoreAfter && (
              <button
                type="button"
                className="ic-present-pill"
                onClick={() => openChannel(activeChannelId)}
              >
                Jump to present
              </button>
            )}

            <ChatMessageList
              messages={messages}
              channel={activeChannel}
              loading={threadLoading}
              error={threadError}
              hasMoreBefore={hasMoreBefore}
              loadingOlder={loadingOlder}
              currentEmployeeId={employee?.id}
              highlightId={highlightId}
              typingNames={typingNames}
              scrollRef={scrollRef}
              onLoadOlder={handleLoadOlder}
              onRetry={() => setReloadNonce((value) => value + 1)}
              onReply={handleReply}
              onEdit={handleEdit}
              onDelete={handleDelete}
              onPinToggle={handlePinToggle}
              onJumpToMessage={handleJumpToMessage}
            />

            <div className="ic-composer-zone">
              {(actionError || sendError) && (
                <div className="ic-composer-error">
                  <AlertCircle size={14} />
                  <span>{actionError || sendError}</span>
                  <button
                    type="button"
                    aria-label="Dismiss"
                    onClick={() => {
                      setActionError('');
                      setSendError('');
                    }}
                  >
                    <X size={13} />
                  </button>
                </div>
              )}

              {replyTo && (
                <div className="ic-composer-reply">
                  <span className="ic-reply-bar" />
                  <span className="ic-reply-copy">
                    <strong>Replying to {replyTo.sender_name}</strong>
                    <small>
                      {replyTo.body
                        ? messagePreview(replyTo)
                        : replyTo.attachments?.length
                          ? 'Attachment'
                          : 'Message'}
                    </small>
                  </span>
                  <button
                    type="button"
                    aria-label="Cancel reply"
                    onClick={() => setReplyTo(null)}
                  >
                    <X size={14} />
                  </button>
                </div>
              )}

              {pendingAttachments.length > 0 && (
                <div className="ic-pending-files">
                  {pendingAttachments.map((attachment) => (
                    <span className="ic-pending-file" key={attachment.id}>
                      {attachment.is_image ? (
                        <img src={attachment.url} alt="" />
                      ) : (
                        <FileIcon size={15} />
                      )}
                      <span className="ic-pending-file-copy">
                        <strong>{attachment.file_name}</strong>
                        <small>{formatFileSize(attachment.file_size)}</small>
                      </span>
                      <button
                        type="button"
                        aria-label={`Remove ${attachment.file_name}`}
                        onClick={() =>
                          setPendingAttachments((previous) =>
                            previous.filter((item) => item.id !== attachment.id)
                          )
                        }
                      >
                        <X size={13} />
                      </button>
                    </span>
                  ))}
                </div>
              )}

              {uploading && (
                <div className="ic-uploading">
                  <RefreshCw size={14} className="ic-spin" />
                  Uploading securely…
                </div>
              )}

              {mentionQuery !== null && mentionSuggestions.length > 0 && (
                <div className="ic-mention-popover">
                  {mentionSuggestions.map((member) => (
                    <button
                      type="button"
                      key={member.id}
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => insertMention(member)}
                    >
                      <span
                        className="ic-avatar ic-avatar-sm"
                        style={{ background: avatarGradient(member.id) }}
                      >
                        {initialsOf(member.name)}
                      </span>
                      <span>
                        <strong>{member.name}</strong>
                        <small>
                          {member.username ? `@${member.username}` : member.role}
                        </small>
                      </span>
                    </button>
                  ))}
                </div>
              )}

              {emojiOpen && (
                <div className="ic-emoji-popover" aria-label="Emoji picker">
                  {EMOJIS.map((emoji) => (
                    <button
                      type="button"
                      key={emoji}
                      onClick={() => insertEmoji(emoji)}
                    >
                      {emoji}
                    </button>
                  ))}
                </div>
              )}

              <div className="ic-composer">
                <div className="ic-composer-tools">
                  <button
                    type="button"
                    className={`ic-icon-button ${emojiOpen ? 'is-active' : ''}`}
                    data-emoji-toggle="true"
                    title="Emoji"
                    aria-label="Insert emoji"
                    onClick={() => setEmojiOpen((previous) => !previous)}
                  >
                    <Smile size={19} />
                  </button>
                  <button
                    type="button"
                    className="ic-icon-button"
                    title="Attach a file (max 10 MB)"
                    aria-label="Attach a file"
                    onClick={() => fileInputRef.current?.click()}
                    disabled={uploading}
                  >
                    <Paperclip size={18} />
                  </button>
                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    hidden
                    onChange={(event) => handleFilesSelected(event.target.files)}
                  />
                </div>

                <textarea
                  ref={composerRef}
                  className="ic-composer-input"
                  rows={1}
                  value={draft}
                  maxLength={4000}
                  placeholder={
                    activeChannel.type === 'DIRECT'
                      ? `Message ${activeChannel.name}`
                      : `Message #${activeChannel.name}`
                  }
                  aria-label="Message"
                  onChange={handleComposerChange}
                  onSelect={(event) =>
                    updateMentionState(draft, event.currentTarget.selectionStart)
                  }
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' && !event.shiftKey) {
                      event.preventDefault();
                      handleSend();
                    }
                    if (event.key === 'Escape') {
                      setMentionQuery(null);
                      setEmojiOpen(false);
                      setReplyTo(null);
                    }
                  }}
                />

                <button
                  type="button"
                  className="ic-send-button"
                  title="Send message"
                  aria-label="Send message"
                  disabled={
                    sending ||
                    uploading ||
                    (!draft.trim() && pendingAttachments.length === 0)
                  }
                  onClick={handleSend}
                >
                  {sending ? (
                    <RefreshCw size={18} className="ic-spin" />
                  ) : (
                    <Send size={18} />
                  )}
                </button>
              </div>

              <div className="ic-composer-foot">
                <span>
                  <Lock size={11} /> Visible only to authorized members
                </span>
                <span>Enter to send · Shift + Enter for a new line</span>
              </div>
            </div>
          </>
        ) : (
          <div className="ic-thread-empty">
            <div className="ic-thread-empty-art">
              <MessageSquare size={26} />
              <span />
            </div>
            <span className="ic-eyebrow">Private team workspace</span>
            <h2>Your team, in one secure place</h2>
            <p>
              Choose a department channel, registered team or direct message.
              Conversations stay visible only to their authorized members.
            </p>
            <div className="ic-empty-points">
              <span>
                <Lock size={13} /> Member-only channels
              </span>
              <span>
                <Pin size={13} /> Pinned decisions
              </span>
              <span>
                <CheckCheck size={13} /> Read receipts
              </span>
            </div>
            <button
              type="button"
              className="ic-primary-button"
              onClick={() => setChannelListOpen(true)}
            >
              Browse conversations
            </button>
          </div>
        )}
      </section>

      {detailsOpen && (
        <button
          type="button"
          className="ic-detail-backdrop"
          aria-label="Close details panel"
          onClick={() => setDetailsOpen(false)}
        />
      )}

      <ChatDetailsPanel
        open={detailsOpen}
        tab={detailTab}
        onTabChange={setDetailTab}
        onClose={() => setDetailsOpen(false)}
        channel={activeChannel}
        members={members}
        pins={pins}
        files={files}
        notifications={notifications}
        notificationsUnread={notificationsUnread}
        currentEmployeeId={employee?.id}
        onlineEmployeeIds={onlineIds}
        searchQuery={searchQuery}
        onSearchQueryChange={setSearchQuery}
        searchScope={searchScope}
        onSearchScopeChange={setSearchScope}
        searchResults={searchResults}
        searching={searching}
        onJumpToMessage={handleJumpToMessage}
        onUnpin={handlePinToggle}
        onOpenNotification={handleOpenNotification}
        onMarkAllNotificationsRead={markAllNotificationsRead}
        onMuteToggle={handleMuteToggle}
        onOpenDirect={handleOpenDirect}
      />
    </div>
  );
};

export default InternalChatPage;
