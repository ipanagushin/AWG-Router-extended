# AWG Router Extended changelog

[English](#en) · [Русский](#ru)

<a id="en"></a>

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
