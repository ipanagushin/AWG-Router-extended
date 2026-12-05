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

## Panel visual style

- Start with the title and current state. Place the measurements and actions next in the order an administrator needs them. Use the existing surfaces, type and status colors so pages read as one panel.
- Use `.btn` for actions and `.icon-btn` for icon-only controls. The exit card’s History button is the reference. The shared `--control-compact` token sets a 28 px minimum on desktop and 32 px at 640 px and below. Use the shared type, padding and 8 px gap. Let buttons fit their labels and wrap rows on a narrow screen. Use `.wide` when a form needs a full-width action.
- Use the primary accent for the main action in a section or dialog. Use the neutral style for supporting actions and `.danger` for destructive actions. Keep an accessible text name on every icon-only button.
- Mark delegated exits with the same share icon beside the name. Use `exitNameHtml` and keep the translated tooltip and accessible name. The status dot always indicates health.
- Keep filter and dialog widths steady while selection, loading, results or pagination change. Reserve space for the scrollbar and constrain long names inside their segment. Use the existing short color transitions and focus styles, with reduced-motion support.
- Match search fields, selects and segmented controls in toolbars to the action height. Give workspace dialogs the available screen height with their header, tabs and footer outside the scrolling body. Let short confirmations fit their content.
- Use one panel for recent events and the same list rows in the full history. Use shared date headings, timestamps, dividers and status chips in event lists.
- Check desktop and a 320 px viewport when changing a shared control. Include long labels and an RTL language when the layout depends on direction or text width.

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
