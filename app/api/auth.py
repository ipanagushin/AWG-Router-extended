"""Вход в панель: пароль, сессии, вход по коду (TOTP), защита от перебора паролей и от запросов
с чужих страниц (same_origin)."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time

from .. import (config, group_access, totp)
from ..checks import bad
from ..panel import (BASE, app, engine, notifier, store, tls)
from ..store import Store, fsync_dir
from ..web import HTTPError, content_length

log = logging.getLogger("awgr")
COOKIE = "awgr_session"
SESSION_TTL = 4 * 3600  # вход в панель действует 4 часа
SYSTEM_ACCOUNT = config.PANEL_USERNAME
USERNAME = re.compile(r"[a-z0-9][a-z0-9_-]{1,31}", re.ASCII)
PW_ITER = 200_000

if not USERNAME.fullmatch(SYSTEM_ACCOUNT):
    raise ValueError("Invalid PANEL_USERNAME. Use 2–32 lowercase letters, digits, hyphens or underscores.")
if store.peek(lambda st: SYSTEM_ACCOUNT in st.get("panel_accounts", {})):
    raise ValueError("PANEL_USERNAME is already used by a group administrator.")

INSTALL_PASSWORD = None
if config.PANEL_PASSWORD_HASH:
    match = re.fullmatch(r"200000:([0-9a-f]{32}):([0-9a-f]{64})", config.PANEL_PASSWORD_HASH)
    if not match:
        raise ValueError("Invalid PANEL_PASSWORD_HASH")
    INSTALL_PASSWORD = {"salt": match[1], "hash": match[2], "iter": 200_000}


# ------------------------------------------------------------------ секреты
def _secret_file(name: str, gen) -> str:
    p = os.path.join(config.DATA_DIR, name)
    if os.path.exists(p):
        with open(p) as f:
            return f.read().strip()
    v = gen()
    fd = os.open(p, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(v)
    return v


os.makedirs(config.DATA_DIR, exist_ok=True)
SECRET = _secret_file("session.key", lambda: secrets.token_hex(32)).encode()
if INSTALL_PASSWORD:
    PASSWORD = ""
elif config.PANEL_PASSWORD:
    PASSWORD = config.PANEL_PASSWORD
else:
    # сам пароль — в журнал только при первом запуске, когда файл создаётся: журнал контейнера живёт
    # долго и попадает в отчёты, а пароль и так лежит в data/panel_password
    _first = not os.path.exists(os.path.join(config.DATA_DIR, "panel_password"))
    PASSWORD = _secret_file("panel_password", lambda: secrets.token_urlsafe(12))
    if _first:
        log.warning("PANEL_PASSWORD is not set. Panel password: %s (file data/panel_password)", PASSWORD)
    else:
        log.warning("PANEL_PASSWORD is not set: the panel password is in data/panel_password")


def _tag(material: str) -> str:
    """Метка сессии из пароля: HMAC с ключом панели, а не голый SHA-256.

    Метка лежит в cookie открытым текстом; без ключа по ней нельзя перебирать пароли.
    """
    return hmac.new(SECRET, material.encode(), hashlib.sha256).hexdigest()[:8]


PW_TAG = _tag(PASSWORD)  # смена пароля = выход везде

# Пароль, заданный в панели, важнее начального пароля из .env.
PW_FILE = os.path.join(config.DATA_DIR, "panel_password.json")
_pw_cache: tuple = (None, None)


def custom_password() -> dict | None:
    global _pw_cache
    try:
        mt = os.stat(PW_FILE).st_mtime
    except OSError:
        return None
    if _pw_cache[0] != mt:
        try:
            with open(PW_FILE) as f:
                d = json.load(f)
            ok = isinstance(d, dict) and d.get("hash") and d.get("salt")
        except (OSError, ValueError):
            ok = False
        _pw_cache = (mt, d if ok else None)
    return _pw_cache[1]


def _pw_hash(pw: str, salt: str, it: int = PW_ITER) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), it).hex()


def check_password(pw: str) -> bool:
    c = custom_password() or INSTALL_PASSWORD
    if c:
        return hmac.compare_digest(_pw_hash(pw, c["salt"], int(c.get("iter") or PW_ITER)), c["hash"])
    return hmac.compare_digest(pw.encode(), PASSWORD.encode())


def set_password(pw: str) -> None:
    salt = secrets.token_hex(16)
    d = {"salt": salt, "iter": PW_ITER, "hash": _pw_hash(pw, salt), "set_at": time.time()}
    tmp = PW_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
        f.flush()
        os.fsync(f.fileno())        # после сбоя питания — новый пароль, а не пустой файл или прежний
    os.replace(tmp, PW_FILE)
    fsync_dir(os.path.dirname(PW_FILE))


def _sign(payload: str) -> str:
    return hmac.new(SECRET, payload.encode(), hashlib.sha256).hexdigest()[:32]


def sec_tag() -> str:
    """Метка в сессии зависит от логина, пароля и настроек входа по коду."""
    c = custom_password() or INSTALL_PASSWORD
    t = totp.load()
    login = "" if SYSTEM_ACCOUNT == config.DEFAULT_PANEL_USERNAME else "|" + SYSTEM_ACCOUNT
    if not c and not t and not login:
        return PW_TAG
    material = ("h:" + c["hash"]) if c else PASSWORD
    return _tag(f"{material}|{t['secret'] if t else ''}{login}")


def make_session() -> str:
    exp = str(int(time.time()) + SESSION_TTL)
    tag = sec_tag()
    return f"{exp}.{tag}.{_sign(exp + tag)}"


def check_session(v: str | None) -> bool:
    if not v or v.count(".") != 2 or not v.isascii():      # не-ASCII: compare_digest падал (500 и трассировка)
        return False
    exp, pw, sig = v.split(".")
    if not hmac.compare_digest(sig, _sign(exp + pw)):
        return False
    if not exp.isdigit():
        return False
    now = time.time()
    # срок не дольше SESSION_TTL: старые длинные сессии (раньше было 7 дней) тоже перестают действовать
    return now < int(exp) <= now + SESSION_TTL and pw == sec_tag()


def account_session(name: str, generation: str) -> str:
    payload = f"{int(time.time()) + SESSION_TTL}.{name}.{generation}"
    return payload + "." + _sign(payload)


def session_account(value: str | None) -> str | None:
    if not value or len(value) > 160 or not value.isascii():
        return None
    parts = value.split(".")
    if len(parts) != 4:
        return None
    exp, name, generation, sig = parts
    if not USERNAME.fullmatch(name) or not exp.isdigit() or len(exp) > 12:
        return None
    now = int(time.time())
    if not now < int(exp) <= now + SESSION_TTL or not hmac.compare_digest(sig, _sign(".".join(parts[:3]))):
        return None
    current = store.peek(lambda st: st.get("panel_accounts", {}).get(name, {}))
    return name if current.get("enabled") and current["generation"] == generation else None


def _account_permission(st: dict, account: str, scope: str | None, params: dict) -> None:
    if scope == "session":
        return
    if scope == "create-client":
        if not group_access.can_create(engine, st, account):
            bad("err.own_exit_required", 403)
        return
    if scope == "client" and st.get("client_owners", {}).get(params.get("pk")) == account:
        return
    if scope in ("exit", "manage-exit"):
        u = Store.upstream(st, params.get("uid")) or {}
        if u.get("owner") == account or scope == "manage-exit" and account in Store.full_exit_groups(u):
            return
    bad("err.forbidden", 403)


def request_account(req) -> str | None:
    account = getattr(req, "account", None)
    return account if isinstance(account, str) else None


def _active_account(st: dict, name: str, generation: str) -> dict:
    record = st.get("panel_accounts", {}).get(name, {})
    if not record.get("enabled") or record.get("generation") != generation:
        bad("auth", 401)
    return record


def _password_record(password: str, *, error_field: str = "password") -> dict:
    if not isinstance(password, str) or not 10 <= len(password) <= 128:
        bad("err.pw_length", field=error_field)
    salt = secrets.token_hex(16)
    return {"salt": salt, "hash": _pw_hash(password, salt), "iter": PW_ITER}


def group_username(name) -> str:
    if not isinstance(name, str) or not USERNAME.fullmatch(name) or name in (SYSTEM_ACCOUNT, config.DEFAULT_PANEL_USERNAME):
        bad("err.account_name", field="username")
    return name


def create_account(name: str, password: str, *, allow_no_exit: bool = False) -> dict:
    group_username(name)
    record = {**_password_record(password), "enabled": True, "generation": secrets.token_hex(16)}
    if allow_no_exit:
        record["allow_no_exit"] = True

    def add(st):
        entries = st.setdefault("panel_accounts", {})
        if name in entries:
            bad("err.account_exists", 409, field="username")
        entries[name] = record
    store.mutate(add)
    return {"username": name, "enabled": True}


def account_summaries(st: dict) -> list[dict]:
    return [{"username": name, "enabled": account["enabled"], "totp": bool(account.get("totp")),
             **({"last_login": account["last_login"]} if account.get("last_login") is not None else {}),
             **({"allow_no_exit": True} if account.get("allow_no_exit") else {}),
             **({} if account.get("hash") else {"needs_password": True})}
            for name, account in sorted(st.get("panel_accounts", {}).items())]


@app.get("/api/accounts")
def accounts(req):
    return {"accounts": store.peek(account_summaries)}


@app.post("/api/accounts")
def add_account(req):
    data = req.json()
    allow = data.get("allow_no_exit", False)
    if type(allow) is not bool:
        bad("err.bad_value", field="allow_no_exit")
    return create_account(data.get("username"), data.get("password"), allow_no_exit=allow)


@app.put("/api/accounts/{username}")
def edit_account(req, username):
    data = req.json()
    password = _password_record(data["password"]) if "password" in data else {}
    enabled = data.get("enabled")
    reset_totp = data.get("reset_totp", False)
    allow = data.get("allow_no_exit")
    if "enabled" in data and not isinstance(enabled, bool):
        bad("err.bad_value")
    if not isinstance(reset_totp, bool):
        bad("err.bad_value")
    if "allow_no_exit" in data and type(allow) is not bool:
        bad("err.bad_value", field="allow_no_exit")

    def edit(st):
        a = st.get("panel_accounts", {}).get(username)
        if not a:
            bad("err.not_found", 404)
        if enabled and not (password or a.get("hash")):
            bad("err.account_password_required", field="password")
        if reset_totp:
            a.pop("totp", None)
        if password or reset_totp or (enabled is not None and a["enabled"] != enabled):
            a.update(password, generation=secrets.token_hex(16))
        if enabled is not None:
            a["enabled"] = enabled
        link = (st.get("telegram_groups", {}).get(username) or {}).get("link") or {}
        if link.get("pending_setup"):
            link["generation"] = a["generation"]
            if a["enabled"] and a.get("hash"):
                link.pop("pending_setup")
        if allow is not None:
            a["allow_no_exit"] = allow
            if allow:
                st.get("group_exit_outages", {}).pop(username, None)
        return {"username": username, "enabled": a["enabled"]}
    with engine.lock:
        if reset_totp:
            with _totp_setup_lock:
                result = store.mutate(edit)
                _group_totp_pending.pop(username, None)
        else:
            result = store.mutate(edit)
    if allow is not None:
        engine.trigger()
    return result


_fails: dict[str, list[float]] = {}


def same_origin(req) -> bool:
    """Запрос, меняющий что-то, пришёл со страницы самой панели. Cookie с SameSite=Strict не уходит с чужих
    сайтов, но уходит со страниц того же сайта: другой порт этого IP, соседний поддомен. Форма оттуда отправит
    POST без тела — его не останавливает проверка JSON. Браузер говорит, откуда запрос (Sec-Fetch-Site), а
    без этого заголовка — Origin; нет ни того, ни другого (curl, старый браузер) — пропускаем, как раньше."""
    if req.method in ("GET", "HEAD"):
        return True
    site = (req.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site:
        return site in ("same-origin", "none")
    origin = (req.headers.get("Origin") or "").strip()
    if not origin or origin == "null":
        return not origin
    if config.PANEL_PUBLIC_URL:
        return origin.lower() == config.PANEL_PUBLIC_URL
    host = (req.headers.get("Host") or "").strip().lower()
    return origin.split("://", 1)[-1].rstrip("/").lower() == host


def auth_mw(req) -> None:
    if not same_origin(req):
        raise HTTPError(403, "err.cross_site")
    if req.path == BASE + "/api/login":
        return
    cookie = req.cookies.get(COOKIE)
    if not check_session(cookie):
        account = session_account(cookie)
        if not account:
            raise HTTPError(401, "auth")
        store.peek(lambda st: _account_permission(st, account, req.scope, req.params))
        req.account = account
        req.account_generation = cookie.split(".")[2]
    req.authed = True
    # тело запроса — только JSON (простые формы с чужих сайтов так не отправить)
    ctype = req.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if content_length(req.headers) > 0 and ctype != "application/json":
        raise HTTPError(415, "err.json_required")


app.middleware = auth_mw


# --------------------------------------------------------------------- auth
FAIL_WINDOW, FAIL_MAX = 600, 8      # не больше FAIL_MAX неудачных попыток за FAIL_WINDOW секунд с адреса
LOGIN_BODY = 64 * 1024              # тело запроса входа: пароль и код, а не мегабайты от кого угодно
_fails_lock = threading.Lock()
_inflight: dict[str, int] = {}     # проверки пароля, которые идут сейчас (ещё не засчитаны)


def _check_blocked(ip: str) -> None:
    """Попытка входа с адреса: идущие сейчас проверки считаются вместе с неудачными. Иначе 24 соединения
    с одного адреса проверяли бы 24 пароля разом, хотя предел — 8 за 10 минут. Старые адреса забываются."""
    now = time.time()
    with _fails_lock:
        for k in [k for k, v in _fails.items() if not v or now - v[-1] >= FAIL_WINDOW]:
            _fails.pop(k, None)
        recent = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
        if recent:
            _fails[ip] = recent
        if len(recent) + _inflight.get(ip, 0) >= FAIL_MAX:
            bad("err.too_many_attempts", 429)
        _inflight[ip] = _inflight.get(ip, 0) + 1


def _done(ip: str) -> None:
    """Проверка с адреса закончилась (успехом или отказом) — она больше не «идёт»."""
    with _fails_lock:
        n = _inflight.get(ip, 0) - 1
        if n > 0:
            _inflight[ip] = n
        else:
            _inflight.pop(ip, None)


def _failed(ip: str, msg: str) -> None:
    with _fails_lock:
        _fails.setdefault(ip, []).append(time.time())
        n = len(_fails[ip])
    if n == FAIL_MAX:
        notifier.event("login", "login_blocked", cooldown=600, ip=ip)
    time.sleep(1)
    bad(msg, 403)


def _set_session(req, session: str | None = None) -> None:
    secure = (config.PANEL_PUBLIC_URL.startswith("https://") if config.PANEL_PUBLIC_URL
              else bool(tls.context()) or req.headers.get("X-Forwarded-Proto") == "https")
    req.cookie(COOKIE, session or make_session(), max_age=SESSION_TTL, path=BASE or "/",
               secure=secure)
    req.authed = True               # вход прошёл: адресу — запасные места (web.RESERVE)


@app.post("/api/login")
def login(req):
    ip = req.client_ip
    _check_blocked(ip)
    try:
        return _login(req, ip)
    finally:
        _done(ip)


# Неверные коды при верном пароле — со всех адресов вместе. Предел по адресу (FAIL_MAX) не спасает от
# подбора с многих адресов: с паролем на руках код из шести цифр подбирался бы за часы. Здесь — не больше
# CODE_MAX за CODE_WINDOW секунд на всех, дальше вход по коду закрыт до конца окна (для владельца тоже: раз
# пароль знает кто-то ещё, его всё равно пора менять), и владелец узнаёт о каждом таком случае.
CODE_WINDOW, CODE_MAX = 600, 10
_code_fails: list[float] = []
_group_code_fails: dict[tuple[str, str], list[float]] = {}
_group_code_inflight: dict[tuple[str, str], int] = {}


def _code_locked() -> bool:
    now = time.time()
    with _fails_lock:
        _code_fails[:] = [t for t in _code_fails if now - t < CODE_WINDOW]
        return len(_code_fails) >= CODE_MAX


def _code_failed(ip: str) -> None:
    with _fails_lock:
        _code_fails.append(time.time())
        n = len(_code_fails)
    if n >= CODE_MAX:
        notifier.event("login", "login_code_locked", cooldown=CODE_WINDOW, ip=ip)
    else:
        notifier.event("login", "login_code_wrong", cooldown=CODE_WINDOW, ip=ip)
    _failed(ip, "err.wrong_code")


def _use_group_code(name: str, generation: str, code: str, ip: str, *, disable: bool = False) -> str:
    # Лимит на второй фактор аккаунта действует со всех IP, включая одновременные запросы.
    key = (name, generation)
    now = time.time()
    with _fails_lock:
        for k in [k for k, times in _group_code_fails.items() if now - times[-1] >= CODE_WINDOW]:
            del _group_code_fails[k]
        recent = [t for t in _group_code_fails.get(key, []) if now - t < CODE_WINDOW]
        if recent:
            _group_code_fails[key] = recent
        inflight = _group_code_inflight.get(key, 0)
        if len(recent) + inflight >= CODE_MAX:
            bad("err.code_locked", 429)
        _group_code_inflight[key] = inflight + 1

    def use(st):
        account = _active_account(st, name, generation)
        factor = account.get("totp")
        if disable and not factor:
            return generation
        step = totp.match(factor["secret"], code, after=factor["last_step"]) if factor else None
        if step is None:
            bad("err.wrong_code", 403)
        if disable:
            account.pop("totp")
            account["generation"] = secrets.token_hex(16)
        else:
            factor["last_step"] = step
            account["last_login"] = int(time.time())
        return account["generation"]

    wrong = False
    try:
        return store.mutate(use)
    except HTTPError as e:
        if e.code != 403:
            raise
        wrong = True
    finally:
        with _fails_lock:
            if wrong:
                _group_code_fails.setdefault(key, []).append(time.time())
            remaining = _group_code_inflight[key] - 1
            if remaining:
                _group_code_inflight[key] = remaining
            else:
                del _group_code_inflight[key]
    _failed(ip, "err.wrong_code")


def _login(req, ip: str):
    body = req.json(limit=LOGIN_BODY)
    name = body.get("username")
    if not name and SYSTEM_ACCOUNT == config.DEFAULT_PANEL_USERNAME:
        name = SYSTEM_ACCOUNT
    if name != SYSTEM_ACCOUNT:
        account = store.peek(lambda st: st.get("panel_accounts", {}).get(name)) if isinstance(name, str) else None
        data = account if account and account.get("hash") else {"salt": "0" * 32, "hash": "0" * 64, "iter": PW_ITER}
        valid = hmac.compare_digest(_pw_hash(str(body.get("password", "")), data["salt"], data["iter"]), data["hash"])
        if not valid or not account or not account.get("enabled"):
            _failed(ip, "err.wrong_password")
        generation = account["generation"]
        if account.get("totp"):
            if not str(body.get("code") or "").strip():
                return {"ok": False, "need_code": True}
            generation = _use_group_code(name, generation, body.get("code"), ip)
        else:
            try:
                store.mutate(lambda st: _active_account(st, name, generation).update(last_login=int(time.time())))
            except OSError:
                log.exception("record group login")
        _fails.pop(ip, None)
        _set_session(req, account_session(name, generation))
        from .telegram import group_notifications

        group_notifications.login_event(name, generation, ip)
        return {"ok": True}
    if not check_password(str(body.get("password", ""))):
        _failed(ip, "err.wrong_password")
    if totp.load():
        # второй шаг: пароль верный, нужен код из приложения
        if not str(body.get("code") or "").strip():
            return {"ok": False, "need_code": True}
        if _code_locked():
            bad("err.code_locked", 429)
        if not totp.check_and_use(body.get("code")):
            _code_failed(ip)
    _fails.pop(ip, None)
    _set_session(req)
    notifier.event("login", "login_ok", cooldown=60, ip=ip)
    return {"ok": True}


@app.post("/api/logout", scope="session")
def logout(req):
    req.cookie(COOKIE, "", max_age=0, path=BASE or "/")
    return {"ok": True}


# -------------------------------------------------------- вход по коду (2FA)
_totp_pending: dict = {}
_group_totp_pending: dict[str, dict] = {}
_totp_setup_lock = threading.Lock()
TOTP_SETUP_TTL = 1800


@app.post("/api/totp/setup", scope="session")
def totp_setup(req):
    name = request_account(req)
    with _totp_setup_lock:
        now = time.time()
        secret = totp.new_secret()
        if name:
            generation = req.account_generation
            account = store.peek(lambda st: _active_account(st, name, generation))
            if account.get("totp"):
                bad("err.totp_already")
            for k in [k for k, p in _group_totp_pending.items() if now - p["t"] > TOTP_SETUP_TTL]:
                del _group_totp_pending[k]
            _group_totp_pending[name] = {"secret": secret, "t": now, "generation": generation}
        else:
            if totp.load():
                bad("err.totp_already")
            _totp_pending.update(secret=secret, t=now)
    label = tls.host() if tls.enabled else engine.srv.public_host(store.snapshot())
    if name:
        label = f"{label} ({name})" if label else name
    return {"secret": secret, "uri": totp.uri(secret, label or "")}


@app.post("/api/totp/enable", scope="session")
def totp_enable(req):
    ip = req.client_ip
    _check_blocked(ip)
    try:
        return _totp_enable(req, ip)
    finally:
        _done(ip)


def _totp_enable(req, ip: str):
    """Включение 2FA — с паролем: иначе чужая открытая сессия (украденная cookie) включила бы свой код,
    и владелец не смог бы войти."""
    body = req.json()
    password = str(body.get("password", ""))
    name = request_account(req)
    if name:
        generation = req.account_generation
        account = store.peek(lambda st: _active_account(st, name, generation))
        valid = hmac.compare_digest(_pw_hash(password, account["salt"], account["iter"]), account["hash"])
    else:
        valid = check_password(password)
    if not valid:
        _failed(ip, "err.wrong_password")
    with _totp_setup_lock:
        p = _group_totp_pending.get(name, {}) if name else _totp_pending
        if not p or time.time() - p["t"] > TOTP_SETUP_TTL or (name and p["generation"] != generation):
            bad("err.totp_expired")
        step = totp.match(p["secret"], body.get("code"))
        if step is None:
            bad("err.wrong_code", 403)
        factor = {"secret": p["secret"], "since": time.time(), "last_step": step}
        if name:
            new_generation = secrets.token_hex(16)

            def enable(st):
                account = _active_account(st, name, generation)
                if account.get("totp"):
                    bad("err.totp_already")
                account.update(totp=factor, generation=new_generation)

            store.mutate(enable)
            del _group_totp_pending[name]
            _set_session(req, account_session(name, new_generation))
        else:
            if totp.load():
                bad("err.totp_already")
            totp.save(factor)
            _totp_pending.clear()
            _set_session(req)
            log.info("Two-factor sign-in enabled")
    return {"ok": True}


@app.post("/api/totp/disable", scope="session")
def totp_disable(req):
    ip = req.client_ip
    _check_blocked(ip)
    try:
        return _totp_disable(req, ip)
    finally:
        _done(ip)


def _totp_disable(req, ip: str):
    body = req.json()
    if name := request_account(req):
        generation = _use_group_code(name, req.account_generation, body.get("code"), ip, disable=True)
        _set_session(req, account_session(name, generation))
        return {"ok": True}
    if not totp.load():
        return {"ok": True}
    if not totp.check_and_use(body.get("code")):
        _failed(ip, "err.wrong_code")
    totp.save(None)
    _set_session(req)
    log.info("Two-factor sign-in disabled")
    return {"ok": True}


# ------------------------------------------------------------- смена пароля
@app.post("/api/password", scope="session")
def change_password(req):
    ip = req.client_ip
    _check_blocked(ip)
    try:
        return _change_password(req, ip)
    finally:
        _done(ip)


def _change_password(req, ip: str):
    body = req.json(limit=LOGIN_BODY)
    if name := request_account(req):
        return _change_account_password(req, ip, name, body)
    if not check_password(str(body.get("current", ""))):
        _failed(ip, "err.wrong_password")
    new = str(body.get("new", ""))
    if len(new) < 10 or len(new) > 128:
        bad("err.pw_length")
    if check_password(new):
        bad("err.pw_same")
    set_password(new)
    _set_session(req)          # остальные сессии больше не действуют
    notifier.event("login", "pw_changed", cooldown=0, ip=ip)
    log.info("Panel password changed in the panel")
    return {"ok": True}


def _change_account_password(req, ip: str, name: str, body: dict):
    generation = req.account_generation
    account = store.peek(lambda st: dict(_active_account(st, name, generation)))
    current = body.get("current")
    if not isinstance(current, str) or len(current) > 128 or not hmac.compare_digest(
        _pw_hash(current, account["salt"], account["iter"]), account["hash"]
    ):
        _failed(ip, "err.wrong_password")

    new = body.get("new")
    if new == current:
        bad("err.pw_same", field="new")
    password = _password_record(new, error_field="new")
    new_generation = secrets.token_hex(16)
    store.mutate(lambda st: _active_account(st, name, generation).update(password, generation=new_generation))
    _set_session(req, account_session(name, new_generation))
    log.info("Group administrator %s changed their password", name)
    return {"ok": True}
