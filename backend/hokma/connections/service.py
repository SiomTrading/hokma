"""What the owner decides in Connections: the key of each provider, which ones are on and in which order.

Keys go to the system credential store and nowhere else (`store.py`). This object never returns a key and never
logs one; it only remembers, in memory, whether each provider has one saved."""
import json
import re
import threading
import time

import logging
from collections.abc import Callable

from hokma.connections.store import (IBKR_MODES, RETIRED_PROVIDERS, SETTINGS_VERSION, ConnectionSettings, KeyStore,
                                     StoreUnavailable)
from hokma.market.providers import USES, ProviderCatalog, ProviderSpec

log = logging.getLogger("hokma.connections")
KEY_VALUE = re.compile(r"[\x21-\x7e]{4,256}")           # printable ASCII, no spaces, no control characters
SESSION_SUFFIX = ".session"                              # the OAuth session of a provider: `hokma-market/<id>.session`
IBKR_LOGIN_ENTRY = "ibkr.login"                          # `hokma-market/ibkr.login`: JSON {"username", "account"}, only to show the mask and check the account
IBKR_USERNAME = re.compile(r"[A-Za-z0-9_.@-]{3,64}")
IBKR_ACCOUNT = re.compile(r"[A-Za-z]{1,3}[0-9]{5,9}")   # 1 to 3 letters (U, DU, DUA...) and 5 to 9 digits
IBKR_ID = "ibkr"


class ServiceError(Exception):
    """`code` is a `connections.*` catalog code; `status` the HTTP status that goes with it."""

    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.code, self.status = code, status


class ConnectionService:
    def __init__(self, catalog: ProviderCatalog, store: KeyStore | None = None,
                 settings: ConnectionSettings | None = None) -> None:
        self.catalog = catalog
        self.store = store or KeyStore()
        self.settings = settings or ConnectionSettings()
        self._saved: dict[str, bool] = {}
        self._ibkr_login = False                         # the IBKR login is in the credential store (never its value)
        self._ibkr_watched: object | None = None         # the session whose status this service listens to (the broker rows follow it)
        self._ibkr_sync_lock = threading.Lock()
        self.loaded = False

    # ---- what the hub asks (ConnectionConfig) ----

    def is_enabled(self, provider_id: str) -> bool:
        spec = self.catalog.get(provider_id)
        if spec is not None and spec.auth == "local":
            return self._local_available(provider_id)                    # data already on this PC: it exists when the store has it, there is no key and no switch (task 3824)
        return self.settings.enabled(provider_id, spec.enabled_by_default if spec else False)

    @staticmethod
    def _local_available(provider_id: str) -> bool:
        if provider_id == "ninjatrader_local":
            try:
                from hokma.market import nt8_local

                return nt8_local.available()
            except Exception:                                            # noqa: BLE001  (a store that cannot be read is a source that is not there)
                return False
        return False

    def has_key(self, provider_id: str) -> bool:
        return self._saved.get(provider_id, False)

    def order(self, asset_class: str) -> list[str]:
        return self.settings.order(asset_class, self.catalog.default_priority.get(asset_class, ()))

    def data_source(self) -> str | None:
        """The broker the user chose as the source of live data, or None (the hub then takes the first one connected)."""
        return self.settings.data_source()

    def set_data_source(self, provider_id: str) -> None:
        spec = self.spec(provider_id)
        if spec.role != "broker" or not self.is_added(provider_id):
            raise ServiceError("connections.bad_data_source", 422)
        self.settings.set_data_source(provider_id)

    def read_secret(self, provider_id: str) -> str | None:
        """Blocking: asks the system store. Called from a thread, only when a connection is being opened."""
        return self.store.get(provider_id)

    # ---- state ----

    def load(self) -> None:
        """Blocking: learn once which providers have a saved key. Never reads or keeps the values."""
        self._retire_providers()
        self._saved = {pid: self.store.has(pid) for pid, spec in self.catalog.providers.items() if spec.needs_key}
        if IBKR_ID in self.catalog.providers:
            self._ibkr_login = self.store.has(IBKR_LOGIN_ENTRY)
            if self._ibkr_login:
                self.bind_ibkr()                           # the library of IBKR loads only when someone has connected it
        self.loaded = True

    def _retire_providers(self) -> None:
        """Once, for a settings file older than version 2 (or none): remove the saved key of every provider Hokma no
        longer offers and its traces in the file. A store that is not available does not stop it: the file is saved as
        version 2 anyway, and the key that stays is never read by any code."""
        if self.settings.version >= SETTINGS_VERSION or self.settings.unreadable:
            return                                     # an unreadable file is not migrated: it is tried again next time
        removed: list[str] = []
        for provider_id in RETIRED_PROVIDERS:
            try:
                if self.store.has(provider_id):
                    removed.append(provider_id)
                self.store.delete(provider_id)
            except StoreUnavailable:
                pass
        try:
            removed += [p for p in self.settings.retire(RETIRED_PROVIDERS) if p not in removed]
        except OSError:
            return                                     # the folder cannot be written now: it is tried again next time
        for provider_id in removed:
            log.info("retired provider removed: %s", provider_id)

    def store_available(self) -> bool:
        return self.store.available()

    # ---- changes (blocking: run them in a thread) ----

    def spec(self, provider_id: str) -> ProviderSpec:
        spec = self.catalog.get(provider_id)
        if spec is None:
            raise ServiceError("connections.unknown_provider", 404)
        return spec

    def put_key(self, provider_id: str, fields: dict) -> None:
        spec = self.spec(provider_id)
        if not spec.needs_key:
            raise ServiceError("connections.bad_key", 400)
        values = {}
        for name in spec.key_fields:
            value = fields.get(name)
            if not isinstance(value, str) or not KEY_VALUE.fullmatch(value.strip()):
                raise ServiceError("connections.bad_key", 422)
            values[name] = value.strip()
        stored = values["key"] if spec.key_fields == ("key",) else json.dumps(values, separators=(",", ":"))
        try:
            self.store.set(provider_id, stored)
        except StoreUnavailable:
            raise ServiceError("connections.store_unavailable", 503) from None
        self._saved[provider_id] = True

    def delete_key(self, provider_id: str) -> None:
        spec = self.spec(provider_id)
        if not spec.needs_key:
            raise ServiceError("connections.bad_key", 400)
        try:
            self.store.delete(provider_id)
        except StoreUnavailable:
            raise ServiceError("connections.store_unavailable", 503) from None
        self._saved[provider_id] = False

    def set_enabled(self, provider_id: str, value: bool) -> None:
        self.spec(provider_id)
        self.settings.set_enabled(provider_id, value)

    def set_priority(self, use: str, order: list[str]) -> None:
        """`use` is any key of `USES` (4.4): an asset class, `bars`, `options` or `news`. The order must list every
        provider of that use exactly once."""
        if use not in USES:
            raise ServiceError("connections.bad_priority", 422)
        expected = set(self.catalog.default_priority.get(use, ()))
        if len(order) != len(set(order)) or set(order) != expected:
            raise ServiceError("connections.bad_priority", 422)
        self.settings.set_order(use, order)

    # ---- what "Add" and "Remove" do (SPEC-015 4.3 rules 3 and 4) ----

    def is_added(self, provider_id: str) -> bool:
        """"Connected" in the sense of the Connections screen (4.3 rule 1): a provider with its key saved, Schwab with a
        sign-in, a provider without key that is switched on. A paused one (key saved, switched off) still counts."""
        spec = self.catalog.get(provider_id)
        if spec is None:
            return False
        if spec.auth == "oauth":
            return self.signed_in(provider_id)
        if spec.needs_key:
            return self.has_key(provider_id)
        return self.is_enabled(provider_id)

    def signed_in(self, provider_id: str) -> bool:
        """An OAuth provider with a live session (cheap, in memory). Only Schwab has one."""
        if provider_id != "schwab":
            return False
        try:
            from hokma.schwab import auth

            return bool(auth.is_connected())
        except Exception:                                  # noqa: BLE001  (no auth module yet, or it cannot say: not signed in)
            return False

    # ---- IBKR: the login (only for the mask and the account check), the mode and the broker rows ----

    def _ibkr_read(self) -> dict | None:
        """Blocking. The saved login, or None. It never leaves this object whole: callers take the mask or the fingerprint check."""
        raw = self.store.get(IBKR_LOGIN_ENTRY)
        try:
            value = json.loads(raw) if raw else None
        except ValueError:
            return None
        if isinstance(value, dict) and isinstance(value.get("username"), str) and isinstance(value.get("account"), str):
            return value
        return None

    def ibkr_account(self) -> str | None:
        """Blocking. The saved account number, for the fingerprint check of the session. It stays inside the connector."""
        saved = self._ibkr_read()
        return saved["account"] if saved else None

    def ibkr_login_saved(self) -> bool:
        return self._ibkr_login

    def ibkr_mask(self) -> str | None:
        """Blocking. `••••1234` of the saved account, or None."""
        from hokma.broker import external

        account = self.ibkr_account()
        return external.mask(account) if account else None

    def bind_ibkr(self) -> None:
        """Teach the one IBKR session which account to expect (it compares fingerprints, never the numbers) and teach the log scrubber the saved
        identifiers. Nothing is opened. A session that cannot be built leaves a line in the log with the type only."""
        try:
            from hokma.broker.ibkr import session as ibkr_session

            session = ibkr_session.get_session()
            session.set_account_check(ibkr_session.fingerprint_check(self.ibkr_account))
            self._watch_ibkr(session)
            saved = self._ibkr_read()
            if saved:
                ibkr_session.register_secret(saved["account"])
                ibkr_session.register_secret(saved["username"], "\u2022\u2022\u2022\u2022user")
        except Exception as exc:                           # noqa: BLE001
            log.warning("the IBKR session was not bound to the saved account: %s", type(exc).__name__)

    def _watch_ibkr(self, session) -> None:
        """Whenever the session reaches Gateway (a card test, the switch, a restart of Hokma, Gateway opened later), the broker row and the accounts of IBKR
        exist and the file the chat reads is written: the rows were only made by `add`, so a connection that came up any other way had none (task 3732)."""
        if self._ibkr_watched is session:
            return
        self._ibkr_watched = session

        def heard(status) -> None:
            if status.state == "live" and self.is_enabled(IBKR_ID):
                threading.Thread(target=self._ibkr_went_live, args=(session,), name="ibkr-rows", daemon=True).start()

        session.add_status_listener(heard)

    def _ibkr_went_live(self, session) -> None:
        """Worker thread (it blocks on the database and on Gateway): open the rows, then keep the shared file."""
        deadline = time.monotonic() + 5
        while not session.is_live and time.monotonic() < deadline:        # the status turns live a moment before the link is usable
            time.sleep(0.1)
        try:
            with self._ibkr_sync_lock:
                self._open_ibkr_accounts()
        except Exception as exc:                           # noqa: BLE001  (only the type)
            log.warning("ibkr accounts were not opened when the session came up: %s", type(exc).__name__)
        try:
            from hokma.broker.ibkr import share

            share.start_writer(session)
            share.start_commands(session)
        except Exception as exc:                           # noqa: BLE001
            log.warning("the IBKR share file did not start: %s", type(exc).__name__)

    def put_ibkr_login(self, username: object, account: object) -> str:
        """Save the IBKR username and account number in the credential store. Returns only the mask. Nothing is saved when there is no store."""
        from hokma.broker import external

        self.spec(IBKR_ID)
        if (not isinstance(username, str) or not IBKR_USERNAME.fullmatch(username.strip())
                or not isinstance(account, str) or not IBKR_ACCOUNT.fullmatch(account.strip())):
            raise ServiceError("connections.ibkr_bad_login", 422)
        value = {"username": username.strip(), "account": account.strip().upper()}
        try:
            self.store.set(IBKR_LOGIN_ENTRY, json.dumps(value, separators=(",", ":")))
        except StoreUnavailable:
            raise ServiceError("connections.store_unavailable", 503) from None
        self._ibkr_login = True
        self.bind_ibkr()
        return external.mask(value["account"])

    def delete_ibkr_login(self) -> None:
        try:
            self.store.delete(IBKR_LOGIN_ENTRY)
        except StoreUnavailable:
            raise ServiceError("connections.store_unavailable", 503) from None
        self._ibkr_login = False

    def ibkr_mode(self) -> str:
        return self.settings.ibkr_mode()

    def set_ibkr_mode(self, mode: object, confirm: object = False) -> dict:
        """`paper` or `live`. Live needs `confirm` and does not touch the orders switch of the IBKR broker (on by default since 1.8.9). Returns
        `{"mode", "changed"}`. The caller applies the new mode to the session (in the event loop)."""
        if mode not in IBKR_MODES:
            raise ServiceError("connections.bad_request", 422)
        self.spec(IBKR_ID)
        previous = self.settings.ibkr_mode()
        if mode == "live" and previous != "live" and confirm is not True:
            raise ServiceError("connections.ibkr_confirm_live", 409)
        if mode == previous:
            return {"mode": mode, "changed": False}
        self.settings.set_ibkr_mode(mode)
        self._ibkr_broker_config()
        return {"mode": mode, "changed": True}

    def _ibkr_broker_config(self, orders_off: bool = False) -> None:
        """`brokers.config.paper` of the IBKR broker follows the mode (as Alpaca's follows its key); with `orders_off` the orders switch goes off too.
        No broker row yet is fine: `mark_added` calls this again after the accounts are opened."""
        try:
            from hokma.db import get_database

            paper = self.settings.ibkr_mode() == "paper"
            with get_database().write() as u:
                for row in u.broker.list_brokers():
                    if row.kind != IBKR_ID:
                        continue
                    config = {**row.config, "paper": paper}
                    if orders_off:
                        config["orders_enabled"] = False
                    if config != row.config:
                        u.broker.set_broker_config(row.id, config)
        except Exception as exc:                           # noqa: BLE001  (the database is not the connection's business)
            log.warning("the IBKR broker was not updated for the mode: %s", type(exc).__name__)

    def _open_ibkr_accounts(self) -> None:
        """The IBKR broker and one account per account Gateway lists (idempotent), with its `paper` flag. The orders switch stays off. No
        credential store for the fingerprint key is `connections.store_unavailable`; any other failure only leaves a line in the log."""
        from hokma.broker import ibkr as ibkr_broker

        try:
            ibkr_broker.sync_accounts()
        except StoreUnavailable:
            raise ServiceError("connections.store_unavailable", 503) from None
        except Exception as exc:                           # noqa: BLE001  (never an account in the log: only the type)
            log.warning("ibkr accounts were not opened as broker accounts: %s", type(exc).__name__)
        self._ibkr_broker_config()

    def _archive_ibkr_accounts(self) -> None:
        """Removing IBKR archives its accounts (nothing is deleted) and turns its orders switch off."""
        try:
            from hokma.db import get_database

            with get_database().write() as u:
                for row in u.broker.list_brokers():
                    if row.kind != IBKR_ID:
                        continue
                    u.broker.archive_broker_accounts(row.id)
                    u.broker.set_broker_config(row.id, {**row.config, "orders_enabled": False, "removed": True})     # bug 1321: ensure_broker reads the mark on reconnect
        except Exception as exc:                           # noqa: BLE001
            log.warning("ibkr broker accounts were not archived: %s", type(exc).__name__)

    def add(self, provider_id: str, fields: dict, test: Callable[[], dict]) -> dict:
        """Save the key (when the provider has one), switch it on and run `test()` (blocking, returns the test result
        of the hub). A failed test undoes the change: the new key is dropped and the previous one, if any, is put
        back; the switch returns to what it was. Returns `{"added": bool, "test": dict}`.

        Schwab (OAuth) is the one exception: its Client ID and Secret are kept when the test fails because there is no
        sign-in yet (the sign-in is the next step); with a live session the same undo rule applies."""
        spec = self.spec(provider_id)
        if spec.auth == "gateway":
            if not self.ibkr_login_saved():
                raise ServiceError("connections.ibkr_no_login", 409)
            self.bind_ibkr()
        keeps_credentials = spec.auth == "oauth" and not self.signed_in(provider_id)
        previous_key = self.store.get(provider_id) if spec.needs_key else None
        previous_enabled = self.settings.explicit_enabled(provider_id)
        if spec.needs_key and (fields or not self.has_key(provider_id)):
            self.put_key(provider_id, fields)              # refuses a malformed key before anything changes
        self.settings.set_enabled(provider_id, True)
        try:
            result = test()
        except BaseException:
            self._undo_add(spec, previous_key, previous_enabled, keeps_credentials)
            raise
        if result.get("ok"):
            self.mark_added(provider_id, first_time=previous_enabled is not True)
            return {"added": True, "test": result}
        self._undo_add(spec, previous_key, previous_enabled, keeps_credentials)
        return {"added": False, "test": result}

    def _undo_add(self, spec: ProviderSpec, previous_key: str | None, previous_enabled: bool | None,
                  keep_new_key: bool) -> None:
        if spec.needs_key and not keep_new_key:
            try:
                if previous_key is not None:
                    self.store.set(spec.id, previous_key)
                    self._saved[spec.id] = True
                else:
                    self.store.delete(spec.id)
                    self._saved[spec.id] = False
            except StoreUnavailable:
                log.error("the key of %s could not be put back after a failed test", spec.id)
        self.settings.restore_enabled(spec.id, previous_enabled)

    def mark_added(self, provider_id: str, first_time: bool | None = None) -> list[int]:
        """The provider is connected for good: switch it on and give it to the desks (rule 5). Schwab, the first time,
        goes to the first place of every use it serves (4.4). Idempotent: a second call changes nothing. Returns the
        desks that got a row. Schwab's `auth.finish_login` calls it after a good test."""
        spec = self.spec(provider_id)
        if first_time is None:
            first_time = self.settings.explicit_enabled(provider_id) is not True
        if spec.auth == "oauth" and first_time:
            self.settings.move_first(tuple(self.catalog.uses_of(provider_id)), provider_id, self.catalog.default_priority)
        if first_time:
            self.settings.set_enabled(provider_id, True)
        if spec.role == "broker" and first_time:
            current = self.settings.data_source()
            if current is None or not self.is_added(current):
                self.settings.set_data_source(provider_id)      # the first broker that connects is the source, until the user picks another
        try:
            from hokma.desks import service as desks

            given = desks.enable_connection_everywhere(provider_id)
        except Exception as exc:                           # noqa: BLE001  (the desks are not the connection's business)
            log.warning("desks were not given %s: %s", provider_id, type(exc).__name__)
            given = []
        if provider_id == "schwab":
            self._open_schwab_accounts()
        if provider_id == IBKR_ID:
            with self._ibkr_sync_lock:
                self._open_ibkr_accounts()
        return given

    def _open_schwab_accounts(self) -> None:
        """SPEC-015 18.2 point 2: the Schwab broker and one account per Schwab account (idempotent). No credential store
        for the fingerprint key is `connections.store_unavailable`; any other failure (Schwab or the database not
        answering now) only leaves a line in the log: the next `mark_added` does it again."""
        from hokma.broker import schwab as schwab_broker

        try:
            schwab_broker.sync_accounts()
        except StoreUnavailable:
            raise ServiceError("connections.store_unavailable", 503) from None
        except Exception as exc:                           # noqa: BLE001  (never a number or a hash in the log: only the type)
            log.warning("schwab accounts were not opened as broker accounts: %s", type(exc).__name__)

    def _archive_schwab_accounts(self) -> None:
        """SPEC-015 18.2 point 2: removing Schwab archives its accounts (nothing is deleted) and turns the orders off."""
        from hokma.broker import schwab as schwab_broker

        try:
            schwab_broker.archive_accounts()
        except Exception as exc:                           # noqa: BLE001
            log.warning("schwab broker accounts were not archived: %s", type(exc).__name__)

    def remove(self, provider_id: str) -> None:
        """Forget the provider: a key provider loses its key and is switched off; Coinbase is switched off; Schwab loses
        its Client ID, Secret and session; IBKR loses its saved login and its accounts are archived with the orders off."""
        spec = self.spec(provider_id)
        if spec.auth == "oauth":
            try:
                from hokma.schwab import auth

                auth.sign_out()
            except Exception as exc:                       # noqa: BLE001  (the entries are deleted below anyway)
                log.info("sign out of %s was not clean: %s", provider_id, type(exc).__name__)
            try:
                self.store.delete(provider_id + SESSION_SUFFIX)
                self.store.delete(provider_id)
            except StoreUnavailable:
                raise ServiceError("connections.store_unavailable", 503) from None
            self._saved[provider_id] = False
            if provider_id == "schwab":
                self._archive_schwab_accounts()
        elif spec.auth == "gateway":
            self.delete_ibkr_login()
            self._archive_ibkr_accounts()
        elif spec.needs_key:
            self.delete_key(provider_id)
        self.settings.set_enabled(provider_id, False)
