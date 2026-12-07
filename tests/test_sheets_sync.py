"""Tests unitaires de sheets_sync avec worksheet mockée (aucun appel API réel)."""
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from presence_db import PresenceDB
from sheets_sync import SheetSync, to_algiers


def cell_val(row, col):
    """Lit une cellule 0-based avec padding (cellules vides = '')."""
    return row[col] if col < len(row) else ""


class FakeWorksheet:
    """Simule une worksheet Google Sheets stockée comme grille de cellules.

    store_perdu=True simule un append dont la réponse HTTP se perd
    (les données sont écrites côté "Google" mais jamais confirmées).
    """

    def __init__(self, header=None, store_perdu=False):
        self.header = list(header) if header is not None else [
            "local_event_id", "recorded_at", "user_id", "status", "event_kind"
        ]
        self.rows = []  # lignes de données (listes de cellules)
        self.store_perdu = store_perdu
        self.append_calls = 0
        self.batch_updates = []
        self.get_all_values_calls = 0
        self.fail_get_all_values = False

    @staticmethod
    def _a1(cell):
        m = re.fullmatch(r"([A-Z]+)(\d+)", cell)
        col = 0
        for ch in m.group(1):
            col = col * 26 + ord(ch) - 64
        return col, int(m.group(2))

    def _set_cell(self, col, row_num, value):
        if row_num == 1:
            while len(self.header) < col:
                self.header.append("")
            self.header[col - 1] = value
        else:
            while len(self.rows) < row_num - 1:
                self.rows.append([])
            r = self.rows[row_num - 2]
            while len(r) < col:
                r.append("")
            r[col - 1] = value

    def row_values(self, row):
        if row == 1:
            return list(self.header)
        if 2 <= row <= len(self.rows) + 1:
            r = self.rows[row - 2]
            return list(r) + [""] * max(0, len(self.header) - len(r))
        return []

    def col_values(self, col):
        assert col == 1
        return [self.header[0]] + [str(r[0]) if r else "" for r in self.rows]

    def get_all_values(self):
        self.get_all_values_calls += 1
        if self.fail_get_all_values:
            raise RuntimeError("API Sheets indisponible (simulé)")
        width = max(len(self.header), max((len(r) for r in self.rows), default=0))
        grid = [list(self.header) + [""] * (width - len(self.header))]
        for r in self.rows:
            grid.append(list(r) + [""] * (width - len(r)))
        return grid

    def append_rows(self, values, value_input_option=None):
        self.append_calls += 1
        if not self.store_perdu:
            for v in values:
                self.rows.append(list(v))

    def batch_update(self, data, **kwargs):
        self.batch_updates.append(list(data))
        for item in data:
            m = re.fullmatch(r"([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?", item["range"])
            c1, r1 = self._a1(m.group(1) + m.group(2))
            c2, r2 = self._a1((m.group(3) or m.group(1)) + (m.group(4) or m.group(2)))
            values = item.get("values") or [[]]
            for ri in range(r1, r2 + 1):
                for ci, c in enumerate(range(c1, c2 + 1)):
                    v = ""
                    if ri - r1 < len(values) and ci < len(values[ri - r1]):
                        v = values[ri - r1][ci]
                    self._set_cell(c, ri, v)


class SheetSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test.db")
        self.creds_path = os.path.join(self.tmp.name, "fake-sa.json")
        with open(self.creds_path, "w") as f:
            f.write("{}")
        self.db = PresenceDB(self.db_path)
        self.ws = FakeWorksheet()
        self.sync = SheetSync(
            self.db,
            spreadsheet_id="fake-spreadsheet-id",
            credentials_path=self.creds_path,
        )
        self.sync._worksheet = self.ws  # injection du mock, pas d'auth réelle

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def record(self, status="online", kind="event", was_online=None,
               expires=None, recorded_at=None):
        return self.db.record(
            user_id=111, status=status, status_type="UserStatusOnline",
            was_online=was_online, expires=expires, event_kind=kind,
            recorded_at=recorded_at,
        )

    def test_sync_inserts_rows_and_marks_synced(self):
        id1 = self.record("online")
        id2 = self.record("offline")
        snap = self.record("online", kind="snapshot")

        n = self.sync.sync_pending()

        self.assertEqual(n, 3)
        self.assertEqual(len(self.ws.rows), 3)
        self.assertEqual(self.ws.rows[0][0], id1)
        self.assertEqual(self.ws.rows[2][4], "snapshot")
        self.assertEqual(self.db.unsynced(), [])

    def test_append_writes_seven_columns(self):
        ts_online = datetime(2026, 12, 6, 18, 0, 0, tzinfo=timezone.utc)
        ts_offline = datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc)
        rec = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        self.record("online", was_online=None, expires=ts_online, recorded_at=rec)
        self.record("offline", was_online=ts_offline, expires=None, recorded_at=rec)

        self.sync.sync_pending()

        self.assertEqual(len(self.ws.rows), 2)
        online_row = self.ws.rows[0]
        offline_row = self.ws.rows[1]
        self.assertEqual(len(online_row), 7)
        # toutes les dates sont envoyées en heure algérienne (+01:00)
        self.assertEqual(online_row[1], "2026-12-06T13:00:00+01:00")   # recorded_at (B)
        self.assertEqual(online_row[5], "")                            # was_online (F)
        self.assertEqual(online_row[6], "2026-12-06T19:00:00+01:00")   # expires (G)
        self.assertEqual(offline_row[5], "2026-12-06T11:00:00+01:00")
        self.assertEqual(offline_row[6], "")

    def test_header_migration_adds_F_and_G_only(self):
        """La migration ajoute was_online/expires sans toucher A-E."""
        self.assertEqual(len(self.ws.header), 5)
        original_a_e = list(self.ws.header)

        self.record("online")
        self.sync.sync_pending()

        self.assertEqual(len(self.ws.header), 7)
        self.assertEqual(self.ws.header[:5], original_a_e)
        self.assertEqual(self.ws.header[5], "was_online")
        self.assertEqual(self.ws.header[6], "expires")

    def test_header_migration_is_idempotent(self):
        self.record("online")
        self.sync.sync_pending()
        updates_after_first = len(self.ws.batch_updates)

        self.sync.sync_pending()

        # _header_checked évite toute réécriture d'en-tête
        self.assertEqual(len(self.ws.batch_updates), updates_after_first)

    def test_backfill_fills_synced_rows(self):
        """Les events déjà synchronisés avec B/F/G vides ou UTC sont complétés
        en heure algérienne, sans toucher aux autres colonnes."""
        ts = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        rec = datetime(2026, 12, 6, 11, 0, 0, tzinfo=timezone.utc)
        id1 = self.record("offline", was_online=ts, recorded_at=rec)
        id2 = self.record("online", expires=ts, recorded_at=rec)

        # Simule des lignes déjà dans le sheet (5 colonnes, anciennes valeurs UTC)
        self.db.mark_synced([id1, id2])
        self.ws.rows.append([id1, "2026-12-06T11:00:00+00:00", 111, "offline", "event"])
        self.ws.rows.append([id2, "2026-12-06T11:30:00+00:00", 111, "online", "event"])

        n = self.sync.sync_pending()

        self.assertEqual(n, 0)  # rien de nouveau à synchroniser

        def cell(row, col):
            return row[col] if col < len(row) else ""

        # B (recorded_at) convertie en heure algérienne : 11:00 UTC -> 12:00+01:00
        self.assertEqual(cell(self.ws.rows[0], 1), "2026-12-06T12:00:00+01:00")
        self.assertEqual(cell(self.ws.rows[0], 5), "2026-12-06T13:00:00+01:00")  # F was_online
        self.assertEqual(cell(self.ws.rows[0], 6), "")                          # G expires
        self.assertEqual(cell(self.ws.rows[1], 1), "2026-12-06T12:00:00+01:00")
        self.assertEqual(cell(self.ws.rows[1], 5), "")
        self.assertEqual(cell(self.ws.rows[1], 6), "2026-12-06T13:00:00+01:00")  # G expires
        # les autres colonnes sont intactes
        self.assertEqual(self.ws.rows[0][0], id1)
        self.assertEqual(self.ws.rows[0][2], 111)
        self.assertEqual(self.ws.rows[0][3], "offline")
        self.assertEqual(self.ws.rows[0][4], "event")

    def test_backfill_is_idempotent(self):
        ts = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        id1 = self.record("offline", was_online=ts)
        self.db.mark_synced([id1])
        self.ws.rows.append([id1, "2026-12-06T11:00:00+00:00", 111, "offline", "event"])

        self.sync.sync_pending()
        updates_first = len(self.ws.batch_updates)
        self.sync.sync_pending()

        # Après le backfill initial (en-tête + F1), plus aucune écriture
        self.assertEqual(len(self.ws.batch_updates), updates_first)

    def test_backfill_creates_no_duplicates(self):
        ts = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        id1 = self.record("offline", was_online=ts)
        self.db.mark_synced([id1])
        self.ws.rows.append([id1, "2026-12-06T11:00:00+00:00", 111, "offline", "event"])

        self.sync.sync_pending()
        self.sync.sync_pending()

        ids_in_col_a = [r[0] for r in self.ws.rows]
        self.assertEqual(ids_in_col_a, [id1])
        self.assertEqual(self.ws.append_calls, 0)

    def test_second_run_is_idempotent(self):
        self.record()
        self.sync.sync_pending()
        calls_after_first = self.ws.append_calls

        n = self.sync.sync_pending()

        self.assertEqual(n, 0)
        self.assertEqual(self.ws.append_calls, calls_after_first)
        self.assertEqual(len(self.ws.rows), 1)

    def test_preexisting_sheet_rows_are_not_duplicated(self):
        """Append réussi mais réponse perdue : l'id est déjà dans le sheet."""
        row_id = self.record("online")
        self.ws.rows.append([row_id, "2026-01-01T00:00:00+00:00", 111, "online", "event"])

        n = self.sync.sync_pending()

        self.assertEqual(n, 1)
        self.assertEqual(self.ws.append_calls, 0)
        self.assertEqual(len(self.ws.rows), 1)
        self.assertEqual(self.db.unsynced(), [])

    def test_unconfirmed_rows_stay_unsynced(self):
        """Si l'append n'aboutit pas à une présence confirmée, rien n'est marqué."""
        self.record("online")
        self.ws.store_perdu = True

        n = self.sync.sync_pending()

        self.assertEqual(n, 0)
        self.assertEqual(len(self.db.unsynced()), 1)
        self.ws.store_perdu = False
        self.ws.append_calls = 0
        n2 = self.sync.sync_pending()
        self.assertEqual(n2, 1)
        self.assertEqual(self.db.unsynced(), [])

    def test_sync_only_processes_batch_of_100(self):
        for _ in range(105):
            self.record("online")
        self.sync.sync_pending()
        remaining = len(self.db.unsynced())
        self.assertEqual(remaining, 5)
        self.assertEqual(len(self.ws.rows), 100)
        self.sync.sync_pending()
        self.assertEqual(self.db.unsynced(), [])

    def test_unavailable_without_credentials(self):
        sync = SheetSync(self.db, spreadsheet_id="x",
                         credentials_path="/nonexistent/creds.json")
        self.assertFalse(sync.available)
        self.record("online")
        self.assertEqual(sync.sync_pending(), 0)
        self.assertEqual(len(self.db.unsynced()), 1)

    def test_backfill_runs_only_once(self):
        """Le 1er cycle fait le backfill, le 2e ne relit pas tout l'historique."""
        ts = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        id1 = self.record("offline", was_online=ts)
        self.db.mark_synced([id1])
        self.ws.rows.append([id1, "2026-12-06T11:00:00+00:00", 111, "offline", "event"])

        self.sync.sync_pending()
        calls_after_first = self.ws.get_all_values_calls
        self.assertGreater(calls_after_first, 0)
        self.assertEqual(cell_val(self.ws.rows[0], 5), "2026-12-06T13:00:00+01:00")

        self.sync.sync_pending()
        self.assertEqual(self.ws.get_all_values_calls, calls_after_first)

    def test_backfill_retries_after_failure(self):
        """Une erreur pendant le backfill permet une nouvelle tentative."""
        ts = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        id1 = self.record("offline", was_online=ts)
        self.db.mark_synced([id1])
        self.ws.rows.append([id1, "2026-12-06T11:00:00+00:00", 111, "offline", "event"])

        self.ws.fail_get_all_values = True
        with self.assertRaises(RuntimeError):
            self.sync.sync_pending()
        self.assertFalse(self.sync._backfill_done)

        # La tentative suivante réussit et complète F
        self.ws.fail_get_all_values = False
        self.sync.sync_pending()
        self.assertTrue(self.sync._backfill_done)
        self.assertEqual(cell_val(self.ws.rows[0], 5), "2026-12-06T13:00:00+01:00")

        # Et les cycles suivants ne relisent plus rien
        calls = self.ws.get_all_values_calls
        self.sync.sync_pending()
        self.assertEqual(self.ws.get_all_values_calls, calls)

    def test_new_rows_still_sync_after_backfill(self):
        """Les nouvelles lignes continuent d'être synchronisées après le backfill."""
        ts = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        old_id = self.record("offline", was_online=ts)
        self.db.mark_synced([old_id])
        self.ws.rows.append([old_id, "2026-12-06T11:00:00+00:00", 111, "offline", "event"])

        self.sync.sync_pending()  # backfill effectué

        new_id = self.record("online", expires=ts)
        self.sync.sync_pending()

        self.assertEqual(self.db.unsynced(), [])
        new_row = self.ws.rows[-1]
        self.assertEqual(new_row[0], new_id)
        self.assertEqual(new_row[4], "event")
        self.assertEqual(cell_val(new_row, 6), "2026-12-06T13:00:00+01:00")

    def test_to_algiers_utc_to_algiers(self):
        """12:00 UTC -> 13:00 Africa/Algiers, décalage +01:00 conservé."""
        result = to_algiers("2026-12-06T12:00:00+00:00")
        self.assertEqual(result, "2026-12-06T13:00:00+01:00")

    def test_to_algiers_empty_values(self):
        self.assertEqual(to_algiers(None), "")
        self.assertEqual(to_algiers(""), "")

    def test_to_algiers_naive_is_utc(self):
        """Une date sans fuseau est interprétée comme UTC."""
        self.assertEqual(to_algiers("2026-12-06T12:00:00"), "2026-12-06T13:00:00+01:00")

    def test_sqlite_stays_utc_after_sync(self):
        """La conversion n'affecte que Sheets : SQLite conserve l'UTC."""
        rec = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        ts = datetime(2026, 12, 6, 18, 0, 0, tzinfo=timezone.utc)
        self.record("online", expires=ts, was_online=rec, recorded_at=rec)

        self.sync.sync_pending()

        row = self.db.conn.execute(
            "SELECT recorded_at, was_online, expires FROM presence_events"
        ).fetchone()
        self.assertTrue(row[0].endswith("+00:00"))
        self.assertTrue(row[1].endswith("+00:00"))
        self.assertTrue(row[2].endswith("+00:00"))
        # et le sheet contient bien l'équivalent algérien
        self.assertEqual(self.ws.rows[0][1], "2026-12-06T13:00:00+01:00")

    def test_backfill_does_not_add_rows(self):
        """Le backfill ne crée jamais de nouvelle ligne dans le sheet."""
        id1 = self.record("online")
        self.db.mark_synced([id1])
        self.ws.rows.append([id1, "2026-01-01T00:00:00+00:00", 111, "online", "event"])
        rows_before = len(self.ws.rows)

        self.sync.sync_pending()
        self.sync.sync_pending()

        self.assertEqual(len(self.ws.rows), rows_before)
        self.assertEqual(self.ws.append_calls, 0)

    def test_backfill_preserves_sheet_when_db_empty(self):
        """was_online/expires vides en SQLite -> valeurs Sheets préservées."""
        rec = datetime(2026, 12, 6, 11, 0, 0, tzinfo=timezone.utc)
        id1 = self.record("online", was_online=None, expires=None, recorded_at=rec)
        self.db.mark_synced([id1])
        # La ligne sheet contient déjà des valeurs en F et G
        self.ws.rows.append(
            [id1, "2026-12-06T11:00:00+00:00", 111, "online", "event",
             "valeur-F-existante", "valeur-G-existante"]
        )

        self.sync.sync_pending()

        # F et G ne sont PAS écrasées par des chaînes vides
        self.assertEqual(cell_val(self.ws.rows[0], 5), "valeur-F-existante")
        self.assertEqual(cell_val(self.ws.rows[0], 6), "valeur-G-existante")
        # B (recorded_at) est tout de même convertie en heure algérienne
        self.assertEqual(cell_val(self.ws.rows[0], 1), "2026-12-06T12:00:00+01:00")

    def test_backfill_converts_nonempty_db_values(self):
        """Une valeur SQLite non vide est toujours convertie en heure algérienne."""
        rec = datetime(2026, 12, 6, 11, 0, 0, tzinfo=timezone.utc)
        ts = datetime(2026, 12, 6, 18, 30, 0, tzinfo=timezone.utc)
        id1 = self.record("online", expires=ts, recorded_at=rec)
        self.db.mark_synced([id1])
        # Sheet contient une ancienne valeur UTC en G
        self.ws.rows.append(
            [id1, "2026-12-06T11:00:00+00:00", 111, "online", "event", "", ""]
        )

        self.sync.sync_pending()

        self.assertEqual(cell_val(self.ws.rows[0], 6), "2026-12-06T19:30:00+01:00")

    def test_backfill_repeat_produces_no_updates(self):
        """Une nouvelle instance SheetSync (redémarrage) ne réécrit rien."""
        rec = datetime(2026, 12, 6, 11, 0, 0, tzinfo=timezone.utc)
        ts = datetime(2026, 12, 6, 18, 0, 0, tzinfo=timezone.utc)
        id1 = self.record("online", expires=ts, recorded_at=rec)
        self.db.mark_synced([id1])
        self.ws.rows.append([id1, "2026-01-01T00:00:00+00:00", 111, "online", "event"])

        self.sync.sync_pending()  # 1er backfill : convertit B/G
        self.assertGreater(len(self.ws.batch_updates), 0)
        updates_before = len(self.ws.batch_updates)

        # Simule un redémarrage : nouvelle instance, même DB et même sheet
        sync2 = SheetSync(self.db, spreadsheet_id="fake",
                          credentials_path=self.creds_path)
        sync2._worksheet = self.ws
        sync2.sync_pending()

        # Aucun batch_update supplémentaire : tout est déjà correct
        self.assertEqual(len(self.ws.batch_updates), updates_before)

    def test_concurrent_sync_is_serialized(self):
        """Le verrou empêche deux syncs simultanées (test basique : pas d'erreur)."""
        import threading
        self.record("online")
        errors = []

        def run():
            try:
                self.sync.sync_pending()
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=run) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(self.ws.rows), 1)
        self.assertEqual(self.db.unsynced(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
