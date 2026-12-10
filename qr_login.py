import asyncio
import os
import qrcode
from telethon import TelegramClient, errors

API_ID = 11484999
API_HASH = "fcd29718080323cdeefa1a4e0d3a3703"
SESSION_PATH = "data/assistant"

async def main():
    os.makedirs("data", exist_ok=True)
    client = TelegramClient(SESSION_PATH, API_ID, API_HASH)
    await client.connect()

    if await client.is_user_authorized():
        print("\nSiz allaqachon muvaffaqiyatli kirgansiz!")
        await client.disconnect()
        return

    qr_login = await client.qr_login()
    print("\n" + "=" * 50)
    print("TELEGRAM ILOVANGIZDAN SKANERLANG:")
    print("1. Telefoningizda Telegram'ni oching.")
    print("2. Sozlamalar (Settings) -> Qurilmalar (Devices) ga kiring.")
    print("3. 'Qurilmani ulash' (Link Desktop Device) tugmasini bosing.")
    print("4. Quyidagi QR-kodni telefon kamerangiz bilan skanerlang:")
    print("=" * 50 + "\n")

    qr = qrcode.QRCode()
    qr.add_data(qr_login.url)
    qr.print_ascii(invert=True)

    try:
        await qr_login.wait(timeout=120)
    except errors.SessionPasswordNeededError:
        pwd = input("\n2-bosqichli parolingizni (Cloud Password) kiriting: ")
        await client.sign_in(password=pwd)
    except asyncio.TimeoutError:
        print("\nVaqt tugadi. Skriptni qaytadan ishga tushiring.")
        await client.disconnect()
        return

    me = await client.get_me()
    print(f"\nTabriklaymiz! Muvaffaqiyatli ulandi: {me.first_name} (ID: {me.id})")
    await client.disconnect()

if __name__ == "__main__":
    asyncio.run(main())
