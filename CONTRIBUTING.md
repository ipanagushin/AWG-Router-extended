# Contributing

Thanks for helping. Bug reports, ideas and pull requests are all welcome, in English,
Русский, 中文 or فارسی.

## Before you start

- For a question or an early idea, use the [fork's issue tracker](https://github.com/ipanagushin/AWG-Router-extended/issues).
- For a bug or a concrete proposal, open an issue first and use the template. For a larger change,
  describe it in an issue before writing code, so nobody's time is wasted.
- Vulnerabilities go through the private form, not a public issue: see [SECURITY.md](SECURITY.md).

## Rules for the code

New to the code? Start with the [architecture overview](docs/ARCHITECTURE.md).

- **Standard library only.** The panel has no Python dependencies; the HTTP layer is `app/web.py`.
- **Every text a user sees exists in four languages: ru, en, zh, fa** (fa is right to left).
  Add the key to all four dictionaries in `app/static/i18n.js` with the same `{placeholders}`.
  Telegram texts live in `notify.TEXTS` and `tgbot.py`.
- Keep the English and Russian guides and release notes in sync. Update the Chinese and Persian
  overviews when the basic installation or project description changes.
- Credit any adapted upstream change with its commit and scope in [docs/UPSTREAM.md](docs/UPSTREAM.md)
  and in the release notes.
- Comments and docstrings in `app/`, `tests/` and `tools/` are written in Russian.
  `install.sh` talks only in English.
- The browser never loads anything from a third-party host: fonts and scripts are served by the panel.
- Third-party code goes into the images only by fingerprint: sources by a 40-character commit hash, base images
  by `@sha256`, and workflow actions by a commit SHA with a `# vN` comment.

## Tests

```bash
python3 -m unittest discover tests
```

Run `ruff check .`, `eslint app/static` and `npm run format:check` as well. GitHub runs these checks on pull requests.
`tests/test_rules.py` checks many of the rules above (translations, saved fields, exit references, pinned
actions and third-party code, nothing loaded from third-party hosts), so a failure there tells you what was missed.
Network tests need a disposable Linux host with root permissions. See the [release guide](docs/RELEASING.md).

## Local frontend formatting

Install the pinned development dependency with `npm ci`. Then use `npm run format` to format the JavaScript, CSS, HTML and web manifest in `app/static`, or `npm run format:check` to see which files Prettier would change. The bundled QR code library is excluded.

To format a single file while working on it, pass its path directly to Prettier.

```bash
npm exec -- prettier --write app/static/js/core.js
```

Run the Python tests after formatting existing frontend files. Some tests match source snippets from the panel.

## Pull requests

- Keep one change per pull request, and say what it fixes or adds and how you checked it.
- Changes in `.github/workflows/` and `tests/e2e/` get an extra careful review, because
  they run on CI machines.
- By contributing you agree that your work is released under the [MIT license](LICENSE).
