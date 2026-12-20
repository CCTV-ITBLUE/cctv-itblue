"""Crash-safe local state. No camera credentials or frame data belong here."""

import json
import sqlite3
import threading
from contextlib import contextmanager


class QueueFullError(RuntimeError):
    pass


class State:
    def __init__(self, path, limit=100000):
        self.limit = limit
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS results (
                id TEXT PRIMARY KEY, body TEXT NOT NULL, rejected TEXT
            );
            CREATE TABLE IF NOT EXISTS auth_state (
                device TEXT PRIMARY KEY, version INTEGER NOT NULL, failures INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS slots (
                policy TEXT PRIMARY KEY, slot TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS commands (
                id TEXT PRIMARY KEY, status TEXT NOT NULL, detail TEXT NOT NULL,
                boot TEXT NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS usage (
                day TEXT NOT NULL, category TEXT NOT NULL,
                sent INTEGER NOT NULL, received INTEGER NOT NULL,
                reported INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, category)
            );
        """)
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(commands)")}
        if "payload" not in columns:
            self.db.execute("ALTER TABLE commands ADD COLUMN payload TEXT NOT NULL DEFAULT '{}'")
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(results)")}
        if "changed" not in columns:
            self.db.execute("ALTER TABLE results ADD COLUMN changed INTEGER NOT NULL DEFAULT 0")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS results_order ON results(changed DESC)"
            " WHERE rejected IS NULL"
        )
        self.db.commit()
        # Last outcome per camera. After a restart the first result counts as a change.
        self.outcomes = {}

    @contextmanager
    def transaction(self):
        with self.lock, self.db:
            yield self.db

    def add(self, result):
        # Allowlist prevents a future caller accidentally putting a task/password into the queue.
        allowed = {
            "result_id",
            "cycle_id",
            "device_id",
            "tested_at",
            "scheduled_at",
            "policy_id",
            "assignment_id",
            "credential_version",
            "ping_ok",
            "tcp_rtsp_ok",
            "auth_ok",
            "frame_ok",
            "latency_ms",
            "outcome",
            "detail",  # one short failure code (agent 1.4.3); it was refused here until 1.7.0
            "image",  # picture numbers and state (agent 1.7.0)
        }
        if set(result) - allowed:
            raise ValueError("Unexpected result fields")
        with self.transaction() as db:
            if db.execute("SELECT count(*) FROM results").fetchone()[0] >= self.limit:
                raise QueueFullError("Offline queue full; monitoring paused")
            device, outcome = result.get("device_id"), result.get("outcome")
            changed = self.outcomes.get(device) != outcome
            db.execute(
                "INSERT OR IGNORE INTO results(id,body,changed) VALUES(?,?,?)",
                (result["result_id"], json.dumps(result, sort_keys=True), changed),
            )
            if result.get("policy_id"):
                db.execute(
                    "INSERT INTO slots VALUES(?,?) ON CONFLICT(policy) "
                    "DO UPDATE SET slot=excluded.slot",
                    (result["policy_id"], result["scheduled_at"]),
                )
        self.outcomes[device] = outcome

    def pending(self, limit=200):
        with self.lock:
            results = [
                json.loads(r[0])
                for r in self.db.execute(
                    # After a long outage the backlog exceeds one batch. Changes of a camera's
                    # state go first (still in time order), so alarms and the live view catch
                    # up before the repetitive rest is delivered for the statistics.
                    "SELECT body FROM results WHERE rejected IS NULL"
                    " ORDER BY changed DESC, rowid LIMIT ?",
                    (limit,),
                )
            ]
        for result in results:
            if (
                result.get("outcome") == "offline"
                and result.get("ping_ok") is False
                and all(
                    result.get(field) is None for field in ("tcp_rtsp_ok", "auth_ok", "frame_ok")
                )
            ):
                # This old ONVIF result has no RTSP evidence to support an outage.
                result["outcome"] = "unknown"
        return results

    def count(self):
        with self.lock:
            return self.db.execute(
                "SELECT count(*) FROM results WHERE rejected IS NULL"
            ).fetchone()[0]

    def has_capacity(self):
        with self.lock:
            return self.db.execute("SELECT count(*) FROM results").fetchone()[0] < self.limit

    def rejected_count(self):
        with self.lock:
            return self.db.execute(
                "SELECT count(*) FROM results WHERE rejected IS NOT NULL"
            ).fetchone()[0]

    def rejected_reasons(self):
        """Bounded reason codes and their counts, for the diagnostic screen."""
        with self.lock:
            return dict(
                self.db.execute(
                    "SELECT rejected,count(*) FROM results WHERE rejected IS NOT NULL"
                    " GROUP BY rejected ORDER BY 2 DESC"
                )
            )

    def acknowledge(self, decisions, sent):
        ids = {r["result_id"] for r in sent}
        with self.transaction() as db:
            for item in decisions:
                if item.get("result_id") not in ids:
                    continue
                if item.get("status") in {"accepted", "duplicate"}:
                    db.execute("DELETE FROM results WHERE id=?", (item["result_id"],))
                elif item.get("status") == "rejected":
                    # Bounded code only, not an arbitrary server error message.
                    reason = item.get("reason")
                    safe = {
                        "assignment_not_active",
                        "id_collision",
                        "device_not_assigned",
                        "result_too_old",
                        "future_timestamp",
                        "invalid_policy",
                        "outside_policy",
                        "invalid_slot",
                        "outside_slot",
                    }
                    db.execute(
                        "UPDATE results SET rejected=? WHERE id=?",
                        (reason if reason in safe else "rejected", item["result_id"]),
                    )

    def last_slot(self, policy):
        with self.lock:
            row = self.db.execute("SELECT slot FROM slots WHERE policy=?", (policy,)).fetchone()
            return row[0] if row else None

    def frozen(self, task):
        with self.transaction() as db:
            row = db.execute(
                "SELECT version, failures FROM auth_state WHERE device=?", (task["id"],)
            ).fetchone()
            if not row or row[0] != task["credential_version"]:
                db.execute(
                    "INSERT INTO auth_state VALUES(?,?,0) ON CONFLICT(device) "
                    "DO UPDATE SET version=excluded.version,failures=0",
                    (task["id"], task["credential_version"]),
                )
                return bool(task["auth_suspended"])
            return bool(task["auth_suspended"] or row[1] >= 2)

    def record_auth(self, task, outcome):
        # Persist BEFORE acknowledging/queuing to survive power loss and an offline reboot.
        with self.transaction() as db:
            if outcome == "auth_error":
                db.execute(
                    "UPDATE auth_state SET failures=failures+1 WHERE device=? AND version=?",
                    (task["id"], task["credential_version"]),
                )
            elif outcome == "online":
                db.execute(
                    "UPDATE auth_state SET failures=0 WHERE device=? AND version=?",
                    (task["id"], task["credential_version"]),
                )

    def command(self, id):
        with self.lock:
            return self.db.execute(
                "SELECT status,detail,boot FROM commands WHERE id=?", (id,)
            ).fetchone()

    def command_payload(self, id):
        with self.lock:
            row = self.db.execute("SELECT payload FROM commands WHERE id=?", (id,)).fetchone()
            return json.loads(row[0]) if row else {}

    def save_command(self, id, status, detail, boot, payload=None):
        payload = payload or {}
        if set(payload) - {
            "device_ids",
            "assignment_id",
            "expires_at",
            "version",
            "manifest",
            "signature",
        }:
            raise ValueError("Unexpected command payload")
        with self.transaction() as db:
            db.execute(
                "INSERT INTO commands(id,status,detail,boot,payload) VALUES(?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status,detail=excluded.detail",
                (id, status, detail, boot, json.dumps(payload)),
            )

    def unacknowledged(self):
        with self.lock:
            return list(
                self.db.execute("SELECT id,status,detail,boot FROM commands WHERE acknowledged=0")
            )

    def ack_command(self, id):
        with self.transaction() as db:
            db.execute("UPDATE commands SET acknowledged=1 WHERE id=?", (id,))

    def add_usage(self, day, rows):
        """Daily totals of transferred bytes; they grow until the day ends."""
        if not rows:
            return
        with self.transaction() as db:
            db.executemany(
                "INSERT INTO usage(day,category,sent,received) VALUES(?,?,?,?)"
                " ON CONFLICT(day,category) DO UPDATE SET"
                " sent=sent+excluded.sent, received=received+excluded.received",
                [(day, category, *totals) for category, totals in rows.items()],
            )
            # Two months are enough to survive any outage of the central.
            db.execute("DELETE FROM usage WHERE day < date(?, '-62 days')", (day,))

    def usage(self, where="sent+received != reported", limit=100):
        with self.lock:
            return [
                {"day": r[0], "category": r[1], "sent": r[2], "received": r[3]}
                for r in self.db.execute(
                    "SELECT day,category,sent,received FROM usage"
                    f" WHERE {where} ORDER BY day DESC LIMIT ?",
                    (limit,),
                )
            ]

    def usage_reported(self, rows):
        with self.transaction() as db:
            db.executemany(
                "UPDATE usage SET reported=? WHERE day=? AND category=?",
                [(r["sent"] + r["received"], r["day"], r["category"]) for r in rows],
            )

    def close(self):
        self.db.close()
