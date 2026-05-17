"""Four Meme platform API client (auth, upload, create token, on-chain)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

import requests
from eth_account import Account
from eth_account.messages import encode_defunct
from web3 import Web3

from config.settings import Settings
from utils.helpers import retry_sync

logger = logging.getLogger(__name__)

# TokenManager2 on BSC (Four Meme)
TOKEN_MANAGER_ADDRESS = "0x5c952063c7fC8610FFDB798152D77C40ee963B0f"
TOKEN_MANAGER_ABI = [
    {
        "inputs": [
            {"internalType": "bytes", "name": "createArg", "type": "bytes"},
            {"internalType": "bytes", "name": "signature", "type": "bytes"},
        ],
        "name": "createToken",
        "outputs": [],
        "stateMutability": "payable",
        "type": "function",
    }
]


@dataclass
class LaunchResult:
    token_address: Optional[str]
    tx_hash: str
    block_number: Optional[int]
    buy_link: str
    img_url: str
    raw: Dict[str, Any]


class FourMemeAPIError(Exception):
    """Raised when Four Meme API returns an error."""


class FourMemeClient:
    """Wrapper for Four.Meme REST API + optional on-chain submission."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.base_url = settings.four_meme_api_base_url.rstrip("/")
        self._access_token: Optional[str] = None
        self._session = requests.Session()
        if settings.four_meme_api_key:
            self._session.headers["X-API-Key"] = settings.four_meme_api_key

        self._account: Optional[Account] = None
        self._wallet_address: Optional[str] = None
        if settings.four_meme_wallet_private_key:
            key = settings.four_meme_wallet_private_key
            if not key.startswith("0x"):
                key = "0x" + key
            self._account = Account.from_key(key)
            self._wallet_address = (
                settings.four_meme_wallet_address or self._account.address
            )

    @property
    def wallet_address(self) -> str:
        if not self._wallet_address:
            raise FourMemeAPIError("Wallet not configured (FOUR_MEME_WALLET_PRIVATE_KEY)")
        return self._wallet_address

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _check_response(self, resp: requests.Response) -> Dict[str, Any]:
        resp.raise_for_status()
        data = resp.json()
        code = str(data.get("code", "0"))
        if code not in ("0", "200", "success"):
            raise FourMemeAPIError(data.get("msg") or data.get("message") or str(data))
        return data

    @retry_sync(max_retries=3, delay=2.0, exceptions=(requests.RequestException, FourMemeAPIError))
    def login(self) -> str:
        """Authenticate via wallet signature and cache access token."""
        if self._access_token:
            return self._access_token

        nonce_resp = self._session.post(
            self._url("/private/user/nonce/generate"),
            json={
                "accountAddress": self.wallet_address,
                "verifyType": "LOGIN",
                "networkCode": "BSC",
            },
            timeout=30,
        )
        nonce_data = self._check_response(nonce_resp)
        nonce = str(nonce_data["data"])

        message = f"You are sign in Meme {nonce}"
        assert self._account is not None
        signed = self._account.sign_message(encode_defunct(text=message))

        login_resp = self._session.post(
            self._url("/private/user/login/dex"),
            json={
                "region": "WEB",
                "langType": "EN",
                "loginIp": "",
                "inviteCode": "",
                "verifyInfo": {
                    "address": self.wallet_address,
                    "networkCode": "BSC",
                    "signature": signed.signature.hex(),
                    "verifyType": "LOGIN",
                },
                "walletName": "MetaMask",
            },
            timeout=30,
        )
        login_data = self._check_response(login_resp)
        self._access_token = str(login_data["data"])
        return self._access_token

    def _auth_headers(self) -> Dict[str, str]:
        token = self.login()
        return {"meme-web-access": token}

    @retry_sync(max_retries=3, delay=2.0, exceptions=(requests.RequestException,))
    def get_public_config(self) -> Dict[str, Any]:
        resp = self._session.get(self._url("/public/config"), timeout=30)
        return self._check_response(resp)

    @retry_sync(max_retries=3, delay=2.0, exceptions=(requests.RequestException,))
    def upload_image(self, image_path: Path) -> str:
        """Upload token image; returns imgUrl."""
        headers = self._auth_headers()
        with open(image_path, "rb") as f:
            resp = self._session.post(
                self._url("/private/token/upload"),
                headers=headers,
                files={"file": (image_path.name, f, "application/octet-stream")},
                timeout=60,
            )
        data = self._check_response(resp)
        return str(data["data"])

    def create_token(
        self,
        name: str,
        symbol: str,
        description: str,
        img_url: str,
        twitter_url: str = "",
        web_url: str = "",
        telegram_url: str = "",
        launch_time: int = 0,
    ) -> Dict[str, Any]:
        """Call create API; returns createArg and signature."""
        config = self.get_public_config()
        raised_token = config.get("data", {}).get("raisedToken") or config.get("raisedToken")
        if not raised_token:
            # Fallback minimal structure
            raised_token = {"symbol": "BNB", "nativeSymbol": "BNB"}

        body = {
            "name": name[:32],
            "shortName": symbol[:10],
            "desc": description[:500],
            "imgUrl": img_url,
            "launchTime": launch_time,
            "label": self.settings.four_meme_token_label,
            "lpTradingFee": 0.0025,
            "raisedAmount": self.settings.four_meme_raised_amount,
            "raisedToken": raised_token,
            "twitterUrl": twitter_url,
            "webUrl": web_url,
            "telegramUrl": telegram_url,
            "preSale": "0",
        }

        headers = {**self._auth_headers(), "Content-Type": "application/json"}
        resp = self._session.post(
            self._url("/private/token/create"),
            headers=headers,
            json=body,
            timeout=60,
        )
        return self._check_response(resp)

    def submit_on_chain(self, create_arg: str, signature: str) -> Dict[str, Any]:
        """Submit createToken transaction on BSC."""
        w3 = Web3(Web3.HTTPProvider(self.settings.bsc_rpc_url))
        if not w3.is_connected():
            raise FourMemeAPIError("Cannot connect to BSC RPC")

        assert self._account is not None
        contract = w3.eth.contract(
            address=Web3.to_checksum_address(TOKEN_MANAGER_ADDRESS),
            abi=TOKEN_MANAGER_ABI,
        )

        create_bytes = bytes.fromhex(create_arg.replace("0x", ""))
        sig_bytes = bytes.fromhex(signature.replace("0x", ""))

        tx = contract.functions.createToken(create_bytes, sig_bytes).build_transaction(
            {
                "from": self.wallet_address,
                "nonce": w3.eth.get_transaction_count(self.wallet_address),
                "gas": 3_000_000,
                "gasPrice": w3.eth.gas_price,
                "value": 0,
                "chainId": 56,
            }
        )

        signed = self._account.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=180)

        token_address = None
        if receipt.status == 1 and receipt.logs:
            # Token address often in logs; caller may parse events separately
            token_address = receipt.logs[0].address if receipt.logs else None

        return {
            "tx_hash": tx_hash.hex(),
            "block_number": receipt.blockNumber,
            "token_address": token_address,
            "status": receipt.status,
        }

    def launch_token(
        self,
        name: str,
        symbol: str,
        description: str,
        image_path: Optional[Path],
        twitter_url: str = "",
        submit_chain: bool = True,
    ) -> LaunchResult:
        """
        Full launch flow: upload image -> create via API -> optional on-chain.
        """
        img_url = ""
        if image_path and image_path.exists():
            img_url = self.upload_image(image_path)
        else:
            raise FourMemeAPIError("Token image is required for Four Meme launch")

        create_resp = self.create_token(
            name=name,
            symbol=symbol,
            description=description,
            img_url=img_url,
            twitter_url=twitter_url,
        )
        payload = create_resp.get("data", create_resp)
        create_arg = payload.get("createArg", "")
        signature = payload.get("signature", "")

        tx_hash = ""
        block_number = None
        token_address = None

        if submit_chain and create_arg and signature:
            chain_result = self.submit_on_chain(create_arg, signature)
            tx_hash = chain_result["tx_hash"]
            block_number = chain_result.get("block_number")
            token_address = chain_result.get("token_address")

        buy_link = ""
        if token_address:
            buy_link = self.settings.four_meme_buy_link_template.format(
                token_address=token_address
            )

        return LaunchResult(
            token_address=token_address,
            tx_hash=tx_hash,
            block_number=block_number,
            buy_link=buy_link,
            img_url=img_url,
            raw={"api": create_resp, "chain": {"tx_hash": tx_hash}},
        )
