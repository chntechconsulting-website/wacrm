/**
 * Phone number presentation helpers.
 *
 * CRM records arrive from Meta, WhatsApp, Excel imports, DooCTI and manual entry,
 * so the same Indian mobile can be stored as "98765 43210", "+91 98765 43210",
 * "919876543210" or "09876543210". Displaying those raw strings made one caller
 * look like several different numbers. These helpers only change presentation;
 * they never rewrite stored values.
 */

export const phoneDigits = (value) => String(value ?? '').replace(/\D/g, '');

export const canonicalPhoneDigits = (value) => {
  let digits = phoneDigits(value);
  if (!digits) return '';
  if (digits.length === 12 && digits.startsWith('91')) {
    digits = digits.slice(2);
  } else if (digits.length === 11 && digits.startsWith('0')) {
    digits = digits.slice(1);
  } else if (digits.length > 10 && digits.startsWith('91')) {
    digits = digits.slice(-10);
  }
  return digits;
};

/**
 * Formats an Indian mobile as "+91 98765 43210". Short extension numbers and
 * numbers that are not recognisably Indian are returned unchanged.
 */
export const formatPhoneDisplay = (value, fallback = '-') => {
  const raw = String(value ?? '').trim();
  if (!raw) return fallback;
  const digits = phoneDigits(raw);
  if (!digits) return fallback;
  if (digits.length <= 5) return raw;

  if (digits.length === 12 && digits.startsWith('91')) {
    const mobile = digits.slice(2);
    return `+91 ${mobile.slice(0, 5)} ${mobile.slice(5)}`;
  }
  if (digits.length === 11 && digits.startsWith('0')) {
    const mobile = digits.slice(1);
    return `+91 ${mobile.slice(0, 5)} ${mobile.slice(5)}`;
  }
  if (digits.length === 10) {
    return `+91 ${digits.slice(0, 5)} ${digits.slice(5)}`;
  }
  return raw;
};

export const phoneDialTarget = (value) => {
  const digits = canonicalPhoneDigits(value);
  if (digits.length === 10) return `+91${digits}`;
  return phoneDigits(value) || '';
};
