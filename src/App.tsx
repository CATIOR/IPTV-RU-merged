import { useEffect, useState } from 'react';
import {
  PLAYLIST_LINKS,
  type StatsData,
  computeBarPercent,
  formatSourceStatus,
  getActiveSourceCount,
} from './utils/stats';

async function copyTextToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback below
  }
  try {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    document.body.appendChild(textarea);
    textarea.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(textarea);
    return ok;
  } catch {
    return false;
  }
}

export function App() {
  const [stats, setStats] = useState<StatsData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    fetch('./stats.json', { cache: 'no-store' })
      .then((res) => {
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        return res.json() as Promise<StatsData>;
      })
      .then((data) => {
        if (active) {
          setStats(data);
          setLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setError(err instanceof Error ? err.message : 'Ошибка загрузки stats.json');
          setLoading(false);
        }
      });
    return () => {
      active = false;
    };
  }, []);

  const handleCopy = async (id: string, url: string) => {
    await copyTextToClipboard(url);
    setCopiedId(id);
    window.setTimeout(() => {
      setCopiedId((prev) => (prev === id ? null : prev));
    }, 2000);
  };

  const maxGroupStreams = stats
    ? Math.max(...stats.groups.map((g) => g.main_streams), 1)
    : 1;
  const activeSources = stats ? getActiveSourceCount(stats.sources) : { ok: 0, total: 0 };

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <main className="mx-auto max-w-5xl px-4 py-8 sm:px-6 lg:px-8">
        <header className="mb-8 flex flex-col gap-3 border-b border-slate-200 pb-6 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <p className="font-mono text-xs font-medium tracking-wide text-slate-500 uppercase">
              CATIOR / IPTV-RU-merged
            </p>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight text-slate-900">
              Статус сборки IPTV-плейлистов
            </h1>
          </div>
          {stats && (
            <div className="text-sm text-slate-600 sm:text-right">
              <p className="font-medium text-slate-900">Обновлено: {stats.updated_at_msk}</p>
              <p className="font-mono text-xs text-slate-500">
                UTC: {stats.updated_at_utc} · режим проверки: {stats.check_mode}
              </p>
            </div>
          )}
        </header>

        <section aria-labelledby="links-heading" className="mb-8">
          <h2 id="links-heading" className="mb-3 text-sm font-semibold tracking-wide text-slate-700 uppercase">
            Прямые ссылки на плейлисты и EPG
          </h2>
          <div className="divide-y divide-slate-200 overflow-hidden rounded-lg border border-slate-200 bg-white">
            {PLAYLIST_LINKS.map((item) => {
              const isCopied = copiedId === item.id;
              return (
                <div
                  key={item.id}
                  className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium text-slate-900">{item.label}</p>
                    <p className="text-xs text-slate-500">{item.subtitle}</p>
                    <code className="mt-1.5 block truncate rounded bg-slate-100 px-2 py-1 font-mono text-xs text-slate-700">
                      {item.url}
                    </code>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleCopy(item.id, item.url)}
                    aria-label={`Скопировать ссылку: ${item.label}`}
                    className={`shrink-0 cursor-pointer rounded-md border px-3.5 py-2 text-xs font-medium transition-colors ${
                      isCopied
                        ? 'border-emerald-600 bg-emerald-600 text-white'
                        : 'border-slate-300 bg-white text-slate-800 hover:bg-slate-100'
                    }`}
                  >
                    {isCopied ? 'Скопировано' : 'Копировать URL'}
                  </button>
                </div>
              );
            })}
          </div>
        </section>

        {loading && (
          <div className="rounded-lg border border-slate-200 bg-white p-6 text-sm text-slate-600">
            Загрузка отчёта последней сборки (stats.json)...
          </div>
        )}

        {error && (
          <div
            role="alert"
            className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800"
          >
            Не удалось загрузить данные сборки: {error}
          </div>
        )}

        {stats && (
          <>
            <section aria-labelledby="summary-heading" className="mb-8">
              <h2 id="summary-heading" className="sr-only">
                Сводные показатели
              </h2>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-lg border border-slate-200 bg-white p-4">
                  <p className="text-xs font-medium text-slate-500">merged_final_perfect.m3u</p>
                  <p className="mt-1 text-2xl font-semibold text-slate-900">
                    {stats.playlists.main.total_streams}
                  </p>
                  <p className="mt-0.5 text-xs text-slate-500">
                    потоков · {stats.playlists.main.unique_channels} уник. каналов
                  </p>
                </div>

                <div className="rounded-lg border border-slate-200 bg-white p-4">
                  <p className="text-xs font-medium text-slate-500">merged_jellyfin.m3u</p>
                  <p className="mt-1 text-2xl font-semibold text-slate-900">
                    {stats.playlists.jellyfin.total_channels}
                  </p>
                  <p className="mt-0.5 text-xs text-slate-500">
                    каналов · 1 поток / уник. tvg-id
                  </p>
                </div>

                <div className="rounded-lg border border-slate-200 bg-white p-4">
                  <p className="text-xs font-medium text-slate-500">Источники</p>
                  <p className="mt-1 text-2xl font-semibold text-slate-900">
                    {activeSources.ok} / {activeSources.total}
                  </p>
                  <p className="mt-0.5 text-xs text-slate-500">
                    скачано {stats.pipeline_summary.total_downloaded} потоков
                  </p>
                </div>

                <div className="rounded-lg border border-slate-200 bg-white p-4">
                  <p className="text-xs font-medium text-slate-500">Очистка</p>
                  <p className="mt-1 text-2xl font-semibold text-slate-900">
                    {stats.pipeline_summary.filtered_out_total + stats.pipeline_summary.duplicates_removed}
                  </p>
                  <p className="mt-0.5 text-xs text-slate-500">
                    отсеяно: {stats.pipeline_summary.filtered_out_total} · дубли:{' '}
                    {stats.pipeline_summary.duplicates_removed}
                  </p>
                </div>
              </div>
            </section>

            <section aria-labelledby="sources-heading" className="mb-8">
              <h2 id="sources-heading" className="mb-3 text-sm font-semibold tracking-wide text-slate-700 uppercase">
                Статус источников
              </h2>
              <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
                <table className="w-full border-collapse text-left text-sm">
                  <thead>
                    <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-500 uppercase">
                      <th className="px-4 py-2.5">Источник</th>
                      <th className="px-4 py-2.5">Приоритет</th>
                      <th className="px-4 py-2.5">Статус</th>
                      <th className="px-4 py-2.5 text-right">Потоков</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200">
                    {stats.sources.map((src) => {
                      const st = formatSourceStatus(src.status);
                      const statusClass =
                        st.tone === 'ok'
                          ? 'text-emerald-700'
                          : st.tone === 'warn'
                            ? 'text-amber-700'
                            : 'text-slate-500';
                      return (
                        <tr key={src.id}>
                          <td className="px-4 py-3">
                            <p className="font-medium text-slate-900">{src.name}</p>
                            <p className="font-mono text-xs text-slate-500 break-all">{src.url}</p>
                          </td>
                          <td className="px-4 py-3 font-mono text-xs text-slate-600">{src.priority}</td>
                          <td className="px-4 py-3 whitespace-nowrap">
                            <span className={`font-medium ${statusClass}`}>{st.label}</span>
                            {src.error && (
                              <span className="block font-mono text-xs text-slate-500">{src.error}</span>
                            )}
                          </td>
                          <td className="px-4 py-3 text-right font-mono text-slate-800">
                            {src.downloaded_streams}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>

            <section aria-labelledby="groups-heading">
              <h2 id="groups-heading" className="mb-3 text-sm font-semibold tracking-wide text-slate-700 uppercase">
                Разбивка по 12 категориям
              </h2>
              <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
                <table className="w-full border-collapse text-left text-sm">
                  <thead>
                    <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-500 uppercase">
                      <th className="px-4 py-2.5">#</th>
                      <th className="px-4 py-2.5">Категория</th>
                      <th className="hidden px-4 py-2.5 sm:table-cell">Доля</th>
                      <th className="px-4 py-2.5 text-right">Основной (потоки)</th>
                      <th className="px-4 py-2.5 text-right">Jellyfin (каналы)</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200">
                    {stats.groups.map((grp, index) => {
                      const pct = computeBarPercent(grp.main_streams, maxGroupStreams);
                      return (
                        <tr key={grp.name}>
                          <td className="px-4 py-2.5 font-mono text-xs text-slate-400">{index + 1}</td>
                          <td className="px-4 py-2.5 font-medium text-slate-900">{grp.name}</td>
                          <td className="hidden w-48 px-4 py-2.5 sm:table-cell">
                            <div className="h-2 w-full overflow-hidden rounded bg-slate-100">
                              <div
                                className="h-full rounded bg-slate-700"
                                style={{ width: `${pct}%` }}
                              />
                            </div>
                          </td>
                          <td className="px-4 py-2.5 text-right font-mono text-slate-800">
                            {grp.main_streams}
                          </td>
                          <td className="px-4 py-2.5 text-right font-mono text-slate-800">
                            {grp.jellyfin_channels}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </main>
    </div>
  );
}

export default App;
