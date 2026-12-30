"""Config flow for Proxmox Monitor."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from . import build_client
from .api import (
    ProxmoxApiError,
    ProxmoxAuthError,
    ProxmoxConnectionError,
    ProxmoxPermissionError,
)
from .const import (
    CONF_BACKUP_LOOKBACK_DAYS,
    CONF_BACKUP_STALE_HOURS,
    CONF_ENABLE_CONTROLS,
    CONF_ERROR_WINDOW_HOURS,
    CONF_FLAG_UNSCHEDULED,
    CONF_GUEST_PRESSURE,
    CONF_KIND,
    CONF_PROTECTED_VMIDS,
    CONF_SCAN_INTERVAL,
    CONF_SLOW_INTERVAL,
    CONF_TOKEN_ID,
    CONF_TOKEN_SECRET,
    CONF_USAGE_WARN_PERCENT,
    DEFAULT_BACKUP_LOOKBACK_DAYS,
    DEFAULT_BACKUP_STALE_HOURS,
    DEFAULT_ENABLE_CONTROLS,
    DEFAULT_ERROR_WINDOW_HOURS,
    DEFAULT_FLAG_UNSCHEDULED,
    DEFAULT_GUEST_PRESSURE,
    DEFAULT_PORT,
    DEFAULT_PROTECTED_VMIDS,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SLOW_INTERVAL,
    DEFAULT_USAGE_WARN_PERCENT,
    DOMAIN,
    KIND_PBS,
    KIND_PVE,
)
from .coordinator import parse_vmids

_LOGGER = logging.getLogger(__name__)


class CannotConnect(Exception):
    """Connection failed."""


class InvalidAuth(Exception):
    """Token rejected."""


class MissingPermission(Exception):
    """Token works but cannot read the basic endpoints."""


async def validate(hass: HomeAssistant, data: dict[str, Any]) -> str:
    """Check the credentials and return a title for the entry."""
    client = build_client(hass, data)
    try:
        version = await client.get("/version") or {}
        if data[CONF_KIND] == KIND_PVE:
            await client.get("/cluster/resources")
            name = None
            try:
                for item in await client.get("/cluster/status") or []:
                    if item.get("type") == "cluster":
                        name = item.get("name")
            except ProxmoxApiError:
                pass
            return f"Proxmox VE {name or data[CONF_HOST]}"
        await client.get("/status/datastore-usage")
        await client.get("/nodes/localhost/status")
        _LOGGER.debug("PBS version %s", version.get("version"))
        return f"Proxmox Backup Server {data[CONF_HOST]}"
    except ProxmoxAuthError as err:
        raise InvalidAuth from err
    except ProxmoxPermissionError as err:
        raise MissingPermission from err
    except ProxmoxConnectionError as err:
        raise CannotConnect from err
    except ProxmoxApiError as err:
        _LOGGER.debug("validation failed: %s", err)
        raise CannotConnect from err


def _server_schema(kind: str, defaults: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
            vol.Required(
                CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT[kind])
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            vol.Required(CONF_TOKEN_ID, default=defaults.get(CONF_TOKEN_ID, "")): str,
            vol.Required(CONF_TOKEN_SECRET): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Required(
                CONF_VERIFY_SSL, default=defaults.get(CONF_VERIFY_SSL, False)
            ): bool,
        }
    )


class ProxmoxMonitorConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._kind: str = KIND_PVE

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick PVE or PBS."""
        return self.async_show_menu(step_id="user", menu_options=[KIND_PVE, KIND_PBS])

    async def async_step_pve(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._kind = KIND_PVE
        return await self._server_step(KIND_PVE, user_input)

    async def async_step_pbs(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._kind = KIND_PBS
        return await self._server_step(KIND_PBS, user_input)

    async def _server_step(
        self, kind: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**user_input, CONF_KIND: kind}
            data[CONF_HOST] = (
                data[CONF_HOST].strip().removeprefix("https://").rstrip("/")
            )
            data[CONF_TOKEN_ID] = data[CONF_TOKEN_ID].strip()
            data[CONF_TOKEN_SECRET] = data[CONF_TOKEN_SECRET].strip()
            if "!" not in data[CONF_TOKEN_ID] or "@" not in data[CONF_TOKEN_ID]:
                errors[CONF_TOKEN_ID] = "invalid_token_id"
            else:
                await self.async_set_unique_id(
                    f"{kind}_{data[CONF_HOST]}:{data[CONF_PORT]}"
                )
                self._abort_if_unique_id_configured()
                try:
                    title = await validate(self.hass, data)
                except InvalidAuth:
                    errors["base"] = "invalid_auth"
                except MissingPermission:
                    errors["base"] = "missing_permission"
                except CannotConnect:
                    errors["base"] = "cannot_connect"
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Unexpected error")
                    errors["base"] = "unknown"
                else:
                    return self.async_create_entry(title=title, data=data)

        return self.async_show_form(
            step_id=kind,
            data_schema=self.add_suggested_values_to_schema(
                _server_schema(kind, user_input or {}),
                {k: v for k, v in (user_input or {}).items() if k != CONF_TOKEN_SECRET},
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Token was rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                **entry.data,
                CONF_TOKEN_ID: user_input[CONF_TOKEN_ID].strip(),
                CONF_TOKEN_SECRET: user_input[CONF_TOKEN_SECRET].strip(),
            }
            try:
                await validate(self.hass, data)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except MissingPermission:
                errors["base"] = "missing_permission"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(entry, data=data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TOKEN_ID, default=entry.data[CONF_TOKEN_ID]): str,
                    vol.Required(CONF_TOKEN_SECRET): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.PASSWORD
                        )
                    ),
                }
            ),
            description_placeholders={"host": entry.data[CONF_HOST]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ProxmoxMonitorOptionsFlow()


def _num(
    minimum: int, maximum: int, unit: str | None = None
) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=1,
            mode=selector.NumberSelectorMode.BOX,
            unit_of_measurement=unit,
        )
    )


class ProxmoxMonitorOptionsFlow(OptionsFlow):
    """Polling intervals and backup thresholds."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                vmids = parse_vmids(user_input.get(CONF_PROTECTED_VMIDS))
            except ValueError:
                errors[CONF_PROTECTED_VMIDS] = "invalid_vmids"
            else:
                data = {
                    k: (int(v) if isinstance(v, float) else v)
                    for k, v in user_input.items()
                }
                if CONF_PROTECTED_VMIDS in data:
                    data[CONF_PROTECTED_VMIDS] = ", ".join(map(str, sorted(vmids)))
                return self.async_create_entry(data=data)

        kind = self.config_entry.data[CONF_KIND]
        opts = self.config_entry.options
        fields: dict[Any, Any] = {
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=opts.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL[kind]),
            ): _num(10, 3600, "s"),
            vol.Required(
                CONF_SLOW_INTERVAL,
                default=opts.get(CONF_SLOW_INTERVAL, DEFAULT_SLOW_INTERVAL),
            ): _num(1, 1440, "min"),
        }
        if kind == KIND_PVE:
            fields.update(
                {
                    vol.Required(
                        CONF_BACKUP_STALE_HOURS,
                        default=opts.get(
                            CONF_BACKUP_STALE_HOURS, DEFAULT_BACKUP_STALE_HOURS
                        ),
                    ): _num(1, 24 * 60, "h"),
                    vol.Required(
                        CONF_BACKUP_LOOKBACK_DAYS,
                        default=opts.get(
                            CONF_BACKUP_LOOKBACK_DAYS, DEFAULT_BACKUP_LOOKBACK_DAYS
                        ),
                    ): _num(1, 90, "d"),
                    vol.Required(
                        CONF_FLAG_UNSCHEDULED,
                        default=opts.get(
                            CONF_FLAG_UNSCHEDULED, DEFAULT_FLAG_UNSCHEDULED
                        ),
                    ): bool,
                    vol.Required(
                        CONF_GUEST_PRESSURE,
                        default=opts.get(CONF_GUEST_PRESSURE, DEFAULT_GUEST_PRESSURE),
                    ): bool,
                    vol.Required(
                        CONF_ENABLE_CONTROLS,
                        default=opts.get(CONF_ENABLE_CONTROLS, DEFAULT_ENABLE_CONTROLS),
                    ): bool,
                    vol.Optional(
                        CONF_PROTECTED_VMIDS,
                        default=opts.get(CONF_PROTECTED_VMIDS, DEFAULT_PROTECTED_VMIDS),
                    ): str,
                }
            )
        else:
            fields.update(
                {
                    vol.Required(
                        CONF_ERROR_WINDOW_HOURS,
                        default=opts.get(
                            CONF_ERROR_WINDOW_HOURS, DEFAULT_ERROR_WINDOW_HOURS
                        ),
                    ): _num(1, 24 * 30, "h"),
                    vol.Required(
                        CONF_USAGE_WARN_PERCENT,
                        default=opts.get(
                            CONF_USAGE_WARN_PERCENT, DEFAULT_USAGE_WARN_PERCENT
                        ),
                    ): _num(50, 100, "%"),
                }
            )
        schema = vol.Schema(fields)
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
