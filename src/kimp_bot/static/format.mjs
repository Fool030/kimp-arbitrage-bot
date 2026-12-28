const missing = value => value == null || Number.isNaN(Number(value));
const minus = value => value.replace('-', '−');

export const fmt = (value, digits = 2) => missing(value) ? '—' : minus(Number(value).toLocaleString('en-US', {minimumFractionDigits: digits, maximumFractionDigits: digits}));
export const compact = (value, digits = 6) => missing(value) ? '—' : minus(Number(value).toLocaleString('en-US', {minimumFractionDigits: 0, maximumFractionDigits: digits}));
export const krw = value => value == null ? '—' : `${Number(value) < 0 ? '−' : ''}₩${Math.abs(Number(value)).toLocaleString('en-US', {maximumFractionDigits: 0})}`;
export const signedKrw = value => `${Number(value) > 0 ? '+' : ''}${krw(value)}`;
export const pct = value => value == null ? '—' : `${Number(value) >= 0 ? '+' : ''}${fmt(value, 3)}%`;
export const pctPoint = value => missing(value) ? '—' : `${pct(value)}p`;
export const premium = value => missing(value) ? '—' : `${fmt(value, 2)}%`;
export const signedPct = value => missing(value) ? '—' : `${Number(value) > 0 ? '+' : ''}${fmt(value, 2)}%`;
export const clamp = (value, min, max) => Math.min(Math.max(value, min), max);

export function duration(from, to) {
  const minutes = Math.max(Math.floor((new Date(to) - new Date(from)) / 60_000), 0);
  const days = Math.floor(minutes / 1_440); const hours = Math.floor(minutes % 1_440 / 60);
  if (days) return `${days}d ${hours}h`;
  return hours ? `${hours}h ${minutes % 60}m` : `${minutes}m`;
}
