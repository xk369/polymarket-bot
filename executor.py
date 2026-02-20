import os
import time
import requests
from dotenv import load_dotenv
from eth_account import Account
from eth_account.messages import encode_defunct
import hashlib
import hmac
import base64
import json
from datetime import datetime, timezone

load_dotenv()

CLOB_API = "https://clob.polymarket.com"

class Executor:
    def __init__(self):
        self.private_key = os.getenv("PRIVATE_KEY")
        self.api_key = os.getenv("POLYMARKET_API_KEY")
        self.secret = os.getenv("POLYMARKET_SECRET")
        self.passphrase = os.getenv("POLYMARKET_PASSPHRASE")
        self.wallet_address = os.getenv("WALLET_ADDRESS")
        self.account = Account.from_key(self.private_key)

    def _get_headers(self, method: str, path: str, body: str = "") -> dict:
        timestamp = str(int(time.time()))
        message = timestamp + method.upper() + path + body
        secret_decoded = base64.b64decode(self.secret)
        signature = base64.b64encode(
            hmac.new(secret_decoded, message.encode(), hashlib.sha256).digest()
        ).decode()

        return {
            "Content-Type": "application/json",
            "POLY_ADDRESS": self.wallet_address,
            "POLY_SIGNATURE": signature,
            "POLY_TIMESTAMP": timestamp,
            "POLY_API_KEY": self.api_key,
            "POLY_PASSPHRASE": self.passphrase,
        }

    def get_balance(self) -> float:
        try:
            path = "/balance"
            headers = self._get_headers("GET", path)
            r = requests.get(f"{CLOB_API}{path}", headers=headers, timeout=10)
            if r.status_code == 200:
                return float(r.json().get("balance", 0))
            return 0
        except Exception as e:
            print(f"⚠️ Balance error: {e}")
            return 0

    def place_order(self, decision: dict) -> dict:
        try:
            path = "/order"
            body_data = {
                "tokenID": decision["token_id"],
                "price": decision["price"],
                "size": decision["size"],
                "side": "BUY",
                "feeRateBps": "0",
                "nonce": str(int(time.time() * 1000)),
                "expiration": "0",
                "type": "GTC"
            }
            body = json.dumps(body_data)
            headers = self._get_headers("POST", path, body)

            r = requests.post(
                f"{CLOB_API}{path}",
                headers=headers,
                data=body,
                timeout=10
            )

            if r.status_code == 200:
                result = r.json()
                print(f"✅ Ордер размещён: {decision['side']} {decision['size']}$ @ {decision['price']}")
                return {"success": True, "order_id": result.get("orderID"), "data": result}
            else:
                print(f"❌ Ошибка ордера: {r.status_code} — {r.text}")
                return {"success": False, "error": r.text}

        except Exception as e:
            print(f"❌ Executor error: {e}")
            return {"success": False, "error": str(e)}

    def get_open_orders(self) -> list:
        try:
            path = "/orders"
            headers = self._get_headers("GET", path)
            r = requests.get(f"{CLOB_API}{path}", headers=headers, timeout=10)
            if r.status_code == 200:
                return r.json()
            return []
        except:
            return []
