# Telegram Presence Analytics

A personal Python tool that monitors the online/offline presence of a Telegram
user in real time, stores every observed status change in a local SQLite
database, and optionally synchronizes the history to Google Sheets.

Built on [Telethon](https://docs.telethon.dev/) (MTProto), it works like a
regular Telegram client: it receives the same push updates an official app
would, with no polling and no third-party scraping.

> **Privacy notice** — read the
> [limitations section](#limitations--telegram-visibility-restrictions)
> before relying on this tool. Telegram does **not** guarantee presence
> updates for every user.

## Features

- Real-time detection of `UserStatusOnline` / `UserStatusOffline` and coarse
  statuses (`recently`, `last week`, `last month`, `empty`) via
  `events.UserUpdate`.
- Local SQLite history (`presence_history.db`) — the source of truth.
  Nothing is ever deleted locally.
- Optional Google Sheets synchronization with duplicate protection,
  automatic retry, and a one-time header migration + backfill.
- All timestamps stored in UTC (SQLite) and displayed in local time;
  Google Sheets receives times in `Africa/Algiers` timezone.
- Unit tests with a mocked Google Sheets worksheet — no real API calls needed.

## Architecture & data flow

```
Telegram MTProto servers
        │  UpdateUserStatus (push)
        ▼
Telethon client (presence_monitor.session)
        │  events.UserUpdate handler
        ▼
presence_db.py ──► presence_history.db (SQLite, WAL, UTC ISO 8601)
        │
        ▼  SheetSync (background task, 30 s cycle + debounce)
sheets_sync.py ──► Google Sheets "Events" (Africa/Algiers times)
```

- `monitor.py` — the monitoring program (Telethon listener + SQLite + sync loop).
- `presence_db.py` — SQLite layer (`PresenceDB`): `record()`, `unsynced()`,
  `mark_synced()`, `synced_events()`.
- `sheets_sync.py` — Google Sheets layer (`SheetSync`): append-only writes,
  deduplication by `local_event_id`, header migration, backfill of
  `recorded_at` / `was_online` / `expires` columns.
- `auth/` — authentication and diagnostic utilities (`qr_auth.py`,
  `debug_auth.py`, `check_session.py`, `main.py`).
- `tests/test_sheets_sync.py` — unit tests (stdlib `unittest`, mocked worksheet).

### Google Sheets layout

Worksheet `Events`, columns:

| Column | Content |
|---|---|
| A `local_event_id` | SQLite row id (dedup key) |
| B `recorded_at` | reception time, Africa/Algiers |
| C `user_id` | Telegram user id |
| D `status` | `online`, `offline`, `recently`, ... |
| E `event_kind` | `snapshot` (startup) or `event` (live update) |
| F `was_online` | last-seen timestamp (offline events) |
| G `expires` | online-session expiry (online events) |

## Requirements

- Python 3.10+ (developed on 3.12)
- A Telegram account and API credentials from
  [my.telegram.org/apps](https://my.telegram.org/apps)
- Optional: a Google Cloud project with the Sheets API enabled and a
  service-account JSON key

## Installation

```bash
git clone https://github.com/gooberbk/telegram-presence-analytics.git
cd telegram-presence-analytics
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Configuration

Copy `.env.example` to `.env` and fill in the values:

```bash
cp .env.example .env
```

- `API_ID` / `API_HASH` — from <https://my.telegram.org/apps>.
- `GOOGLE_SPREADSHEET_ID` — optional; the id is in the spreadsheet URL.
  Without it (or without `secrets/google-service-account.json`), the monitor
  runs in local-only mode.

For Google Sheets: place the service-account JSON at
`secrets/google-service-account.json` (the `secrets/` directory is
git-ignored) and share the spreadsheet with the service account's email
as **Editor**.

## Authentication

The first run needs an interactive login. The recommended method is QR code
(no SMS code required):

```bash
python auth/qr_auth.py
```

Scan the QR code with Telegram on your phone
(Settings → Devices → Link Desktop Device). If your account has two-step
verification, the password is requested with hidden input.

The session is persisted in `presence_monitor.session` — never commit it.
Diagnostics: `python auth/check_session.py` and `python auth/debug_auth.py`.

## Running the monitor

```bash
python monitor.py --phone "+213XXXXXXXX"
```

`--phone` must be the target account's number in international format,
and that account must be in your contacts for reliable presence updates.

The program prints each detected change and stores it in SQLite. Press
`Ctrl+C` to stop; a final Sheets sync runs before shutdown.

For always-on deployment (e.g. systemd), run the same command as a
`Type=simple` service with `Restart=always` and the project directory as
`WorkingDirectory`.

## Running the tests

```bash
python tests/test_sheets_sync.py
```

All tests use stdlib `unittest` and a mocked worksheet — no Telegram or
Google credentials are needed.

## Data stored locally

`presence_history.db` (SQLite, WAL mode):

```sql
presence_events (
    id, user_id, event_kind, status, status_type,
    was_online, expires, recorded_at, synced_at
)
```

All timestamps are stored as UTC ISO 8601. `synced_at` tracks which rows
have been confirmed in Google Sheets; rows are never deleted.

## Synchronization guarantees

- **Append-only**: the sync never modifies or deletes existing sheet rows.
- **No duplicates**: `local_event_id` (the SQLite id) is checked before
  every append; if an append succeeded but its response was lost, the next
  cycle detects the id already present and only marks it synced.
- **Confirmed writes only**: `synced_at` is set only after the row's
  presence is re-verified in the sheet.
- **Retries**: exponential backoff (5s/20s/60s, 4 attempts) plus the
  periodic 30 s cycle; failures leave rows unsynced for the next run.
- **Backfill**: on first run, missing `recorded_at`/`was_online`/`expires`
  cells of already-synced rows are filled once, in Africa/Algiers time.
  Cells are only written when different, and never erased when SQLite is
  empty.
- **Timeouts**: HTTP connect/read timeouts of 10s/30s prevent hung requests.

## Limitations — Telegram visibility restrictions

This tool can only report what Telegram chooses to send. Important caveats:

- **Contacts only (in practice)**: presence updates are pushed reliably
  mainly for accounts in your contacts. Tracking arbitrary users is not
  guaranteed.
- **Privacy settings**: if the target sets *Last seen & online* to
  *Nobody*, you will only receive coarse statuses (`recently`,
  `last week`, `last month`) — not precise online/offline transitions.
  *My contacts* gives precise data only to contacts.
- **Best effort**: Telegram may delay, coalesce, or skip updates; the
  offline transition is not instantaneous.
- **No guarantee of completeness**: absence of an event does not prove
  the user was offline.

This is a personal monitoring tool for accounts you are permitted to
observe — not a tool for covert surveillance of third parties.

## License

MIT — see [LICENSE](LICENSE).
