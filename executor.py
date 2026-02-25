import os
from dotenv import load_dotenv

from py_clob_client.client import ClobClient
from py_clob_client.clob_types import (
    ApiCreds,
    BalanceAllowanceParams,
    AssetType,
    OrderArgs,
    OrderType,
    PartialCreateOrderOptions,
)
from py_clob_client.order_builder.constants import BUY

load_dotenv('/home/polybot/polybot/.env')

CLOB_API = "https://clob.polymarket.com"


class Executor:
    def __init__(self):
        self.private_key = os.getenv("PRIVATE_KEY")
        self.wallet_address = os.getenv("WALLET_ADDRESS")

        # Для Polymarket аккаунтов чаще всего нужен signature_type=2 (GNOSIS_SAFE/proxy)
        self.signature_type = int(os.getenv("POLY_SIGNATURE_TYPE", "2"))

        # Инициализация через официальный SDK-клиент CLOB
        self.client_l1 = ClobClient(
            CLOB_API,
            key=self.private_key,
            chain_id=137,
            signature_type=self.signature_type,
            funder=self.wallet_address,
        )

        creds = self.client_l1.create_or_derive_api_creds()
        self.creds = ApiCreds(
            api_key=creds.api_key,
            api_secret=creds.api_secret,
            api_passphrase=creds.api_passphrase,
        )

        self.client = ClobClient(
            CLOB_API,
            key=self.private_key,
            chain_id=137,
            creds=self.creds,
            signature_type=self.signature_type,
            funder=self.wallet_address,
        )

    def get_balance(self) -> float:
        """Возвращает баланс USDC в обычном формате (например 49.99)."""
        try:
            params = BalanceAllowanceParams(
                asset_type=AssetType.COLLATERAL,
                signature_type=self.signature_type,
            )
            resp = self.client.get_balance_allowance(params)
            raw = int(resp.get("balance", "0"))
            # CLOB возвращает баланс в 1e6 (USDC микрос)
            return raw / 1_000_000
        except Exception as e:
            print(f"⚠️ Balance error: {e}")
            return 0.0

    def place_order(self, decision: dict) -> dict:
        try:
            order_args = OrderArgs(
                token_id=str(decision["token_id"]),
                price=float(decision["price"]),
                size=float(decision["size"]),
                side=BUY,
            )

            # В наших входах всегда BUY нужного outcome-token
            options = PartialCreateOrderOptions(
                tick_size="0.01",
                neg_risk=False,
            )

            response = self.client.create_and_post_order(
                order_args,
                options=options,
            )

            print(
                f"✅ Ордер размещён: {decision['side']} ${decision['size']} @ {decision['price']}"
            )
            return {
                "success": True,
                "order_id": response.get("orderID") if isinstance(response, dict) else None,
                "data": response,
            }
        except Exception as e:
            err = str(e)
            print(f"❌ Executor error: {err}")
            return {"success": False, "error": err}

    def get_open_orders(self) -> list:
        try:
            res = self.client.get_orders()
            if isinstance(res, list):
                return res
            if isinstance(res, dict):
                return res.get("data", []) if isinstance(res.get("data"), list) else []
            return []
        except Exception:
            return []
