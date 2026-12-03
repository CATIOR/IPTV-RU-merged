export interface SourceReport {
  id: string;
  name: string;
  type: 'remote' | 'local' | string;
  url: string;
  priority: number;
  status: 'ok' | 'error' | 'disabled' | 'missing' | string;
  downloaded_streams: number;
  error: string | null;
}

export interface GroupReport {
  name: string;
  main_streams: number;
  main_channels: number;
  jellyfin_channels: number;
}

export interface StatsData {
  updated_at_utc: string;
  updated_at_msk: string;
  check_mode: string;
  epg: {
    primary: string;
    fallback: string;
  };
  sources: SourceReport[];
  pipeline_summary: {
    total_downloaded: number;
    duplicates_removed: number;
    filtered_out_total: number;
    filtered_breakdown: Record<string, number>;
    max_mirrors_per_channel: number;
  };
  playlists: {
    main: {
      filename: string;
      total_streams: number;
      unique_channels: number;
    };
    jellyfin: {
      filename: string;
      total_channels: number;
    };
  };
  groups: GroupReport[];
}

export interface CopyLinkItem {
  id: string;
  label: string;
  subtitle: string;
  url: string;
}

export const PLAYLIST_LINKS: CopyLinkItem[] = [
  {
    id: 'main',
    label: 'IPTV-плееры (TiviMate, Televizo, OTT Navigator, VLC)',
    subtitle: 'merged_final_perfect.m3u — до 3 лучших зеркал на канал',
    url: 'https://raw.githubusercontent.com/CATIOR/IPTV-RU-merged/main/merged_final_perfect.m3u',
  },
  {
    id: 'jellyfin',
    label: 'Jellyfin Live TV',
    subtitle: 'merged_jellyfin.m3u — 1 лучший поток на канал, уникальные tvg-id и tvg-chno',
    url: 'https://raw.githubusercontent.com/CATIOR/IPTV-RU-merged/main/merged_jellyfin.m3u',
  },
  {
    id: 'epg',
    label: 'EPG для Jellyfin и IPTV-плееров (XMLTV)',
    subtitle: 'Основной рабочий телегид iptvx.one',
    url: 'https://iptvx.one/epg/epg.xml.gz',
  },
];

export function formatSourceStatus(status: string): { label: string; tone: 'ok' | 'warn' | 'muted' } {
  switch (status) {
    case 'ok':
      return { label: 'Доступен', tone: 'ok' };
    case 'error':
      return { label: 'Недоступен', tone: 'warn' };
    case 'disabled':
      return { label: 'Отключён', tone: 'muted' };
    case 'missing':
      return { label: 'Не найден', tone: 'muted' };
    default:
      return { label: status, tone: 'muted' };
  }
}

export function computeBarPercent(value: number, maxValue: number): number {
  if (maxValue <= 0 || value <= 0) return 0;
  return Math.min(100, Math.round((value / maxValue) * 100));
}

export function getActiveSourceCount(sources: SourceReport[]): { ok: number; total: number } {
  const remoteOrEnabled = sources.filter((s) => s.status !== 'disabled');
  const ok = remoteOrEnabled.filter((s) => s.status === 'ok').length;
  return { ok, total: remoteOrEnabled.length };
}
