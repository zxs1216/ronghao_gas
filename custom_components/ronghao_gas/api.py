"""Client for the Ronghao Gas web API (v4 / RSA-OAEP + AES-256-GCM)."""

from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass
from datetime import timedelta
import json
import os
import random
import string
import time
from typing import Any

from aiohttp import ClientError, ClientSession
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from homeassistant.util import dt as dt_util


class RonghaoGasApiError(Exception):
    """Base API error."""


class RonghaoGasAuthError(RonghaoGasApiError):
    """Raised when the API reports an authentication failure."""


class RonghaoGasAesKeyError(RonghaoGasApiError):
    """Raised when the configured RSA public key is invalid."""


@dataclass(frozen=True)
class RonghaoGasConfig:
    """Connection settings for Ronghao Gas."""

    api_base_url: str
    bearer_token: str
    rsa_public_key: str
    user_id: str
    userfiles_id: str
    userinfo_id: str
    open_id: str = ""
    filiale: str = "tianchang"
    timeout: int = 30


class RonghaoGasApi:
    """Async API client replicating the mini program's v4 encryption.

    请求体使用混合加密：客户端生成随机 32 字节 AES-256 密钥与 12 字节 IV，
    以 AES-256-GCM 加密 JSON；再用服务端下发的 RSA 公钥（OAEP-SHA256）
    加密 "aesKeyHex|毫秒时间戳|随机16字节Hex" 作为 ukey。
    响应体同样是 "base64(IV):base64(密文+16字节tag)"，用同一个 AES 密钥解密。
    """

    def __init__(self, session: ClientSession, config: RonghaoGasConfig) -> None:
        """Initialize the API client."""
        self._session = session
        self._config = config
        self._base_url = config.api_base_url.rstrip("/")
        self._public_key: rsa.RSAPublicKey | None = None

    async def async_validate(self) -> dict[str, Any]:
        """Fetch data once and ensure the configured account returns a meter."""
        data = await self.async_fetch_all()
        if not data.get("meter"):
            raise RonghaoGasApiError("No gas meter data returned")
        return data

    async def async_fetch_all(self) -> dict[str, Any]:
        """Fetch all data groups used by Home Assistant sensors."""
        meter_result, sell_list, hand_plan = await asyncio.gather(
            self.async_fetch_meter(),
            self.async_fetch_sell_list(),
            self.async_fetch_hand_plan(),
        )

        meter = _first(meter_result)
        user_info = await self.async_fetch_user_info(meter) if meter else {}

        return {
            "user_info": user_info if isinstance(user_info, dict) else {},
            "meter": meter if isinstance(meter, dict) else {},
            "sell_list": _as_list(sell_list),
            "hand_plan": _as_list(hand_plan),
            "updated_at": dt_util.now().isoformat(timespec="seconds"),
        }

    async def async_fetch_meter(self) -> Any:
        """Fetch gas meter data (new bound-user endpoint since 2026-12)."""
        return await self._post_encrypted(
            "/rs/bound-user/logic/searchUserMeterByParam",
            {
                "f_userinfo_id": int(self._config.userinfo_id),
                "f_open_id": self._config.open_id,
            },
        )

    async def async_fetch_sell_list(self) -> Any:
        """Fetch purchase records (new params endpoint since 2026-12)."""
        return await self._post_encrypted(
            "/rs/sql/searchUserSellDetailToNewParams/params",
            {
                "params": {
                    "f_user_id": str(self._config.user_id),
                    "startDate": "2020-01-01",
                }
            },
        )

    async def async_fetch_hand_plan(self) -> Any:
        """Fetch meter reading / usage records (new params endpoint since 2026-12)."""
        now = dt_util.now()
        start = now - timedelta(days=90)
        return await self._post_encrypted(
            "/rs/sql/searchUserHandPlanDetailToNewParams/params",
            {
                "params": {
                    "f_user_id": str(self._config.user_id),
                    "startDate": start.strftime("%Y-%m-%d 00:00:00"),
                }
            },
        )

    async def async_fetch_user_info(self, meter: dict[str, Any]) -> Any:
        """Fetch account/user information using the meter archive object.

        2026-12 起该接口也要求携带 f_open_id，否则返回 400「缺少微信标识或微信标识不一致」。
        """
        payload = dict(meter)
        if self._config.open_id:
            payload["f_open_id"] = self._config.open_id
        return await self._post_encrypted("/rs/logic/queryUserInformation", payload)

    async def _post_encrypted(self, path: str, payload: dict[str, Any]) -> Any:
        """POST an encrypted payload and decrypt the response."""
        body, aes_key = self._encrypt_payload(payload)
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._config.bearer_token}",
            "Origin": "https://www.rhwxsf.com",
            "Referer": "https://www.rhwxsf.com/ronghao/index.html",
            "X-Sec": "1",
            "X-Rand": _random_rand(),
            "X-Ts": str(int(time.time() * 1000)),
            # 新版服务端强制要求：分公司代码（缺失时 bound-user 接口返回 400）
            "componentdir": self._config.filiale,
        }
        url = f"{self._base_url}{path}"

        try:
            async with asyncio.timeout(self._config.timeout):
                async with self._session.post(url, data=body, headers=headers) as response:
                    text = await response.text()
                    if response.status in (401, 403):
                        raise RonghaoGasAuthError(
                            f"HTTP {response.status}: {_safe_text(text)}"
                        )
                    if response.status >= 400:
                        raise RonghaoGasApiError(
                            f"HTTP {response.status}: {_safe_text(text, aes_key)}"
                        )
        except TimeoutError as err:
            raise RonghaoGasApiError("Timed out connecting to Ronghao Gas") from err
        except ClientError as err:
            raise RonghaoGasApiError(f"Connection error: {err}") from err

        return self._decrypt_response(text, aes_key)

    def _encrypt_payload(self, payload: dict[str, Any]) -> tuple[str, bytes]:
        """Return the encrypted request JSON and the session AES key."""
        aes_key = os.urandom(32)
        iv = os.urandom(12)
        plaintext = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")

        # AES-256-GCM：cryptography 会把 16 字节 tag 追加在密文末尾
        blob = AESGCM(aes_key).encrypt(iv, plaintext, None)

        # ukey 明文 = aesKeyHex|毫秒时间戳|随机16字节Hex
        stamp = (
            aes_key.hex()
            + "|"
            + str(int(time.time() * 1000))
            + "|"
            + os.urandom(16).hex()
        )
        encrypted_key = self._public_key_obj().encrypt(
            stamp.encode("utf-8"),
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )

        body = json.dumps(
            {
                "ukey": base64.b64encode(encrypted_key).decode("ascii"),
                "encrypted": base64.b64encode(iv).decode("ascii")
                + ":"
                + base64.b64encode(blob).decode("ascii"),
            },
            separators=(",", ":"),
        )
        return body, aes_key

    def _decrypt_response(self, text: str, aes_key: bytes) -> Any:
        """Decrypt an API response in "base64(IV):base64(cipher+tag)" form."""
        stripped = text.strip()
        if not stripped:
            raise RonghaoGasApiError("Empty response from Ronghao Gas")
        if stripped.startswith(("RequestError", "Internal Server Error")):
            raise RonghaoGasApiError(_safe_text(stripped))

        if ":" not in stripped[:64]:
            # 非加密响应（通常是明文错误信息）
            raise RonghaoGasApiError(f"Unexpected response: {_safe_text(stripped)}")

        iv_b64, cipher_b64 = stripped.split(":", 1)
        try:
            iv = base64.b64decode(iv_b64)
            blob = base64.b64decode(cipher_b64)
            plaintext = AESGCM(aes_key).decrypt(iv, blob, None)
        except (ValueError, binascii.Error) as err:
            raise RonghaoGasApiError(
                f"Failed to decrypt Ronghao Gas response: {err}"
            ) from err

        try:
            return json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return plaintext.decode("utf-8", "replace")

    def _public_key_obj(self) -> rsa.RSAPublicKey:
        """Load and cache the configured RSA public key."""
        if self._public_key is not None:
            return self._public_key

        raw = self._config.rsa_public_key.strip()
        # 兼容用户粘贴 PEM 或纯 Base64(DER) 两种形式
        if raw.startswith("-----BEGIN"):
            try:
                key = serialization.load_pem_public_key(raw.encode("utf-8"))
            except ValueError as err:
                raise RonghaoGasAesKeyError(f"Invalid PEM public key: {err}") from err
        else:
            compact = "".join(raw.split())
            try:
                der = base64.b64decode(compact, validate=True)
            except (binascii.Error, ValueError) as err:
                raise RonghaoGasAesKeyError(
                    "RSA public key must be Base64(DER) or PEM"
                ) from err
            try:
                key = serialization.load_der_public_key(der)
            except ValueError as err:
                raise RonghaoGasAesKeyError(f"Invalid DER public key: {err}") from err

        if not isinstance(key, rsa.RSAPublicKey):
            raise RonghaoGasAesKeyError("Configured key is not an RSA public key")
        self._public_key = key
        return key


def _random_rand() -> str:
    """Return the 5-char X-Rand value used by the mini program."""
    alphabet = string.ascii_lowercase + string.digits
    return "".join(random.choices(alphabet, k=5))


def _safe_text(text: str, aes_key: bytes | None = None) -> str:
    """Return a short, log-safe description of a response body.

    加密响应尝试解密后返回明文字段；解密失败时只返回长度，避免日志噪音。
    """
    stripped = text.strip()
    if aes_key is not None and ":" in stripped[:64]:
        try:
            iv_b64, cipher_b64 = stripped.split(":", 1)
            plaintext = AESGCM(aes_key).decrypt(
                base64.b64decode(iv_b64), base64.b64decode(cipher_b64), None
            )
            return plaintext.decode("utf-8", "replace")[:160]
        except Exception:  # noqa: BLE001 - 日志场景不抛出
            return f"<encrypted response, {len(stripped)} chars>"
    return stripped[:160]


def _first(value: Any) -> Any:
    """Return the first item of a list, otherwise the value itself."""
    if isinstance(value, list):
        return value[0] if value else {}
    return value


def _as_list(value: Any) -> list[Any]:
    """Return value as a list."""
    return value if isinstance(value, list) else []
