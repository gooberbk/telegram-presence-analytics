
import os
import asyncio
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.errors import RPCError

load_dotenv()

API_ID = int(os.getenv("API_ID"))
API_HASH = os.getenv("API_HASH")

client = TelegramClient(
    "presence_monitor",
    API_ID,
    API_HASH
)

async def main():
    try:
        print("Connexion à Telegram...")
        await client.start()

        me = await client.get_me()
        print("Authentification réussie !")
        print("Nom :", me.first_name)

    except RPCError as e:
        print("Erreur Telegram :", type(e).__name__)
        print("Détail :", str(e))

    except Exception as e:
        print("Erreur :", type(e).__name__)
        print("Détail :", str(e))

    finally:
        await client.disconnect()

asyncio.run(main())
