
import os
import asyncio
import getpass
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.errors import (
    FloodWaitError,
    PhoneNumberInvalidError,
    PhoneNumberBannedError,
    PhoneNumberFloodError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)

load_dotenv()

API_ID = int(os.getenv("API_ID"))
API_HASH = os.getenv("API_HASH")

client = TelegramClient("presence_monitor", API_ID, API_HASH)


def describe_sent_code(sent):
    print("=== Résultat de la demande de code ===")
    print("Type de livraison :", type(sent.type).__name__)
    if sent.next_type is not None:
        print("Prochain type possible :", type(sent.next_type).__name__)
    if sent.timeout:
        print("Timeout avant renvoi possible (secondes) :", sent.timeout)


def describe_sent_code_type(sent_code_type):
    """Traduction lisible des types de livraison Telegram."""
    return {
        "SentCodeTypeApp": "Application Telegram (message du service Telegram)",
        "SentCodeTypeSms": "SMS",
        "SentCodeTypeCall": "Appel téléphonique",
        "SentCodeTypeFlashCall": "Appel flash (numéro affiché)",
        "SentCodeTypeMissedCall": "Appel manqué",
        "SentCodeTypeEmailCode": "Email",
        "SentCodeTypeFragmentSms": "SMS Fragment",
        "SentCodeTypeFirebaseSms": "SMS Firebase",
        "SentCodeTypeSmsWord": "SMS (mot)",
        "SentCodeTypeSmsPhrase": "SMS (phrase)",
        "SentCodeTypeSetUpEmailRequired": "Email à configurer requis",
        "SentCodeTypeUnknown": "Inconnu",
    }.get(type(sent_code_type).__name__, type(sent_code_type).__name__)


async def main():
    try:
        await client.connect()

        if await client.is_user_authorized():
            print("La session est déjà autorisée. Aucun code ne sera demandé.")
            me = await client.get_me()
            print("Compte connecté :", me.first_name, "(id:", me.id, ")")
            return

        phone = input("Numéro de téléphone (format international, ex: +33612345678) : ").strip()
        if not phone:
            print("Numéro vide, abandon.")
            return

        print("Envoi de la demande de code à Telegram...")
        sent = await client.send_code_request(phone)

        describe_sent_code(sent)
        print()
        print("Canal de livraison détecté :", describe_sent_code_type(sent.type))
        if sent.next_type is not None:
            print("Canal alternatif proposé ensuite :", describe_sent_code_type(sent.next_type))

        answer = input("\nVoulez-vous saisir le code reçu maintenant pour terminer la connexion ? (o/N) : ").strip().lower()
        if answer not in ("o", "oui", "y", "yes"):
            print("Session non connectée. Le code expirera ; auth/main.py redemandera un code plus tard.")
            return

        code = input("Code reçu : ").strip()
        try:
            await client.sign_in(phone, code)
        except SessionPasswordNeededError:
            password = getpass.getpass("Mot de passe 2FA : ")
            await client.sign_in(password=password)

        me = await client.get_me()
        print("Authentification réussie !")
        print("Compte connecté :", me.first_name, "(id:", me.id, ")")

    except FloodWaitError as e:
        print(f"Erreur Telegram : FloodWaitError — réessayer dans {e.seconds} secondes.")
        print("Ne relancez pas le script avant ce délai.")

    except (PhoneNumberInvalidError, PhoneNumberBannedError, PhoneNumberFloodError) as e:
        print("Erreur Telegram :", type(e).__name__)
        print("Détail :", str(e))

    except PhoneCodeExpiredError:
        print("Erreur : le code a expiré. Relancez le script pour en demander un nouveau.")

    except PhoneCodeInvalidError:
        print("Erreur : code invalide. Vérifiez le code saisi.")

    except Exception as e:
        print("Erreur :", type(e).__name__)
        print("Détail :", str(e))

    finally:
        await client.disconnect()


asyncio.run(main())
