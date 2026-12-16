// Shared helpers for the Internal Team Chat UI. Keeping formatting in one
// place keeps the channel list, thread and right panel consistent.

const AVATAR_PALETTES = [
  ['#0f2a4d', '#1d4ed8'],
  ['#7f1d1d', '#dc2626'],
  ['#134e4a', '#0d9488'],
  ['#4c1d95', '#7c3aed'],
  ['#78350f', '#d97706'],
  ['#1e293b', '#475569'],
  ['#831843', '#db2777'],
  ['#164e63', '#0891b2'],
];

const hashSeed = (seed) => {
  const raw = String(seed ?? '');
  let hash = 0;
  for (let index = 0; index < raw.length; index += 1) {
    hash = (hash * 31 + raw.charCodeAt(index)) % 1000003;
  }
  return Math.abs(hash);
};

export const initialsOf = (name) => {
  const cleaned = String(name || '').trim();
  if (!cleaned) return '?';
  const parts = cleaned.split(/\s+/).filter(Boolean);
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0] || ''}${parts[parts.length - 1][0] || ''}`.toUpperCase();
};

export const avatarGradient = (seed) => {
  const palette = AVATAR_PALETTES[hashSeed(seed) % AVATAR_PALETTES.length];
  return `linear-gradient(135deg, ${palette[0]}, ${palette[1]})`;
};

const toDate = (value) => {
  if (!value) return null;
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
};

export const formatClockTime = (value) => {
  const date = toDate(value);
  if (!date) return '';
  return date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
};

export const formatChannelTimestamp = (value) => {
  const date = toDate(value);
  if (!date) return '';
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const startOfDate = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const diffDays = Math.round((startOfToday - startOfDate) / 86400000);

  if (diffDays === 0) return formatClockTime(date);
  if (diffDays === 1) return 'Yesterday';
  if (diffDays > 1 && diffDays < 7) {
    return date.toLocaleDateString(undefined, { weekday: 'short' });
  }
  return date.toLocaleDateString(undefined, {
    day: '2-digit',
    month: 'short',
    year: date.getFullYear() === now.getFullYear() ? undefined : 'numeric',
  });
};

export const formatFullDate = (value) => {
  const date = toDate(value);
  if (!date) return '';
  return date.toLocaleString(undefined, {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
};

export const dayKeyOf = (value) => {
  const date = toDate(value);
  if (!date) return 'unknown';
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(
    date.getDate()
  ).padStart(2, '0')}`;
};

export const formatDayLabel = (value) => {
  const date = toDate(value);
  if (!date) return '';
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const startOfDate = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const diffDays = Math.round((startOfToday - startOfDate) / 86400000);
  if (diffDays === 0) return 'Today';
  if (diffDays === 1) return 'Yesterday';
  return date.toLocaleDateString(undefined, {
    weekday: 'long',
    day: 'numeric',
    month: 'long',
    year: date.getFullYear() === now.getFullYear() ? undefined : 'numeric',
  });
};

export const formatFileSize = (bytes) => {
  const value = Number(bytes) || 0;
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
};

export const messagePreview = (message) => {
  if (!message) return '';
  if (message.is_deleted) return 'This message was deleted';
  const body = String(message.body || '').replace(/\s+/g, ' ').trim();
  if (body) return body.length > 120 ? `${body.slice(0, 120)}…` : body;
  const attachments = message.attachments || [];
  if (attachments.some((item) => item.is_image)) return 'Photo';
  if (attachments.length) return 'Attachment';
  return '';
};

export const channelPreview = (channel) => {
  const last = channel?.last_message;
  if (!last) return 'No messages yet';
  const prefix = last.sender_name ? `${last.sender_name}: ` : '';
  const body = last.body
    ? String(last.body).replace(/\s+/g, ' ').trim()
    : last.has_attachment
      ? 'Attachment'
      : '';
  if (!body) return prefix ? `${prefix}…` : 'No messages yet';
  const clipped = body.length > 64 ? `${body.slice(0, 64)}…` : body;
  return `${prefix}${clipped}`;
};

export const isSameSenderGroup = (previous, message) => {
  if (!previous || !message) return false;
  const previousSender = previous.sender?.id ?? null;
  const sender = message.sender?.id ?? null;
  if (!previousSender || previousSender !== sender) return false;
  if (!previous.created_at || !message.created_at) return false;
  const delta = new Date(message.created_at).getTime() - new Date(previous.created_at).getTime();
  return delta >= 0 && delta < 5 * 60 * 1000;
};

export const mergeMessages = (base, incoming) => {
  const byId = new Map();
  [...(base || []), ...(incoming || [])].forEach((message) => {
    if (!message || message.id == null) return;
    byId.set(Number(message.id), message);
  });
  return [...byId.values()].sort((a, b) => Number(a.id) - Number(b.id));
};

export const buildChatSocketUrl = () => {
  const apiBase = import.meta.env.VITE_API_BASE_URL || '';
  if (/^https?:\/\//i.test(apiBase)) {
    const trimmed = apiBase.replace(/\/+$/, '').replace(/\/api$/i, '');
    return `${trimmed.replace(/^http/i, 'ws')}/ws/internal-chat`;
  }
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${window.location.host}/ws/internal-chat`;
};
