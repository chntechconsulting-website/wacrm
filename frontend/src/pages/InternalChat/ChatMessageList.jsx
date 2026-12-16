import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  CheckCheck,
  ChevronDown,
  CornerUpLeft,
  Download,
  File as FileIcon,
  Image as ImageIcon,
  MoreVertical,
  Pencil,
  Pin,
  RefreshCw,
  Trash2,
} from 'lucide-react';
import {
  avatarGradient,
  dayKeyOf,
  formatClockTime,
  formatDayLabel,
  formatFileSize,
  formatFullDate,
  initialsOf,
  isSameSenderGroup,
} from './chatUtils';

const MENTION_PATTERN = /(@"([^"\n]{1,100})"|@[A-Za-z0-9_.-]{2,100})/g;

const RichBody = ({ body }) => {
  const parts = String(body || '').split(MENTION_PATTERN);
  return (
    <>
      {parts.map((part, index) => {
        if (!part) return null;
        if (part.startsWith('@')) {
          return (
            <span className="ic-mention" key={`mention-${index}`}>
              {part}
            </span>
          );
        }
        return <React.Fragment key={`text-${index}`}>{part}</React.Fragment>;
      })}
    </>
  );
};

const AttachmentView = ({ attachments }) => {
  if (!attachments?.length) return null;
  const images = attachments.filter((item) => item.is_image);
  const files = attachments.filter((item) => !item.is_image);

  return (
    <div className="ic-attachments">
      {images.length > 0 && (
        <div className={`ic-image-grid ${images.length === 1 ? 'is-single' : ''}`}>
          {images.map((image) => (
            <a
              key={image.id}
              className="ic-image-tile"
              href={image.url}
              target="_blank"
              rel="noreferrer"
              title={image.file_name}
            >
              <img src={image.url} alt={image.file_name} loading="lazy" />
            </a>
          ))}
        </div>
      )}
      {files.map((file) => (
        <a
          key={file.id}
          className="ic-file-card"
          href={file.download_url || file.url}
          target="_blank"
          rel="noreferrer"
          title={`Download ${file.file_name}`}
        >
          <span className="ic-file-icon">
            {String(file.mime_type || '').includes('pdf') ? (
              <FileIcon size={18} />
            ) : (
              <ImageIcon size={18} />
            )}
          </span>
          <span className="ic-file-copy">
            <strong>{file.file_name}</strong>
            <small>{formatFileSize(file.file_size)}</small>
          </span>
          <Download size={15} />
        </a>
      ))}
    </div>
  );
};

const MessageRow = ({
  message,
  groupStart,
  currentEmployeeId,
  highlighted,
  onReply,
  onEdit,
  onDelete,
  onPinToggle,
  onJumpToMessage,
}) => {
  const [menuOpen, setMenuOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [editDraft, setEditDraft] = useState(message.body || '');
  const [saving, setSaving] = useState(false);
  const [editError, setEditError] = useState('');
  const rowRef = useRef(null);
  const editRef = useRef(null);

  const mine = Boolean(message.is_mine) || Number(message.sender?.id) === Number(currentEmployeeId);
  const deleted = Boolean(message.is_deleted);
  const senderName = message.sender?.name || 'System';

  useEffect(() => {
    if (!menuOpen) return undefined;
    const closeMenu = (event) => {
      if (rowRef.current && !rowRef.current.contains(event.target)) {
        setMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', closeMenu);
    return () => document.removeEventListener('mousedown', closeMenu);
  }, [menuOpen]);

  useEffect(() => {
    if (editing && editRef.current) {
      editRef.current.focus();
      editRef.current.setSelectionRange(editRef.current.value.length, editRef.current.value.length);
    }
  }, [editing]);

  const readNames = (message.read_by || []).map((reader) => reader.name).filter(Boolean);

  const handleCopy = async () => {
    setMenuOpen(false);
    if (!message.body) return;
    try {
      await navigator.clipboard.writeText(message.body);
    } catch {
      // Clipboard access can be denied; the message remains selectable.
    }
  };

  const beginEdit = () => {
    setMenuOpen(false);
    setEditDraft(message.body || '');
    setEditError('');
    setEditing(true);
  };

  const saveEdit = async () => {
    const nextBody = editDraft.trim();
    if (!nextBody) {
      setEditError('Message cannot be empty.');
      return;
    }
    setSaving(true);
    setEditError('');
    try {
      await onEdit(message, nextBody);
      setEditing(false);
    } catch (err) {
      setEditError(
        err?.response?.data?.detail || 'Could not save your edit. Please try again.'
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className={`ic-message-row ${mine ? 'is-mine' : ''} ${
        groupStart ? 'is-group-start' : ''
      } ${highlighted ? 'is-highlighted' : ''}`}
      id={`ic-message-${message.id}`}
      ref={rowRef}
    >
      {!mine && (
        <div className="ic-message-avatar-slot">
          {groupStart ? (
            <span
              className="ic-avatar ic-avatar-sm"
              style={{ background: avatarGradient(message.sender?.id || senderName) }}
              title={senderName}
            >
              {initialsOf(senderName)}
            </span>
          ) : null}
        </div>
      )}

      <div className="ic-message-main">
        {groupStart && !mine && !deleted && (
          <div className="ic-message-sender">
            <strong>{senderName}</strong>
            {message.sender?.role && <span>{message.sender.role}</span>}
          </div>
        )}

        {message.is_pinned && (
          <div className="ic-message-pin-badge">
            <Pin size={11} />
            <span>
              Pinned
              {message.pinned_by?.name ? ` by ${message.pinned_by.name}` : ''}
              {message.pinned_by?.pinned_at
                ? ` · ${formatFullDate(message.pinned_by.pinned_at)}`
                : ''}
            </span>
          </div>
        )}

        <div className={`ic-bubble ${deleted ? 'is-deleted' : ''}`}>
          {message.reply_to && (
            <button
              type="button"
              className="ic-reply-quote"
              onClick={() => onJumpToMessage(message.reply_to.id)}
              title="Jump to the original message"
            >
              <span className="ic-reply-bar" />
              <span className="ic-reply-copy">
                <strong>{message.reply_to.sender_name || 'Teammate'}</strong>
                <small>
                  {message.reply_to.is_deleted
                    ? 'This message was deleted'
                    : message.reply_to.body || 'Attachment'}
                </small>
              </span>
            </button>
          )}

          {editing ? (
            <div className="ic-inline-edit">
              <textarea
                ref={editRef}
                value={editDraft}
                rows={3}
                maxLength={4000}
                onChange={(event) => setEditDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.shiftKey) {
                    event.preventDefault();
                    saveEdit();
                  }
                  if (event.key === 'Escape') {
                    setEditing(false);
                    setEditError('');
                  }
                }}
              />
              {editError && <small className="ic-inline-error">{editError}</small>}
              <div className="ic-inline-edit-actions">
                <button
                  type="button"
                  className="ic-text-button"
                  onClick={() => {
                    setEditing(false);
                    setEditError('');
                  }}
                  disabled={saving}
                >
                  Cancel
                </button>
                <button
                  type="button"
                  className="ic-text-button is-primary"
                  onClick={saveEdit}
                  disabled={saving}
                >
                  {saving ? 'Saving…' : 'Save'}
                </button>
              </div>
            </div>
          ) : (
            <>
              <AttachmentView attachments={message.attachments} />
              {deleted ? (
                <p className="ic-deleted-copy">This message was deleted</p>
              ) : (
                message.body && (
                  <p className="ic-bubble-body">
                    <RichBody body={message.body} />
                  </p>
                )
              )}
              <div className="ic-bubble-meta">
                {message.is_edited && !deleted && <span>edited</span>}
                <span>{formatClockTime(message.created_at)}</span>
                {mine && !deleted && (
                  <span
                    className={`ic-read-state ${readNames.length ? 'is-read' : ''}`}
                    title={
                      readNames.length
                        ? `Seen by ${readNames.join(', ')}`
                        : 'Sent'
                    }
                  >
                    <CheckCheck size={13} />
                    {readNames.length > 0 && <span>{readNames.length}</span>}
                  </span>
                )}
              </div>
            </>
          )}
        </div>

        {!editing && !deleted && (
          <div className={`ic-message-actions ${mine ? 'is-mine' : ''}`}>
            <button
              type="button"
              title="Reply"
              aria-label="Reply"
              onClick={() => onReply(message)}
            >
              <CornerUpLeft size={14} />
            </button>
            <button
              type="button"
              title={message.is_pinned ? 'Unpin message' : 'Pin message'}
              aria-label={message.is_pinned ? 'Unpin message' : 'Pin message'}
              onClick={() => onPinToggle(message)}
            >
              <Pin size={14} />
            </button>
            <button
              type="button"
              title="More actions"
              aria-label="More actions"
              onClick={() => setMenuOpen((previous) => !previous)}
            >
              <MoreVertical size={15} />
            </button>

            {menuOpen && (
              <div className={`ic-message-menu ${mine ? 'is-mine' : ''}`}>
                <button type="button" onClick={handleCopy} disabled={!message.body}>
                  <span>Copy text</span>
                </button>
                <button type="button" onClick={() => { setMenuOpen(false); onReply(message); }}>
                  <CornerUpLeft size={13} />
                  <span>Reply</span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setMenuOpen(false);
                    onPinToggle(message);
                  }}
                >
                  <Pin size={13} />
                  <span>{message.is_pinned ? 'Unpin' : 'Pin'}</span>
                </button>
                {mine && (
                  <button type="button" onClick={beginEdit}>
                    <Pencil size={13} />
                    <span>Edit</span>
                  </button>
                )}
                {mine && (
                  <button
                    type="button"
                    className="is-danger"
                    onClick={() => {
                      setMenuOpen(false);
                      onDelete(message);
                    }}
                  >
                    <Trash2 size={13} />
                    <span>Delete</span>
                  </button>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
};

const ChatMessageList = ({
  messages,
  channel,
  loading,
  error,
  hasMoreBefore,
  loadingOlder,
  currentEmployeeId,
  highlightId,
  typingNames,
  scrollRef,
  onLoadOlder,
  onRetry,
  onReply,
  onEdit,
  onDelete,
  onPinToggle,
  onJumpToMessage,
}) => {
  const lastIdRef = useRef(null);
  const [showJumpButton, setShowJumpButton] = useState(false);

  useEffect(() => {
    const container = scrollRef.current;
    if (!container) return;
    const handleScroll = () => {
      const distance =
        container.scrollHeight - container.scrollTop - container.clientHeight;
      setShowJumpButton(distance > 280);
    };
    container.addEventListener('scroll', handleScroll, { passive: true });
    return () => container.removeEventListener('scroll', handleScroll);
  }, [scrollRef]);

  useEffect(() => {
    const container = scrollRef.current;
    const last = messages[messages.length - 1];
    if (!container) return;
    const lastId = last ? Number(last.id) : null;
    const previousLastId = lastIdRef.current;
    lastIdRef.current = lastId;
    if (!lastId) return;

    if (previousLastId === null) {
      requestAnimationFrame(() => {
        container.scrollTop = container.scrollHeight;
      });
      return;
    }

    if (lastId > previousLastId) {
      const distance =
        container.scrollHeight - container.scrollTop - container.clientHeight;
      if (distance < 260 || last.is_mine) {
        requestAnimationFrame(() => {
          container.scrollTop = container.scrollHeight;
        });
      }
    }
  }, [messages, scrollRef]);

  useEffect(() => {
    if (!highlightId) return;
    const container = scrollRef.current;
    if (!container) return;
    const target = container.querySelector(`#ic-message-${highlightId}`);
    if (target) {
      target.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
  }, [highlightId, messages, scrollRef]);

  const rendered = useMemo(() => {
    const nodes = [];
    let previous = null;
    messages.forEach((message) => {
      const currentDay = dayKeyOf(message.created_at);
      const previousDay = previous ? dayKeyOf(previous.created_at) : null;
      if (!previous || currentDay !== previousDay) {
        nodes.push(
          <div className="ic-day-divider" key={`day-${currentDay}-${message.id}`}>
            <span>{formatDayLabel(message.created_at)}</span>
          </div>
        );
      }
      nodes.push(
        <MessageRow
          key={message.id}
          message={message}
          groupStart={!isSameSenderGroup(previous, message)}
          currentEmployeeId={currentEmployeeId}
          highlighted={Number(highlightId) === Number(message.id)}
          onReply={onReply}
          onEdit={onEdit}
          onDelete={onDelete}
          onPinToggle={onPinToggle}
          onJumpToMessage={onJumpToMessage}
        />
      );
      previous = message;
    });
    return nodes;
  }, [
    messages,
    currentEmployeeId,
    highlightId,
    onReply,
    onEdit,
    onDelete,
    onPinToggle,
    onJumpToMessage,
  ]);

  if (loading) {
    return (
      <div className="ic-thread-scroll" ref={scrollRef}>
        <div className="ic-message-skeleton-list" aria-hidden="true">
          {[0, 1, 2, 3, 4, 5].map((item) => (
            <div
              className={`ic-message-skeleton ${item % 3 === 2 ? 'is-mine' : ''}`}
              key={item}
            >
              <span className="ic-skeleton-avatar" />
              <div>
                <i />
                <i />
              </div>
            </div>
          ))}
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="ic-thread-scroll" ref={scrollRef}>
        <div className="ic-thread-state">
          <span className="ic-thread-state-icon is-error">
            <AlertCircle size={22} />
          </span>
          <strong>Conversation could not be loaded</strong>
          <p>{error}</p>
          <button type="button" className="ic-primary-button" onClick={onRetry}>
            <RefreshCw size={15} />
            Try again
          </button>
        </div>
      </div>
    );
  }

  if (!messages.length) {
    return (
      <div className="ic-thread-scroll" ref={scrollRef}>
        <div className="ic-thread-state">
          <span className="ic-thread-state-icon">
            <ChatEmptyIllustration />
          </span>
          <strong>Start the conversation</strong>
          <p>
            {channel?.type === 'DIRECT'
              ? `This is the beginning of your private conversation with ${channel?.name}.`
              : 'Messages in this private channel are visible only to its authorized members.'}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="ic-thread-scroll" ref={scrollRef}>
      <div className="ic-thread-inner">
        {hasMoreBefore && (
          <div className="ic-load-older-wrap">
            <button
              type="button"
              className="ic-load-older"
              onClick={onLoadOlder}
              disabled={loadingOlder}
            >
              {loadingOlder ? (
                <>
                  <RefreshCw size={14} className="ic-spin" />
                  Loading earlier messages
                </>
              ) : (
                <>
                  <ChevronDown size={14} className="ic-flip-vertical" />
                  Load earlier messages
                </>
              )}
            </button>
          </div>
        )}

        {rendered}

        {typingNames.length > 0 && (
          <div className="ic-typing-row">
            <span className="ic-typing-dots">
              <i />
              <i />
              <i />
            </span>
            <span>
              {typingNames.slice(0, 3).join(', ')}
              {typingNames.length > 3 ? ` +${typingNames.length - 3}` : ''}{' '}
              {typingNames.length === 1 ? 'is typing' : 'are typing'}
            </span>
          </div>
        )}
      </div>

      {showJumpButton && (
        <button
          type="button"
          className="ic-jump-bottom"
          title="Jump to latest messages"
          aria-label="Jump to latest messages"
          onClick={() => {
            const container = scrollRef.current;
            if (container) {
              container.scrollTo({ top: container.scrollHeight, behavior: 'smooth' });
            }
          }}
        >
          <ChevronDown size={18} />
        </button>
      )}
    </div>
  );
};

const ChatEmptyIllustration = () => (
  <svg viewBox="0 0 64 64" width="58" height="58" aria-hidden="true">
    <rect x="7" y="12" width="42" height="30" rx="9" fill="#e2e8f0" />
    <rect x="15" y="20" width="34" height="30" rx="9" fill="#0f2a4d" />
    <path d="M22 50l7-8" stroke="#0f2a4d" strokeWidth="5" strokeLinecap="round" />
    <path d="M25 30h14M25 37h9" stroke="#ffffff" strokeWidth="2.6" strokeLinecap="round" />
    <circle cx="49" cy="18" r="7" fill="#dc2626" />
    <path d="M46 18l2 2 4-4" stroke="#ffffff" strokeWidth="1.8" fill="none" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

export default ChatMessageList;
