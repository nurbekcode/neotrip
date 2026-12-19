"""Persistent, atomic rolling limits for public form submissions.

The database is separate from Django's application database and file cache.
No Django migrations or external service are needed.
"""
from contextlib import closing
from hashlib import sha256
from ipaddress import ip_address, ip_network, IPv6Address
import math
import sqlite3
import time

LIMIT = 3
WINDOW_SECONDS = 24 * 60 * 60

# Scope by URL name, not the URL path or its language/article ID.
FORM_SCOPES = {
    "main_about": "about-comment",
    "main_contact": "contact",
    "detail_post": "blog-comment",
    "register": "signup",
    "reset_password": "password-reset",
}

# Local reverse proxies and Docker bridge networks. Override with the actual
# trusted proxy IP/network via FORM_RATE_LIMIT_TRUSTED_PROXIES in production.
DEFAULT_TRUSTED_PROXIES = "127.0.0.0/8,::1/128,172.16.0.0/12"


def _address(value):
    try:
        address = ip_address(value.strip())
    except (ValueError, AttributeError):
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def client_ip(meta, trusted_proxies=DEFAULT_TRUSTED_PROXIES):
    """Ignore forwarded headers except from a configured reverse proxy.

    For Nginx's proxy_add_x_forwarded_for, the rightmost address is the peer
    Nginx actually saw. Do not trust the client-controlled leftmost value.
    """
    peer = _address(meta.get("REMOTE_ADDR", ""))
    if peer is None:
        return "unknown"

    networks = []
    for item in trusted_proxies.split(","):
        if item.strip():
            try:
                networks.append(ip_network(item.strip(), strict=False))
            except ValueError:
                # Invalid configuration must not make a proxy trusted.
                continue
    if any(peer in network for network in networks):
        forwarded = meta.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            candidate = _address(forwarded.rsplit(",", 1)[-1])
        else:
            candidate = _address(meta.get("HTTP_X_REAL_IP", ""))
        if candidate is not None:
            return str(candidate)
    return str(peer)


def identities_for(meta, user_id=None, trusted_proxies=DEFAULT_TRUSTED_PROXIES):
    """Rate-limit every IP and, for logged-in users, their account as well."""
    identities = ["ip:" + client_ip(meta, trusted_proxies)]
    if user_id is not None:
        identities.append("user:" + str(user_id))
    return tuple(
        sha256(identity.encode("utf-8")).hexdigest() for identity in identities
    )


def reserve_submission(database, scope, identities, *, now=None):
    """Atomically consume one slot for all identities, or return Retry-After.

    A return value of 0 means allowed. A positive number of seconds means
    that the request was rejected; it does not consume another slot.
    """
    identities = tuple(dict.fromkeys(identities))
    if not identities:
        raise ValueError("At least one rate-limit identity is required")

    now = time.time() if now is None else now
    cutoff = now - WINDOW_SECONDS

    with closing(sqlite3.connect(str(database), timeout=5)) as connection:
        with connection:
            # SQLite serializes writers across processes, so concurrent POSTs
            # cannot all read the same remaining allowance and slip through.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS form_submission (
                    scope TEXT NOT NULL,
                    identity TEXT NOT NULL,
                    submitted_at REAL NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS submission_scope_identity "
                "ON form_submission(scope, identity, submitted_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS submission_expiry "
                "ON form_submission(submitted_at)"
            )
            connection.execute(
                "DELETE FROM form_submission WHERE submitted_at <= ?", (cutoff,)
            )

            retry_after = 0
            for identity in identities:
                count, oldest = connection.execute(
                    "SELECT COUNT(*), MIN(submitted_at) FROM form_submission "
                    "WHERE scope = ? AND identity = ?",
                    (scope, identity),
                ).fetchone()
                if count >= LIMIT:
                    retry_after = max(
                        retry_after, 1, math.ceil(oldest + WINDOW_SECONDS - now)
                    )

            if retry_after:
                return retry_after

            connection.executemany(
                "INSERT INTO form_submission(scope, identity, submitted_at) "
                "VALUES (?, ?, ?)",
                [(scope, identity, now) for identity in identities],
            )
            return 0
