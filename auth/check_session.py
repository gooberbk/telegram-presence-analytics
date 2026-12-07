
import os
import asyncio
from dotenv import load_dotenv
from telethon import TelegramClient

load_dotenv()

async def main():
    client = TelegramClient(
        "presence_monitor",
        int(os.getenv("API_ID")),
        os.getenv("API_HASH")
    )

    await client.connect()

    print("Connexion au serveur :", client.is_connected())
    print("Session autorisée :", await client.is_user_authorized())

    await client.disconnect()

asyncio.run(main())
