const digits = (value) => String(value || '').replace(/\D/g, '');

export const formatWhatsAppPhone = (value) => {
  const raw = String(value || '').trim();
  const number = digits(raw);
  if (!number) return raw || '—';
  if (number.length === 12 && number.startsWith('91')) {
    return `+91 ${number.slice(2, 7)} ${number.slice(7)}`;
  }
  if (number.length === 11 && number.startsWith('0')) {
    return `+91 ${number.slice(1, 6)} ${number.slice(6)}`;
  }
  if (number.length === 10) {
    return `+91 ${number.slice(0, 5)} ${number.slice(5)}`;
  }
  return raw.startsWith('+') ? raw : `+${number}`;
};

const hasLetters = (value) => {
  try {
    return /\p{L}/u.test(value);
  } catch (error) {
    return /[A-Za-z]/.test(value);
  }
};

export const whatsAppDisplayName = (conversation = {}) => {
  const raw = String(
    conversation.contact_name || conversation.lead_name || ''
  ).trim();
  const phone = conversation.phone || '';
  if (!raw) return formatWhatsAppPhone(phone);
  if (!hasLetters(raw)) return formatWhatsAppPhone(phone || raw);

  const rawDigits = digits(raw);
  if (rawDigits && phone && rawDigits === digits(phone)) {
    return formatWhatsAppPhone(phone);
  }
  return raw;
};

export const whatsAppInitial = (conversation = {}) => {
  const name = whatsAppDisplayName(conversation);
  const letters = name.replace(/[^\p{L}\p{N}]/gu, '');
  return (letters[0] || 'W').toUpperCase();
};
