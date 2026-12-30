"""Data update coordinators for Proxmox VE and Proxmox Backup Server."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, TypeVar

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    ProxmoxApiError,
    ProxmoxAuthError,
    ProxmoxClient,
    ProxmoxConnectionError,
    ProxmoxPermissionError,
)
from .const import (
    ACTION_REBOOT,
    ACTION_SHUTDOWN,
    CONF_BACKUP_LOOKBACK_DAYS,
    CONF_BACKUP_STALE_HOURS,
    CONF_ENABLE_CONTROLS,
    CONF_ERROR_WINDOW_HOURS,
    CONF_FLAG_UNSCHEDULED,
    CONF_GUEST_PRESSURE,
    CONF_PROTECTED_VMIDS,
    CONF_SCAN_INTERVAL,
    CONF_SLOW_INTERVAL,
    CONF_USAGE_WARN_PERCENT,
    DEFAULT_BACKUP_LOOKBACK_DAYS,
    DEFAULT_BACKUP_STALE_HOURS,
    DEFAULT_ENABLE_CONTROLS,
    DEFAULT_ERROR_WINDOW_HOURS,
    DEFAULT_FLAG_UNSCHEDULED,
    DEFAULT_GUEST_PRESSURE,
    DEFAULT_PROTECTED_VMIDS,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SLOW_INTERVAL,
    DEFAULT_USAGE_WARN_PERCENT,
    DOMAIN,
    FEATURE_BACKUP_COVERAGE,
    FEATURE_BACKUP_TASKS,
    FEATURE_GUEST_AGENT,
    FEATURE_GUEST_INFO,
    FEATURE_JOBS,
    FEATURE_PRESSURE,
    FEATURE_SNAPSHOTS,
    FEATURE_TASKS,
    FEATURE_UPDATES,
    IGNORED_FS_TYPES,
    IGNORED_IFACE_PREFIXES,
    KIND_PBS,
    KIND_PVE,
    OSTYPE_NAMES,
    QEMU_ONLY_ACTIONS,
)
from .vzdump import GuestBackupResult, VzdumpTaskResult, parse_vzdump_log

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")
_R = TypeVar("_R")

PARALLEL_REQUESTS = 6
TASK_LOG_MAX_LINES = 100_000


def pct(used: float | None, total: float | None) -> float | None:
    """Percentage helper that tolerates missing/zero values."""
    if used is None or not total:
        return None
    return round(used / total * 100, 1)


def ts(epoch: float | None) -> datetime | None:
    """Unix epoch -> aware UTC datetime."""
    if not epoch:
        return None
    return dt_util.utc_from_timestamp(float(epoch))


def boot_time(uptime: float | None) -> datetime | None:
    """Uptime seconds -> boot timestamp, rounded to the minute to avoid churn."""
    if not uptime:
        return None
    boot = dt_util.utcnow() - timedelta(seconds=float(uptime))
    return boot.replace(second=0, microsecond=0)


def task_state(status: str | None) -> str:
    """Normalise a Proxmox task / job status string."""
    if status is None or status == "":
        return "running"
    up = status.upper()
    if up == "OK":
        return "ok"
    if up.startswith("WARNINGS") or up.startswith("WARNING"):
        return "warning"
    if up == "UNKNOWN":
        return "unknown"
    return "error"


def parse_vmids(text: str | None) -> set[int]:
    """Parse "100, 105 110" into {100, 105, 110}; raises ValueError on junk."""
    out: set[int] = set()
    for part in (text or "").replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        vmid = int(part)
        if vmid < 1:
            raise ValueError(part)
        out.add(vmid)
    return out


def _addresses(iface: dict[str, Any]) -> list[str]:
    """IP addresses of one interface, from guest-agent or LXC interface data."""
    ips = [
        a.get("ip-address")
        for a in iface.get("ip-addresses") or []
        if isinstance(a, dict) and a.get("ip-address")
    ]
    if not ips:  # LXC: inet / inet6 as "addr/prefix" strings
        for key in ("inet", "inet6"):
            for item in str(iface.get(key) or "").replace(",", " ").split():
                ips.append(item.split("/")[0])
    return [ip.split("%")[0] for ip in ips]


def summarize_interfaces(data: Any) -> dict[str, Any] | None:
    """Reduce guest-agent / LXC interface lists to IPs, MACs and a primary IP."""
    if isinstance(data, dict):
        data = data.get("result", data)
    if not isinstance(data, list):
        return None
    interfaces: dict[str, list[str]] = {}
    macs: dict[str, str] = {}
    candidates: list[tuple[int, str]] = []
    for iface in data:
        if not isinstance(iface, dict):
            continue
        name = str(iface.get("name") or "?")
        mac = iface.get("hardware-address") or iface.get("hwaddr")
        ips = _addresses(iface)
        if name == "lo":
            continue
        if ips:
            interfaces[name] = ips
        if mac and mac != "00:00:00:00:00:00":
            macs[name] = mac
        if name.startswith(IGNORED_IFACE_PREFIXES):
            continue
        for ip in ips:
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                continue
            if addr.is_loopback or addr.is_link_local or addr.is_multicast:
                continue
            # prefer private IPv4, then any IPv4, then global IPv6
            rank = 0 if addr.version == 4 and addr.is_private else 1
            if addr.version == 6:
                rank = 2 if addr.is_global else 3
            candidates.append((rank, ip))
    candidates.sort(key=lambda c: c[0])
    return {
        "primary_ip": candidates[0][1] if candidates else None,
        "ip_addresses": interfaces,
        "mac_addresses": macs,
    }


def os_name(ostype: str | None) -> str | None:
    """Readable name for a Proxmox ostype code."""
    if not ostype:
        return None
    return OSTYPE_NAMES.get(ostype, ostype.replace("-", " ").title())


class _FeatureTracker:
    """Remembers which optional endpoints the token may use.

    A 403 disables the feature (logged once); it is re-tried after a reload.
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self.state: dict[str, bool] = {}

    def denied(self, feature: str, err: Exception) -> None:
        if self.state.get(feature) is not False:
            _LOGGER.warning(
                "%s: token lacks permission for %s (%s) - those entities will be "
                "unavailable. See the README for the required privileges",
                self._name,
                feature,
                err,
            )
        self.state[feature] = False

    def ok(self, feature: str) -> None:
        self.state[feature] = True

    def allowed(self, feature: str) -> bool:
        return self.state.get(feature, True)


def _options(entry: ConfigEntry, kind: str) -> dict[str, Any]:
    defaults = {
        CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL[kind],
        CONF_SLOW_INTERVAL: DEFAULT_SLOW_INTERVAL,
        CONF_BACKUP_STALE_HOURS: DEFAULT_BACKUP_STALE_HOURS,
        CONF_BACKUP_LOOKBACK_DAYS: DEFAULT_BACKUP_LOOKBACK_DAYS,
        CONF_GUEST_PRESSURE: DEFAULT_GUEST_PRESSURE,
        CONF_FLAG_UNSCHEDULED: DEFAULT_FLAG_UNSCHEDULED,
        CONF_ERROR_WINDOW_HOURS: DEFAULT_ERROR_WINDOW_HOURS,
        CONF_USAGE_WARN_PERCENT: DEFAULT_USAGE_WARN_PERCENT,
        CONF_ENABLE_CONTROLS: DEFAULT_ENABLE_CONTROLS,
        CONF_PROTECTED_VMIDS: DEFAULT_PROTECTED_VMIDS,
    }
    return {**defaults, **entry.options}


class _BaseCoordinator(DataUpdateCoordinator[_T]):
    """Shared plumbing for both coordinators."""

    kind: str

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: ProxmoxClient
    ) -> None:
        self.options = _options(entry, self.kind)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {self.kind} {client.host}",
            update_interval=timedelta(seconds=int(self.options[CONF_SCAN_INTERVAL])),
        )
        self.client = client
        self.features = _FeatureTracker(f"{self.kind.upper()} {client.host}")
        self._sem = asyncio.Semaphore(PARALLEL_REQUESTS)
        self._last_slow: datetime | None = None
        self._slow_interval = timedelta(minutes=int(self.options[CONF_SLOW_INTERVAL]))

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        async with self._sem:
            return await self.client.get(path, params)

    async def _optional(
        self, feature: str, coro: Awaitable[_R], default: _R | None = None
    ) -> _R | None:
        """Run an optional request; 403 disables the feature, other errors log."""
        try:
            result = await coro
        except ProxmoxAuthError:
            raise
        except ProxmoxPermissionError as err:
            self.features.denied(feature, err)
            return default
        except ProxmoxApiError as err:
            _LOGGER.debug("%s: %s request failed: %s", self.name, feature, err)
            return default
        self.features.ok(feature)
        return result

    def _slow_due(self) -> bool:
        now = dt_util.utcnow()
        if self._last_slow is None or now - self._last_slow >= self._slow_interval:
            self._last_slow = now
            return True
        return False

    async def _async_update_data(self) -> _T:
        try:
            return await self._fetch()
        except ProxmoxAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except ProxmoxConnectionError as err:
            raise UpdateFailed(str(err)) from err
        except ProxmoxApiError as err:
            raise UpdateFailed(str(err)) from err

    async def _fetch(self) -> _T:  # pragma: no cover - abstract
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Proxmox VE
# ---------------------------------------------------------------------------


@dataclass
class PveData:
    """Snapshot of a PVE cluster (or single node)."""

    cluster_name: str | None = None
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    guests: dict[int, dict[str, Any]] = field(default_factory=dict)
    storages: dict[str, dict[str, Any]] = field(default_factory=dict)
    backup_tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    backups_available: bool = False
    coverage_available: bool = False


class PveCoordinator(_BaseCoordinator[PveData]):
    """Polls a Proxmox VE cluster."""

    kind = KIND_PVE

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: ProxmoxClient
    ) -> None:
        super().__init__(hass, entry, client)
        self._counters: dict[int, tuple[float, str, dict[str, float]]] = {}
        self._agent_enabled: dict[int, bool] = {}
        self._pressure: dict[int, dict[str, float]] = {}
        self._qmpstatus: dict[int, str] = {}
        self._task_cache: dict[str, tuple[dict[str, Any], VzdumpTaskResult]] = {}
        # slow-cycle results
        self._cluster_name: str | None = None
        self._updates: dict[str, list[dict[str, Any]] | None] = {}
        self._fsinfo: dict[int, dict[str, Any] | None] = {}
        self._not_backed_up: set[int] | None = None
        self._backup_tasks: dict[str, dict[str, Any]] = {}
        self._backups: dict[int, dict[str, Any]] = {}
        self._guest_info: dict[int, dict[str, Any]] = {}
        self._guest_extra: dict[int, dict[str, Any]] = {}
        self._can_power: dict[int, bool] = {}
        self._power_issue: list[str] = []
        self._task_poll = 1.0  # seconds between task-status polls
        self._info_due: set[int] = set()  # guests to re-read info for next cycle
        self.controls_enabled = bool(self.options[CONF_ENABLE_CONTROLS])
        try:
            self.protected_vmids = parse_vmids(self.options[CONF_PROTECTED_VMIDS])
        except ValueError:
            self.protected_vmids = set()

    # -- fast cycle ---------------------------------------------------------

    async def _fetch(self) -> PveData:
        resources: list[dict[str, Any]] = await self._get("/cluster/resources") or []
        mono = time.monotonic()

        nodes: dict[str, dict[str, Any]] = {}
        guests: dict[int, dict[str, Any]] = {}
        storages: dict[str, dict[str, Any]] = {}

        for res in resources:
            rtype = res.get("type")
            if rtype == "node":
                nodes[res["node"]] = self._node_from_resource(res)
            elif rtype in ("qemu", "lxc") and not res.get("template"):
                guest = self._guest_from_resource(res, mono)
                guests[guest["vmid"]] = guest
            elif rtype == "storage":
                key, storage = self._storage_from_resource(res)
                existing = storages.get(key)
                if existing is None or (
                    existing["status"] != "available"
                    and storage["status"] == "available"
                ):
                    storages[key] = storage

        # drop counters of guests that vanished
        for vmid in list(self._counters):
            if vmid not in guests:
                self._counters.pop(vmid, None)

        online = [n for n, d in nodes.items() if d["online"]]
        await asyncio.gather(*(self._fetch_node_status(nodes[n]) for n in online))

        running = [g for g in guests.values() if g["running"]]
        want_status = self.options[CONF_GUEST_PRESSURE] and self.features.allowed(
            FEATURE_PRESSURE
        )
        if want_status:
            await asyncio.gather(*(self._fetch_guest_status(g) for g in running))
        else:
            self._pressure.clear()

        if self._slow_due():
            self._info_due.clear()
            await self._slow_update(nodes, guests)
        elif due := {v: guests[v] for v in self._info_due if v in guests}:
            # right after a power action: pick up the new IP/agent state quickly
            self._info_due.clear()
            unknown = [g for g in due.values() if g["vmid"] not in self._agent_enabled]
            await asyncio.gather(*(self._fetch_guest_status(g) for g in unknown))
            await self._fetch_guest_info(due, prune=False)

        self._merge(nodes, guests)

        return PveData(
            cluster_name=self._cluster_name,
            nodes=nodes,
            guests=guests,
            storages=storages,
            backup_tasks=dict(self._backup_tasks),
            backups_available=self.features.allowed(FEATURE_BACKUP_TASKS),
            coverage_available=self._not_backed_up is not None,
        )

    @staticmethod
    def _node_from_resource(res: dict[str, Any]) -> dict[str, Any]:
        online = res.get("status") == "online"
        return {
            "node": res["node"],
            "online": online,
            "status": res.get("status"),
            "cpu": round(res["cpu"] * 100, 1) if online and "cpu" in res else None,
            "maxcpu": res.get("maxcpu"),
            "mem_used": res.get("mem") if online else None,
            "mem_total": res.get("maxmem"),
            "uptime": res.get("uptime") if online else None,
            "io_wait": None,
            "loadavg": None,
            "swap_used": None,
            "swap_total": None,
            "rootfs_used": res.get("disk") if online else None,
            "rootfs_total": res.get("maxdisk"),
            "pveversion": None,
            "kversion": None,
        }

    def _guest_from_resource(self, res: dict[str, Any], mono: float) -> dict[str, Any]:
        vmid = int(res["vmid"])
        status = res.get("status", "unknown")
        running = status == "running"
        gtype = res["type"]
        guest: dict[str, Any] = {
            "vmid": vmid,
            "type": gtype,
            "name": res.get("name") or f"{gtype}-{vmid}",
            "node": res.get("node"),
            "status": status,
            "running": running,
            "cpu": round(res.get("cpu", 0) * 100, 1) if running else 0.0,
            "maxcpu": res.get("maxcpu"),
            "mem_used": res.get("mem") if running else 0,
            "mem_total": res.get("maxmem"),
            "maxdisk": res.get("maxdisk"),
            "uptime": res.get("uptime") if running else None,
            "tags": [t for t in (res.get("tags") or "").split(";") if t],
            "lock": res.get("lock"),
            "hastate": res.get("hastate"),
            "disk_used": None,
            "disk_total": None,
            "disk_source": None,
            "filesystems": None,
            "diskread_rate": None,
            "diskwrite_rate": None,
            "netin_rate": None,
            "netout_rate": None,
        }
        if gtype == "lxc" and running:
            guest["disk_used"] = res.get("disk")
            guest["disk_total"] = res.get("maxdisk")
            guest["disk_source"] = "rootfs"
        elif gtype == "lxc":
            guest["disk_total"] = res.get("maxdisk")

        # throughput from cumulative counters
        counters = {
            k: float(res[k])
            for k in ("diskread", "diskwrite", "netin", "netout")
            if res.get(k) is not None
        }
        prev = self._counters.get(vmid)
        if running and prev and prev[1] == guest["node"]:
            dt = mono - prev[0]
            if dt > 0:
                for key, value in counters.items():
                    old = prev[2].get(key)
                    if old is not None and value >= old:
                        guest[f"{key}_rate"] = round((value - old) / dt, 1)
        for key in ("diskread", "diskwrite", "netin", "netout"):
            guest[f"{key}_total"] = counters.get(key) if running else None
        if running:
            self._counters[vmid] = (mono, guest["node"], counters)
        else:
            self._counters.pop(vmid, None)
        return guest

    @staticmethod
    def _storage_from_resource(res: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        shared = bool(res.get("shared"))
        name = res.get("storage")
        key = f"shared/{name}" if shared else f"{res.get('node')}/{name}"
        return key, {
            "key": key,
            "storage": name,
            "node": None if shared else res.get("node"),
            "shared": shared,
            "status": res.get("status"),
            "plugintype": res.get("plugintype"),
            "content": sorted((res.get("content") or "").split(",")),
            "used": res.get("disk"),
            "total": res.get("maxdisk"),
        }

    async def _fetch_node_status(self, node: dict[str, Any]) -> None:
        try:
            status = await self._get(f"/nodes/{node['node']}/status")
        except (ProxmoxPermissionError, ProxmoxConnectionError) as err:
            _LOGGER.debug("node status %s failed: %s", node["node"], err)
            return
        except ProxmoxAuthError:
            raise
        except ProxmoxApiError as err:  # e.g. 595 node unreachable via proxy
            _LOGGER.debug("node status %s failed: %s", node["node"], err)
            return
        if not status:
            return
        if (cpu := status.get("cpu")) is not None:
            node["cpu"] = round(cpu * 100, 1)
        if (wait := status.get("wait")) is not None:
            node["io_wait"] = round(wait * 100, 2)
        if load := status.get("loadavg"):
            try:
                node["loadavg"] = [float(x) for x in load]
            except (TypeError, ValueError):
                pass
        mem = status.get("memory") or {}
        if mem.get("total"):
            node["mem_used"] = mem.get("used")
            node["mem_total"] = mem.get("total")
        swap = status.get("swap") or {}
        node["swap_used"] = swap.get("used")
        node["swap_total"] = swap.get("total")
        rootfs = status.get("rootfs") or {}
        if rootfs.get("total"):
            node["rootfs_used"] = rootfs.get("used")
            node["rootfs_total"] = rootfs.get("total")
        node["uptime"] = status.get("uptime", node["uptime"])
        node["pveversion"] = status.get("pveversion")
        node["kversion"] = status.get("kversion")
        cpuinfo = status.get("cpuinfo") or {}
        node["cpu_model"] = cpuinfo.get("model")

    async def _fetch_guest_status(self, guest: dict[str, Any]) -> None:
        vmid = guest["vmid"]
        path = f"/nodes/{guest['node']}/{guest['type']}/{vmid}/status/current"
        try:
            status = await self._get(path)
        except ProxmoxAuthError:
            raise
        except ProxmoxPermissionError as err:
            self.features.denied(FEATURE_PRESSURE, err)
            return
        except ProxmoxApiError as err:
            _LOGGER.debug("guest status %s failed: %s", vmid, err)
            return
        if not status:
            return
        if guest["type"] == "lxc" and status.get("maxswap"):
            self._guest_extra[vmid] = {
                "swap_used": status.get("swap"),
                "swap_total": status.get("maxswap"),
            }
        if guest["type"] == "qemu":
            self._agent_enabled[vmid] = bool(status.get("agent"))
            if qmp := status.get("qmpstatus"):
                self._qmpstatus[vmid] = qmp
        if "pressureiosome" in status:
            self._pressure[vmid] = {
                k: float(status[k])
                for k in (
                    "pressurecpusome",
                    "pressurecpufull",
                    "pressureiosome",
                    "pressureiofull",
                    "pressurememorysome",
                    "pressurememoryfull",
                )
                if status.get(k) is not None
            }
            self.features.ok(FEATURE_PRESSURE)
        elif self.features.state.get(FEATURE_PRESSURE) is None:
            # PVE < 9 does not report PSI per guest: stop asking every cycle
            _LOGGER.info("PVE does not report per-guest pressure (PVE 9+ needed)")
            self.features.state[FEATURE_PRESSURE] = False

    # -- slow cycle ---------------------------------------------------------

    async def _slow_update(
        self, nodes: dict[str, dict[str, Any]], guests: dict[int, dict[str, Any]]
    ) -> None:
        online = [n for n, d in nodes.items() if d["online"]]
        await asyncio.gather(
            self._fetch_cluster_name(),
            self._fetch_updates(online),
            self._fetch_backup_coverage(),
            self._fetch_backups(online, guests),
            self._fetch_agent_fs(guests),
        )
        # needs the agent-enabled flags refreshed by _fetch_agent_fs
        await asyncio.gather(
            self._fetch_guest_info(guests), self._fetch_power_permissions(guests)
        )

    async def _fetch_cluster_name(self) -> None:
        try:
            status = await self._get("/cluster/status") or []
        except ProxmoxAuthError:
            raise
        except ProxmoxApiError:
            return
        for item in status:
            if item.get("type") == "cluster":
                self._cluster_name = item.get("name")
                return
        self._cluster_name = None

    async def _fetch_updates(self, online: list[str]) -> None:
        if not self.features.allowed(FEATURE_UPDATES):
            return

        async def one(node: str) -> None:
            pkgs = await self._optional(
                FEATURE_UPDATES, self._get(f"/nodes/{node}/apt/update")
            )
            if pkgs is not None:
                self._updates[node] = pkgs
            elif not self.features.allowed(FEATURE_UPDATES):
                self._updates[node] = None

        await asyncio.gather(*(one(n) for n in online))

    async def _fetch_backup_coverage(self) -> None:
        if not self.features.allowed(FEATURE_BACKUP_COVERAGE):
            return
        data = await self._optional(
            FEATURE_BACKUP_COVERAGE, self._get("/cluster/backup-info/not-backed-up")
        )
        if data is not None:
            self._not_backed_up = {int(item["vmid"]) for item in data if "vmid" in item}

    async def _fetch_agent_fs(self, guests: dict[int, dict[str, Any]]) -> None:
        if not self.features.allowed(FEATURE_GUEST_AGENT):
            return
        vms = [g for g in guests.values() if g["type"] == "qemu" and g["running"]]
        # make sure we know whether the agent is enabled (the fast cycle keeps
        # this fresh when per-guest pressure polling is on)
        fast_status = self.options[CONF_GUEST_PRESSURE] and self.features.allowed(
            FEATURE_PRESSURE
        )
        unknown = [
            g for g in vms if not fast_status or g["vmid"] not in self._agent_enabled
        ]
        if unknown:
            await asyncio.gather(*(self._fetch_guest_status(g) for g in unknown))

        async def one(guest: dict[str, Any]) -> None:
            vmid = guest["vmid"]
            path = f"/nodes/{guest['node']}/qemu/{vmid}/agent/get-fsinfo"
            try:
                data = await self._get(path)
            except ProxmoxAuthError:
                raise
            except ProxmoxPermissionError as err:
                self.features.denied(FEATURE_GUEST_AGENT, err)
                return
            except ProxmoxApiError as err:
                # agent configured but not running / not responding
                _LOGGER.debug("get-fsinfo %s failed: %s", vmid, err)
                self._fsinfo[vmid] = None
                return
            self._fsinfo[vmid] = summarize_fsinfo(data)

        targets = [g for g in vms if self._agent_enabled.get(g["vmid"])]
        await asyncio.gather(*(one(g) for g in targets))
        for vmid in list(self._fsinfo):
            if vmid not in guests or not guests[vmid]["running"]:
                self._fsinfo.pop(vmid, None)

    async def _fetch_guest_info(
        self, guests: dict[int, dict[str, Any]], prune: bool = True
    ) -> None:
        """Config (start at boot, OS type) plus IPs / OS from agent or LXC."""
        if not self.features.allowed(FEATURE_GUEST_INFO):
            return

        async def one(guest: dict[str, Any]) -> None:
            vmid, node, gtype = guest["vmid"], guest["node"], guest["type"]
            base = f"/nodes/{node}/{gtype}/{vmid}"
            info: dict[str, Any] = {}
            try:
                config = await self._get(f"{base}/config") or {}
            except ProxmoxAuthError:
                raise
            except ProxmoxPermissionError as err:
                self.features.denied(FEATURE_GUEST_INFO, err)
                return
            except ProxmoxApiError as err:
                _LOGGER.debug("config %s failed: %s", vmid, err)
                config = {}
            info["onboot"] = bool(int(config.get("onboot", 0) or 0))
            info["ostype"] = config.get("ostype")
            info["os"] = os_name(config.get("ostype"))
            info["hostname"] = config.get("hostname") if gtype == "lxc" else None
            info["agent_running"] = None

            if guest["running"] and gtype == "lxc":
                try:
                    nets = await self._get(f"{base}/interfaces")
                except ProxmoxAuthError:
                    raise
                except ProxmoxApiError as err:  # PVE < 8.1 has no endpoint
                    _LOGGER.debug("lxc interfaces %s failed: %s", vmid, err)
                    nets = None
                if (summary := summarize_interfaces(nets)) is not None:
                    info.update(summary)
            elif guest["running"] and self._agent_enabled.get(vmid):
                try:
                    osinfo = await self._get(f"{base}/agent/get-osinfo")
                    nets = await self._get(f"{base}/agent/network-get-interfaces")
                except ProxmoxAuthError:
                    raise
                except ProxmoxApiError as err:
                    # enabled in config, but the agent isn't answering
                    _LOGGER.debug("guest agent %s not answering: %s", vmid, err)
                    info["agent_running"] = False
                else:
                    info["agent_running"] = True
                    result = (osinfo or {}).get("result", osinfo) or {}
                    if isinstance(result, dict):
                        info["os"] = (
                            result.get("pretty-name")
                            or result.get("name")
                            or info["os"]
                        )
                        info["kernel"] = result.get("kernel-release")
                    if (summary := summarize_interfaces(nets)) is not None:
                        info.update(summary)
            self._guest_info[vmid] = info

        await asyncio.gather(*(one(g) for g in guests.values()))
        if prune:
            for vmid in list(self._guest_info):
                if vmid not in guests:
                    self._guest_info.pop(vmid, None)

    async def _fetch_power_permissions(self, guests: dict[int, dict[str, Any]]) -> None:
        """Ask Proxmox which guests this token may power-manage."""
        if not self.controls_enabled:
            self._can_power.clear()
            return
        targets = [v for v in guests if v not in self.protected_vmids]

        async def one(vmid: int) -> None:
            path = f"/vms/{vmid}"
            try:
                perms = await self._get("/access/permissions", {"path": path})
            except ProxmoxAuthError:
                raise
            except ProxmoxApiError as err:
                _LOGGER.debug("permission lookup for %s failed: %s", vmid, err)
                return  # unknown: let the action itself report a problem
            privs = (perms or {}).get(path) or {}
            self._can_power[vmid] = bool(privs.get("VM.PowerMgmt"))

        await asyncio.gather(*(one(v) for v in targets))
        for vmid in list(self._can_power):
            if vmid not in guests or vmid in self.protected_vmids:
                self._can_power.pop(vmid, None)
        denied = sorted(
            f"{v} {guests[v]['name']}" for v, ok in self._can_power.items() if not ok
        )
        self._update_power_issue(denied)

    @callback
    def _update_power_issue(self, denied: list[str]) -> None:
        issue_id = f"missing_power_permission_{self.config_entry.entry_id}"
        if denied == self._power_issue:
            return
        self._power_issue = denied
        if not denied:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="missing_power_permission",
            translation_placeholders={
                "entry": self.config_entry.title,
                "guests": ", ".join(denied[:20]) + (" ..." if len(denied) > 20 else ""),
            },
        )

    def can_power(self, vmid: int) -> bool | None:
        """True / False when known, None when Proxmox didn't say."""
        return self._can_power.get(vmid)

    def controls_for(self, vmid: int) -> bool:
        """Whether control entities should exist for a guest."""
        return self.controls_enabled and vmid not in self.protected_vmids

    # -- power actions -------------------------------------------------------

    async def async_guest_action(self, vmid: int, action: str) -> None:
        """Run start/shutdown/stop/reboot/... on a guest and wait for the task."""
        guest = self.data.guests.get(vmid) if self.data else None
        if guest is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="guest_not_found",
                translation_placeholders={"vmid": str(vmid)},
            )
        name = f"{guest['name']} ({vmid})"
        if not self.controls_for(vmid):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="controls_disabled",
                translation_placeholders={"name": name},
            )
        if action in QEMU_ONLY_ACTIONS and guest["type"] != "qemu":
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="action_failed",
                translation_placeholders={
                    "action": action,
                    "name": name,
                    "error": "not supported for containers",
                },
            )
        node = guest["node"]
        path = f"/nodes/{node}/{guest['type']}/{vmid}/status/{action}"
        _LOGGER.info("%s: %s requested from Home Assistant", name, action)
        try:
            upid = await self.client.post(path)
        except ProxmoxAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except ProxmoxPermissionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_power_permission",
                translation_placeholders={"name": name},
            ) from err
        except ProxmoxApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="action_failed",
                translation_placeholders={
                    "action": action,
                    "name": name,
                    "error": err.reason or str(err),
                },
            ) from err

        # shutdown/reboot wait for the guest OS; don't block the UI on that
        wait = 15 if action in (ACTION_SHUTDOWN, ACTION_REBOOT) else 45
        exitstatus = await self._wait_task(node, upid, wait) if upid else "OK"
        self._schedule_refreshes(vmid)
        if exitstatus is None:
            self.config_entry.async_create_background_task(
                self.hass,
                self._watch_task(node, upid, action, name, vmid),
                f"{DOMAIN} watch {action} {vmid}",
            )
            return
        if exitstatus != "OK" and not str(exitstatus).startswith("WARNINGS"):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="action_failed",
                translation_placeholders={
                    "action": action,
                    "name": name,
                    "error": str(exitstatus),
                },
            )

    async def _task_status(self, node: str, upid: str) -> dict[str, Any] | None:
        try:
            return await self._get(f"/nodes/{node}/tasks/{upid}/status")
        except ProxmoxAuthError:
            raise
        except ProxmoxApiError as err:
            _LOGGER.debug("task status %s failed: %s", upid, err)
            return None

    async def _wait_task(
        self, node: str, upid: str, timeout: float, poll: float | None = None
    ) -> str | None:
        """Exit status once the task stops, or None if still running/unknown."""
        deadline = time.monotonic() + timeout
        misses = 0
        while True:
            status = await self._task_status(node, upid)
            if status and status.get("status") == "stopped":
                return status.get("exitstatus") or "unknown"
            misses = misses + 1 if status is None else 0
            if misses >= 5 or time.monotonic() >= deadline:
                return None
            await asyncio.sleep(poll or self._task_poll)

    async def _watch_task(
        self, node: str, upid: str, action: str, name: str, vmid: int
    ) -> None:
        """Follow a long shutdown/reboot and tell the user if it fails."""
        exitstatus = await self._wait_task(node, upid, 900, poll=5 * self._task_poll)
        self._schedule_refreshes(vmid)
        if (
            exitstatus is None
            or exitstatus == "OK"
            or exitstatus.startswith("WARNINGS")
        ):
            return
        _LOGGER.warning("%s of %s failed: %s", action, name, exitstatus)
        persistent_notification.async_create(
            self.hass,
            f"{action.capitalize()} of {name} failed: {exitstatus}",
            title="Proxmox",
            notification_id=f"{DOMAIN}_{upid}",
        )

    @callback
    def _schedule_refreshes(self, vmid: int | None = None) -> None:
        """Refresh now and again shortly after, while the guest changes state.

        The later refreshes also re-read the guest's IP / OS info, since a
        freshly started guest takes a while to bring its agent and network up.
        """
        self.hass.async_create_task(self.async_request_refresh())
        for delay, info in ((5, False), (20, True), (60, True)):

            @callback
            def _later(_now: Any, info: bool = info) -> None:
                if info and vmid is not None:
                    self._info_due.add(vmid)
                self.hass.async_create_task(self.async_request_refresh())

            self.config_entry.async_on_unload(
                async_call_later(self.hass, delay, _later)
            )

    async def _fetch_backups(
        self, online: list[str], guests: dict[int, dict[str, Any]]
    ) -> None:
        if not self.features.allowed(FEATURE_BACKUP_TASKS):
            return
        since = int(time.time() - int(self.options[CONF_BACKUP_LOOKBACK_DAYS]) * 86400)

        async def node_tasks(node: str) -> list[dict[str, Any]]:
            tasks = await self._optional(
                FEATURE_BACKUP_TASKS,
                self._get(
                    f"/nodes/{node}/tasks",
                    {
                        "typefilter": "vzdump",
                        "since": since,
                        "limit": 1000,
                        "source": "all",
                    },
                ),
            )
            return [dict(t, node=t.get("node") or node) for t in tasks or []]

        task_lists = await asyncio.gather(*(node_tasks(n) for n in online))
        tasks = [t for lst in task_lists for t in lst]
        if not self.features.allowed(FEATURE_BACKUP_TASKS):
            return

        async def parse(
            task: dict[str, Any],
        ) -> tuple[dict[str, Any], VzdumpTaskResult] | None:
            upid = task.get("upid")
            if not upid:
                return None
            finished = bool(task.get("endtime"))
            if finished and upid in self._task_cache:
                return self._task_cache[upid]
            try:
                log = await self._get(
                    f"/nodes/{task['node']}/tasks/{upid}/log",
                    {"start": 0, "limit": TASK_LOG_MAX_LINES},
                )
            except ProxmoxAuthError:
                raise
            except ProxmoxApiError as err:
                _LOGGER.debug("cannot read task log %s: %s", upid, err)
                return None
            lines = [entry.get("t", "") for entry in log or []]
            parsed = parse_vzdump_log(lines, task_finished=finished)
            # a single-guest task that died before logging anything useful
            if finished and not parsed.guests and task.get("id"):
                try:
                    vmid = int(task["id"])
                except (TypeError, ValueError):
                    vmid = None
                if vmid is not None and task_state(task.get("status")) == "error":
                    parsed.guests[vmid] = GuestBackupResult(
                        vmid=vmid, status="failed", error=task.get("status")
                    )
            entry = (task, parsed)
            if finished:
                self._task_cache[upid] = entry
            return entry

        parsed_tasks = [
            p for p in await asyncio.gather(*(parse(t) for t in tasks)) if p
        ]
        # forget cached tasks that fell out of the lookback window
        live = {t.get("upid") for t in tasks}
        for upid in list(self._task_cache):
            if upid not in live:
                self._task_cache.pop(upid, None)

        parsed_tasks.sort(key=lambda p: p[0].get("starttime") or 0)
        backups: dict[int, dict[str, Any]] = {}
        node_summary: dict[str, dict[str, Any]] = {
            n: {
                "last_task": None,
                "failed_tasks": [],
                "running": False,
            }
            for n in online
        }
        now = time.time()
        window = 86400  # failed-task window for node summary

        for task, parsed in parsed_tasks:
            node = task["node"]
            state = task_state(task.get("status")) if task.get("endtime") else "running"
            summary = node_summary.setdefault(
                node, {"last_task": None, "failed_tasks": [], "running": False}
            )
            info = {
                "upid": task.get("upid"),
                "start": ts(task.get("starttime")),
                "end": ts(task.get("endtime")),
                "status": task.get("status") or "running",
                "state": state,
                "guests": sorted(parsed.guests),
                "errors": parsed.job_errors[:5],
            }
            summary["last_task"] = info
            if state == "running":
                summary["running"] = True
            if state == "error" and (task.get("endtime") or 0) >= now - window:
                summary["failed_tasks"].append(info)

            when = ts(task.get("endtime")) or dt_util.utcnow()
            for vmid, res in parsed.guests.items():
                prev = backups.get(vmid, {})
                entry = {
                    "last_status": res.status,
                    "last_time": when
                    if res.status != "running"
                    else prev.get("last_time"),
                    "last_error": res.error if res.status == "failed" else None,
                    "last_warnings": res.warnings[:5],
                    "last_duration": res.duration,
                    "last_size": res.size,
                    "last_target": res.target,
                    "last_node": node,
                    "last_upid": task.get("upid"),
                    "last_success": prev.get("last_success"),
                }
                if res.status == "running":
                    # keep the previous completed result visible
                    entry["previous_status"] = prev.get("last_status")
                    entry["last_error"] = prev.get("last_error")
                if res.status in ("ok", "warning"):
                    entry["last_success"] = when
                backups[vmid] = entry

        self._backups = backups
        self._backup_tasks = node_summary

    # -- merge --------------------------------------------------------------

    def _merge(
        self, nodes: dict[str, dict[str, Any]], guests: dict[int, dict[str, Any]]
    ) -> None:
        stale_after = timedelta(hours=int(self.options[CONF_BACKUP_STALE_HOURS]))
        flag_unscheduled = bool(self.options[CONF_FLAG_UNSCHEDULED])
        now = dt_util.utcnow()
        backups_known = self.features.allowed(FEATURE_BACKUP_TASKS) and (
            self._last_slow is not None
        )

        for name, node in nodes.items():
            if name in self._updates:
                node["updates"] = self._updates[name]
            else:
                node["updates"] = None
            node["updates_available"] = self.features.allowed(FEATURE_UPDATES)

        for vmid, guest in guests.items():
            if vmid in self._pressure and guest["running"]:
                p = self._pressure[vmid]
                guest["pressure_io_some"] = p.get("pressureiosome")
                guest["pressure_io_full"] = p.get("pressureiofull")
                guest["pressure_cpu_some"] = p.get("pressurecpusome")
                guest["pressure_mem_some"] = p.get("pressurememorysome")
                guest["pressure_mem_full"] = p.get("pressurememoryfull")
            if guest["type"] == "qemu":
                qmp = self._qmpstatus.get(vmid)
                if guest["running"] and qmp and qmp not in ("running",):
                    guest["status"] = qmp  # paused, suspended, prelaunch ...
                guest["agent"] = self._agent_enabled.get(vmid)
                fs = self._fsinfo.get(vmid)
                if guest["running"] and fs:
                    guest["disk_used"] = fs["used"]
                    guest["disk_total"] = fs["total"]
                    guest["disk_source"] = "guest-agent"
                    guest["filesystems"] = fs["filesystems"]

            info = self._guest_info.get(vmid, {})
            guest["onboot"] = info.get("onboot")
            guest["os"] = info.get("os")
            guest["ostype"] = info.get("ostype")
            guest["kernel"] = info.get("kernel")
            guest["hostname"] = info.get("hostname")
            guest["agent_running"] = (
                info.get("agent_running") if guest["running"] else None
            )
            running_info = guest["running"]
            guest["primary_ip"] = info.get("primary_ip") if running_info else None
            guest["ip_addresses"] = info.get("ip_addresses") if running_info else None
            guest["mac_addresses"] = info.get("mac_addresses") if running_info else None
            extra = self._guest_extra.get(vmid, {})
            guest["swap_used"] = extra.get("swap_used") if running_info else None
            guest["swap_total"] = extra.get("swap_total")
            guest["can_power"] = self._can_power.get(vmid)

            # backup state
            backup = self._backups.get(vmid)
            in_job = None
            if self._not_backed_up is not None:
                in_job = vmid not in self._not_backed_up
            guest["backup_scheduled"] = in_job
            guest["backup"] = backup
            reasons: list[str] = []
            if backups_known:
                if backup and backup["last_status"] == "failed":
                    reasons.append(f"last backup failed: {backup['last_error']}")
                elif (
                    backup
                    and backup["last_status"] == "running"
                    and backup.get("previous_status") == "failed"
                ):
                    reasons.append(f"previous backup failed: {backup['last_error']}")
                if in_job is False and flag_unscheduled:
                    reasons.append("not included in any backup job")
                if in_job is not False:
                    last_ok = backup.get("last_success") if backup else None
                    if last_ok is None:
                        reasons.append(
                            "no successful backup within the lookback window"
                        )
                    elif now - last_ok > stale_after:
                        hours = int((now - last_ok).total_seconds() // 3600)
                        reasons.append(f"last successful backup {hours} h ago")
                guest["backup_problem"] = bool(reasons)
            else:
                guest["backup_problem"] = None
            guest["backup_problem_reasons"] = reasons


def summarize_fsinfo(data: Any) -> dict[str, Any] | None:
    """Aggregate QEMU guest agent get-fsinfo output."""
    if isinstance(data, dict):
        data = data.get("result", data)
    if not isinstance(data, list):
        return None
    seen: set[str] = set()
    filesystems = []
    used_total = 0
    size_total = 0
    for fs in data:
        if not isinstance(fs, dict):
            continue
        total = fs.get("total-bytes")
        used = fs.get("used-bytes")
        fstype = str(fs.get("type", "")).lower()
        if not total or used is None or fstype in IGNORED_FS_TYPES:
            continue
        ident = fs.get("name") or fs.get("mountpoint")
        # btrfs/bind mounts expose the same device several times
        key = f"{ident}|{total}"
        if key in seen:
            continue
        seen.add(key)
        used_total += used
        size_total += total
        filesystems.append(
            {
                "mountpoint": fs.get("mountpoint"),
                "type": fs.get("type"),
                "used_percent": pct(used, total),
                "used_gib": round(used / 2**30, 2),
                "total_gib": round(total / 2**30, 2),
            }
        )
    if not filesystems:
        return None
    filesystems.sort(key=lambda f: f["used_percent"] or 0, reverse=True)
    return {"used": used_total, "total": size_total, "filesystems": filesystems}


# ---------------------------------------------------------------------------
# Proxmox Backup Server
# ---------------------------------------------------------------------------


@dataclass
class PbsData:
    """Snapshot of a Proxmox Backup Server."""

    version: str | None = None
    node: dict[str, Any] = field(default_factory=dict)
    updates: list[dict[str, Any]] | None = None
    datastores: dict[str, dict[str, Any]] = field(default_factory=dict)
    failed_tasks: list[dict[str, Any]] | None = None


class PbsCoordinator(_BaseCoordinator[PbsData]):
    """Polls a Proxmox Backup Server."""

    kind = KIND_PBS

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: ProxmoxClient
    ) -> None:
        super().__init__(hass, entry, client)
        self._version: str | None = None
        self._updates: list[dict[str, Any]] | None = None
        self._failed_tasks: list[dict[str, Any]] | None = None
        self._store_slow: dict[str, dict[str, Any]] = {}
        self._jobs: dict[str, list[dict[str, Any]]] = {}

    async def _fetch(self) -> PbsData:
        status, usage = await asyncio.gather(
            self._get("/nodes/localhost/status"),
            self._get("/status/datastore-usage"),
        )
        node = self._node(status or {})

        datastores: dict[str, dict[str, Any]] = {}
        for item in usage or []:
            store = item.get("store")
            if not store:
                continue
            datastores[store] = self._datastore(item)

        if self._slow_due():
            await self._slow_update(list(datastores))

        warn = float(self.options[CONF_USAGE_WARN_PERCENT])
        for store, ds in datastores.items():
            ds.update(self._store_slow.get(store, {}))
            jobs = self._jobs.get(store, [])
            ds["jobs"] = jobs
            ds["failed_jobs"] = [j for j in jobs if j["state"] == "error"]
            reasons: list[str] = []
            if ds.get("error"):
                reasons.append(f"datastore error: {ds['error']}")
            if ds.get("usage") is not None and ds["usage"] >= warn:
                reasons.append(f"usage {ds['usage']} % >= {warn:g} %")
            for job in ds["failed_jobs"]:
                reasons.append(f"{job['kind']} job {job['id']} failed: {job['status']}")
            task_errors = [
                t for t in ds.get("task_errors") or [] if t["state"] == "error"
            ]
            if task_errors:
                reasons.append(f"{len(task_errors)} failed task(s) in window")
            if ds.get("failed_verifications"):
                reasons.append(
                    f"{len(ds['failed_verifications'])} snapshot(s) failed verification"
                )
            ds["problem_reasons"] = reasons
            ds["problem"] = bool(reasons)

        return PbsData(
            version=self._version,
            node=node,
            updates=self._updates,
            datastores=datastores,
            failed_tasks=self._failed_tasks,
        )

    @staticmethod
    def _node(status: dict[str, Any]) -> dict[str, Any]:
        mem = status.get("memory") or {}
        swap = status.get("swap") or {}
        root = status.get("root") or {}
        cpu = status.get("cpu")
        wait = status.get("wait")
        load = status.get("loadavg")
        return {
            "cpu": round(cpu * 100, 1) if cpu is not None else None,
            "io_wait": round(wait * 100, 2) if wait is not None else None,
            "loadavg": [float(x) for x in load] if load else None,
            "mem_used": mem.get("used"),
            "mem_total": mem.get("total"),
            "swap_used": swap.get("used"),
            "swap_total": swap.get("total"),
            "rootfs_used": root.get("used"),
            "rootfs_total": root.get("total"),
            "uptime": status.get("uptime"),
            "kversion": status.get("kversion"),
            "cpu_model": (status.get("cpuinfo") or {}).get("model"),
        }

    @staticmethod
    def _datastore(item: dict[str, Any]) -> dict[str, Any]:
        total = item.get("total")
        used = item.get("used")
        full = item.get("estimated-full-date")
        estimated_full = None
        if isinstance(full, (int, float)) and full > time.time():
            estimated_full = ts(full)
        gc = item.get("gc-status") or {}
        dedup = None
        if gc.get("disk-bytes"):
            dedup = round(gc.get("index-data-bytes", 0) / gc["disk-bytes"], 2)
        return {
            "store": item["store"],
            "total": total,
            "used": used,
            "avail": item.get("avail"),
            "usage": pct(used, total),
            "estimated_full": estimated_full,
            "error": item.get("error"),
            "mount_status": item.get("mount-status"),
            "dedup_factor": dedup,
            "gc_pending_bytes": gc.get("pending-bytes"),
            "gc_removed_bytes": gc.get("removed-bytes"),
        }

    async def _slow_update(self, stores: list[str]) -> None:
        window = int(self.options[CONF_ERROR_WINDOW_HOURS]) * 3600
        since = int(time.time() - window)

        async def version() -> None:
            try:
                data = await self._get("/version")
            except ProxmoxAuthError:
                raise
            except ProxmoxApiError:
                return
            if data:
                self._version = (
                    f"{data.get('version')}-{data.get('release')}"
                    if data.get("release")
                    else data.get("version")
                )

        async def updates() -> None:
            if not self.features.allowed(FEATURE_UPDATES):
                return
            pkgs = await self._optional(
                FEATURE_UPDATES, self._get("/nodes/localhost/apt/update")
            )
            if pkgs is not None:
                self._updates = pkgs

        async def failed_tasks() -> None:
            if not self.features.allowed(FEATURE_TASKS):
                return
            tasks = await self._optional(
                FEATURE_TASKS,
                self._get(
                    "/nodes/localhost/tasks",
                    {"errors": True, "since": since, "limit": 0},
                ),
            )
            if tasks is not None:
                self._failed_tasks = [_pbs_task(t) for t in tasks]

        async def store_tasks(store: str) -> list[dict[str, Any]] | None:
            if not self.features.allowed(FEATURE_TASKS):
                return None
            tasks = await self._optional(
                FEATURE_TASKS,
                self._get(
                    "/nodes/localhost/tasks",
                    {"errors": True, "since": since, "limit": 0, "store": store},
                ),
            )
            return None if tasks is None else [_pbs_task(t) for t in tasks]

        async def store_snapshots(store: str) -> dict[str, Any] | None:
            if not self.features.allowed(FEATURE_SNAPSHOTS):
                return None
            namespaces = await self._optional(
                FEATURE_SNAPSHOTS,
                self._get(f"/admin/datastore/{store}/namespace", {"max-depth": 7}),
            )
            if namespaces is None:
                return None
            ns_list = sorted({n.get("ns", "") for n in namespaces} | {""})
            snaps: list[dict[str, Any]] = []
            for ns in ns_list:
                params = {"ns": ns} if ns else None
                part = await self._optional(
                    FEATURE_SNAPSHOTS,
                    self._get(f"/admin/datastore/{store}/snapshots", params),
                )
                for snap in part or []:
                    snap = dict(snap)
                    snap["_ns"] = ns
                    snaps.append(snap)
            return summarize_snapshots(snaps)

        async def jobs() -> None:
            if not self.features.allowed(FEATURE_JOBS):
                return
            results = await asyncio.gather(
                *(
                    self._optional(FEATURE_JOBS, self._get(f"/admin/{kind}"))
                    for kind in ("gc", "verify", "sync", "prune")
                )
            )
            by_store: dict[str, list[dict[str, Any]]] = {}
            for kind, items in zip(
                ("gc", "verify", "sync", "prune"), results, strict=True
            ):
                for item in items or []:
                    store = item.get("store")
                    if not store:
                        continue
                    status = item.get("last-run-state")
                    by_store.setdefault(store, []).append(
                        {
                            "kind": kind,
                            "id": item.get("id") or store,
                            "status": status,
                            "state": task_state(status) if status else "never",
                            "last_run": ts(item.get("last-run-endtime")),
                            "next_run": ts(item.get("next-run")),
                        }
                    )
            self._jobs = by_store

        per_store_tasks = asyncio.gather(*(store_tasks(s) for s in stores))
        per_store_snaps = asyncio.gather(*(store_snapshots(s) for s in stores))
        _, _, _, _, tasks_res, snaps_res = await asyncio.gather(
            version(),
            updates(),
            failed_tasks(),
            jobs(),
            per_store_tasks,
            per_store_snaps,
        )
        for store, tasks, snaps in zip(stores, tasks_res, snaps_res, strict=True):
            slow = self._store_slow.setdefault(store, {})
            if tasks is not None:
                slow["task_errors"] = tasks
            if snaps is not None:
                slow.update(snaps)
        for store in list(self._store_slow):
            if store not in stores:
                self._store_slow.pop(store, None)


def _pbs_task(task: dict[str, Any]) -> dict[str, Any]:
    status = task.get("status")
    return {
        "type": task.get("worker_type"),
        "id": task.get("worker_id"),
        "status": status,
        "state": task_state(status) if task.get("endtime") else "running",
        "start": ts(task.get("starttime")),
        "end": ts(task.get("endtime")),
        "user": task.get("user"),
        "upid": task.get("upid"),
    }


def summarize_snapshots(snaps: list[dict[str, Any]]) -> dict[str, Any]:
    """Count snapshots / groups and collect verification failures."""
    groups: dict[tuple[str, str, str], float] = {}
    failed: list[str] = []
    unverified = 0
    newest = 0.0
    for snap in snaps:
        btype = snap.get("backup-type", "?")
        bid = str(snap.get("backup-id", "?"))
        ns = snap.get("_ns", "")
        btime = float(snap.get("backup-time") or 0)
        key = (ns, btype, bid)
        groups[key] = max(groups.get(key, 0.0), btime)
        newest = max(newest, btime)
        verification = snap.get("verification") or {}
        state = verification.get("state")
        if state == "failed":
            when = dt_util.utc_from_timestamp(btime).isoformat() if btime else "?"
            prefix = f"{ns}/" if ns else ""
            failed.append(f"{prefix}{btype}/{bid}/{when}")
        elif state is None:
            unverified += 1
    return {
        "snapshots": len(snaps),
        "groups": len(groups),
        "last_backup": ts(newest) if newest else None,
        "failed_verifications": failed,
        "unverified": unverified,
        "group_last_backup": {
            f"{ns + '/' if ns else ''}{t}/{i}": ts(v)
            for (ns, t, i), v in groups.items()
        },
    }


type ProxmoxCoordinator = PveCoordinator | PbsCoordinator
