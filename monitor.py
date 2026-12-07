import os
import sys
import asyncio
import argparse
from datetime import datetime, timezone

from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.tl import types
from telethon.errors import RPCError

from presence_db import PresenceDB
from sheets_sync import SheetSync

load_dotenv()

API_ID = int(os.getenv("API_ID"))
API_HASH = os.getenv("API_HASH")

LOCAL_TZ = datetime.now().astimezone().tzinfo

client = TelegramClient("presence_monitor", API_ID, API_HASH)


def to_local(dt):
    """Convertit un datetime (UTC) vers le fuseau horaire local du système."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return datetime.fromtimestamp(dt.timestamp(), tz=LOCAL_TZ)


def describe_status(status):
    """Retourne une description lisible d'un UserStatus."""
    if status is None:
        return "inconnu"
    if isinstance(status, types.UserStatusOnline):
        return f"EN LIGNE (jusqu'à {to_local(status.expires):%H:%M:%S} local)"
    if isinstance(status, types.UserStatusOffline):
        return f"HORS LIGNE (dernière connexion : {to_local(status.was_online):%Y-%m-%d %H:%M:%S} local)"
    if isinstance(status, types.UserStatusRecently):
        return "statut imprécis : vu récemment"
    if isinstance(status, types.UserStatusLastWeek):
        return "statut imprécis : vu la semaine dernière"
    if isinstance(status, types.UserStatusLastMonth):
        return "statut imprécis : vu le mois dernier"
    if isinstance(status, types.UserStatusEmpty):
        return "statut masqué ou indéterminé"
    return f"type inconnu : {type(status).__name__}"


def status_fields(status):
    """Extrait les champs normalisés d'un UserStatus pour la base."""
    fields = {
        "status": "unknown",
        "status_type": None,
        "was_online": None,
        "expires": None,
    }
    if status is None:
        return fields

    fields["status_type"] = type(status).__name__

    if isinstance(status, types.UserStatusOnline):
        fields["status"] = "online"
        fields["expires"] = status.expires
    elif isinstance(status, types.UserStatusOffline):
        fields["status"] = "offline"
        fields["was_online"] = status.was_online
    elif isinstance(status, types.UserStatusRecently):
        fields["status"] = "recently"
    elif isinstance(status, types.UserStatusLastWeek):
        fields["status"] = "last_week"
    elif isinstance(status, types.UserStatusLastMonth):
        fields["status"] = "last_month"
    elif isinstance(status, types.UserStatusEmpty):
        fields["status"] = "empty"

    return fields


async def main():
    parser = argparse.ArgumentParser(
        description="Surveille les mises à jour de présence Telegram et les enregistre."
    )
    parser.add_argument(
        "--phone",
        required=True,
        help="Numéro de téléphone du compte B à observer (format international, ex: +33612345678)",
    )
    args = parser.parse_args()

    target_id = None
    db = None
    syncer = None
    sync_task = None

    try:
        await client.connect()

        if not await client.is_user_authorized():
            print("Erreur : la session n'est pas autorisée. Lancez d'abord auth/qr_auth.py.")
            return

        # Résolution du compte B via les contacts
        try:
            entity = await client.get_entity(args.phone)
        except (ValueError, RPCError) as e:
            print(f"Erreur de résolution : impossible de trouver un contact pour {args.phone}")
            print(f"Détail : {type(e).__name__} — {e}")
            print("Vérifiez que le compte B est dans vos contacts et que le numéro est au format international.")
            return

        if not isinstance(entity, types.User):
            print(f"Erreur : {args.phone} ne correspond pas à un compte utilisateur.")
            return

        target_id = entity.id
        name = " ".join(filter(None, [entity.first_name, entity.last_name])) or "(sans nom)"

        db = PresenceDB()
        syncer = SheetSync(db)
        sync_event = asyncio.Event()
        sync_task = None  # démarré plus bas si disponible

        async def sync_loop():
            """Sync périodique (30 s) + déclenchée après chaque insert (debounce 5 s)."""
            while True:
                try:
                    await asyncio.wait_for(sync_event.wait(), timeout=30)
                except asyncio.TimeoutError:
                    pass
                await asyncio.sleep(5)  # debounce : regroupe les inserts rapprochés
                sync_event.clear()
                try:
                    n = await asyncio.to_thread(syncer.sync_with_retry)
                    if n:
                        print(f"{n} événement(s) synchronisé(s) vers Google Sheets")
                except Exception as e:
                    print(f"Synchronisation Sheets en échec : {type(e).__name__} — {e}. "
                          f"Nouvel essai au prochain cycle.")

        if syncer.available:
            sync_task = asyncio.create_task(sync_loop())
        else:
            print("Google Sheets non configuré (credentials/ID absents) — mode local uniquement.")

        def request_sync():
            if sync_task is not None:
                sync_event.set()

        # Instantané du statut au démarrage
        snap = status_fields(entity.status)
        snap_id = db.record(
            user_id=target_id,
            event_kind="snapshot",
            **snap,
        )
        request_sync()

        print(f"Cible : {name} (user_id: {target_id})")
        print(f"Statut actuel : {describe_status(entity.status)} — enregistré (id={snap_id})")
        print()
        print("Écoute des mises à jour en cours... (Ctrl+C pour arrêter)")
        print("Ouvrez/fermez Telegram sur le compte B pour déclencher des événements.\n")

        @client.on(events.UserUpdate)
        async def presence_handler(event):
            # Horodatage le plus proche possible de la réception de l'event
            received_at = datetime.now(timezone.utc)
            # Ignorer les actions "typing" et tout autre utilisateur
            if event.user_id != target_id or event.status is None:
                return
            fields = status_fields(event.status)
            row_id = db.record(user_id=target_id, event_kind="event",
                               recorded_at=received_at, **fields)
            request_sync()
            print(f"[{datetime.now(tz=LOCAL_TZ):%H:%M:%S}] Mise à jour : "
                  f"{describe_status(event.status)} — enregistré (id={row_id})")

        await client.run_until_disconnected()

        print(f"\n{db.count} événement(s) enregistré(s) dans presence_history.db")

    except KeyboardInterrupt:
        print("\nArrêt demandé (Ctrl+C).")
        if db is not None:
            print(f"{db.count} événement(s) enregistré(s) dans presence_history.db")

    finally:
        if sync_task is not None:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                pass
            # Synchronisation finale avant fermeture
            try:
                n = await asyncio.to_thread(syncer.sync_with_retry)
                if n:
                    print(f"{n} événement(s) synchronisé(s) vers Google Sheets (final)")
            except BaseException as e:
                # CancelledError est une BaseException : ne pas laisser
                # interrompre la fermeture de la base et du client.
                print(f"Synchronisation finale Sheets en échec : {type(e).__name__} — {e}")
        if db is not None:
            db.close()
        await client.disconnect()


asyncio.run(main())
