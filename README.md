# CATIOR/IPTV-RU-merged

Автоматизированный Python-пайплайн для сборки, нормализации, дедупликации и валидации русскоязычных IPTV-плейлистов с автообновлением через GitHub Actions каждые 12 часов.

## Прямые ссылки на плейлисты и EPG

| Назначение | URL |
| --- | --- |
| **Основной плейлист** (TiviMate, Televizo, OTT Navigator, VLC — до 3 зеркал на канал) | `https://raw.githubusercontent.com/CATIOR/IPTV-RU-merged/main/merged_final_perfect.m3u` |
| **Jellyfin Live TV** (ровно 1 лучший поток на канал, уникальные `tvg-id`, сквозной `tvg-chno`) | `https://raw.githubusercontent.com/CATIOR/IPTV-RU-merged/main/merged_jellyfin.m3u` |
| **EPG (телепрограмма, основной)** | `https://iptvx.one/epg/epg.xml.gz` |
| **EPG (резервный)** | `http://epg.it999.ru/epg2.xml.gz` |

---

## Подключение к плеерам

### Jellyfin Live TV
1. Откройте **Панель управления → Прямое ТВ (Live TV) → Добавить тюнер → M3U Tuner**.
2. В поле **Файл или URL** вставьте:
   ```
   https://raw.githubusercontent.com/CATIOR/IPTV-RU-merged/main/merged_jellyfin.m3u
   ```
3. В разделе **Поставщики телепрограммы (TV Guide Data Providers) → Добавить → XMLTV** укажите:
   ```
   https://iptvx.one/epg/epg.xml.gz
   ```
4. Нажмите **Обновить данные телегида (Refresh Guide)**. Благодаря уникальным `tvg-id` и 1 потоку на канал обходится баг Jellyfin #10561 с дублями каналов.

### Televizo / TiviMate / OTT Navigator
1. Добавьте новый плейлист по URL:
   ```
   https://raw.githubusercontent.com/CATIOR/IPTV-RU-merged/main/merged_final_perfect.m3u
   ```
2. EPG подтянется автоматически из заголовка `#EXTM3U url-tvg="..."`. При необходимости вручную укажите `https://iptvx.one/epg/epg.xml.gz`.
3. Включите автообновление плейлиста раз в 12–24 часа.

---

## Структура репозитория

```text
├── config/
│   ├── sources.yaml              # Список доноров, EPG и лимиты (min_channels, max_mirrors)
│   ├── blacklist.yaml            # Перепутанные потоки, мусорные заглушки, 18+ фильтры
│   ├── channel_catalog.json      # Канонический словарь каналов (tvg_id, логотипы, 12 групп)
│   └── custom_channels.m3u       # Ручные каналы пользователя (приоритет 0)
├── scripts/
│   ├── iptv_lib.py               # Парсер M3U, нормализатор, скоринг, дедупликатор, рендерер
│   ├── bootstrap_catalog.py      # Одноразовый бутстрап словаря из эталонного M3U
│   ├── merge_iptv.py             # Главный CLI-скрипт сборки плейлистов и stats.json
│   ├── validate_playlists.py     # Автотесты выходных M3U (UTF-8, >=300, 0 дублей)
│   ├── test_pipeline.py          # Модульные тесты (unittest)
│   └── requirements.txt          # PyYAML, requests (скрипты работают и без них на stdlib)
├── .github/workflows/
│   └── update-playlist.yml       # Автосборка по расписанию (0 */12 * * *) и вручную
├── docs/stats.json               # JSON-отчёт последней сборки (дублируется в public/stats.json)
├── merged_final_perfect.m3u      # Основной плейлист
└── merged_jellyfin.m3u           # Плейлист для Jellyfin
```

---

## Локальный запуск

```bash
# Установка зависимостей (опционально — скрипты умеют работать и на чистом Python 3.11+ stdlib)
pip install -r scripts/requirements.txt

# Запуск модульных тестов
python3 -m unittest scripts/test_pipeline.py -v

# Живая многопоточная проверка потоков (режим по умолчанию — 40 потоков, 512Б + защита RU-CDN)
python3 scripts/merge_iptv.py --check-mode probe

# Быстрый режим без сетевого прозвона (только синтаксис, истёкшие токены и DNS)
python3 scripts/merge_iptv.py --check-mode safe

# Валидация итоговых плейлистов
python3 scripts/validate_playlists.py
```

---

## Добавление своих источников и каналов

- **Новый источник M3U**: добавьте блок в `config/sources.yaml` (или переключите `enabled: false` для отключения).
- **Свои каналы**: допишите их в `config/custom_channels.m3u` — они попадут в оба плейлиста с высшим приоритетом (`priority: 0`).
- **Блокировка перепутанного потока**: добавьте правило `channel_pattern` + `url_substring` в `config/blacklist.yaml`.
