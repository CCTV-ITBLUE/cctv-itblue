"""Unpaired probes that reported themselves from the local network.

Reports are unauthenticated, so they stay in bounded process memory and grant nothing.
A probe gets a certificate only after an operator adds it in the panel.
"""

import threading
from datetime import timedelta

from app.kernel.models import utc_now

VISIBLE_FOR = timedelta(seconds=60)
LIMIT = 32
LIMIT_PER_ADDRESS = 4


class Discovery:
    def __init__(self):
        self._lock = threading.Lock()
        self._found = {}
        self._refused_at = None

    def _prune(self):
        oldest = utc_now() - VISIBLE_FOR
        self._found = {k: v for k, v in self._found.items() if v["last_seen_at"] > oldest}

    def report(self, fingerprint, entry):
        """Remember a report; return False when the list or the sender's share is full."""
        with self._lock:
            self._prune()
            address = entry["ip_address"]
            same = sum(item["ip_address"] == address for item in self._found.values())
            if fingerprint not in self._found and (
                len(self._found) >= LIMIT or same >= LIMIT_PER_ADDRESS
            ):
                self._refused_at = utc_now()
                return False
            self._found[fingerprint] = entry | {
                "fingerprint": fingerprint,
                "last_seen_at": utc_now(),
            }
            return True

    def take(self, fingerprint):
        """Hand a report over once, so two clicks cannot add the same device twice."""
        with self._lock:
            self._prune()
            return self._found.pop(fingerprint, None)

    def overflowed(self):
        """True when some devices were recently left out of the list."""
        with self._lock:
            return bool(self._refused_at and self._refused_at > utc_now() - VISIBLE_FOR)

    def forget(self, fingerprint):
        with self._lock:
            self._found.pop(fingerprint, None)

    def visible(self):
        """Public fields only, with a warning when two devices claim one MAC address."""
        with self._lock:
            self._prune()
            found = list(self._found.values())
        macs = [mac for item in found for mac in item["mac_addresses"]]
        return [
            {key: value for key, value in item.items() if key not in ("public_key", "instance_id")}
            | {"duplicate_mac": any(macs.count(mac) > 1 for mac in item["mac_addresses"])}
            for item in sorted(found, key=lambda item: (item["hostname"], item["fingerprint"]))
        ]
