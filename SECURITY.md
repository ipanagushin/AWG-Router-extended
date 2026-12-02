# Security / Безопасность

[English](#en) · [Русский](#ru)

<a id="en"></a>

## Reporting a vulnerability

Use [private vulnerability reporting for AWG Router Extended](https://github.com/ipanagushin/AWG-Router-extended/security/advisories/new). Include the Extended version, installation mode, what you observed and which component is affected. Redact passwords, keys, private links, certificates and configuration secrets.

For problems that affect only the original AWG Router, use [the upstream security policy](https://github.com/r-slashslash/AWG-Router/security). For a finding that affects both, report the fork impact so the maintainers can coordinate.

## Deployment model

The panel needs privileged network access to manage an AmneziaWG server. Give system administrator access only to trusted operators. Use HTTPS or the SSH-only access mode, enable two-factor authentication and store backups privately. See [the upgrade guide](docs/RELEASING.md) for trusted release sources and migration.

<a id="ru"></a>

## Как сообщить об уязвимости

Воспользуйтесь [закрытой формой AWG Router Extended](https://github.com/ipanagushin/AWG-Router-extended/security/advisories/new). Укажите версию форка, способ установки, затронутый компонент и наблюдаемое поведение. Удалите из материалов пароли, закрытые ключи, приватные ссылки, сертификаты и секреты конфигурации.

Проблемы, которые относятся только к оригинальному AWG Router, отправляйте по [правилам безопасности оригинала](https://github.com/r-slashslash/AWG-Router/security). Если проблема общая, укажите, как она затрагивает форк.

## Модель развёртывания

Панели нужны привилегии для управления AmneziaWG и сетью. Давайте доступ системного администратора только доверенным операторам. Используйте HTTPS или режим доступа по SSH, включайте двухфакторную аутентификацию и храните бэкапы в закрытом месте. Источники обновлений и переход на релизный канал описаны в [инструкции к релизу](docs/RELEASING.md#ru).
