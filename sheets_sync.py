import os
import threading
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ALGIERS_TZ = ZoneInfo("Africa/Algiers")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CREDENTIALS_PATH = os.path.join(BASE_DIR, "secrets", "google-service-account.json")
DEFAULT_WORKSHEET = "Events"
BATCH_SIZE = 100
MAX_ATTEMPTS = 4
BACKOFF_SECONDS = (5, 20, 60)

EXPECTED_HEADER = [
    "local_event_id",
    "recorded_at",
    "user_id",
    "status",
    "event_kind",
    "was_online",
    "expires",
]


def _to_int(value):
    try:
        return int(str(value).strip())
    except (ValueError, TypeError, AttributeError):
        return None


def to_algiers(iso_value):
    """Convertit une date ISO 8601 (UTC en base) en heure algérienne.

    - Les dates sans fuseau sont interprétées comme UTC (convention projet).
    - Retourne une chaîne ISO 8601 avec décalage (+01:00), ou "" si absent.
    """
    if not iso_value:
        return ""
    dt = datetime.fromisoformat(str(iso_value).strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ALGIERS_TZ).isoformat()


class SheetSync:
    """Synchronise presence_events (SQLite) vers un onglet Google Sheets.

    - SQLite reste la source de vérité : rien n'est jamais supprimé.
    - Un événement n'est marqué `synced_at` qu'après vérification de sa
      présence effective dans la colonne `local_event_id` du sheet.
    - Le verrou `threading.Lock` garantit une seule synchro à la fois.
    - L'en-tête est migré (colonnes was_online/expires ajoutées en F/G)
      sans toucher aux colonnes existantes.
    - Un backfill complète F/G pour les événements déjà synchronisés.
    """

    def __init__(self, db, spreadsheet_id=None,
                 credentials_path=DEFAULT_CREDENTIALS_PATH,
                 worksheet_name=DEFAULT_WORKSHEET):
        self.db = db
        self.spreadsheet_id = spreadsheet_id or os.getenv("GOOGLE_SPREADSHEET_ID")
        self.credentials_path = credentials_path
        self.worksheet_name = worksheet_name
        self._lock = threading.Lock()
        self._worksheet = None
        self._header_checked = False
        self._backfill_done = False
        self.last_error = None
        self.last_backfill = 0

    @property
    def available(self):
        """True si les credentials et l'ID de spreadsheet sont configurés."""
        return bool(self.spreadsheet_id) and os.path.exists(self.credentials_path)

    def _get_worksheet(self):
        """Retourne la worksheet (auth lazy, au premier usage réel)."""
        if self._worksheet is not None:
            return self._worksheet
        import gspread
        gc = gspread.service_account(filename=self.credentials_path)
        gc.set_timeout((10, 30))  # (connexion, lecture) en secondes
        spreadsheet = gc.open_by_key(self.spreadsheet_id)
        self._worksheet = spreadsheet.worksheet(self.worksheet_name)
        return self._worksheet

    def _existing_ids(self, ws):
        """Ids déjà présents dans la colonne A (local_event_id)."""
        ids = set()
        for value in ws.col_values(1):
            parsed = _to_int(value)
            if parsed is not None:
                ids.add(parsed)
        return ids

    def _ensure_header(self, ws):
        """Ajoute les colonnes was_online/expires (F1/G1) si absentes.

        N'écrit que les cellules strictement nécessaires, jamais A-E.
        """
        if self._header_checked:
            return
        header = ws.row_values(1)
        updates = []
        for col_letter, expected, index in (("F", "was_online", 5), ("G", "expires", 6)):
            current = header[index] if len(header) > index else ""
            if (current or "") != expected:
                updates.append({"range": f"{col_letter}1", "values": [[expected]]})
        if updates:
            ws.batch_update(updates)
        self._header_checked = True

    def _synced_rows(self):
        """Lit id/recorded_at/was_online/expires des events synchronisés.

        synced_events() de PresenceDB ne retourne pas recorded_at ; on lit
        donc directement la connexion sous son verrou (presence_db.py
        n'est pas modifié).
        """
        with self.db._lock:
            cur = self.db.conn.execute(
                "SELECT id, recorded_at, was_online, expires FROM presence_events "
                "WHERE synced_at IS NOT NULL ORDER BY id"
            )
            return [
                {"id": r[0], "recorded_at": r[1], "was_online": r[2], "expires": r[3]}
                for r in cur.fetchall()
            ]

    def _backfill(self, ws):
        """Complète les colonnes B (recorded_at), F (was_online), G (expires)
        des lignes déjà présentes dans le sheet, en heure algérienne.

        Compare chaque cellule avec la valeur SQLite convertie et ne réécrit
        que les cellules différentes. N'ajoute jamais de ligne.
        Retourne le nombre de lignes modifiées.
        """
        grid = ws.get_all_values()
        if len(grid) < 2:
            return 0

        # local_event_id -> numéro de ligne sheet (1-based)
        pos = {}
        for row_num, row in enumerate(grid[1:], start=2):
            rid = _to_int(row[0] if row else None)
            if rid is not None:
                pos[rid] = row_num

        # index de colonne (0-based) -> lettre A1
        targets = {1: "B", 5: "F", 6: "G"}
        updates = []
        touched = 0
        for ev in self._synced_rows():
            row_num = pos.get(ev["id"])
            if row_num is None:
                continue  # pas encore dans le sheet
            row = grid[row_num - 1]

            expected = {
                1: to_algiers(ev["recorded_at"]),
                5: to_algiers(ev["was_online"]),
                6: to_algiers(ev["expires"]),
            }

            row_updates = []
            for idx, letter in targets.items():
                # was_online/expires : ne jamais effacer une valeur Sheets
                # existante quand SQLite est vide (None ou "").
                # recorded_at (B) est NOT NULL : toujours traité.
                if idx != 1 and not (ev[{5: "was_online", 6: "expires"}[idx]] or ""):
                    continue
                cur = row[idx] if len(row) > idx else ""
                new = expected[idx]
                if (cur or "") != new:
                    row_updates.append({"range": f"{letter}{row_num}", "values": [[new]]})

            if row_updates:
                updates.extend(row_updates)
                touched += 1

        if updates:
            ws.batch_update(updates)
        return touched

    def sync_pending(self):
        """Une passe de synchronisation. Retourne le nombre d'events confirmés.

        Lève une exception en cas d'erreur API/réseau : les events non
        confirmés restent `synced_at IS NULL` pour le prochain cycle.
        """
        if not self.available:
            return 0

        with self._lock:
            ws = self._get_worksheet()
            self._ensure_header(ws)

            confirmed = 0
            rows = self.db.unsynced(limit=BATCH_SIZE)
            if rows:
                existing = self._existing_ids(ws)
                missing = [r for r in rows if r["id"] not in existing]

                if missing:
                    ws.append_rows(
                        [[r["id"], to_algiers(r["recorded_at"]), r["user_id"],
                          r["status"], r["event_kind"],
                          to_algiers(r["was_online"]), to_algiers(r["expires"])]
                         for r in missing],
                        value_input_option="RAW",
                    )
                    # Relecture post-append : ne marque que ce qui est confirmé présent
                    present = self._existing_ids(ws)
                    confirmed_ids = [r["id"] for r in missing if r["id"] in present]
                else:
                    # Tous les events en attente sont déjà dans le sheet
                    # (ex. append réussi mais réponse perdue au cycle précédent)
                    confirmed_ids = [r["id"] for r in rows]

                self.db.mark_synced(confirmed_ids)
                confirmed = len(confirmed_ids)

            # Backfill complet une seule fois par instance, uniquement
            # après succès : une erreur API laisse _backfill_done à False
            # et le prochain cycle retentera.
            if not self._backfill_done:
                self.last_backfill = self._backfill(ws)
                self._backfill_done = True
            return confirmed

    def sync_with_retry(self):
        """sync_pending() avec backoff exponentiel. Retourne le nb confirmé."""
        for attempt in range(MAX_ATTEMPTS):
            try:
                self.last_error = None
                return self.sync_pending()
            except Exception as e:
                self.last_error = e
                if attempt == MAX_ATTEMPTS - 1:
                    raise
                time.sleep(BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)])
