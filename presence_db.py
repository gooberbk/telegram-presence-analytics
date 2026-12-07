import os
import sqlite3
import threading
from datetime import datetime, timezone

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "presence_history.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS presence_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    event_kind   TEXT NOT NULL,
    status       TEXT NOT NULL,
    status_type  TEXT,
    was_online   TEXT,
    expires      TEXT,
    recorded_at  TEXT NOT NULL,
    synced_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_presence_user_time
    ON presence_events (user_id, recorded_at);
"""

INSERT_SQL = """
INSERT INTO presence_events
    (user_id, event_kind, status, status_type, was_online, expires, recorded_at)
VALUES (?, ?, ?, ?, ?, ?, ?)
"""


def _utc_iso(dt):
    """Convertit un datetime en ISO 8601 UTC, ou None."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


class PresenceDB:
    """Accès minimal à la base SQLite d'historique de présence."""

    def __init__(self, path=DB_PATH):
        # isolation_level=None : autocommit, chaque INSERT est immédiat
        # check_same_thread=False + _lock : la connexion est partagée entre
        # le thread de la boucle Telethon (record) et le thread de synchro.
        self.conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._lock = threading.Lock()
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        # Migration idempotente pour les bases créées avant synced_at
        cols = {row[1] for row in self.conn.execute("PRAGMA table_info(presence_events)")}
        if "synced_at" not in cols:
            self.conn.execute("ALTER TABLE presence_events ADD COLUMN synced_at TEXT")
        self._count = 0

    def record(self, user_id, status, status_type=None,
               was_online=None, expires=None, event_kind="event",
               recorded_at=None):
        """Insère un événement et retourne son id (lastrowid).

        recorded_at : datetime optionnel (heure de réception de l'event).
        S'il est absent, l'heure courante UTC est utilisée.
        """
        ts = _utc_iso(recorded_at) if recorded_at is not None \
            else datetime.now(tz=timezone.utc).isoformat()
        with self._lock:
            cur = self.conn.execute(INSERT_SQL, (
                user_id,
                event_kind,
                status,
                status_type,
                _utc_iso(was_online),
                _utc_iso(expires),
                ts,
            ))
        self._count += 1
        return cur.lastrowid

    @property
    def count(self):
        """Nombre d'enregistrements effectués depuis l'ouverture."""
        return self._count

    def unsynced(self, limit=100):
        """Retourne les événements non encore synchronisés, du plus ancien au plus récent."""
        cols = ("id", "recorded_at", "user_id", "status", "event_kind",
                "was_online", "expires")
        with self._lock:
            cur = self.conn.execute(
                "SELECT id, recorded_at, user_id, status, event_kind, was_online, expires "
                "FROM presence_events WHERE synced_at IS NULL ORDER BY id LIMIT ?",
                (limit,),
            )
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    def synced_events(self):
        """id, was_online, expires des événements déjà synchronisés (backfill Sheets)."""
        with self._lock:
            cur = self.conn.execute(
                "SELECT id, was_online, expires FROM presence_events "
                "WHERE synced_at IS NOT NULL ORDER BY id"
            )
            return [
                {"id": row[0], "was_online": row[1], "expires": row[2]}
                for row in cur.fetchall()
            ]

    def mark_synced(self, ids):
        """Marque les événements donnés comme synchronisés (UTC ISO 8601)."""
        if not ids:
            return
        now = datetime.now(tz=timezone.utc).isoformat()
        placeholders = ",".join("?" * len(ids))
        with self._lock:
            self.conn.execute(
                f"UPDATE presence_events SET synced_at = ? WHERE id IN ({placeholders})",
                [now, *ids],
            )

    def close(self):
        with self._lock:
            self.conn.close()
