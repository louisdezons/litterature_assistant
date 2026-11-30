"""Online, non-expiring mutual exclusion for agents on separate computers.

The coordination directory must be outside desktop synchronization. Only this
protocol may remove its lock; there is deliberately no timeout or force takeover.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import getpass
import json
import os
import re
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


class Reservation:
    def __init__(self, client, url, owner):
        self.client, self.url, self.owner = client, url, owner
        self.last_check = 0
        self.failed = False

    def request(self, method, suffix="", **kwargs):
        try:
            return self.client.request(method, self.url + suffix, **kwargs)
        except httpx.HTTPError:
            self.failed = True
            raise CoordinationLost("Nextcloud is unreachable. Analysis stopped; its server lock is retained until the stopped run is recovered.") from None

    def check(self, force=False):
        if self.failed:
            raise CoordinationLost("Analysis ownership could not be verified. No further results will be published.")
        if not force and time.monotonic() - self.last_check < 3:
            return
        response = self.request("GET", "/owner.json", headers={"Cache-Control": "no-cache"})
        try:
            valid = response.status_code == 200 and response.json().get("token") == self.owner["token"]
        except (ValueError, AttributeError):
            valid = False
        if not valid:
            self.failed = True
            raise CoordinationLost("Analysis ownership changed or Nextcloud refused access. This run stopped without publishing further results.")
        self.last_check = time.monotonic()


def check_ownership(*, force=False):
    active = _active.get()
    if active:
        active.check(force)


@contextmanager
def analysis_guard(cfg):
    options = settings(cfg)
    if options is None:
        yield
        return
    from .cancellation import analysis_lock
    # Docker and the native worker may have different flock domains. Protect
    # the local receipt with the same atomic-directory protocol on both sides.
    with analysis_lock(runtime_dir(cfg) / "online-reservation"):
        with _reservation(cfg, options):
            yield


@contextmanager
def _reservation(cfg, options):
    from .day_analysis import device_id
    url, username, password = options
    owner = {"token": uuid4().hex, "device_id": device_id(cfg),
             "started_at": datetime.now(timezone.utc).isoformat()}
    receipt = runtime_dir(cfg) / "coordination-receipt.json"
    with httpx.Client(auth=(username, password), timeout=10, follow_redirects=False, trust_env=False) as client:
        reservation = Reservation(client, url + "/analysis-lock", owner)
        # Persist before MKCOL: a lost response may still mean we acquired it.
        # Never overwrite an earlier receipt needed to recover an uncertain lock.
        if receipt.exists():
            raise PipelineError("This computer has an unreleased analysis lock. Stop its agents and recover the lock before retrying.")
        save_json(receipt, {"url": url, **owner})
        response = reservation.request("MKCOL")
        if response.status_code != 201:
            if 400 <= response.status_code < 500:
                receipt.unlink(missing_ok=True)
            if response.status_code in (405, 409, 423):
                raise PipelineError("Another computer holds the analysis lock, or the coordination folder is missing. Wait for it to finish; do not delete an active lock.")
            raise PipelineError("Nextcloud refused the analysis lock. Check the coordination folder and credentials.")
        response = reservation.request("PUT", "/owner.json", json=owner)
        if response.status_code not in (200, 201, 204):
            raise PipelineError("Could not record analysis ownership. The server lock is retained; recover it before retrying.")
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
            if not reservation.failed:
                reservation.check(force=True)
                response = reservation.request("DELETE")
                if response.status_code not in (200, 204):
                    raise CoordinationLost("Nextcloud did not release the analysis lock. Results already saved are preserved; recover the lock before retrying.")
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
            reservation = Reservation(client, url + "/analysis-lock", owner)
            response = reservation.request("PROPFIND", headers={"Depth": "0"})
            if response.status_code == 404:
                receipt.unlink()
                return
            reservation.check(force=True)
            response = reservation.request("DELETE")
            if response.status_code not in (200, 204):
                raise PipelineError("Nextcloud refused lock recovery; the receipt was preserved.")
            receipt.unlink()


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
