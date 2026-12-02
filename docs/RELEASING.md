# Release and upgrade guide

[English](#en) · [Русский](#ru)

<a id="en"></a>

## Release channel

The installer saves `AWGR_REPO` and `AWGR_BRANCH` in the installation's `.env`. The defaults are `ipanagushin/AWG-Router-extended` and `main`.

- With `main`, the installer downloads `awg-router.tar.gz` and its SHA-256 from the latest published release. A copy of the archive can also be fetched via the GitHub API. Both the asset and latest-release API must report 404 before the installer tries the branch archive.
- A different branch selects its source archive. `--update --local` uses the directory that holds both the installer and the existing `.env`.
- When the release archive includes `IMAGES`, the installer pulls the images by digest. A source build or an inaccessible image can require a local Docker build.

The first public version is `2.0.0`. Use `MAJOR.MINOR.PATCH` for the fork's releases, such as `2.0.1` for fixes and `2.1.0` for backward-compatible features. Keep `app/version.py`, the bilingual entry in [CHANGELOG.md](../CHANGELOG.md) and `release-notes/v<VERSION>.md` in sync. Publish stable versions as regular GitHub releases and mark them as latest.

Write each release's full notes once in `release-notes/v<VERSION>.md`. The changelog links to that file and the release workflow uses it as the GitHub release description. The version in the panel footer opens the GitHub release for the installed tag, which becomes publicly accessible when the release is published.

## GitHub setup and first publication

1. Enable Actions and private vulnerability reporting for the fork. Keep the default token read-only for general workflows. The release job requests its own write permissions.
2. Run **Release** from `main` or merge the release commit into `main`. Unit and network tests must pass before the workflow builds the images, creates the checksummed archive and prepares a draft.
3. In GHCR settings, check that `ghcr.io/ipanagushin/awg-router-extended` is linked to this repository and is public. Verify that the digests from the draft archive's `IMAGES` file can be pulled anonymously on a clean host.
4. Verify the draft artifact and perform a test upgrade of an existing Extended installation using a disposable host or a restored test snapshot. Check client keys, group membership, pinned routes, and access under both administrator roles.
5. Publish the draft as the latest release. Verify that the installer can fetch both release assets. The release E2E workflow checks packaged installation and update in host and container modes. With only one published release it updates that version to itself.

PRs use low-privilege checks for Python, ESLint and Prettier. Network and kernel tests run before the release draft and can be dispatched manually. The release workflow attaches provenance and SBOMs when the runner can produce them. [GitHub Actions settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository) · [GHCR visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

To test the draft, download both assets to the same directory on the test host. The explicit local archive path selects that specific build.

```bash
sha256sum -c awg-router.tar.gz.sha256 &&
  sudo env AWGR_REPO=ipanagushin/AWG-Router-extended AWGR_BRANCH=main \
  AWGR_SRC_URL="file://$PWD/awg-router.tar.gz" awg-router update
```

## Moving from a development build

Keep a panel backup and a server snapshot. Builds `1.25.0` and `1.25.1` already on the fork's `main` channel recognize `2.0.0` as an update. If an installation tracks a development branch, switch it to the release channel after publication.

```bash
sudo env AWGR_REPO=ipanagushin/AWG-Router-extended AWGR_BRANCH=main awg-router update
```

The normal installer updates only the panel. Keep the recovery image and pre-update configuration available. Use a previous build of Extended to roll back an Extended installation. An upstream panel does not understand the fork's group and exit policy fields.

<a id="ru"></a>

## Канал релизов

Установщик сохраняет `AWGR_REPO` и `AWGR_BRANCH` в `.env` установки. Значения по умолчанию: `ipanagushin/AWG-Router-extended` и `main`.

- Для `main` скачиваются архив `awg-router.tar.gz` и SHA-256 последнего опубликованного релиза. При сбое прямой загрузки возможна загрузка через API GitHub. Архив ветки используется только когда и файл релиза, и API последнего релиза вернули 404.
- Для другой ветки установщик берёт архив её исходников. Команда `--update --local` использует каталог, в котором находятся и установщик, и `.env` существующей установки.
- Если в архиве есть `IMAGES`, образы загружаются по digest. Без готового доступного образа для установки может понадобиться локальная сборка Docker.

Первый публичный выпуск называется `2.0.0`. Используем формат `MAJOR.MINOR.PATCH`. Например, `2.0.1` для исправлений и `2.1.0` для обратно совместимых функций. Один и тот же номер указываем в `app/version.py`, в [CHANGELOG.md](../CHANGELOG.md#ru) и в `release-notes/v<VERSION>.md`. Стабильный выпуск публикуем обычным релизом и отмечаем как последний.

Полный список изменений каждого выпуска ведём в `release-notes/v<VERSION>.md`. История изменений ссылается на этот файл, а Actions используют его как описание релиза на GitHub. Номер версии в футере ведёт на GitHub-релиз установленной версии. Страница становится публичной после публикации релиза.

## Первая публикация в GitHub

1. Включите Actions и закрытую форму сообщений об уязвимостях. Обычным проверкам оставьте права на чтение. Релизная задача объявляет права на запись отдельно.
2. Запустите **Release** для `main` или включите релизный коммит в `main`. После модульных и сетевых тестов workflow собирает образы, архив и контрольную сумму, затем создаёт черновик.
3. Убедитесь, что пакет `ghcr.io/ipanagushin/awg-router-extended` связан с репозиторием и публичен. На чистом хосте проверьте анонимную загрузку по digest из файла `IMAGES` внутри архива.
4. Проверьте архив черновика и обновите тестовую копию существующей установки Extended на отдельном хосте или снимке. Проверьте ключи клиентов, принадлежность к группам, закреплённые маршруты и вход под обеими ролями.
5. Опубликуйте черновик как последний релиз. Проверьте, что установщик скачивает архив и контрольную сумму. Workflow E2E проверяет установку и обновление в режимах хоста и контейнера. При первом релизе он проверит обновление на ту же версию.

На PR запускаются Python, ESLint и Prettier с правами на чтение. Сетевые тесты и проверка модуля ядра запускаются вручную или перед созданием релизного черновика. Workflow по возможности прикладывает attestations и SBOM. [Настройки GitHub Actions](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository) · [Доступность пакетов GHCR](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

Для проверки черновика скачайте оба файла в один каталог на тестовом хосте. Локальный путь к архиву указывает установщику конкретную сборку.

```bash
sha256sum -c awg-router.tar.gz.sha256 &&
  sudo env AWGR_REPO=ipanagushin/AWG-Router-extended AWGR_BRANCH=main \
  AWGR_SRC_URL="file://$PWD/awg-router.tar.gz" awg-router update
```

## Переход с рабочей сборки

Сделайте бэкап панели и снимок сервера. Сборки `1.25.0` и `1.25.1` на канале `main` форка увидят `2.0.0` как обновление. Если установка следует за веткой разработки, переключите её на канал релизов после публикации.

```bash
sudo env AWGR_REPO=ipanagushin/AWG-Router-extended AWGR_BRANCH=main awg-router update
```

Обычное обновление заменяет только панель. Сохраните прежний образ и конфигурацию для возврата. Для отката установки Extended используйте предыдущую сборку Extended и сохранённую копию. Схема оригинальной панели не поддерживает данные групп и политики выходов форка.
