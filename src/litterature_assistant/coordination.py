"""Online, non-expiring mutual exclusion for agents on separate computers.

The coordination directory must be outside desktop synchronization. Only this
protocol may remove its lock; there is deliberately no timeout or force takeover.
A computer only ever deletes the reservation whose token its own receipt records.

Because the reservation never changes owner by itself, an outage is waited out:
nothing is published until ownership is verified again. A run that stops anyway
leaves its receipt, and this computer's next run releases that reservation.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import getpass
import json
import os
import re
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4
from xml.etree import ElementTree

import httpx

from .core import PipelineError, load_json, runtime_dir, save_json


class CoordinationLost(PipelineError):
    pass


_active = ContextVar("analysis_coordination", default=None)


def settings(cfg):
    options = cfg.get("coordination", {})
    marker = load_json(cfg["data_dir"] / "analysis-coordination.json", {})
    if not options.get("enabled") and not marker:
        return None
    url = options.get("url", "").rstrip("/")
    parsed = urlsplit(url)
    password = os.environ.get(options.get("password_env", "NEXTCLOUD_APP_PASSWORD")) or options.get("app_password")
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or not options.get("username") or not password):
        raise PipelineError("Configure the Nextcloud coordination URL, username and app password in this computer’s private config.toml before analyzing.")
    if marker and marker.get("url") != url:
        raise PipelineError("This library requires the same Nextcloud coordination URL on both computers.")
    return url, options["username"], password


INTERACTIVE_WAIT = 20  # Seconds a click or a manual command waits for Nextcloud.
UNREACHABLE = ("Nextcloud is unreachable. Analysis stopped without publishing further results; "
               "this computer releases its reservation on its next run, once Nextcloud answers.")
ORPHANED = ("Nextcloud holds an analysis lock without an owner record, so it cannot be released automatically. "
            "Stop the agents on both computers, delete the analysis-lock folder in the Nextcloud coordination "
            "folder, then retry.")


def outage_wait(cfg, interactive=False):
    """Seconds to wait for an unreachable Nextcloud before stopping."""
    minutes = cfg.get("coordination", {}).get("outage_wait_minutes", 30)
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 0 <= minutes <= 1440:
        raise PipelineError("coordination.outage_wait_minutes must be a number of minutes between 0 and 1440.")
    return min(minutes * 60, INTERACTIVE_WAIT) if interactive else minutes * 60


def _notice(message):
    print(f"{datetime.now().astimezone():%H:%M} {message}", file=sys.stderr, flush=True)


class Reservation:
    def __init__(self, client, url, owner, patience=0):
        self.client, self.url, self.owner, self.patience = client, url, owner, patience
        self.last_check = 0
        self.failed = False
        self.silent_since = None

    def attempt(self, method, suffix="", **kwargs):
        """Send once. None means no usable answer: the server may or may not have acted."""
        try:
            response = self.client.request(method, self.url + suffix, **kwargs)
        except httpx.HTTPError as error:
            response, reason = None, type(error).__name__
        # A gateway error, maintenance mode or throttling says nothing about the lock.
        if response is not None and response.status_code < 500 and response.status_code != 429:
            if self.silent_since is not None and self.patience:
                _notice("Nextcloud answers again; continuing.")
            self.silent_since = None
            return response
        if self.silent_since is None:
            self.silent_since = time.monotonic()
            if self.patience:
                wait = f"{self.patience / 60:g} min" if self.patience >= 60 else f"{self.patience:g} s"
                reason = f"HTTP {response.status_code}" if response is not None else reason
                _notice(f"Nextcloud is unreachable ({reason}); waiting up to {wait} for it. Nothing is published meanwhile.")
        return None

    def remaining(self, since=None):
        """Seconds of patience left; stops the run once the outage has outlasted it."""
        left = (self.silent_since if since is None else since) + self.patience - time.monotonic()
        if left <= 0:
            self.failed = True
            raise CoordinationLost(UNREACHABLE)
        return left

    def wait(self, delay, since=None):
        time.sleep(min(delay, self.remaining(since)))

    def request(self, method, suffix="", **kwargs):
        """An idempotent request, repeated until Nextcloud answers."""
        delay = 1
        while True:
            response = self.attempt(method, suffix, **kwargs)
            if response is not None:
                return response
            self.wait(delay)
            delay = min(delay * 2, 30)

    def owned(self, response, token):
        """True if owner.json names `token`, False if it names another one, None if unreadable."""
        try:
            found = response.json().get("token") if response.status_code == 200 else None
        except (ValueError, AttributeError):
            found = None
        return found == token if isinstance(found, str) else None

    def check(self, force=False):
        if self.failed:
            raise CoordinationLost("Analysis ownership could not be verified. No further results will be published.")
        if not force and time.monotonic() - self.last_check < 3:
            return
        headers = {"Cache-Control": "no-cache"}
        if force:
            response = self.request("GET", "/owner.json", headers=headers)
        else:
            # Polling only stops doomed work early: every publication forces a
            # verified check, so an outage need not interrupt the reading agent.
            response = self.attempt("GET", "/owner.json", headers=headers)
            if response is None:
                self.remaining()
                self.last_check = time.monotonic()
                return
        if not self.owned(response, self.owner["token"]):
            self.failed = True
            raise CoordinationLost("Analysis ownership changed or Nextcloud refused access. This run stopped without publishing further results.")
        self.last_check = time.monotonic()


def check_ownership(*, force=False):
    active = _active.get()
    if active:
        active.check(force)


@contextmanager
def analysis_guard(cfg, *, interactive=False):
    options = settings(cfg)
    if options is None:
        yield
        return
    patience = outage_wait(cfg, interactive)
    from .cancellation import analysis_lock
    # Docker and the native worker may have different flock domains. Protect
    # the local receipt with the same atomic-directory protocol on both sides.
    with analysis_lock(runtime_dir(cfg) / "online-reservation"):
        with _reservation(cfg, options, patience):
            yield


def _settle(reservation, token):
    """Release the reservation recorded under `token` if Nextcloud still holds it.

    Returns False when the lock now belongs to another reservation, which is
    left untouched. Raises while the outcome cannot be established.
    """
    started, delay = time.monotonic(), 1
    while True:
        response = reservation.request("PROPFIND", headers={"Depth": "0"})
        if response.status_code == 404:
            return True  # Never created, or already released.
        if response.status_code == 207:
            answer = reservation.request("GET", "/owner.json", headers={"Cache-Control": "no-cache"})
            owned = reservation.owned(answer, token)
            if owned is False:
                return False
            if owned is None and answer.status_code == 404:
                raise PipelineError(ORPHANED)
            if owned:
                response = reservation.attempt("DELETE")
                if response is None:
                    # The lost reply may hide a success after which a peer reserved:
                    # verify the owner again instead of repeating the DELETE.
                    reservation.wait(delay, started)
                    delay = min(delay * 2, 30)
                    continue
                if response.status_code in (200, 204, 404):
                    return True
        raise PipelineError("Nextcloud refused access to the analysis lock; this computer’s receipt was preserved. Check the coordination folder and credentials.")


def _settle_receipt(reservation, receipt):
    """Release what a stopped run of this computer left on the server.

    Only call while holding the online-reservation lease: it proves that the
    run which wrote the receipt no longer relies on its reservation.
    """
    recorded = load_json(receipt, {})
    if not recorded:
        return True
    if recorded.get("url", "") + "/analysis-lock" != reservation.url:
        raise PipelineError("This computer’s unreleased analysis lock was taken with another coordination URL. Restore that URL in config.toml and run recover-analysis-lock.")
    released = _settle(reservation, recorded.get("token"))
    receipt.unlink()
    return released


@contextmanager
def _reservation(cfg, options, patience):
    from .day_analysis import device_id
    url, username, password = options
    owner = {"token": uuid4().hex, "device_id": device_id(cfg),
             "started_at": datetime.now(timezone.utc).isoformat()}
    receipt = runtime_dir(cfg) / "coordination-receipt.json"
    with httpx.Client(auth=(username, password), timeout=10, follow_redirects=False, trust_env=False) as client:
        reservation = Reservation(client, url + "/analysis-lock", owner, patience)
        started, delay = time.monotonic(), 1
        while True:
            # A receipt is a reservation that a stopped run could not release, or
            # an attempt below whose outcome is unknown. Settle it with the server.
            _settle_receipt(reservation, receipt)
            # Persist before MKCOL: a lost response may still mean we acquired it.
            save_json(receipt, {"url": url, **owner})
            response = reservation.attempt("MKCOL")
            if response is not None:
                break
            reservation.wait(delay, started)
            delay = min(delay * 2, 30)
        if response.status_code != 201:
            if 300 <= response.status_code < 500:
                receipt.unlink(missing_ok=True)
            if response.status_code in (405, 409, 423):
                raise PipelineError("Another computer holds the analysis lock, or the coordination folder is missing. Wait for it to finish; do not delete an active lock.")
            raise PipelineError("Nextcloud refused the analysis lock. Check the coordination folder and credentials.")
        response = reservation.request("PUT", "/owner.json", json=owner)
        if response.status_code not in (200, 201, 204):
            raise PipelineError("Could not record analysis ownership. The server lock is retained; see the README to remove it.")
        reservation.check(force=True)
        save_json(cfg["data_dir"] / "analysis-coordination.json", {"url": url})
        token = _active.set(reservation)
        try:
            yield
            reservation.check(force=True)
        finally:
            _active.reset(token)
            # Never release after an uncertain ownership check. No automatic
            # expiry means a sleeping process cannot resume under a new owner.
            # The receipt then lets this computer's next run release the lock.
            if not reservation.failed:
                reservation.check(force=True)
                _settle(reservation, owner["token"])
                receipt.unlink(missing_ok=True)


def recover_lock(cfg):
    """Recover only this stopped computer's recorded reservation, never a peer's."""
    from .cancellation import analysis_lock
    from .core import run_lock
    options = settings(cfg)
    if options is None:
        raise PipelineError("Nextcloud coordination is not configured.")
    url, username, password = options
    receipt = runtime_dir(cfg) / "coordination-receipt.json"
    with (analysis_lock(runtime_dir(cfg)), run_lock(runtime_dir(cfg)),
          analysis_lock(runtime_dir(cfg) / "online-reservation")):
        owner = load_json(receipt, {})
        if not owner or owner.get("url") != url:
            raise PipelineError("No recovery receipt for this computer and coordination folder.")
        with httpx.Client(auth=(username, password), timeout=10, follow_redirects=False, trust_env=False) as client:
            reservation = Reservation(client, url + "/analysis-lock", owner, outage_wait(cfg, interactive=True))
            if not _settle_receipt(reservation, receipt):
                raise CoordinationLost("Another run now holds the analysis lock; this computer had nothing left to release.")


def setup_error(response, operation):
    status = response.status_code
    advice = {
        401: "Nextcloud rejected the username or app password. Use the username and password shown when you create an app password in Nextcloud Settings → Security.",
        403: "Nextcloud denied access. Check that the app password has filesystem access and that the account can create folders at this location.",
        404: "Nextcloud could not find this path. Check the URL in Nextcloud Files settings → WebDAV.",
        405: "The server rejected this WebDAV method. Check that the URL points to the authenticated Nextcloud WebDAV endpoint.",
        409: "The parent folder is missing or inaccessible. Use an existing parent folder in Nextcloud.",
        429: "Nextcloud is rate limiting requests. Wait before retrying.",
    }.get(status, "Check the Nextcloud WebDAV endpoint and try again.")
    if 300 <= status < 400:
        advice = "The endpoint redirects. Use the direct HTTPS WebDAV URL shown in Nextcloud Files settings."
    return PipelineError(f"{operation} failed (HTTP {status}). {advice}")


def verify_coordination_folder(client, address):
    def properties(url):
        return client.request(
            "PROPFIND", url, headers={"Depth": "0", "Content-Type": "application/xml"},
            content=b'<propfind xmlns="DAV:"><prop><resourcetype/></prop></propfind>',
        )

    response = properties(address)
    if response.status_code == 404:
        # Authenticate against the existing parent before attempting a write.
        parent = properties(address.rsplit("/", 1)[0])
        if parent.status_code != 207:
            raise setup_error(parent, "Checking the Nextcloud parent folder")
        created = client.request("MKCOL", address)
        if created.status_code not in (201, 405):  # A peer may have just created it.
            raise setup_error(created, "Creating the Nextcloud coordination folder")
        response = properties(address)
    if response.status_code != 207:
        raise setup_error(response, "Checking the Nextcloud coordination folder")
    try:
        collection = ElementTree.fromstring(response.content).find(".//{DAV:}resourcetype/{DAV:}collection")
    except ElementTree.ParseError:
        raise PipelineError("Nextcloud returned invalid WebDAV folder properties. Check the WebDAV URL.") from None
    if collection is None:
        raise PipelineError("The coordination URL must point to a Nextcloud folder.")


def configure_nextcloud(cfg, *, url=None, username=None):
    """Store a masked local credential only after validating the WebDAV folder."""
    from .core import atomic_write, run_lock
    from .cancellation import analysis_lock
    options = dict(cfg.get("coordination", {}), enabled=True)
    if url is not None:
        options["url"] = url.rstrip("/")
    if username is not None:
        options["username"] = username
    options["app_password"] = getpass.getpass("Nextcloud app password (hidden): ").strip()
    # Validate exactly the entered credential, even if an old environment
    # override is present in this terminal but absent from the worker service.
    options["password_env"] = ""
    candidate = dict(cfg, coordination=options)
    address, account, password = settings(candidate)
    options["password_env"] = "NEXTCLOUD_APP_PASSWORD"
    with analysis_lock(runtime_dir(cfg)), run_lock(runtime_dir(cfg)):
        with httpx.Client(auth=(account, password), timeout=10, follow_redirects=False, trust_env=False) as client:
            try:
                verify_coordination_folder(client, address)
            except httpx.HTTPError:
                raise PipelineError("Nextcloud is unreachable. Configuration was not saved.") from None
        path = cfg["config_path"]
        original = path.read_text()
        section = "[coordination]\n" + "\n".join(
            f"{key} = {('true' if value else 'false') if isinstance(value, bool) else json.dumps(value)}"
            for key, value in options.items()) + "\n"
        pattern = r"(?ms)^\[coordination\][ \t]*(?:#[^\n]*)?\n.*?(?=^\[|\Z)"
        updated = re.sub(pattern, lambda _: section + "\n", original) if re.search(pattern, original) else original.rstrip() + "\n\n" + section
        atomic_write(path, updated)
        path.chmod(0o600)
        save_json(cfg["data_dir"] / "analysis-coordination.json", {"url": address})
