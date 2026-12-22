# Release and upgrade guide

[English](#en) · [Русский](#ru)

<a id="en"></a>

## Release channel

The installer saves `AWGR_REPO` and `AWGR_BRANCH` in the installation's `.env`. The defaults are `ipanagushin/AWG-Router-extended` and `main`.

- With `main`, the installer downloads `awg-router.tar.gz` and its SHA-256 from the latest published release. A copy of the archive can also be fetched via the GitHub API. Both the asset and latest-release API must report 404 before the installer tries the branch archive.
- Set `AWGR_TAG=v2.4.0` to select a published release for one installer run. The installer uses `/releases/download/v2.4.0/`, verifies the SHA-256 and checks `app/version.py` inside the archive. If that release is unavailable, the selected installation stops. See the [tagged install command](../README.md#install-a-specific-release).
- A different branch selects its source archive. `--update --local` uses the directory that holds both the installer and the existing `.env`.
- When the release archive includes `IMAGES`, the installer pulls the images by digest. A source build or an inaccessible image can require a local Docker build.

The first public version is `2.0.0`. Use `MAJOR.MINOR.PATCH` for the fork's releases, such as `2.1.1` for fixes and `2.1.0` for backward-compatible features. Keep `app/version.py`, the bilingual entry in [CHANGELOG.md](../CHANGELOG.md) and `release-notes/v<VERSION>.md` in sync. Publish stable versions as regular GitHub releases and mark them as latest.

Write each release's full notes once in `release-notes/v<VERSION>.md`. The changelog links to that file and the release workflow uses it as the GitHub release description. The version in the panel footer opens the GitHub release for the installed tag, which becomes publicly accessible when the release is published.

## Publishing 2.4.0 on GitHub

1. Enable **Release**, **Network tests** and **E2E** under Actions. Keep the default token read-only for general workflows. The release job requests its own write permissions.
2. Merge the release pull request into `main`. The push to `main` runs **Release**. If needed, dispatch **Release** from `main` with `check` off. After the unit and network tests, the workflow builds images, creates the archive and checksum, and prepares a draft for `v2.4.0` targeting the exact commit it built. The tag is created when you publish the draft.
3. In GHCR settings, check that `ghcr.io/ipanagushin/awg-router-extended` is linked to this repository and is public. Verify that the digests from the draft archive's `IMAGES` file can be pulled anonymously on a clean host.
4. Verify the draft artifact and upgrade disposable installations from `v2.3.6` in host and container modes. Check that existing VPN clients still connect and that the footer points to `v2.4.0`. Check group visibility, UDP status, load indicators, quota enforcement and history after a restart. On an isolated Linux test machine with Python 3.12+, run `unshare -Urn python3 -B tools/route_lab.py --benchmark --flowtable` to compare median UDP processing time with 8–48 rules. Verify that changing policy blocks established TCP, revoking access blocks active UDP, and limits and counters still work with a full cache. Keep flowtable out of production because offloaded packets skip forwarding counters.
5. In **Releases**, publish the `v2.4.0` draft as the latest release. Verify that `awg-router.tar.gz` and `awg-router.tar.gz.sha256` can be downloaded. **E2E** checks packaged installation and upgrade from the previous release in host and container modes.

Run **Release** with `check` enabled to test the build on a branch before merging. It runs tests and builds the images locally on its runner without pushing them or editing the release. After publication, **Release** verifies that the attached archive matches the tag and contains both image digests. **E2E** uses the exact published tag. A manual **E2E** run tests the latest release channel.

Fetch and inspect the tag locally after publication.

```bash
git fetch origin tag v2.4.0
git show --no-patch v2.4.0
```

Download the published assets with GitHub CLI and verify the checksum on Linux.

```bash
gh release download v2.4.0 --repo ipanagushin/AWG-Router-extended --pattern 'awg-router.tar.gz*'
sha256sum -c awg-router.tar.gz.sha256
```

PRs use low-privilege checks for Python, ESLint and Prettier. Network and kernel tests run before the release draft and can be dispatched manually. **CodeQL** scans the panel code. **Dependency versions** checks packages pinned in the images. These two workflows can run independently of publication. The release workflow attaches provenance and SBOMs when available. [GitHub Actions settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository) · [GHCR visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

To test the draft, download both assets to the same directory on the test host. The explicit local archive path selects that specific build.

```bash
sha256sum -c awg-router.tar.gz.sha256 &&
  sudo env AWGR_REPO=ipanagushin/AWG-Router-extended AWGR_BRANCH=main \
  AWGR_SRC_URL="file://$PWD/awg-router.tar.gz" awg-router update
```

## Upgrading an existing installation

Keep a panel backup and a server snapshot. Installations tracking the fork's `main` channel can update after publication. To choose the exact release, use the [tagged upgrade command](../release-notes/v2.4.0.md#en). If the installation tracks a development branch, switch it to the release channel after publication.

```bash
sudo env AWGR_REPO=ipanagushin/AWG-Router-extended AWGR_BRANCH=main awg-router update
```

The normal installer updates only the panel. Keep the recovery image and pre-update configuration available. Use a previous build of Extended to roll back an Extended installation. An upstream panel does not understand the fork's group and exit policy fields.

Backups with shared exits, shared pins or a pending grace period after revocation use a separate format. Restore them with a build that supports exit sharing. Before rolling back, check the current exit restrictions against the snapshot you intend to use. If a once-public exit was restricted after the snapshot, preserve that restriction in the older build or keep the exit disabled during rollback. Check both new connections and existing pins before enabling traffic.

Version `2.0.0` rejects backups that contain rules with the **Automatic** exit. For a rollback to `2.0.0`, restore the snapshot taken before the upgrade.

<a id="ru"></a>

## Канал релизов

Установщик сохраняет `AWGR_REPO` и `AWGR_BRANCH` в `.env` установки. Значения по умолчанию: `ipanagushin/AWG-Router-extended` и `main`.

- Для `main` скачиваются архив `awg-router.tar.gz` и SHA-256 последнего опубликованного релиза. При сбое прямой загрузки возможна загрузка через API GitHub. Архив ветки используется только когда и файл релиза, и API последнего релиза вернули 404.
- `AWGR_TAG=v2.4.0` выбирает опубликованный выпуск для одного запуска установщика. Файлы скачиваются из `/releases/download/v2.4.0/`, затем сверяются SHA-256 и версия в `app/version.py` внутри архива. При недоступности выбранного выпуска установка останавливается. [Команда установки по тегу](../README.ru.md#установка-конкретной-версии)
- Для другой ветки установщик берёт архив её исходников. Команда `--update --local` использует каталог, в котором находятся и установщик, и `.env` существующей установки.
- Если в архиве есть `IMAGES`, образы загружаются по digest. Без готового доступного образа для установки может понадобиться локальная сборка Docker.

Первый публичный выпуск называется `2.0.0`. Используем формат `MAJOR.MINOR.PATCH`. Например, `2.1.1` для исправлений и `2.1.0` для обратно совместимых функций. Один и тот же номер указываем в `app/version.py`, в [CHANGELOG.md](../CHANGELOG.md#ru) и в `release-notes/v<VERSION>.md`. Стабильный выпуск публикуем обычным релизом и отмечаем как последний.

Полный список изменений каждого выпуска ведём в `release-notes/v<VERSION>.md`. История изменений ссылается на этот файл, а Actions используют его как описание релиза на GitHub. Номер версии в футере ведёт на GitHub-релиз установленной версии. Страница становится публичной после публикации релиза.

## Публикация 2.4.0 в GitHub

1. В разделе Actions включите **Release**, **Network tests** и **E2E**. Обычным проверкам оставьте права на чтение. Релизная задача объявляет права на запись отдельно.
2. Влейте релизный pull request в `main`. Push в `main` запускает **Release**. При необходимости запустите его вручную на `main` с выключенным `check`. После модульных и сетевых тестов workflow соберёт образы, архив и контрольную сумму, затем подготовит черновик `v2.4.0` с привязкой к коммиту сборки. Тег появится при публикации черновика.
3. Убедитесь, что пакет `ghcr.io/ipanagushin/awg-router-extended` связан с репозиторием и публичен. На чистом хосте проверьте анонимную загрузку по digest из файла `IMAGES` внутри архива.
4. Проверьте архив черновика. Обновите тестовые установки с `v2.3.6` в режимах хоста и контейнера. Убедитесь, что прежние клиенты подключаются, а ссылка в футере ведёт на `v2.4.0`. Проверьте права групп, статусы UDP и нагрузки, квоты и сохранение истории после перезапуска. В изолированной тестовой среде Linux с Python 3.12+ выполните `unshare -Urn python3 -B tools/route_lab.py --benchmark --flowtable`. Сравните медианное время обработки UDP при 8–48 правилах. Убедитесь, что смена политики блокирует активный TCP, отзыв доступа останавливает UDP, а лимиты и счётчики работают при заполненном кэше. Оставьте flowtable на стенде, поскольку ускоренные пакеты обходят счётчики пересылки.
5. В разделе **Releases** опубликуйте черновик `v2.4.0` как последний релиз. Проверьте, что скачиваются `awg-router.tar.gz` и `awg-router.tar.gz.sha256`. Workflow **E2E** проверяет установку из архива и обновление с предыдущего релиза в режимах хоста и контейнера.

До слияния можно запустить **Release** для рабочей ветки с включённым `check`. Он прогонит тесты и соберёт образы на CI без загрузки в реестр и изменения релиза. После публикации **Release** проверяет соответствие приложенного архива тегу и наличие ссылок на оба образа. **E2E** проверяет именно опубликованный тег. При ручном запуске **E2E** проверяется канал последнего релиза.

После публикации скачайте тег и проверьте его коммит локально.

```bash
git fetch origin tag v2.4.0
git show --no-patch v2.4.0
```

Скачайте файлы релиза через GitHub CLI и проверьте контрольную сумму на Linux.

```bash
gh release download v2.4.0 --repo ipanagushin/AWG-Router-extended --pattern 'awg-router.tar.gz*'
sha256sum -c awg-router.tar.gz.sha256
```

На PR запускаются Python, ESLint и Prettier с правами на чтение. Сетевые тесты и проверка модуля ядра запускаются вручную или перед созданием релизного черновика. **CodeQL** анализирует исходники панели, а **Dependency versions** отслеживает версии зависимостей в образах. Эти два workflow можно включать независимо от публикации. Релизный workflow по возможности прикладывает attestations и SBOM. [Настройки GitHub Actions](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository) · [Доступность пакетов GHCR](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

Для проверки черновика скачайте оба файла в один каталог на тестовом хосте. Локальный путь к архиву указывает установщику конкретную сборку.

```bash
sha256sum -c awg-router.tar.gz.sha256 &&
  sudo env AWGR_REPO=ipanagushin/AWG-Router-extended AWGR_BRANCH=main \
  AWGR_SRC_URL="file://$PWD/awg-router.tar.gz" awg-router update
```

## Обновление существующей установки

Сделайте бэкап панели и снимок сервера. Установки на канале `main` форка увидят обновление после публикации. Для установки конкретной версии используйте [команду обновления по тегу](../release-notes/v2.4.0.md#ru). Если установка следует за веткой разработки, переключите её на канал релизов после публикации.

```bash
sudo env AWGR_REPO=ipanagushin/AWG-Router-extended AWGR_BRANCH=main awg-router update
```

Обычное обновление заменяет только панель. Сохраните прежний образ и конфигурацию для возврата. Для отката установки Extended используйте предыдущую сборку Extended и сохранённую копию. Схема оригинальной панели не поддерживает данные групп и политики выходов форка.

Копии с общими выходами, закреплениями на них или действующим сроком после отзыва используют отдельный формат. Восстанавливайте их сборкой с поддержкой общего доступа. Перед откатом сверьте текущие ограничения выходов со снимком. Если после создания снимка публичный выход закрыли, сохраните ограничение в старой версии или отключите выход на время отката. Перед включением трафика проверьте новые соединения и сохранённые закрепления.

Версия `2.0.0` отклоняет бэкапы с правилами, где выход установлен в режим **Автоматически**. Для отката на `2.0.0` используйте снимок, сделанный до обновления.
