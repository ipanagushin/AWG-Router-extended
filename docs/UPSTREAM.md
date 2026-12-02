# Upstream review

[English](#en) · [Русский](#ru)

<a id="en"></a>

AWG Router Extended diverged from [AWG Router 1.24.0 at `98b740f`](https://github.com/r-slashslash/AWG-Router/commit/98b740f). This review used the published [1.25.0 release at `7f1f446`](https://github.com/r-slashslash/AWG-Router/releases/tag/v1.25.0).

| Upstream change | Decision for Extended |
| --- | --- |
| Current speeds requested only for the Clients tab | Adapted from [`d2e8cf4`](https://github.com/r-slashslash/AWG-Router/commit/d2e8cf4). Extended skips the extra AWG query when its browser opts out. Existing API consumers can still read speeds without the new header. Background peak sampling is independent. |
| Docker Compose diagnostics | Adapted from [`397c06c`](https://github.com/r-slashslash/AWG-Router/commit/397c06c). Report the download or checksum error and the attempted distro package, retaining Extended's existing package selection. |
| Cloud metadata block | Adapted the narrowly scoped rule from [`52a545d`](https://github.com/r-slashslash/AWG-Router/commit/52a545d) to deny forwarded VPN traffic to the Alibaba Cloud metadata address. The rest of the routing changes in that commit were kept out of this adaptation. |
| Panel address separate from the VPN endpoint | Our independently developed endpoint and ingress address settings already cover this use case. Upstream's new per-address outgoing routing is a separate capability. |
| Multiple outgoing addresses, DNS interception, encrypted rule DNS and restart traffic guards | These touch route selection, host/container networking and the backup format. Review them as a coordinated change with real host/container tests before importing. |
| ARM64 server image and reduced container privileges | Review together with the managed container and installer migration. The fork currently publishes an amd64 server container and a multi-architecture panel. |
| Connection flushing and policy memoization | Revisit with Extended's owner-aware routes, fallbacks and session handling covered by tests. |

When adapting another upstream change, record its commit and the scope in this file and the next release notes. The public fork version stays on its own sequence.

<a id="ru"></a>

## Сравнение с оригиналом

Точка расхождения с оригиналом [AWG Router 1.24.0, коммит `98b740f`](https://github.com/r-slashslash/AWG-Router/commit/98b740f). Разбор сделан по опубликованному [релизу 1.25.0, коммит `7f1f446`](https://github.com/r-slashslash/AWG-Router/releases/tag/v1.25.0).

| Изменение оригинала | Решение для Extended |
| --- | --- |
| Опрос текущей скорости только на вкладке «Клиенты» | Перенесено из [`d2e8cf4`](https://github.com/r-slashslash/AWG-Router/commit/d2e8cf4) с адаптацией к ролям. Браузер вне вкладки может пропустить дополнительный запрос к AWG. Запросы без нового заголовка получают скорость как раньше. Сбор пиков в фоне работает отдельно. |
| Диагностика установки Docker Compose | Перенесена из [`397c06c`](https://github.com/r-slashslash/AWG-Router/commit/397c06c). Видно причину сбоя загрузки или проверки суммы и название пакета. Используется выбор пакетов, существовавший в Extended. |
| Защита служебного адреса облака | Из [`52a545d`](https://github.com/r-slashslash/AWG-Router/commit/52a545d) перенесено правило для трафика VPN к служебному адресу Alibaba Cloud. Остальные изменения маршрутизации из этого коммита требуют отдельного разбора. |
| Раздельные адреса панели и VPN | Форк уже умеет отдельно задавать адрес панели и входной адрес в конфигурациях. Выбор исходящего IP для конкретного маршрута в апстриме добавляет другую возможность. |
| Несколько исходящих IP, перехват DNS, шифрованный DNS правил, защита при перезапуске | Это меняет выбор маршрутов и работу сети на хосте и в контейнере. Для переноса нужны реальные сетевые проверки на обоих режимах и проверка восстановления из копии. |
| Серверный образ arm64 и снижение привилегий контейнера | Требуется отдельная проверка миграции управляемого контейнера. Сейчас готовый образ VPN-сервера в выпуске форка ориентирован на amd64. |
| Закрытие соединений при ручной смене маршрута и кеш политик | Нужны проверки на закреплениях, резервировании и правилах с учётом владельца выхода. |

Точечные заимствования отмечаем ссылкой на коммит и описанием перенесённой части здесь и в заметках к выпуску. Версии форка развиваются в своей серии.
