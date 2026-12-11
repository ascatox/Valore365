import { describe, expect, it } from 'vitest';
import { formatMoney, formatMoneyOrNA, formatNum, formatPct, getVariationColor, isZeroAtPrecision } from './formatters';

describe('zero at the displayed precision', () => {
  it('detects values that round to zero', () => {
    expect(isZeroAtPrecision(0)).toBe(true);
    expect(isZeroAtPrecision(-0)).toBe(true);
    expect(isZeroAtPrecision(-0.004)).toBe(true);
    expect(isZeroAtPrecision(-0.006)).toBe(false);
    expect(isZeroAtPrecision(-0.04, 1)).toBe(true);
  });

  it('formatPct prints an unsigned 0,00% for zero, -0 and tiny values', () => {
    expect(formatPct(0)).toBe('0,00%');
    expect(formatPct(-0)).toBe('0,00%');
    expect(formatPct(-0.004)).toBe('0,00%');
    expect(formatPct(0.004)).toBe('0,00%');
  });

  it('formatPct keeps the sign of non-zero values', () => {
    expect(formatPct(1.234)).toBe('+1,23%');
    expect(formatPct(-1.234)).toBe('-1,23%');
    expect(formatPct(-0.006)).toBe('-0,01%');
  });

  it('formatNum never prints a negative zero', () => {
    expect(formatNum(-0)).toBe('0,00');
    expect(formatNum(-0.004)).toBe('0,00');
    expect(formatNum(-0.04, 1)).toBe('0,0');
  });

  it('getVariationColor is neutral for values displayed as zero', () => {
    expect(getVariationColor(0)).toBe('gray');
    expect(getVariationColor(-0)).toBe('gray');
    expect(getVariationColor(-0.004)).toBe('gray');
    expect(getVariationColor(-0.006)).toBe('red');
    expect(getVariationColor(0.006)).toBe('green');
  });

  it('money values that round to zero have no sign', () => {
    expect(formatMoney(-0.004, 'EUR', true)).not.toMatch(/^[+-]/);
    expect(formatMoney(-1.5, 'EUR', true)).toMatch(/^-/);
    expect(formatMoney(1.5, 'EUR', true)).toMatch(/^\+/);
    expect(formatMoneyOrNA(-0.004, 'EUR')).not.toMatch(/-/);
  });
});
