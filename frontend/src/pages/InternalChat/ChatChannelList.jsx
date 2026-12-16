import React, { useMemo, useState } from 'react';
import {
  Hash,
  Lock,
  MessageSquarePlus,
  Pin,
  Search,
  UserPlus,
  Users,
  VolumeX,
  Wifi,
  WifiOff,
  X,
} from 'lucide-react';
import {
  avatarGradient,
  channelPreview,
  formatChannelTimestamp,
  initialsOf,
} from './chatUtils';

const ChannelAvatar = ({ channel, online }) => {
  if (channel.type === 'DIRECT') {
    const person = channel.other_employee;
    return (
      <span className="ic-avatar-wrap">
        <span
          className="ic-avatar ic-avatar-sm"
          style={{ background: avatarGradient(person?.id || channel.id) }}
        >
          {initialsOf(person?.name || channel.name)}
        </span>
        <span className={`ic-presence-dot ${online ? 'is-online' : ''}`} />
      </span>
    );
  }
  const Icon = channel.type === 'TEAM' ? Users : Hash;
  return (
    <span className={`ic-channel-glyph ${channel.type === 'TEAM' ? 'is-team' : ''}`}>
      <Icon size={17} />
      <Lock size={9} className="ic-channel-lock" />
    </span>
  );
};

const ChannelRow = ({ channel, active, onlineEmployeeIds, onSelect }) => {
  const online =
    channel.type === 'DIRECT' &&
    onlineEmployeeIds.has(Number(channel.other_employee?.id));
  return (
    <button
      type="button"
      className={`ic-channel-row ${active ? 'is-active' : ''}`}
      onClick={() => onSelect(channel)}
      title={channel.name}
    >
      <ChannelAvatar channel={channel} online={online} />
      <span className="ic-channel-copy">
        <span className="ic-channel-topline">
          <span className="ic-channel-name">{channel.name}</span>
          <span className="ic-channel-time">
            {formatChannelTimestamp(channel.last_message_at)}
          </span>
        </span>
        <span className="ic-channel-bottomline">
          <span className="ic-channel-preview">{channelPreview(channel)}</span>
          <span className="ic-channel-flags">
            {channel.is_muted && <VolumeX size={12} aria-label="Muted" />}
            {Number(channel.pinned_count) > 0 && (
              <span className="ic-pin-count">
                <Pin size={11} />
                {channel.pinned_count}
              </span>
            )}
            {Number(channel.unread_count) > 0 && (
              <span className="ic-unread-pill">
                {Number(channel.unread_count) > 99 ? '99+' : channel.unread_count}
              </span>
            )}
          </span>
        </span>
      </span>
    </button>
  );
};

const ChatChannelList = ({
  channels,
  contacts,
  activeChannelId,
  employee,
  onlineEmployeeIds,
  loading,
  socketState,
  onSelectChannel,
  onOpenDirect,
  mobileOpen = false,
}) => {
  const [query, setQuery] = useState('');
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [peopleOpen, setPeopleOpen] = useState(false);
  const [peopleQuery, setPeopleQuery] = useState('');

  const normalizedQuery = query.trim().toLowerCase();

  const filteredChannels = useMemo(() => {
    return channels.filter((channel) => {
      if (unreadOnly && !Number(channel.unread_count)) return false;
      if (!normalizedQuery) return true;
      return (
        String(channel.name || '').toLowerCase().includes(normalizedQuery) ||
        channelPreview(channel).toLowerCase().includes(normalizedQuery)
      );
    });
  }, [channels, normalizedQuery, unreadOnly]);

  const teamChannels = filteredChannels.filter((channel) => channel.type !== 'DIRECT');
  const directChannels = filteredChannels.filter((channel) => channel.type === 'DIRECT');

  const contactMatches = useMemo(() => {
    if (!normalizedQuery) return [];
    return contacts
      .filter((contact) => {
        const haystack = `${contact.name || ''} ${contact.username || ''} ${
          contact.role || ''
        }`.toLowerCase();
        return haystack.includes(normalizedQuery);
      })
      .slice(0, 8);
  }, [contacts, normalizedQuery]);

  const peopleMatches = useMemo(() => {
    const term = peopleQuery.trim().toLowerCase();
    if (!term) return contacts;
    return contacts.filter((contact) => {
      const haystack = `${contact.name || ''} ${contact.username || ''} ${
        contact.department || ''
      } ${contact.role || ''}`.toLowerCase();
      return haystack.includes(term);
    });
  }, [contacts, peopleQuery]);

  const selectChannel = (channel) => {
    onSelectChannel(channel.id);
  };

  const selectContact = (contact) => {
    setPeopleOpen(false);
    setPeopleQuery('');
    onOpenDirect(contact);
  };

  const socketLabel =
    socketState === 'open'
      ? 'Live'
      : socketState === 'connecting'
        ? 'Connecting'
        : 'Reconnecting';

  return (
    <aside
      className={`ic-channels-panel ${mobileOpen ? 'is-mobile-open' : ''}`}
      aria-label="Conversations"
    >
      <div className="ic-channels-head">
        <div className="ic-brand">
          <span className="ic-brand-mark">
            <MessageSquarePlus size={18} />
          </span>
          <span>
            <strong>Team Chat</strong>
            <small>Private workspace</small>
          </span>
        </div>
        <button
          type="button"
          className="ic-icon-button is-solid"
          title="New direct message"
          aria-label="New direct message"
          onClick={() => setPeopleOpen(true)}
        >
          <UserPlus size={17} />
        </button>
      </div>

      <div className="ic-channel-search">
        <Search size={15} />
        <input
          type="search"
          value={query}
          placeholder="Search conversations"
          aria-label="Search conversations"
          onChange={(event) => setQuery(event.target.value)}
        />
        {query && (
          <button
            type="button"
            className="ic-search-clear"
            aria-label="Clear search"
            onClick={() => setQuery('')}
          >
            <X size={13} />
          </button>
        )}
      </div>

      <div className="ic-channel-filters">
        <button
          type="button"
          className={!unreadOnly ? 'is-active' : ''}
          onClick={() => setUnreadOnly(false)}
        >
          All chats
        </button>
        <button
          type="button"
          className={unreadOnly ? 'is-active' : ''}
          onClick={() => setUnreadOnly(true)}
        >
          Unread
        </button>
      </div>

      <div className="ic-channel-scroll">
        {loading ? (
          <div className="ic-channel-skeleton-list" aria-hidden="true">
            {[0, 1, 2, 3, 4].map((item) => (
              <div className="ic-channel-skeleton" key={item}>
                <span />
                <div>
                  <i />
                  <i />
                </div>
              </div>
            ))}
          </div>
        ) : (
          <>
            {teamChannels.length > 0 && (
              <div className="ic-channel-group">
                <div className="ic-group-title">
                  <span>Channels</span>
                  <Lock size={11} />
                </div>
                {teamChannels.map((channel) => (
                  <ChannelRow
                    key={channel.id}
                    channel={channel}
                    active={Number(channel.id) === Number(activeChannelId)}
                    onlineEmployeeIds={onlineEmployeeIds}
                    onSelect={selectChannel}
                  />
                ))}
              </div>
            )}

            {directChannels.length > 0 && (
              <div className="ic-channel-group">
                <div className="ic-group-title">
                  <span>Direct messages</span>
                  <span className="ic-group-count">{directChannels.length}</span>
                </div>
                {directChannels.map((channel) => (
                  <ChannelRow
                    key={channel.id}
                    channel={channel}
                    active={Number(channel.id) === Number(activeChannelId)}
                    onlineEmployeeIds={onlineEmployeeIds}
                    onSelect={selectChannel}
                  />
                ))}
              </div>
            )}

            {normalizedQuery && contactMatches.length > 0 && (
              <div className="ic-channel-group">
                <div className="ic-group-title">
                  <span>People</span>
                </div>
                {contactMatches.map((contact) => (
                  <button
                    type="button"
                    key={`contact-${contact.id}`}
                    className="ic-channel-row is-person"
                    onClick={() => selectContact(contact)}
                  >
                    <span className="ic-avatar-wrap">
                      <span
                        className="ic-avatar ic-avatar-sm"
                        style={{ background: avatarGradient(contact.id) }}
                      >
                        {initialsOf(contact.name)}
                      </span>
                      <span
                        className={`ic-presence-dot ${
                          onlineEmployeeIds.has(Number(contact.id)) ? 'is-online' : ''
                        }`}
                      />
                    </span>
                    <span className="ic-channel-copy">
                      <span className="ic-channel-topline">
                        <span className="ic-channel-name">{contact.name}</span>
                      </span>
                      <span className="ic-channel-preview">
                        {contact.department || contact.role || 'Teammate'}
                      </span>
                    </span>
                  </button>
                ))}
              </div>
            )}

            {!teamChannels.length &&
              !directChannels.length &&
              !(normalizedQuery && contactMatches.length) && (
                <div className="ic-channel-empty">
                  <Lock size={22} />
                  <strong>
                    {unreadOnly ? 'You are all caught up' : 'No conversations found'}
                  </strong>
                  <p>
                    {unreadOnly
                      ? 'New messages from your private team will appear here.'
                      : normalizedQuery
                        ? 'Try a different name or message.'
                        : 'Private channels appear automatically for your department and registered team.'}
                  </p>
                </div>
              )}
          </>
        )}
      </div>

      <div className="ic-channels-footer">
        <span
          className="ic-avatar ic-avatar-sm"
          style={{ background: avatarGradient(employee?.id || 'me') }}
        >
          {initialsOf(employee?.name || 'You')}
        </span>
        <span className="ic-footer-copy">
          <strong>{employee?.name || 'Your account'}</strong>
          <small>{employee?.department || 'Private member'}</small>
        </span>
        <span
          className={`ic-connection-pill is-${socketState}`}
          title={socketLabel}
        >
          {socketState === 'open' ? <Wifi size={12} /> : <WifiOff size={12} />}
          {socketLabel}
        </span>
      </div>

      {peopleOpen && (
        <div className="ic-people-overlay" role="dialog" aria-label="Start a direct message">
          <div className="ic-people-head">
            <div>
              <strong>New message</strong>
              <small>People in your private team scope</small>
            </div>
            <button
              type="button"
              className="ic-icon-button"
              aria-label="Close"
              onClick={() => setPeopleOpen(false)}
            >
              <X size={16} />
            </button>
          </div>
          <div className="ic-channel-search">
            <Search size={15} />
            <input
              type="search"
              value={peopleQuery}
              placeholder="Search teammates"
              aria-label="Search teammates"
              onChange={(event) => setPeopleQuery(event.target.value)}
              autoFocus
            />
          </div>
          <div className="ic-people-scroll">
            {peopleMatches.length === 0 ? (
              <div className="ic-channel-empty">
                <Users size={20} />
                <strong>No teammates found</strong>
                <p>Direct messages are limited to your authorized team scope.</p>
              </div>
            ) : (
              peopleMatches.map((contact) => (
                <button
                  type="button"
                  key={contact.id}
                  className="ic-person-row"
                  onClick={() => selectContact(contact)}
                >
                  <span className="ic-avatar-wrap">
                    <span
                      className="ic-avatar"
                      style={{ background: avatarGradient(contact.id) }}
                    >
                      {initialsOf(contact.name)}
                    </span>
                    <span
                      className={`ic-presence-dot ${
                        onlineEmployeeIds.has(Number(contact.id)) ? 'is-online' : ''
                      }`}
                    />
                  </span>
                  <span className="ic-person-copy">
                    <strong>{contact.name}</strong>
                    <small>
                      {contact.department || contact.role || 'Teammate'}
                      {contact.username ? ` · @${contact.username}` : ''}
                    </small>
                  </span>
                  <MessageSquarePlus size={16} className="ic-person-action" />
                </button>
              ))
            )}
          </div>
        </div>
      )}
    </aside>
  );
};

export default ChatChannelList;
