"""Ronghao Gas integration."""

from __future__ import annotations

import asyncio
import logging
import re

from aiohttp import web

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError

from .const import (
    ATTR_ENTRY_ID,
    CONF_AES_KEY,
    CONF_BEARER_TOKEN,
    CONF_USERINFO_ID,
    CONF_OPEN_ID,
    DATA_COORDINATORS,
    DOMAIN,
    PLATFORMS,
    SERVICE_REFRESH,
)
from .coordinator import RonghaoGasDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

_WEBHOOK_PREFIX = f"{DOMAIN}_"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9+/_=-]{32,512}$")
_PUBKEY_RE = re.compile(r"^[A-Za-z0-9+/=\s]{200,800}$")


def webhook_id_for_entry(entry: ConfigEntry) -> str:
    """Return a deterministic webhook id so external pushers need no discovery.

    The id only depends on userinfo_id, which is stable for a gas account, so
    a local sync script can push fresh credentials without looking anything up.
    """
    userinfo_id = str(entry.data.get(CONF_USERINFO_ID, "")).strip().lower()
    return f"{DOMAIN}_{userinfo_id}"


def _normalize_public_key(raw: str) -> str:
    """Return the Base64 DER body of a public key.

    Accepts a raw Base64 body or a PEM block, with or without newlines.
    """
    key = raw.strip()
    key = key.replace("-----BEGIN PUBLIC KEY-----", "")
    key = key.replace("-----END PUBLIC KEY-----", "")
    key = "".join(key.split())
    return key


def _register_credentials_webhook(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Register the local credential push webhook for this entry.

    Registered before the first refresh so that even when the entry starts in
    a failed/auth state, a push of fresh credentials can still revive it.
    """
    webhook_id = webhook_id_for_entry(entry)

    # Tolerate repeated registration across entry reloads.
    try:
        webhook.async_unregister(hass, webhook_id)
    except (KeyError, ValueError):
        pass

    async def _handle_credentials_webhook(
        hass: HomeAssistant, hook_id: str, request: web.Request
    ) -> web.Response:
        """Accept fresh credentials pushed by a local sync tool."""
        try:
            payload = await request.json()
        except ValueError:
            return web.json_response(
                {"ok": False, "error": "invalid_json"}, status=400
            )
        if not isinstance(payload, dict):
            return web.json_response(
                {"ok": False, "error": "invalid_payload"}, status=400
            )

        token = str(
            payload.get("bearer_token") or payload.get("token") or ""
        ).strip()
        pubkey = _normalize_public_key(
            str(
                payload.get("rsa_public_key")
                or payload.get("public_key")
                or payload.get("aes_key")
                or ""
            )
        )

        if not token or not _TOKEN_RE.match(token):
            return web.json_response(
                {"ok": False, "error": "invalid_token"}, status=400
            )
        if not pubkey or not _PUBKEY_RE.match(pubkey):
            return web.json_response(
                {"ok": False, "error": "invalid_public_key"}, status=400
            )

        userinfo_id = hook_id.removeprefix(_WEBHOOK_PREFIX)
        for entry in hass.config_entries.async_entries(DOMAIN):
            if str(entry.data.get(CONF_USERINFO_ID, "")).strip().lower() != userinfo_id:
                continue

            new_data = dict(entry.data)
            changed = False
            if token != new_data.get(CONF_BEARER_TOKEN):
                new_data[CONF_BEARER_TOKEN] = token
                changed = True
            if pubkey != new_data.get(CONF_AES_KEY):
                new_data[CONF_AES_KEY] = pubkey
                changed = True
            # 新版接口要求 openid；同步脚本会随凭据一起推过来
            open_id = str(payload.get("f_open_id") or payload.get("open_id") or "").strip()
            if open_id and open_id != new_data.get(CONF_OPEN_ID):
                new_data[CONF_OPEN_ID] = open_id
                changed = True

            if not changed:
                return web.json_response(
                    {"ok": True, "updated": False, "message": "credentials unchanged"}
                )

            hass.config_entries.async_update_entry(entry, data=new_data)
            _LOGGER.info(
                "Ronghao Gas credentials updated via webhook (userinfo_id=%s); reloading entry",
                userinfo_id,
            )
            await hass.config_entries.async_reload(entry.entry_id)
            return web.json_response(
                {
                    "ok": True,
                    "updated": True,
                    "message": "credentials updated and entry reloaded",
                }
            )

        return web.json_response({"ok": False, "error": "entry_not_found"}, status=404)

    webhook.async_register(
        hass,
        DOMAIN,
        f"Ronghao Gas credential push ({entry.data.get(CONF_USERINFO_ID)})",
        webhook_id,
        _handle_credentials_webhook,
        local_only=True,
    )
    _LOGGER.info(
        "Ronghao Gas credential webhook ready: POST token/public key to "
        "/api/webhook/%s (local only)",
        webhook_id,
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Ronghao Gas from a config entry."""
    _register_credentials_webhook(hass, entry)

    coordinator = RonghaoGasDataUpdateCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    domain_data = hass.data.setdefault(DOMAIN, {DATA_COORDINATORS: {}})
    domain_data.setdefault(DATA_COORDINATORS, {})[entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinators = hass.data.get(DOMAIN, {}).get(DATA_COORDINATORS, {})
        coordinators.pop(entry.entry_id, None)
        if not coordinators:
            if hass.services.has_service(DOMAIN, SERVICE_REFRESH):
                hass.services.async_remove(DOMAIN, SERVICE_REFRESH)
            hass.data.pop(DOMAIN, None)
            try:
                webhook.async_unregister(hass, webhook_id_for_entry(entry))
            except (KeyError, ValueError):
                pass
    return unload_ok


def _register_services(hass: HomeAssistant) -> None:
    """Register integration services once."""
    if hass.services.has_service(DOMAIN, SERVICE_REFRESH):
        return

    async def async_refresh(call: ServiceCall) -> None:
        """Refresh one or all Ronghao Gas config entries."""
        coordinators = hass.data.get(DOMAIN, {}).get(DATA_COORDINATORS, {})
        entry_id = call.data.get(ATTR_ENTRY_ID)

        if entry_id:
            coordinator = coordinators.get(entry_id)
            if coordinator is None:
                raise HomeAssistantError(f"Ronghao Gas entry not found: {entry_id}")
            await coordinator.async_request_refresh()
            return

        await asyncio.gather(
            *(coordinator.async_request_refresh() for coordinator in coordinators.values())
        )

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, async_refresh)
