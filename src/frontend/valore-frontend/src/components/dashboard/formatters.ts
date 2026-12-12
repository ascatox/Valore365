import { STORAGE_KEYS } from './constants';

const PRIVACY_MASK = '******';

const isPrivacyModeEnabled = () => {
  if (typeof window === 'undefined') return false;
  return window.localStorage.getItem(STORAGE_KEYS.privacyModeEnabled) === 'true';
};

/**
 * True when `value` rounds to zero at `decimals` precision (0, -0, -0.004 at
 * 2 decimals...). Such values are displayed as a plain, unsigned zero with a
 * neutral colour: never "-0,00" or "+-0,00%", never red/green.
 */
export const isZeroAtPrecision = (value: number, decimals = 2) =>
  Math.abs(value) < 0.5 / 10 ** decimals;

export const formatNum = (value: number, decimals = 2) =>
  new Intl.NumberFormat('it-IT', {
    useGrouping: 'always',
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  }).format(isZeroAtPrecision(value, decimals) ? 0 : value);

export const formatPct = (value: number) => {
  if (isZeroAtPrecision(value, 2)) return `${formatNum(0, 2)}%`;
  return `${value > 0 ? '+' : ''}${formatNum(value, 2)}%`;
};

export const getVariationColor = (value: number) => {
  if (Number.isNaN(value) || isZeroAtPrecision(value, 2)) return 'gray';
  return value > 0 ? 'green' : 'red';
};

export const formatMoney = (value: number, currency = 'EUR', withSign = false) => {
  if (isPrivacyModeEnabled()) return PRIVACY_MASK;
  const formatter = new Intl.NumberFormat('it-IT', {
    useGrouping: 'always',
    style: 'currency',
    currency,
    maximumFractionDigits: 2,
  });
  const formatted = formatter.format(Math.abs(value));
  if (!withSign) return formatted;
  if (isZeroAtPrecision(value, formatter.resolvedOptions().maximumFractionDigits ?? 2)) return formatted;
  return `${value > 0 ? '+' : value < 0 ? '-' : ''}${formatted}`;
};

/**
 * Null-safe variant of formatMoney — returns 'N/D' for null/undefined/non-finite values.
 */
export const formatMoneyOrNA = (value: number | null | undefined, currency?: string | null) => {
  if (isPrivacyModeEnabled()) return PRIVACY_MASK;
  if (value == null || !Number.isFinite(value)) return 'N/D';
  const formatter = new Intl.NumberFormat('it-IT', {
    useGrouping: 'always',
    style: 'currency',
    currency: currency || 'EUR',
    maximumFractionDigits: 2,
  });
  const digits = formatter.resolvedOptions().maximumFractionDigits ?? 2;
  return formatter.format(isZeroAtPrecision(value, digits) ? 0 : value);
};

export const formatTransactionSideLabel = (side: string) => {
  switch (side) {
    case 'buy': return 'Acquisto';
    case 'sell': return 'Vendita';
    case 'dividend': return 'Dividendo';
    case 'deposit': return 'Deposito';
    case 'withdrawal': return 'Prelievo';
    case 'fee': return 'Commissione';
    case 'interest': return 'Interesse';
    default: return side;
  }
};

export const formatGrossTotal = (quantity: number | string, price: number | string): string => {
  if (isPrivacyModeEnabled()) return PRIVACY_MASK;
  const toNum = (v: number | string | null | undefined): number | null => {
    if (typeof v === 'number') return Number.isFinite(v) ? v : null;
    if (typeof v === 'string') {
      const trimmed = v.trim();
      if (!trimmed) return null;
      const parsed = Number(trimmed.replace(',', '.'));
      return Number.isFinite(parsed) ? parsed : null;
    }
    return null;
  };
  const q = toNum(quantity);
  const p = toNum(price);
  if (q == null || p == null) return '';
  return new Intl.NumberFormat('it-IT', {
    useGrouping: 'always',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(q * p);
};

// Amount a transaction moves: fees and taxes add to a buy and reduce every other side.
export const getTransactionNetTotal = (tx: { side: string; quantity: number; price: number; fees?: number | null; taxes?: number | null }) => {
  const gross = tx.quantity * tx.price;
  const costs = (tx.fees ?? 0) + (tx.taxes ?? 0);
  return tx.side === 'buy' ? gross + costs : gross - costs;
};

export const getTransactionSideColor = (side: string) => {
  switch (side) {
    case 'buy': return 'teal';
    case 'sell': return 'orange';
    case 'dividend': return 'blue';
    default: return 'gray';
  }
};

export const formatShortDate = (value?: string | null) => {
  if (!value) return null;
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return null;
  return dt.toLocaleDateString('it-IT', { day: '2-digit', month: '2-digit', year: 'numeric' });
};

export const formatDateTime = (value?: string | null) => {
  if (!value) return 'N/D';
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return 'N/D';
  return dt.toLocaleString('it-IT', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
};

// Compact Italian relative time for news ("5m fa", "3h fa", "2g fa").
export const formatTimeAgo = (value: string | null | undefined, now: Date = new Date()) => {
  if (!value) return '';
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return '';
  const diffMin = Math.floor((now.getTime() - dt.getTime()) / 60000);
  if (diffMin < 1) return 'ora';
  if (diffMin < 60) return `${diffMin}m fa`;
  const diffHours = Math.floor(diffMin / 60);
  if (diffHours < 24) return `${diffHours}h fa`;
  return `${Math.floor(diffHours / 24)}g fa`;
};
