# AWG Router Extended changelog

[English](#en) · [Русский](#ru)

<a id="en"></a>

## 2.4.0

- Separate UDP uncertainty and measured load from outages. Compare latency at similar traffic levels, batch history writes and cache eligible established routes.
- **Telegram.** System and group menus show the same quality indicators and one-hour history. Measured load and unconfirmed UDP replies keep an exit in the available count. Manual checks test only the selected exit. Alerts no longer assume clients switched to a fallback.

[Release notes and upgrade instructions](release-notes/v2.4.0.md#en)

## 2.3.6

- Edit, reschedule and copy Telegram campaigns. Track exit alerts per recipient and retry without holding up other chats. Compare monthly group traffic with `/top` and export a shareable image.

[Release notes and upgrade instructions](release-notes/v2.3.6.md#en)

## 2.3.5

- Reduce per-packet accounting work with grouped counters and shared IP sets. Optional lightweight statistics pauses per-rule totals while keeping quota safeguards.
- Show packet rates, host softirq, steal, MTU and queues. Spread exit checks under load.

[Release notes and upgrade instructions](release-notes/v2.3.5.md#en)

## 2.3.4

- Skip per-exit MSS lookups on data packets and stagger direct and tunnel checks.
- Review CPU and exit throughput alongside individual checks. The panel distinguishes isolated and repeated misses.

[Release notes and upgrade instructions](release-notes/v2.3.4.md#en)

## 2.3.3

- Up to eight simultaneous exit checks share one Python process to reduce periodic CPU spikes. Each exit retains its routing mark and interface.
- TCP DNS connections use TCP_NODELAY. The domain handler stops reading empty TLS handshake records.

[Release notes and upgrade instructions](release-notes/v2.3.3.md#en)

## 2.3.2

- The Telegram broadcast editor supports Markdown with formatting buttons and a live preview. Formatting also works in image captions and recurring broadcasts. Existing plain-text campaigns retain their content.
- System administrators can issue and revoke read-only API tokens for the count of enabled group accounts. The report returns one number.

[Release notes and upgrade instructions](release-notes/v2.3.2.md#en)

## 2.3.1

- Telegram cards and the fallback image now use the same name and logo as the web panel.
- The bot shows exit statistics and the last hour of exit checks as images. The monthly report can compare downloaded and uploaded traffic by client. Important statuses stay visible in the message, and statistics are available as text if the bot cannot show an image.

[Release notes and upgrade instructions](release-notes/v2.3.1.md#en)

## 2.3.0

- Group administrators can connect Telegram from **Account → Notifications** and manage their group's clients, exits and delegation in the bot. A Telegram account linked to both roles can switch between system and group menus.
- Group notifications cover client access, exit health, balancing, sign-ins and monthly traffic. The system administrator can set group-wide policies independently of personal subscriptions.
- System administrators can preview and send text or image broadcasts now or on a schedule. An automatic Telegram route uses the shared exit pool. Startup broadcasts wait five minutes and require VPN readiness.
- Backups preserve Telegram links and broadcast schedules, including images and the time zone. Restored broadcasts are paused.

[Full release notes and upgrade instructions](release-notes/v2.3.0.md#en)

## 2.2.0

- Sort clients by name, activity, default exit or monthly traffic. The desktop table and mobile menu show the active sort. The online filter can be toggled independently.
- Group administrators can change their own password by confirming the current password.
- Dashboard, client and exit views use compact controls, a shared delegation icon, responsive dialogs and consistent history layouts. The demo and README screenshots now show representative group and system administrator scenarios.
- Editing an exit preserves load-balanced routing rules. A transient SOCKS5 failure is rechecked before failover, and interface polling timeouts no longer abort the health pass.
- DNS cache entries respect each rule's fallback settings. Route diagnostics use less memory for IPv4 lists, and the domain handler limits download size and TLS inspection work.
- The installer protects existing AWG containers during temporary Docker errors and detects APT package candidates reliably.
- Domain addresses survive routing reloads, and DNS replies wait for the nftables set update. AWG exits use the existing TLS and QUIC probes to distinguish lost internet access from a working private tunnel.
- Updates preserve custom AWG container, configuration path and interface settings. Reconfiguration checks the configured server before making changes.

[Full release notes, upstream credits and upgrade instructions](release-notes/v2.2.0.md#en)

## 2.1.1

- Delegated exits now appear alongside owned exits. Recipients can manage the shared exit and view its availability history.

[Full release notes and upgrade instructions](release-notes/v2.1.1.md#en)

## 2.1.0

- Share an owned VPN exit with specific administrator groups. Their clients can use it in automatic routing or pin to it. The panel shows which clients and groups would be affected before access is revoked.
- System administrators can move an automatically routed client to another eligible exit. IP and domain rules can follow the same automatic exit as the client.
- The dashboard shows VPN node health, exit availability and a history of transport, ICMP, TLS and QUIC checks. During a detected shared outage, the node guard pauses discretionary moves while allowing necessary failover.
- Client speed charts show peaks for the local hour, day and month. The dashboard has updated exit and balancing history views.

[Full release notes and upgrade instructions](release-notes/v2.1.0.md#en)

## 2.0.0

First public release in the fork's own version series. AWG Router Extended started from [AWG Router 1.24.0](https://github.com/r-slashslash/AWG-Router/releases/tag/v1.24.0).

### Groups and routing

- Run multiple groups in one AmneziaWG installation. Group administrators manage their own clients and exits. The system administrator controls access to the shared exit pool.
- Automatic routing prefers the group's own exits and uses the shared pool when eligible. For a pinned exit, choose automatic fallback or traffic blocking. The balancer looks for sustained congestion and avoids moving a lone active client just because it fills the channel.
- See the default exit and route failures in the client list. The pool shows active client counts and exit availability. Tap or hover over the status dot to see latency.

### Statistics and administration

- See hourly and daily speed peaks, lifetime traffic and monthly traffic by exit in each client card. The group overview shows its own and guest clients currently using the group's exits.
- The balancing journal explains switches and their result. Groups can browse seven days of their own events. The system administrator can export up to 30 days in CSV or JSON Lines.
- Groups without a working exit get a warning and a configurable grace period before clients are paused. An available exit or an exception clears the timer. Recovery respects manual disablement and client limits.
- Backups preserve group membership, exit ownership, pool permissions and pinned routes. The administrator list shows the latest sign-in and 2FA status.

### Panel and releases

- The client list has an online filter and configuration filenames use client names. On phones, the panel has bottom navigation and a compact header. Signing out requires confirmation.
- The footer links the installed version to its release notes. The installer can select a published version by tag and verifies the archive before applying it.

[Full release notes and upstream credits](release-notes/v2.0.0.md#en)

Internal builds `1.25.0` and `1.25.1` used temporary numbers. Their code history remains available in Git. For earlier original-project releases, see the [upstream changelog at 1.24.0](https://github.com/r-slashslash/AWG-Router/blob/98b740f/CHANGELOG.md).

<a id="ru"></a>

## 2.4.0

- Панель различает пропуски UDP, нагрузку и недоступность. Балансировщик сравнивает задержку при сходном трафике. История сохраняется пакетами, решения для подходящих соединений кэшируются.
- **Telegram.** В системном и групповом меню доступны одинаковые индикаторы качества и история за час. Выходы под нагрузкой и с неподтверждённым UDP остаются в числе доступных. Ручная проверка относится только к выбранному выходу. Из уведомлений убрано предположение о переключении клиентов на резерв.

[Описание выпуска и обновление](release-notes/v2.4.0.md#ru)

## 2.3.6

- Рассылки Telegram можно редактировать, переносить и копировать. Бот отслеживает состояние выходов для каждого получателя и повторяет отправку без задержки других чатов. Команда `/top` показывает рейтинг групп по трафику за месяц.

[Описание и обновление](release-notes/v2.3.6.md#ru)

## 2.3.5

- Группировка счётчиков и объединение совместимых списков IP сокращают число проверок пакета. В настройках можно приостановить учёт по правилам, если нет квот правил.
- Панель показывает пакеты в секунду, softirq, steal, MTU и очереди. Под нагрузкой проверки выходов разнесены по времени.

[Описание и обновление](release-notes/v2.3.5.md#ru)

## 2.3.4

- Проверки MSS по выходам выполняются только для начала TCP-соединения. Прямая и туннельные проверки разнесены по времени.
- В истории показаны нагрузка CPU и скорость выхода во время проверки. Единичные и повторные пропуски ответов различаются.

[Описание и обновление](release-notes/v2.3.4.md#ru)

## 2.3.3

- До восьми одновременных проверок выходов используют один процесс Python. Это снижает пики нагрузки при запуске проверок. Каждый выход сохраняет свою метку и интерфейс.
- Для DNS по TCP включён TCP_NODELAY. Обработчик доменных правил прекращает чтение при пустой записи рукопожатия TLS.

[Заметки к выпуску и инструкция по обновлению](release-notes/v2.3.3.md#ru)

## 2.3.2

- В редакторе рассылок Telegram появились Markdown, кнопки форматирования и живой предпросмотр. Форматирование работает и в подписях к картинкам, и в повторяющихся рассылках. Существующие рассылки сохраняют обычный текст.
- Системный администратор может создавать и отзывать токены внешнего API. С токеном доступно одно число, количество включённых администраторов групп.

[Заметки к выпуску и инструкция по обновлению](release-notes/v2.3.2.md#ru)

## 2.3.1

- Карточки Telegram и запасная картинка используют название и логотип веб-панели.
- Бот показывает статистику выходов и историю проверок за последний час картинками. В итогах месяца можно сравнить скачанный и отправленный трафик клиентов. Важные статусы видны в сообщении, а при недоступности картинки бот показывает статистику текстом.

[Заметки к выпуску и инструкция по обновлению](release-notes/v2.3.1.md#ru)

## 2.3.0

- Администраторы групп подключают Telegram в разделе **Аккаунт → Уведомления** и управляют своими клиентами, выходами и делегированием в боте. Если один Telegram привязан к обеим ролям, между меню можно переключаться.
- Групповые уведомления охватывают доступ клиентов, состояние выходов, балансировку, входы и итоги месяца. Системный администратор управляет правилами для групп отдельно от своих подписок.
- Системный администратор может посмотреть предпросмотр и отправить текст или картинку сразу либо по расписанию. Режим **Авто** использует общий пул выходов. Рассылки после запуска ждут пять минут и готовности VPN.
- Бэкап сохраняет привязки Telegram, расписания, картинки и часовой пояс. Восстановленные рассылки ставятся на паузу.

[Полный список изменений и инструкция по обновлению](release-notes/v2.3.0.md#ru)

## 2.2.0

- Клиентов можно сортировать по имени, активности, выходу по умолчанию или трафику за месяц. Выбранный порядок виден в таблице и мобильном меню. Фильтр «Только в сети» переключается независимо.
- Администратор группы может изменить свой пароль, подтвердив текущий.
- На обзоре, в клиентах и выходах обновлены размеры кнопок, значок делегирования, адаптивность окон и оформление журналов. Демо и скриншоты README показывают рабочие сценарии системного администратора и администратора группы.
- Редактор выхода сохраняет правила с балансировкой. Ошибка SOCKS5 перепроверяется перед переключением, а таймаут опроса интерфейсов больше не прерывает проверку выходов.
- Кеш DNS учитывает настройки резервного запроса для правил. Проверка маршрута расходует меньше памяти на списки IPv4. Добавлены ограничения на размер загружаемых доменных списков и обработку TLS.
- Установщик сохраняет существующие контейнеры AWG при временном сбое Docker и надёжно определяет наличие пакетов в APT.
- Адреса доменов сохраняются при пересборке маршрутов. DNS ждёт записи в nftables перед ответом. Выход AWG переходит на резерв при потере Интернета после ранее успешной проверки.
- Обновление сохраняет имя контейнера AWG, путь к конфигурации и имя интерфейса. Перенастройка проверяет указанный сервер перед изменениями.

[Полный список изменений, исходные коммиты и инструкция по обновлению](release-notes/v2.2.0.md#ru)

## 2.1.1

- Делегированные выходы теперь отображаются рядом с собственными. Получатели могут управлять общим выходом и смотреть историю доступности.

[Полный список изменений и инструкция по обновлению](release-notes/v2.1.1.md#ru)

## 2.1.0

- Собственным VPN-выходом можно поделиться с выбранными группами администраторов. Их клиенты могут использовать его в автоматической маршрутизации или закрепить за ним маршрут. Перед отзывом доступа панель показывает, каких клиентов и групп он коснётся.
- Системный администратор может перевести клиента с автоматической маршрутизацией на другой доступный выход. Правила по IP и доменам могут использовать тот же выход, который автоматически выбрала балансировка для клиента.
- На обзоре видны состояние узла, доступность выходов и история проверок транспорта, ICMP, TLS и QUIC. При общем сбое защита узла приостанавливает необязательные переключения и сохраняет аварийное переключение.
- Графики скорости клиентов показывают пики за час, день и месяц по местному времени. Обновлены представления истории выходов и балансировки.

[Полный список изменений и инструкция по обновлению](release-notes/v2.1.0.md#ru)

## 2.0.0

Первый публичный выпуск в собственной серии версий форка. AWG Router Extended вырос из [AWG Router 1.24.0](https://github.com/r-slashslash/AWG-Router/releases/tag/v1.24.0).

### Группы и маршрутизация

- В одной установке AmneziaWG могут работать несколько групп. Администратор группы управляет своими клиентами и выходами, системный администратор настраивает доступ к общему пулу.
- Автоматическая балансировка отдаёт приоритет своим выходам. При сбое закреплённого выхода можно перейти на автоматический выбор или заблокировать трафик. Заполнение канала одним активным клиентом само по себе не приводит к переключению.
- В списке клиентов видны выход по умолчанию и проблемы с маршрутом. В общем пуле показаны доступность выходов и число активных клиентов. Задержку можно посмотреть по наведению или нажатию на точку статуса.

### Статистика и администрирование

- В карточке клиента есть почасовые и дневные пики скорости, трафик за всё время и разбивка за месяц по выходам. На обзоре группы видны свои и чужие клиенты, использующие её выходы.
- Журнал балансировки показывает причины и результаты переключений. Группа видит свои события за семь дней. Системный администратор может выгрузить до 30 дней в CSV или JSON Lines.
- Группа без рабочего выхода получает предупреждение и настраиваемый срок до приостановки клиентов. Доступный выход или исключение сбрасывают таймер. При восстановлении учитываются ручные отключения и лимиты клиентов.
- Бэкапы сохраняют принадлежность клиентов и выходов к группам, доступ к общему пулу и закреплённые маршруты. В списке администраторов видны время последнего входа и статус 2FA.

### Панель и релизы

- В списке клиентов есть фильтр «В сети», а имена конфигураций берутся из имён клиентов. На телефонах появились нижняя навигация и компактная шапка. Выход из панели требует подтверждения.
- Версия в футере ведёт на её патчноут. Установщик позволяет выбрать опубликованную версию по тегу и проверяет архив перед установкой.

[Полный патчноут и ссылки на перенесённые правки](release-notes/v2.0.0.md#ru)

Рабочие сборки `1.25.0` и `1.25.1` использовали временные номера. Их история доступна в Git. Изменения ранних версий описаны в [истории оригинала на 1.24.0](https://github.com/r-slashslash/AWG-Router/blob/98b740f/CHANGELOG.md).
