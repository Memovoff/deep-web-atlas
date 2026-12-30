import { describe, expect, it } from 'vitest';
import { countLabel, formatConfidence, plural, shortUrl, truncateText } from './format';

describe('format helpers', () => {
  it('declines Russian plurals correctly', () => {
    expect(plural(1, ['объект', 'объекта', 'объектов'])).toBe('объект');
    expect(plural(2, ['объект', 'объекта', 'объектов'])).toBe('объекта');
    expect(plural(5, ['объект', 'объекта', 'объектов'])).toBe('объектов');
    expect(plural(11, ['объект', 'объекта', 'объектов'])).toBe('объектов');
    expect(plural(21, ['объект', 'объекта', 'объектов'])).toBe('объект');
    expect(plural(0, ['связь', 'связи', 'связей'])).toBe('связей');
  });

  it('formats counts with non-breaking Russian thousands separators', () => {
    const label = countLabel(1200, ['объект', 'объекта', 'объектов']);
    expect(label.replace(/\s/g, ' ')).toMatch(/^1[\s\u00a0]200 объектов$/);
  });

  it('shortens URLs and text predictably', () => {
    expect(shortUrl('https://www.example.org/path/')).toBe('example.org/path');
    expect(shortUrl('https://example.org/' + 'a'.repeat(100), 20)).toHaveLength(20);
    expect(shortUrl(null)).toBe('');
    expect(truncateText('  много   пробелов  ', 50)).toBe('много пробелов');
    expect(truncateText('абвгдеёжзийклмнопрстуфхцчшщъыьэюя', 10)).toBe('абвгдеёжз…');
  });

  it('formats confidence as a percentage', () => {
    expect(formatConfidence(0.456)).toBe('46%');
    expect(formatConfidence(null)).toBe('—');
  });
});
