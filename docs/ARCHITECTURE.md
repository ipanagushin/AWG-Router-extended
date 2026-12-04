# AWG Router Extended architecture

The routing and VPN engine started from upstream 1.24.0. See the [upstream review](UPSTREAM.md)
for the origin of individual later changes.

A short map of how AWG Router works, for people who want to read or change the code.
Details live in the code and in the docstrings (written in Russian); numbers live in constants,
mostly in `app/config.py`.

## The big picture

```
browser / Telegram bot
        │
   panel (app/panel.py, app/api/*, app/web.py)  ──  state.json, traffic.json, tls.json  (./data)
        │
   engine (app/engine/*)  ──►  AWG server  (container, host or demo "Target")
        │                         exits: AmneziaWG tunnels awgrN, SOCKS5 proxies
        ├─ nftables / ip rule / tc      (routing, accounting, speed limits)
        ├─ sniproxy.py                  (domain rules; quic.py, nfqueue.py — HTTP/3 by name)
        └─ dnsproxy.py                  (optional DNS on the server)
```

The panel is a single Python process that uses only the standard library, including its own small
HTTP framework (`app/web.py`). It runs in a privileged container with the host network and PID
namespace, and enters the network of the AWG container with `nsenter`.

## Where the code lives

| Part | Files |
|---|---|
| Start | `app/main.py` (`python3 -m app.main`) |
| Shared objects: state, engine, HTTPS, notifications, the web app | `app/panel.py` |
| API by topic | `app/api/`: `auth` (login, sessions, 2FA, `same_origin`), `clients` (clients, limits, masking, the client's page `/s/…`), `exits`, `routing` (rules, lists, route check), `server` (AWG server, engine, HTTPS, updates), `state` (`/api/state`, settings), `backup`, `telegram` (settings and bot control) |
| Input checks, one per kind of thing | `app/checks.py`; the server's client settings in `users.py` |
| Engine (`Engine`, one class in parts) | `app/engine/`: `__init__` (the pass, loops, events), `tunnels` (exits' tunnels, health, traffic, quotas), `routes` (routing decisions, nftables, ip rule), `sni` (domain rules, QUIC by name), `dns` (DNS on the server), `server` (AWG server, kernel module, rules "before the panel"), `speed` (`tc`), `diag` (exit check, route check), `common` |
| Interface | `app/static/js/`, loaded in the order of `index.html`: `core.js` first (helpers, API, state, header, windows), a file per tab (`overview`, `clients`, `routing` — rules and the rule window with its lists, also used for a client's own rules, `clientrules` — the Client rules section of Routing (1.24.0), `exits`, `server`, `system`, `settings` — Telegram, password, backup); a window over a window (the rule window over the client window) is the second `dialog`, `#modal2`, `start.js` last; texts in `i18n.js`; the light or dark theme — `theme.js` in `<head>` (also on the client's page) |

## The AWG server ("Target")

`app/system.py` describes where the AmneziaWG server lives, as a `Target`:

- `ContainerTarget` — the AmneziaWG server in a Docker container (`amnezia-awg2`: the panel's own or the AmneziaVPN
  app's), layout `/opt/amnezia/awg/`;
- `HostTarget` — AmneziaWG installed on the host (`awg-quick@awg0`);
- `DemoTarget` — a fake server for `DRY_RUN=1` and for UI work.

Peers are changed with `awg syncconf`. Port, S1–S4, H1–H4 and HeaderProtectionKey need an
interface restart; a new port of a server in a container re-creates the container (Docker publishes the port
when it is created): `Target.change_port` → `system.recreate_with_port`, with the old container brought back
if the new one doesn't come up. A change or an update of the panel's own container cut off midway leaves the
server stopped under another name; `system.recover_renamed` (from `discover`) brings it back with its old config
(`data/port-change.json`). A disabled client is kept in the config as a commented block marked
`#awgr:disabled`, so its address stays taken.

The server's interface comes from `awg-quick`, which takes the AmneziaWG kernel module when it is loaded
and `amneziawg-go` otherwise; the panel shows which one runs and warns when a module older than 3.x meets
an AWG 3.1 config. Tunnels to exits follow the server's engine (`EXIT_ENGINE` in `.env` can
pin them); any failure on the module moves them back to `amneziawg-go` until the server restarts. If the server's interface disappears while its target is
still there (for example, the kernel killed `amneziawg-go` when memory ran out), the engine restarts the
server with growing pauses.

The kernel module is the recommended engine. The installer asks for it on a new install (`kernel_fit`), and
the panel offers it (`api.server.engine_offer`) with a button that runs `install.sh --install-kernel` on the host
(`app/kernelmod.py`; its own state is `data/engine.json`, not part of backups). Whatever goes wrong, the
server ends up on `amneziawg-go`: a failed build changes nothing; a module lost after a kernel update is
reported (`Engine._watch_module`); a server that doesn't come up on a loaded module after `KERNEL_GIVE_UP`
restarts gets the module blocked and unloaded (`Engine._drop_module`, `kernelmod.block`), because awg-quick
falls back to `amneziawg-go` only when no module is loaded. The same block is how a manual choice of
`amneziawg-go` works (`Engine.switch_engine`): stop the server, block and unload the module, start the server;
choosing the module again lifts the block and restarts it (or installs the module first).

On a new target (the container restarted, so its network is empty) a pass puts in the rule set before it
starts any tunnel, with every exit that has no tunnel yet treated as down (`Engine._hold_rules`); the usual
apply at the end of the pass replaces it. The panel hears about a container start from Docker's event stream at
once, and the same "no tunnels yet" rule set is kept next to the server's config so that the panel's own AWG
container and the host service apply it themselves before the server comes up (`Engine._save_hold`). AWG exits wait while the 3.x module is loaded and the server's
interface is not up yet (`Engine.engine_pending`), so they don't start on `amneziawg-go` first. If
`awg syncconf` fails, the server's files are put back (`users._put_back`), so the files always match the
interface.

## Routing

For every exit N the panel creates a tunnel interface `awgrN` and sets up:

1. nftables `prerouting` puts a mark `MARK_BASE + N` on a client's packets;
2. an `ip rule` with priority `RULE_PRIO_BASE + N` sends marked packets to the table `TABLE_BASE + N`;
3. that table has `default dev awgrN` and a fallback route `unreachable`, so if the tunnel is gone
   nothing leaks;
4. SNAT to the tunnel address, MSS clamping and `rp_filter=2` complete the path.

`nftgen.layout()` builds the rule set and is shared with the sniproxy config, so policy names must
match. The accounting table `awgr_acct` is never rebuilt together with `awgr`, or counters reset
(`nftgen.ACCT_VER` is bumped when it changes).

Which exit a client uses is decided in `engine.resolve`: the chosen exit if it works, otherwise the
fallback; an exit over its monthly quota follows `quota_action`. With load balancing on,
`balance.Balancer` assigns the least busy exit and moves a client only after sustained overload. A rule
with load balancing (`balance`, 1.24.0) has its own `Balancer` per rule (per client and rule for a client's own
rule): `Engine.rule_out` gives the exit it assigned, the rule's `balance_fb` when none works, Block while a ticked exit
is still connecting, and the rule's `quota_action` once its monthly limit is used up.

Traffic by rule (1.24.0): every line of a policy chain sets a conntrack label with the rule's number — its place
among the client's enabled rules, `RULE_DEFAULT_SLOT` for Default — and the table `awgr_racct`
(`nftgen.racct_ruleset`, kept like `awgr_acct`: chains rewritten, sets with counters kept) counts bytes per client
and number. `sniproxy.py` counts its own connections by `client|exit|number`; `Engine.rule_keys` maps numbers back
to rules for `traffic.py`. A QUIC verdict carries the number in `QUIC_SLOT_MASK`, which the chain `q_lab` turns into
the label and takes off before routing.

A rule's speed limit (1.24.0) is a pair of nftables `limit` objects; its connections also get labels
`RULE_LIM_BASE + j` and `RULE_LIM_ANY`, and the chains `rl_f` (forward) and `rl_i` (input) drop what is over the limit
where packets arrive. `sniproxy.py` passes `j` in `RULE_LIM_MASK` of its sockets' marks (and QUIC verdicts), the
`type route` chain `rl_lab` in output turns it into labels and takes it off before the route is chosen again; the
proxy uses it only once a ruleset with `rl_lab` is in (`_rlim_key`), and `c_guard_post` drops packets still carrying
it. Numbers `j` are kept between passes (`Engine.rule_limits`).

## Domain rules

Domain rules can lead to any exit. nftables redirects TCP 80/443 of such clients to
`sniproxy.py`, which reads the site name (SNI or Host header): a match goes through a SOCKS5 proxy by name,
or to its original address with the mark of an AmneziaWG exit or Direct, or is closed for Block;
anything else goes to its original address with the client's policy mark. A domain rule that leads where
everything else goes, with no address rules, changes nothing and turns no redirect on. A connection whose
original address is the handler itself was opened to its port directly, not redirected, and is closed. Once
the path is chosen, data is relayed inside the kernel (`splice`), so Python only reads the name and counts bytes.

QUIC (UDP 443) of these clients is read by name too: the first packets of a new connection go to a kernel
queue (`nfqueue.py`, netlink without libraries), `quic.py` decrypts the Initial packets (their keys come from
the connection ID in the header, RFC 9001 / 9369), puts the ClientHello together from CRYPTO frames and
`sniproxy.py` answers with a mark: the exit's tunnel (an AmneziaWG exit, or a SOCKS5 exit with "Let QUIC
through the proxy", where it goes over UDP ASSOCIATE), the main table (Direct), a reject (Block and other SOCKS5
exits: the browser falls back to TCP, where the proxy gets the name) or "pass" to the address rules. A SOCKS5
exit without that box rejects UDP 443 for everyone routed to it, not only for domain rules. The decision,
"pass" included, goes into the conntrack mark for the rest of the connection. A ClientHello that doesn't come together in time
and QUIC that isn't Initial are rejected; no listener (`bypass`) or no `nft_queue` in the kernel means QUIC is
blocked for these clients, as before.

DNS on the server (`dnsproxy.py`) resolves names from domain rules through the rule's exit. With the DNS
filter setting, only addresses that it returned for those names (the `dom4` set with timeouts, refilled after
every rebuild of the table) are redirected to the handler.
On the direct path only, when the encrypted shared servers don't answer (DoH/DoT cut from the server's country),
it asks the country's local DNS by plain DNS (`direct_fallback`, from `countries.py` by the server's country) and
skips the encrypted servers for `DIRECT_RETRY`, then tries them again with one query in the background; paths
through an exit and names of a domain rule without a path (its exit down or "Block") never fall back.

The panel looks at the handler every second: it touches a heartbeat file every second, and a handler that
exited or stopped touching it for `SNI_HANG` seconds is restarted. While it is down, redirected connections are
refused. When domain rules can't work at all (the handler isn't running), the panel builds the table without
the redirect, so listed sites follow the address rules — or, with `routing.strict`, the policies that have
domain rules become a block.

## Speed limits

`shaping.plan` builds `tc` commands (HTB; `ifb` devices for incoming traffic) and
`Engine._sync_shaping` applies them. Only queues owned by the panel (`shaping.HANDLE`,
`shaping.IFB_PREFIX`) are touched. Nothing set means `tc` is not called at all.

## Panel state

- `state.json` — settings, clients, exits, rules. A new field needs a default in
  `store.DEFAULT_STATE`, an input check in `app/checks.py` (client settings of the server: in `users.py`),
  used both by the API handler and by backup restore (`clean_backup_state` drops unknown fields; where a
  backup always got a default instead of an error, it still does — `checks.forgive`). It is written with
  `fsync`; the previous version stays as `state.json.bak`, and the panel starts from it when `state.json`
  is damaged. State and backups of earlier releases are kept in `tests/fixtures/old` and must load as
  before (`tests/test_old_files.py`).
- Lists live inside rules: a list that is no longer in any rule (shared or a client's own) is deleted when the rules are saved (`api.routing.drop_unused_lists`).
- Texts of the lists typed in by hand (networks and domains, up to 2 MB each) are not in `state.json`: each
  is in `data/texts/<id>-<tag>.txt`, and the list in the state has an empty `source` and the file's tag
  `text`. Read a text with `Store.list_text`; a backup is `Store.snapshot(texts=True)` (texts inline, as
  before 1.21.0). A new text gets a new file written before `state.json` refers to it; the previous one
  stays while `state.json.bak` needs it.
- `traffic.json` — counters and bounded speed peaks. The traffic format stays at version 2.
- `tls.json` — HTTPS settings for this particular server, with the Cloudflare API token when the domain is verified
  through Cloudflare DNS (1.24.0); written `0600`, not part of backups.
- `/api/state` is polled every few seconds. Speed samples are outside the tag, and the panel requests them only on the Clients tab. Load history with separate requests,
  and read the state once per request (`store.snapshot()` copies all of it). The server keeps connections
  open (HTTP/1.1) and compresses text responses from `web.GZIP_MIN` bytes; static files are compressed once per
  version (`web.gzip_static`). Pages refer to static files as `static/v-<tag>/…` (`App.static_tag`: a hash of the names,
  times and sizes of all of them), sent as `immutable`: the browser keeps them until an update changes the tag. Public routes (`/s/…`) read the state with `store.peek`, without a copy.
- Requests that change something must come from the panel's own page (`api.auth.same_origin`: `Sec-Fetch-Site`,
  or `Origin`): the `SameSite=Strict` cookie is also sent from other pages of the same site.

## Groups, statistics and administration

- `api/auth.py` authorizes operations by role and owner. Group accounts, client ownership and exit ownership live in the store.
- `engine/routes.py` evaluates group assignments, fixed exits and fallback policy. `group_access.py` manages timers and records which clients it suspended before changing their enabled state.
- An exit keeps one owner and can grant access to additional groups. Among stable exits with spare capacity, new assignments prefer owned exits, then exits shared with the group, then eligible pool exits. A pin to another group's exit requires a current grant. After revocation, the pin uses its configured fallback, and proxy routes are refreshed with the new permissions.
- System administrators can queue a manual move for an automatically routed client. Reconciliation checks the client and destination again before applying the move. An **Automatic** IP or domain rule uses the same assignment as the client's default automatic routing, subject to the rule's quota.
- `balance_journal.py` stores a bounded history for diagnostics. `api/state.py` scopes journal rows and exit activity to the caller. `api/clients.py` serves one client's historical speed peaks on demand.
- `api/backup.py` preserves group associations and live suspension intent on compatible restores. Treat the full backup as sensitive because it can contain VPN keys.

### Exit quality

- The dashboard shows the AWG interface status on the route diagram. It highlights a suspected shared outage, an unavailable AWG interface, or an active redistribution pause above the exit picker. One background worker checks both TLS targets with mark zero every 30 seconds. Once a direct path has responded, two missed direct samples plus recent TLS failures at a majority of measured outer endpoints suggest a shared problem. The failed endpoints must include at least two distinct addresses. A confirmed direct routing error or an unavailable AWG interface also triggers the guard. On an intentionally isolated node, a failed direct path at startup is diagnostic only.
- During the guard, load- and probe-based redistribution pauses. Existing routing still enforces access rules and handles unavailable exits. Exit probe measurements stay visible, and probe failures during the guard are excluded from later quality decisions. The timeline marks intervals that overlapped the guard. Two newly successful direct checks clear a network hold. A responding majority with at least two distinct exit addresses also clears it even when the direct check still fails.
- The router checks enabled exits in the AWG server's network namespace at most once every 30 seconds per exit, with eight concurrent probes. Two small TCP/TLS exchanges and up to six 1200-byte QUIC probes test the marked route through the exit. SOCKS5 runs the UDP check when QUIC is enabled. Each exit independently waits a random 60 to 90 minutes before its first round of four direct ICMP Echo requests and again after each round. The live panel labels the last ICMP measurement with its own timestamp, and the history counts only actual ICMP rounds.
- The dashboard shows recent AWG handshakes or SOCKS5 checks alongside direct ICMP, and TLS latency alongside the tunneled TLS and UDP checks. Zero ICMP replies are displayed as a warning on the ICMP row. Once an endpoint has answered, later missed replies count as loss. QUIC version-negotiation replies are optional and can be rate-limited by the targets. The dashboard shows missed UDP probe replies, and the balancer uses the better response rate among targets known to respond through that exit. ICMP and UDP loss become actionable for balancing when a TLS target also fails. The router icon pulses while a probe is active, subject to reduced-motion preferences. The checks originate at the router and describe the exit path. The client's last handshake describes client ingress.
- System administrators can configure the pool load threshold (85% by default), latency threshold (500 ms), consecutive checks (2), and packet loss threshold (25%) in System settings. The network guard is enabled by default and can be disabled independently of diagnostics. An unavailable AWG interface still pauses discretionary moves.
- The pool prefers working alternatives that the client may use. A UDP reply with no TLS response keeps the exit eligible as a degraded route. A late probe shows a pending status and preserves the last trusted decision while the transport remains available. A client with a fixed exit and a blocking fallback can continue using its degraded exit while that exit still responds. Changes to automatic assignments apply to new connections.
- Exit incidents and recoveries are stored separately from route changes, under `exit-journal` in the data directory. System administrators see all exits in the quality dashboard and seven-day journal. Group administrators see those details for their own exits. Shared exits show a summarized status in the exit list.
- `exit-availability.sqlite` stores individual path checks and rolls up signal outcomes into 150-second intervals for about one day. Separate TLS and UDP failures in one interval can remain degradations when each sample still confirms a working path. The dashboard reads one authorized exit at a time. Selecting an interval shows recorded checks, older summaries and gaps in time order. The 24-hour view groups availability by hour. A missed ICMP reply contributes to degradation on an endpoint that has answered ICMP.
- The speed chart compares the selected 15-minute or two-hour window with the preceding window of the same length when at least half the earlier samples exist. The aggregate peak is calculated from simultaneous samples of the visible clients. Per-client rankings use browser-local hour, day and month boundaries. The panel combines retained daily, hourly and 15-minute peak buckets within each period. Fine buckets are retained for the last local day and around month boundaries.
- Speed sampling runs every 30 seconds in the background. The last four hours of aggregate samples are kept in hourly files under `traffic.json.speed-history`, so charts and comparisons survive a panel restart. The overview and client speed charts draw unmeasured intervals at the baseline and label them as missing in the tooltip. The recorded peaks and average use measured values.

## Interface and texts

The browser UI is plain JavaScript in `app/static` and loads nothing from third-party hosts.
Every string exists in four languages (ru, en, zh, fa) in `app/static/i18n.js`; the server returns
`Msg("key", **params)` and the browser translates it. Telegram texts are in `notify.TEXTS` and `tgbot.py`; when the bot
has to show a panel message (an error), `app/uitext.py` reads the same dictionaries from `i18n.js`.

## Other parts

| Module | What it does |
|---|---|
| `tlsmgr.py`, `tlsconf.py`, `webfront.py` | HTTPS: Let's Encrypt (lego; HTTP-01 on port 80 or through a web server, DNS-01 through Cloudflare), own certificate |
| `notify.py`, `tgbot.py` | Telegram notifications and control (every Bot API request goes through `notify.Paths`: the chosen path, then other working exits — never Direct after an exit; "Turn on the bot" is the main switch); clients who opened their invitation see their own access in a private chat (bindings in `data/tgbot.json`, checked against the personal link's key on every message) and, if on, get reminders about the end date and the limit (`Notifier.client_fn` → `Bot.remind`, sent by the `tgbot-remind` thread) |
| `socks.py`, `health.py`, `probe.py` | SOCKS5 exit health checks and external IP probe |
| `countries.py` | Ready rules for Russia, China and Iran: the country's domain zones and DNS (the **Apply for …** buttons on Overview and Routing, the local DNS of the direct path in `dnsproxy.py`) |
| `selfupdate.py`, `updates.py` | Update check and self-update from GitHub releases |
| `awgconf.py`, `awgserver.py`, `cps.py` | AmneziaWG configs and the I1–I5 masking templates |
| `tgreq.py` | A request through an exit (Telegram, list downloads, a name's address), run inside the AWG server's network with the exit's mark |
| `totp.py` | Two-factor sign-in codes (RFC 6238); the secret is in `data/totp.json` |
| `qr.py`, `static/qrcode.js` | QR codes: PNG for Telegram (no third-party library), the browser's own for the panel and the client's page |
| `tgcard.py`, `tgcard.atlas` | The bot's menu and Status pictures (PNG, no third-party library): the words, ASCII characters and icons are alpha masks in `tgcard.atlas`, made by `tools/tgcard_atlas.py` in Chrome — run it after changing the `pc_*` / `ps_*` texts in `tgbot.py` (`AtlasTest` fails until then) |
| `static/share.html`, `static/share.js` | The client's personal page (`/s/…`, no sign-in): config, QR code, traffic and term |
| `hostnet.py` | The host's addresses, CPU and memory without outside requests (`/proc`; the panel runs in the host's network) |
| `initserver.py`, `movehost.py`, `uninstall.py` | Run by the installer: a new AWG server in the AmneziaVPN format, moving the container's server to the host, removing the panel's routing |

## Tests

`python3 -m unittest discover tests` runs without root. The network tests (`tests/*_e2e.py`) need
root and run real nftables, tunnels and `tc` in network namespaces; CI runs them for every change
to `main`.
