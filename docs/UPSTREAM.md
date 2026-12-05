# Upstream review

[English](#en) · [Русский](#ru)

<a id="en"></a>

AWG Router Extended diverged from [AWG Router 1.24.0 at `98b740f`](https://github.com/r-slashslash/AWG-Router/commit/98b740f).

### AWG Router 1.25.0

This review used the published [1.25.0 release at `7f1f446`](https://github.com/r-slashslash/AWG-Router/releases/tag/v1.25.0).

| Upstream change | Decision for Extended |
| --- | --- |
| Current speeds requested only for the Clients tab | Adapted from [`d2e8cf4`](https://github.com/r-slashslash/AWG-Router/commit/d2e8cf4). Extended skips the extra AWG query when its browser opts out. Existing API consumers can still read speeds without the new header. Background peak sampling is independent. |
| Docker Compose diagnostics | Adapted from [`397c06c`](https://github.com/r-slashslash/AWG-Router/commit/397c06c). Report the download or checksum error and the attempted distro package, retaining Extended's existing package selection. |
| Cloud metadata block | Adapted the narrowly scoped rule from [`52a545d`](https://github.com/r-slashslash/AWG-Router/commit/52a545d) to deny forwarded VPN traffic to the Alibaba Cloud metadata address. The rest of the routing changes in that commit were kept out of this adaptation. |
| Panel address separate from the VPN endpoint | Our independently developed endpoint and ingress address settings already cover this use case. Upstream's new per-address outgoing routing is a separate capability. |
| Multiple outgoing addresses, DNS interception, encrypted rule DNS and restart traffic guards | These touch route selection, host/container networking and the backup format. Review them as a coordinated change with real host/container tests before importing. |
| ARM64 server image and reduced container privileges | Review together with the managed container and installer migration. The fork currently publishes an amd64 server container and a multi-architecture panel. |
| Connection flushing and policy memoization | Revisit with Extended's owner-aware routes, fallbacks and session handling covered by tests. |

### AWG Router 1.26.0

Core changes reviewed in the [1.25.0 to 1.26.0 comparison](https://github.com/r-slashslash/AWG-Router/compare/v1.25.0...v1.26.0).

| Upstream change | Decision for Extended |
| --- | --- |
| Exit editor, SOCKS5 checks, QUIC classification | The exit editor preserves load-balanced rules even when their first exit matches the one being edited. The SOCKS5 monitor confirms an initial failure after six seconds before publishing it. The domain classifier recognizes supported QUIC long headers with a cleared fixed bit. [`32477ea`](https://github.com/r-slashslash/AWG-Router/commit/32477ea) |
| DNS cache, rule diagnostics, domain lists and TLS | DNS cache entries include permission to use direct fallback. Route diagnostics use packed IPv4 ranges. Each domain list URL has a 16 MiB response limit. The TLS inspector limits the number of records read for one ClientHello. [`cbbf046`](https://github.com/r-slashslash/AWG-Router/commit/cbbf046) |
| Interface polling | Extended already batches AWG and SOCKS5 counter reads. A timed-out interface query now leaves tunnel state intact and allows the health pass to finish. [`152081b`](https://github.com/r-slashslash/AWG-Router/commit/152081b) |
| Separate DNS address set | Domain addresses live in their own nftables table. The DNS proxy waits for the netlink transaction before replying, with an nft command fallback. Reloading routes preserves addresses and expiry. The kernel test checks both a route reload and TTL renewal. [`c566c24`](https://github.com/r-slashslash/AWG-Router/commit/c566c24) |
| Internet reachability beyond AWG | Extended reuses its TLS and QUIC health checks. Three failed rounds can activate fallback after a successful internet check for the same configuration. A private exit can keep routing through a working tunnel, and the node guard freezes the outcome during a shared outage. [`d518902`](https://github.com/r-slashslash/AWG-Router/commit/d518902), [`97d92c5`](https://github.com/r-slashslash/AWG-Router/commit/97d92c5) |
| Installer and release archives | The installer reads the complete APT policy output before checking for a candidate. It requires confirmation from the in-container probe before treating the server config as missing. Extended already locks installation before download and verifies tagged release archives against SHA-256. [`3b007af`](https://github.com/r-slashslash/AWG-Router/commit/3b007af), [`261010b`](https://github.com/r-slashslash/AWG-Router/commit/261010b), [`a4f0999`](https://github.com/r-slashslash/AWG-Router/commit/a4f0999), [`bb30d6f`](https://github.com/r-slashslash/AWG-Router/commit/bb30d6f) |

Extended installer tests cover panel-only updates, custom AWG container and config paths, reconfiguration, and restoration of the previous panel environment after a failed start. Replacing the installer-managed AWG container requires saving its recovery marker first. [`1c6c0cc`](https://github.com/r-slashslash/AWG-Router/commit/1c6c0cc)

Extended selects a release with `AWGR_TAG`. It keeps the panel origin (`AWGR_PANEL_URL`) and VPN endpoint (`AWGR_PUBLIC_HOST`) separate. It locks each installation in its own `data/install.lock` and uses its existing download path. Upstream's `AWGR_LOCK`, `AWGR_LOCKED` and `AWGR_FROM` are tied to the upstream installer and its outgoing-address settings.

Further integration work identified in this release

- DNS interception, encrypted DNS blocking and behavior while the SNI helper is down require checking Extended's DNS settings and strict routing in combination. SOCKS5 without UDP, DNS retry over TCP and encrypted resolver validation are related scenarios. [`dbf247a`](https://github.com/r-slashslash/AWG-Router/commit/dbf247a), [`32477ea`](https://github.com/r-slashslash/AWG-Router/commit/32477ea), [`d518902`](https://github.com/r-slashslash/AWG-Router/commit/d518902)
- Cloud metadata rules for proxied traffic, Docker bridge isolation and host NAT recovery need host and container integration tests. Port changes and backup validation also need coverage for the fork's installer and restore paths. [`53cfde5`](https://github.com/r-slashslash/AWG-Router/commit/53cfde5), [`269d818`](https://github.com/r-slashslash/AWG-Router/commit/269d818), [`5e1d4c4`](https://github.com/r-slashslash/AWG-Router/commit/5e1d4c4), [`1c6c0cc`](https://github.com/r-slashslash/AWG-Router/commit/1c6c0cc), [`8fbfab8`](https://github.com/r-slashslash/AWG-Router/commit/8fbfab8)

When adapting another upstream change, record its commit and the scope in this file and the next release notes. The public fork version stays on its own sequence.

<a id="ru"></a>

## Сравнение с оригиналом

Точка расхождения с оригиналом [AWG Router 1.24.0, коммит `98b740f`](https://github.com/r-slashslash/AWG-Router/commit/98b740f).

### AWG Router 1.25.0

Разбор сделан по опубликованному [релизу 1.25.0, коммит `7f1f446`](https://github.com/r-slashslash/AWG-Router/releases/tag/v1.25.0).

| Изменение оригинала | Решение для Extended |
| --- | --- |
| Опрос текущей скорости только на вкладке «Клиенты» | Перенесено из [`d2e8cf4`](https://github.com/r-slashslash/AWG-Router/commit/d2e8cf4) с адаптацией к ролям. Браузер вне вкладки может пропустить дополнительный запрос к AWG. Запросы без нового заголовка получают скорость как раньше. Сбор пиков в фоне работает отдельно. |
| Диагностика установки Docker Compose | Перенесена из [`397c06c`](https://github.com/r-slashslash/AWG-Router/commit/397c06c). Видно причину сбоя загрузки или проверки суммы и название пакета. Используется выбор пакетов, существовавший в Extended. |
| Защита служебного адреса облака | Из [`52a545d`](https://github.com/r-slashslash/AWG-Router/commit/52a545d) перенесено правило для трафика VPN к служебному адресу Alibaba Cloud. Остальные изменения маршрутизации из этого коммита требуют отдельного разбора. |
| Раздельные адреса панели и VPN | Форк уже умеет отдельно задавать адрес панели и входной адрес в конфигурациях. Выбор исходящего IP для конкретного маршрута в апстриме добавляет другую возможность. |
| Несколько исходящих IP, перехват DNS, шифрованный DNS правил, защита при перезапуске | Это меняет выбор маршрутов и работу сети на хосте и в контейнере. Для переноса нужны реальные сетевые проверки на обоих режимах и проверка восстановления из копии. |
| Серверный образ arm64 и снижение привилегий контейнера | Требуется отдельная проверка миграции управляемого контейнера. Сейчас готовый образ VPN-сервера в выпуске форка ориентирован на amd64. |
| Закрытие соединений при ручной смене маршрута и кеш политик | Нужны проверки на закреплениях, резервировании и правилах с учётом владельца выхода. |

### AWG Router 1.26.0

Разбор ядра по [сравнению версий 1.25.0 и 1.26.0](https://github.com/r-slashslash/AWG-Router/compare/v1.25.0...v1.26.0).

| Изменение оригинала | Решение для Extended |
| --- | --- |
| Редактор выхода, проверки SOCKS5, распознавание QUIC | Редактор сохраняет правила с балансировкой, даже если изменяемый выход стоит в них первым. Первую ошибку SOCKS5 проверяем повторно через шесть секунд. Обработчик доменных правил распознаёт длинные заголовки поддерживаемых версий QUIC со сброшенным фиксированным битом. [`32477ea`](https://github.com/r-slashslash/AWG-Router/commit/32477ea) |
| Кеш DNS, проверка маршрута, доменные списки и TLS | Кеш DNS учитывает разрешение на прямой резервный запрос. «Проверка маршрута» хранит диапазоны IPv4 в компактном виде. Размер ответа на каждый URL доменного списка ограничен 16 МиБ. Обработчик TLS ограничивает число записей в одном ClientHello. [`cbbf046`](https://github.com/r-slashslash/AWG-Router/commit/cbbf046) |
| Опрос интерфейсов | Extended уже читает счётчики AWG и SOCKS5 пакетно. Теперь после таймаута запроса интерфейсов состояние туннелей сохраняется и опрос выходов доходит до конца. [`152081b`](https://github.com/r-slashslash/AWG-Router/commit/152081b) |
| Отдельный набор адресов из DNS | Адреса доменов живут в своей таблице nftables. DNS отвечает после успешной записи через netlink или резервную команду nft. Пересборка маршрутов сохраняет адреса и сроки. Тест в ядре проверяет пересборку и продление срока адреса. [`c566c24`](https://github.com/r-slashslash/AWG-Router/commit/c566c24) |
| Доступность Интернета за выходом AWG | Extended использует существующие проверки TLS и QUIC. Три неудачные проверки переводят выход на резерв, если с его конфигурацией Интернет ранее отвечал. Выход во внутреннюю сеть продолжает работать по рукопожатию, а защита ноды сохраняет последнее решение во время общего сбоя. [`d518902`](https://github.com/r-slashslash/AWG-Router/commit/d518902), [`97d92c5`](https://github.com/r-slashslash/AWG-Router/commit/97d92c5) |
| Установщик и архивы релиза | Установщик проверяет кандидата в полном выводе APT. Отсутствие конфигурации сервера подтверждается отдельным кодом завершения проверки внутри контейнера. Форк уже использует блокировку параллельной установки до скачивания и проверяет архивы релизов по SHA-256. [`3b007af`](https://github.com/r-slashslash/AWG-Router/commit/3b007af), [`261010b`](https://github.com/r-slashslash/AWG-Router/commit/261010b), [`a4f0999`](https://github.com/r-slashslash/AWG-Router/commit/a4f0999), [`bb30d6f`](https://github.com/r-slashslash/AWG-Router/commit/bb30d6f) |

Тесты установщика Extended покрывают обновление только панели, пользовательские имя контейнера и путь к конфигурации, перенастройку и возврат прежнего окружения при сбое запуска. Обновление управляемого контейнера AWG начинается после записи отметки восстановления. [`1c6c0cc`](https://github.com/r-slashslash/AWG-Router/commit/1c6c0cc)

Extended выбирает релиз через `AWGR_TAG`. Адрес панели (`AWGR_PANEL_URL`) и адрес VPN (`AWGR_PUBLIC_HOST`) задаются отдельно. Блокировка привязана к каталогу установки через `data/install.lock`. Переменные апстрима `AWGR_LOCK`, `AWGR_LOCKED` и `AWGR_FROM` относятся к его установщику и выбору исходящего адреса.

Что требует отдельной проверки перед переносом

- Перехват DNS, блокировка шифрованного DNS и поведение при недоступном обработчике SNI зависят от сочетания настройки DNS и строгой маршрутизации. Отдельные сценарии нужны для SOCKS5 без UDP, повтора DNS по TCP и проверки шифрованного DNS при сохранении настроек сервера. [`dbf247a`](https://github.com/r-slashslash/AWG-Router/commit/dbf247a), [`32477ea`](https://github.com/r-slashslash/AWG-Router/commit/32477ea), [`d518902`](https://github.com/r-slashslash/AWG-Router/commit/d518902)
- Защита служебных адресов облака для проксируемого трафика, изоляция сети Docker и восстановление NAT требуют сетевых тестов на хосте и в контейнере. Для смены порта и проверки резервных копий нужны сценарии нашего установщика и восстановления. [`53cfde5`](https://github.com/r-slashslash/AWG-Router/commit/53cfde5), [`269d818`](https://github.com/r-slashslash/AWG-Router/commit/269d818), [`5e1d4c4`](https://github.com/r-slashslash/AWG-Router/commit/5e1d4c4), [`1c6c0cc`](https://github.com/r-slashslash/AWG-Router/commit/1c6c0cc), [`8fbfab8`](https://github.com/r-slashslash/AWG-Router/commit/8fbfab8)

Точечные заимствования отмечаем ссылкой на коммит и описанием перенесённой части здесь и в заметках к выпуску. Версии форка развиваются в своей серии.
