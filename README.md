# AWG Router Extended

English · [Русский](README.ru.md) · [中文](README.zh.md) · [فارسی](README.fa.md)

AWG Router Extended is a self-hosted AmneziaWG panel for running one VPN installation across several independently managed groups. It is maintained by [ipanagushin](https://github.com/ipanagushin) and based on [AWG Router by r-slashslash](https://github.com/r-slashslash/AWG-Router), starting from upstream [1.24.0](https://github.com/r-slashslash/AWG-Router/releases/tag/v1.24.0).

[Releases](https://github.com/ipanagushin/AWG-Router-extended/releases) · [2.4.0 release notes](release-notes/v2.4.0.md#en) · [Changelog](CHANGELOG.md) · [Issues](https://github.com/ipanagushin/AWG-Router-extended/issues)

![Group overview with exit monitoring, the availability timeline and live speeds](docs/screenshots/overview.png)

## What the fork adds

- The system administrator manages the installation, group administrators and shared exit policies. Group administrators manage their own VPN clients and exits.
- Clients prefer their group's exits and can use compatible exits from the shared pool. A pinned exit can fall back to automatic balancing or block traffic according to the client's setting.
- Owners can delegate an exit to specific administrators. Recipients see it alongside their own exits with a delegation icon. They can enable or disable it and edit its connection settings. System administrators can move automatically routed clients to another eligible exit. IP and domain rules can follow the client's automatic exit.
- The dashboard shows VPN node health and exit availability history, including transport, ICMP, TLS and QUIC checks.
- Groups can see how many of their own and other clients are active on their exits. The group journal contains events relevant to that group. The system administrator can inspect and export balancing history, including reasons for switches.
- Client profiles have readable file names. Client statistics show hourly and daily speed peaks and traffic by exit. The list starts in name order and can be sorted by name, activity, exit or monthly traffic. A quick filter shows clients currently online.
- Groups without a usable own exit enter a grace period. The system administrator can make exceptions. Automatic recovery respects the clients' manual state and individual limits.
- Group administrators can change their password in **Security** by confirming their current password.
- The panel has mobile bottom navigation, compact controls and a sorting menu for the client list. The interface supports English, Russian, Chinese and Persian. Release notes are published in English and Russian.

| Client list sorted by monthly traffic | System administrator's balancing journal |
| --- | --- |
| ![Clients sorted by monthly traffic with search, filters and route indicators](docs/screenshots/clients.png) | ![Balancing decisions with routes, reasons and outcomes](docs/screenshots/balance-journal.png) |

| Client statistics | Exit management on mobile |
| --- | --- |
| ![Speed peaks and traffic for each exit used by a client](docs/screenshots/client-stats.png) | ![Mobile exit cards with an editable delegated exit](docs/screenshots/mobile.png) |

## Telegram

Under **System → Telegram**, system administrators can edit the text, photo, audience and schedule before dispatch. Cancellation stops remaining deliveries. Messages already delivered stay in the chats. **Copy** opens a new campaign with the date cleared. Photos share a 12 MiB storage budget. Older archived photos may be removed to make room.

System and group administrators can select an exit and open **Exit quality** to see protocol checks and the last hour of history. 🔵 indicates measured exit or node load. 🟡 “UDP unconfirmed” appears after all UDP targets stay silent for two checks while TLS works. Both conditions keep the exit available. A manual check tests only the selected exit.

Link the bot in your account settings and enable exit notifications. The system administrator must also allow them for groups. Owners and administrators with full access receive 🔴 for an unavailable exit, 🟠 for high latency or partial availability and 🟢 for recovery.

Use `/top` to see your group's rank by combined uploads and downloads for this month or last month. The ranking includes enabled groups with traffic and uses current client ownership. System administrators see the top eight and can use **Shareable image** to get a separate picture with group names and traffic.

## Install

Download and run the fork's installer on an Ubuntu or Debian server. A fresh installation can use an installer-managed AmneziaWG container or AmneziaWG on the host. Release builds provide a server image for amd64 and a panel image for amd64 and arm64.

```bash
curl -fsSL https://raw.githubusercontent.com/ipanagushin/AWG-Router-extended/main/install.sh -o install.sh
sudo bash install.sh
```

### Install a specific release

After [v2.4.0](https://github.com/ipanagushin/AWG-Router-extended/releases/tag/v2.4.0) is published, this command installs that exact version.

```bash
curl -fsSL https://raw.githubusercontent.com/ipanagushin/AWG-Router-extended/v2.4.0/install.sh -o install.sh &&
  sudo env AWGR_TAG=v2.4.0 bash install.sh
```

Use the same tag in the URL and in `AWGR_TAG`. The installer fetches that release's archive and verifies its checksum and version. The tag applies to this run. Later updates use the configured release channel.

### Panel behind a reverse proxy

The installer shows the panel's URL and initial sign-in details. The VPN needs its configured UDP port open. For an existing reverse proxy, pass `AWGR_PANEL_URL` to the installer and point the proxy at the local panel endpoint printed at the end.

```bash
sudo env AWGR_PANEL_URL=https://panel.example.com bash install.sh
```

## Update an existing fork installation

Export a backup from the panel first. For an installation already on the fork's release channel, update from **System → Update** or run:

```bash
sudo awg-router update
```

If the installation tracks a development branch, switch to the fork's release channel with this command.

```bash
sudo env AWGR_REPO=ipanagushin/AWG-Router-extended AWGR_BRANCH=main awg-router update
```

A normal update replaces the panel container and keeps its settings, VPN clients and keys. The [release and upgrade guide](docs/RELEASING.md) covers testing the draft on an existing installation.

## Try it locally

```bash
python3 -m app.demo --port 8080
```

Open [the local demo](http://127.0.0.1:8080/). The screenshots show the built-in scenario with simulated traffic, exit checks and balancing events. Sign in as `demo-admin` / `demo-admin` to see the delegated Amsterdam exit. Use `demo-partner` / `demo-partner` for its owner or `admin` / `demo` to see all groups and shared routing rules.

The demo listens on localhost, stores its data in `demo/showcase/` and simulates VPN commands. Pass `--data-dir` with an empty directory to start with a fresh copy. On Windows, run the command in WSL.

## Project history

AWG Router Extended starts its own public release series at `2.0.0`. Selected fixes from later upstream releases are credited in the [upstream review](docs/UPSTREAM.md) and the [release notes](CHANGELOG.md).

[Architecture](docs/ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [MIT license](LICENSE)
