import React from 'react';
import {
  AtSign,
  Bell,
  CheckCheck,
  Download,
  File as FileIcon,
  Hash,
  Image as ImageIcon,
  Lock,
  MessageSquarePlus,
  Paperclip,
  Pin,
  RefreshCw,
  Search,
  Users,
  Volume2,
  VolumeX,
  X,
} from 'lucide-react';
import {
  avatarGradient,
  formatChannelTimestamp,
  formatFileSize,
  initialsOf,
  messagePreview,
} from './chatUtils';

const TABS = [
  { id: 'pins', icon: Pin, label: 'Pinned' },
  { id: 'files', icon: Paperclip, label: 'Files' },
  { id: 'members', icon: Users, label: 'People' },
  { id: 'search', icon: Search, label: 'Search' },
  { id: 'alerts', icon: Bell, label: 'Alerts' },
];

const EmptyState = ({ icon: Icon, title, copy }) => (
  <div className="ic-panel-empty">
    <span>
      <Icon size={20} />
    </span>
    <strong>{title}</strong>
    <p>{copy}</p>
  </div>
);

const PanelAvatar = ({ person, size = 'md' }) => (
  <span className="ic-avatar-wrap">
    <span
      className={`ic-avatar ${size === 'sm' ? 'ic-avatar-sm' : ''}`}
      style={{ background: avatarGradient(person?.id || person?.name) }}
    >
      {initialsOf(person?.name)}
    </span>
    <span className={`ic-presence-dot ${person?.online ? 'is-online' : ''}`} />
  </span>
);

const ChatDetailsPanel = ({
  open,
  tab,
  onTabChange,
  onClose,
  channel,
  members,
  pins,
  files,
  notifications,
  notificationsUnread,
  currentEmployeeId,
  onlineEmployeeIds,
  searchQuery,
  onSearchQueryChange,
  searchScope,
  onSearchScopeChange,
  searchResults,
  searching,
  onJumpToMessage,
  onUnpin,
  onOpenNotification,
  onMarkAllNotificationsRead,
  onMuteToggle,
  onOpenDirect,
}) => {
  const memberList = members || [];
  const onlineCount = memberList.filter((member) =>
    onlineEmployeeIds.has(Number(member.id))
  ).length;

  return (
    <aside
      className={`ic-detail-panel ${open ? 'is-open' : ''}`}
      aria-label="Conversation details"
    >
      <div className="ic-detail-head">
        <div>
          <strong>Conversation details</strong>
          <small>Private to authorized members</small>
        </div>
        <button
          type="button"
          className="ic-icon-button"
          onClick={onClose}
          aria-label="Close details panel"
          title="Close"
        >
          <X size={16} />
        </button>
      </div>

      {channel && (
        <div className="ic-detail-summary">
          <span className="ic-detail-channel-icon">
            {channel.type === 'TEAM' ? <Users size={18} /> : <Hash size={18} />}
            <Lock size={9} />
          </span>
          <span className="ic-detail-summary-copy">
            <strong>{channel.name}</strong>
            <small>
              {channel.type === 'DEPARTMENT'
                ? 'Department channel'
                : channel.type === 'TEAM'
                  ? 'Registered team channel'
                  : 'Direct message'}
              {' · '}
              {memberList.length} {memberList.length === 1 ? 'member' : 'members'}
              {onlineCount > 0 ? ` · ${onlineCount} online` : ''}
            </small>
          </span>
          <button
            type="button"
            className="ic-icon-button"
            onClick={() => onMuteToggle(channel)}
            title={channel.is_muted ? 'Unmute notifications' : 'Mute notifications'}
            aria-label={channel.is_muted ? 'Unmute notifications' : 'Mute notifications'}
          >
            {channel.is_muted ? <VolumeX size={16} /> : <Volume2 size={16} />}
          </button>
        </div>
      )}

      <div className="ic-detail-tabs" role="tablist">
        {TABS.map(({ id, icon: Icon, label }) => (
          <button
            type="button"
            key={id}
            role="tab"
            aria-selected={tab === id}
            className={tab === id ? 'is-active' : ''}
            title={label}
            onClick={() => onTabChange(id)}
          >
            <Icon size={16} />
            <span>{label}</span>
            {id === 'pins' && pins.length > 0 && <em>{pins.length}</em>}
            {id === 'files' && files.length > 0 && <em>{files.length}</em>}
            {id === 'alerts' && notificationsUnread > 0 && (
              <em className="is-alert">{notificationsUnread > 9 ? '9+' : notificationsUnread}</em>
            )}
          </button>
        ))}
      </div>

      <div className="ic-detail-scroll">
        {tab === 'pins' && (
          <div className="ic-panel-section">
            {pins.length === 0 ? (
              <EmptyState
                icon={Pin}
                title="No pinned messages"
                copy="Pin important decisions and links with the message menu so the whole team can find them."
              />
            ) : (
              pins.map((message) => (
                <div className="ic-pin-card" key={message.id}>
                  <div className="ic-pin-card-head">
                    <span>
                      <Pin size={12} />
                      {message.pinned_by?.name || message.pin?.pinned_by?.name || 'Teammate'}
                    </span>
                    <small>
                      {formatChannelTimestamp(
                        message.pin?.pinned_at || message.pinned_at
                      )}
                    </small>
                  </div>
                  <button
                    type="button"
                    className="ic-pin-card-body"
                    onClick={() => onJumpToMessage(message.id)}
                  >
                    <strong>{message.sender?.name || 'Teammate'}</strong>
                    <span>{messagePreview(message)}</span>
                  </button>
                  <div className="ic-pin-card-actions">
                    <button type="button" onClick={() => onJumpToMessage(message.id)}>
                      Jump to message
                    </button>
                    <button type="button" className="is-danger" onClick={() => onUnpin(message)}>
                      Unpin
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {tab === 'files' && (
          <div className="ic-panel-section">
            {files.length === 0 ? (
              <EmptyState
                icon={Paperclip}
                title="No shared files"
                copy="Images and documents shared in this conversation will be listed here."
              />
            ) : (
              files.map((file) => (
                <a
                  className="ic-panel-file"
                  key={file.id}
                  href={file.download_url || file.url}
                  target="_blank"
                  rel="noreferrer"
                  title={`Download ${file.file_name}`}
                >
                  <span className="ic-panel-file-icon">
                    {file.is_image ? <ImageIcon size={17} /> : <FileIcon size={17} />}
                  </span>
                  <span className="ic-panel-file-copy">
                    <strong>{file.file_name}</strong>
                    <small>
                      {formatFileSize(file.file_size)}
                      {file.uploaded_by?.name ? ` · ${file.uploaded_by.name}` : ''}
                      {` · ${formatChannelTimestamp(file.created_at)}`}
                    </small>
                  </span>
                  <Download size={15} />
                </a>
              ))
            )}
          </div>
        )}

        {tab === 'members' && (
          <div className="ic-panel-section">
            <div className="ic-panel-summary">
              <Users size={14} />
              {memberList.length} authorized {memberList.length === 1 ? 'member' : 'members'}
            </div>
            {memberList.length === 0 ? (
              <EmptyState
                icon={Users}
                title="Members unavailable"
                copy="Only members of this private conversation can see its participant list."
              />
            ) : (
              memberList.map((member) => (
                <div className="ic-member-row" key={member.id}>
                  <PanelAvatar
                    person={{
                      ...member,
                      online: onlineEmployeeIds.has(Number(member.id)),
                    }}
                  />
                  <span className="ic-member-copy">
                    <strong>
                      {member.name}
                      {Number(member.id) === Number(currentEmployeeId) && (
                        <em>you</em>
                      )}
                    </strong>
                    <small>
                      {member.member_role === 'MANAGER'
                        ? 'Manager'
                        : member.member_role === 'ADMIN'
                          ? 'Admin'
                          : member.department || member.role || 'Member'}
                      {member.username ? ` · @${member.username}` : ''}
                    </small>
                  </span>
                  {Number(member.id) !== Number(currentEmployeeId) && (
                    <button
                      type="button"
                      className="ic-icon-button"
                      title={`Message ${member.name}`}
                      aria-label={`Message ${member.name}`}
                      onClick={() => onOpenDirect(member)}
                    >
                      <MessageSquarePlus size={15} />
                    </button>
                  )}
                </div>
              ))
            )}
          </div>
        )}

        {tab === 'search' && (
          <div className="ic-panel-section ic-search-panel">
            <div className="ic-search-field">
              <Search size={15} />
              <input
                type="search"
                value={searchQuery}
                placeholder={
                  channel ? 'Search this conversation' : 'Search your conversations'
                }
                aria-label="Search messages"
                onChange={(event) => onSearchQueryChange(event.target.value)}
                autoFocus
              />
            </div>
            <div className="ic-search-scope">
              <button
                type="button"
                className={searchScope === 'channel' ? 'is-active' : ''}
                onClick={() => onSearchScopeChange('channel')}
                disabled={!channel}
              >
                This chat
              </button>
              <button
                type="button"
                className={searchScope === 'all' ? 'is-active' : ''}
                onClick={() => onSearchScopeChange('all')}
              >
                All chats
              </button>
            </div>
            {searching ? (
              <div className="ic-panel-loading">
                <RefreshCw size={16} className="ic-spin" />
                Searching messages
              </div>
            ) : searchResults.length === 0 ? (
              <EmptyState
                icon={Search}
                title={searchQuery.trim().length >= 2 ? 'No matches' : 'Search messages'}
                copy={
                  searchQuery.trim().length >= 2
                    ? 'Try another word or search across all your private chats.'
                    : 'Type at least two characters to search message text.'
                }
              />
            ) : (
              searchResults.map((result) => (
                <button
                  type="button"
                  className="ic-search-result"
                  key={`${result.channel_id}-${result.id}`}
                  onClick={() => onJumpToMessage(result.id, result.channel_id)}
                >
                  <span className="ic-search-result-head">
                    <strong>{result.sender?.name || 'Teammate'}</strong>
                    <small>
                      {result.channel_name} · {formatChannelTimestamp(result.created_at)}
                    </small>
                  </span>
                  <span className="ic-search-result-body">{messagePreview(result)}</span>
                </button>
              ))
            )}
          </div>
        )}

        {tab === 'alerts' && (
          <div className="ic-panel-section">
            <div className="ic-panel-summary">
              <Bell size={14} />
              Chat notifications
              {notificationsUnread > 0 && (
                <button
                  type="button"
                  className="ic-text-button is-primary"
                  onClick={onMarkAllNotificationsRead}
                >
                  <CheckCheck size={13} />
                  Mark all read
                </button>
              )}
            </div>
            {notifications.length === 0 ? (
              <EmptyState
                icon={Bell}
                title="No notifications"
                copy="Mentions and new messages in your private team channels appear here."
              />
            ) : (
              notifications.map((notification) => (
                <button
                  type="button"
                  key={notification.id}
                  className={`ic-alert-row ${
                    notification.is_read ? '' : 'is-unread'
                  }`}
                  onClick={() => onOpenNotification(notification)}
                >
                  <span className="ic-alert-icon">
                    {String(notification.type).toUpperCase() === 'MENTION' ? (
                      <AtSign size={15} />
                    ) : (
                      <Bell size={15} />
                    )}
                  </span>
                  <span className="ic-alert-copy">
                    <span className="ic-alert-top">
                      <strong>{notification.sender_name}</strong>
                      <small>{formatChannelTimestamp(notification.created_at)}</small>
                    </span>
                    <span className="ic-alert-team">{notification.team_name}</span>
                    <span className="ic-alert-preview">{notification.preview}</span>
                  </span>
                  {!notification.is_read && <span className="ic-alert-dot" />}
                </button>
              ))
            )}
          </div>
        )}
      </div>
    </aside>
  );
};

export default ChatDetailsPanel;
