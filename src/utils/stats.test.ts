import test from 'node:test';
import assert from 'node:assert/strict';
import {
  PLAYLIST_LINKS,
  computeBarPercent,
  formatSourceStatus,
  getActiveSourceCount,
} from './stats';

test('PLAYLIST_LINKS exposes exact main, jellyfin, and EPG URLs', () => {
  const byId = Object.fromEntries(PLAYLIST_LINKS.map((l) => [l.id, l.url]));
  assert.equal(
    byId.main,
    'https://raw.githubusercontent.com/CATIOR/IPTV-RU-merged/main/merged_final_perfect.m3u',
  );
  assert.equal(
    byId.jellyfin,
    'https://raw.githubusercontent.com/CATIOR/IPTV-RU-merged/main/merged_jellyfin.m3u',
  );
  assert.equal(byId.epg, 'https://iptvx.one/epg/epg.xml.gz');
});

test('formatSourceStatus maps statuses to readable Russian labels', () => {
  assert.deepEqual(formatSourceStatus('ok'), { label: 'Доступен', tone: 'ok' });
  assert.deepEqual(formatSourceStatus('error'), { label: 'Недоступен', tone: 'warn' });
  assert.deepEqual(formatSourceStatus('disabled'), { label: 'Отключён', tone: 'muted' });
});

test('computeBarPercent clamps percentages cleanly', () => {
  assert.equal(computeBarPercent(0, 100), 0);
  assert.equal(computeBarPercent(50, 100), 50);
  assert.equal(computeBarPercent(150, 100), 100);
  assert.equal(computeBarPercent(10, 0), 0);
});

test('getActiveSourceCount excludes disabled sources', () => {
  const res = getActiveSourceCount([
    { id: 'a', name: 'A', type: 'remote', url: '', priority: 1, status: 'ok', downloaded_streams: 100, error: null },
    { id: 'b', name: 'B', type: 'remote', url: '', priority: 2, status: 'error', downloaded_streams: 0, error: 'HTTP 404' },
    { id: 'c', name: 'C', type: 'remote', url: '', priority: 3, status: 'disabled', downloaded_streams: 0, error: null },
  ]);
  assert.deepEqual(res, { ok: 1, total: 2 });
});
