import os
import asyncio
import getpass
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError

load_dotenv()

API_ID = int(os.getenv("API_ID"))
API_HASH = os.getenv("API_HASH")

client = TelegramClient("presence_monitor", API_ID, API_HASH)

MAX_QR_ATTEMPTS = 3


def display_qr(url):
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.print_ascii(invert=True)
    except ImportError:
        print("Package 'qrcode' non installé — affichage de l'URL brute :")
        print(url)
        print("(Installez-le avec : ./venv/bin/pip install qrcode)")


async def main():
    await client.connect()

    try:
        if await client.is_user_authorized():
            me = await client.get_me()
            print(f"Session déjà autorisée : {me.first_name} (id: {me.id})")
            return

        for attempt in range(1, MAX_QR_ATTEMPTS + 1):
            qr_login = await client.qr_login()
            print(f"\n=== QR code #{attempt} — expire à {qr_login.expires:%H:%M:%S} UTC ===")
            display_qr(qr_login.url)

            try:
                # wait() doit tourner pendant que vous scannez le QR.
                # Peut lever asyncio.TimeoutError (expiration)
                # ou SessionPasswordNeededError (compte avec 2FA).
                await qr_login.wait()
                print("Token importé avec succès.")

            except asyncio.TimeoutError:
                print("QR code expiré avant le scan.")
                continue

            except SessionPasswordNeededError:
                password = getpass.getpass("Mot de passe 2FA : ")
                await client.sign_in(password=password)

            # Vérification de l'autorisation après scan ou après 2FA
            if await client.is_user_authorized():
                me = await client.get_me()
                print(f"Authentification réussie : {me.first_name} (id: {me.id})")
                print("Session autorisée :", await client.is_user_authorized())
                return

            print("Le scan a réussi mais la session n'est pas autorisée. Abandon.")
            return

        print(f"Échec après {MAX_QR_ATTEMPTS} QR codes expirés.")
        print("Relancez le script pour générer un nouveau QR code.")

    finally:
        await client.disconnect()


asyncio.run(main())
