"""How much data the probe exchanges with the central, as a mobile operator would bill it.

Every connection to the central reports its own totals from the kernel (TCP_INFO): they include
encryption and retransmissions. Headers are added per packet. Camera traffic stays in the local
network and is not part of it.
"""

import socket
import struct
import sys
import threading
from datetime import datetime
from pathlib import Path

import httpcore

MONITORING, PREVIEW, NETWORK = "monitoring", "preview", "network"
HEADERS = 52  # IPv4 (20) + TCP (20) + timestamps (12) per packet
TCP_INFO = 11
_INFO_SIZE = 208


def tcp_totals(sock):
    """(sent, received) bytes of this connection on the wire, or None when the system cannot say."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        info = sock.getsockopt(socket.IPPROTO_TCP, TCP_INFO, 256)
    except (OSError, AttributeError):
        return None
    if len(info) < _INFO_SIZE:
        return None
    (received,) = struct.unpack_from("Q", info, 128)
    packets_out, packets_in = struct.unpack_from("II", info, 136)
    (sent,) = struct.unpack_from("Q", info, 200)
    return sent + HEADERS * packets_out, received + HEADERS * packets_in


def interface_totals(root="/sys/class/net"):
    """(sent, received) of the physical network cards: the central, the cameras and the rest."""
    sent = received = 0
    for path in Path(root).glob("*/device"):
        try:
            statistics = path.parent / "statistics"
            out = int((statistics / "tx_bytes").read_text())
            received += int((statistics / "rx_bytes").read_text())
            sent += out
        except (OSError, ValueError):
            continue
    return sent, received


class Meter:
    """Totals not yet saved, by category. Shared by all connections of the probe."""

    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}
        self.interfaces = None

    def add(self, category, sent, received):
        if sent <= 0 and received <= 0:
            return
        with self.lock:
            before = self.pending.get(category, (0, 0))
            self.pending[category] = (before[0] + max(0, sent), before[1] + max(0, received))

    def read_interfaces(self):
        now = interface_totals()
        before, self.interfaces = self.interfaces, now
        if before:  # Counters start again from zero after a reboot or a driver reset.
            self.add(NETWORK, *(a - b if a >= b else a for a, b in zip(now, before, strict=True)))

    def save(self, state):
        self.read_interfaces()
        with self.lock:
            rows, self.pending = self.pending, {}
        try:
            state.add_usage(datetime.now().astimezone().date().isoformat(), rows)
        except Exception:
            for category, totals in rows.items():
                self.add(category, *totals)
            raise


class Tap(httpcore.NetworkBackend):
    """Opens the connections of one HTTP client and counts them."""

    def __init__(self, meter, category=MONITORING):
        self.meter, self.category = meter, category
        self.inner = httpcore.SyncBackend()
        self.lock = threading.Lock()
        self.streams = set()

    def connect_tcp(self, *args, **kwargs):
        return CountedStream(self.inner.connect_tcp(*args, **kwargs), self)

    def connect_unix_socket(self, *args, **kwargs):
        return CountedStream(self.inner.connect_unix_socket(*args, **kwargs), self)

    def sleep(self, seconds):
        self.inner.sleep(seconds)

    def settle(self, category=None):
        """Add what went through since the last time, under the given category."""
        with self.lock:
            streams = list(self.streams)
        for stream in streams:
            stream.settle(category)


class CountedStream(httpcore.NetworkStream):
    def __init__(self, inner, tap, seen=(0, 0), plain=(0, 0)):
        self.inner, self.tap, self.seen = inner, tap, seen
        self.out, self.back = plain
        with tap.lock:
            tap.streams.add(self)

    def read(self, max_bytes, timeout=None):
        data = self.inner.read(max_bytes, timeout)
        self.back += len(data)
        return data

    def write(self, buffer, timeout=None):
        self.inner.write(buffer, timeout)
        self.out += len(buffer)

    def settle(self, category=None):
        sock = self.inner.get_extra_info("socket")
        # Without kernel counters (not Linux) only the content is counted.
        totals = (tcp_totals(sock) if sock else None) or (self.out, self.back)
        with self.tap.lock:
            seen, self.seen = self.seen, totals
        self.tap.meter.add(category or self.tap.category, totals[0] - seen[0], totals[1] - seen[1])

    def close(self):
        try:
            self.settle()
        finally:
            with self.tap.lock:
                self.tap.streams.discard(self)
            self.inner.close()

    def start_tls(self, *args, **kwargs):
        with self.tap.lock:
            self.tap.streams.discard(self)
        secured = self.inner.start_tls(*args, **kwargs)
        return CountedStream(secured, self.tap, self.seen, (self.out, self.back))

    def get_extra_info(self, info):
        return self.inner.get_extra_info(info)


def count(client, meter, category=MONITORING):
    """Make an httpx client count its traffic. httpx has no public option for this."""
    client.tap = Tap(meter, category)
    client._transport._pool._network_backend = client.tap
    return client


def settle(client, category=None):
    tap = getattr(client, "tap", None)
    if tap is not None:
        tap.settle(category)
