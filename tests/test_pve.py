"""End-to-end test of the PVE side with a mocked API."""

from __future__ import annotations

import time

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.proxmox_monitor.const import (
    CONF_KIND,
    CONF_TOKEN_ID,
    CONF_TOKEN_SECRET,
    DOMAIN,
)
from tests.test_vzdump import LOG

BASE = "https://pve.local:8006/api2/json"
NOW = int(time.time())
UPID_OK = f"UPID:pve1:0000A1B2:01234567:{NOW - 86400 * 2:08X}:vzdump::root@pam:"
UPID_BAD = f"UPID:pve1:0000A1B3:01234568:{NOW - 3600:08X}:vzdump::root@pam:"

RESOURCES = [
    {
        "type": "node",
        "node": "pve1",
        "id": "node/pve1",
        "status": "online",
        "cpu": 0.12,
        "maxcpu": 16,
        "mem": 8 * 2**30,
        "maxmem": 64 * 2**30,
        "disk": 10 * 2**30,
        "maxdisk": 100 * 2**30,
        "uptime": 86400,
    },
    {"type": "node", "node": "pve2", "id": "node/pve2", "status": "offline"},
    {
        "type": "qemu",
        "vmid": 100,
        "name": "haos",
        "node": "pve1",
        "status": "running",
        "cpu": 0.05,
        "maxcpu": 4,
        "mem": 3 * 2**30,
        "maxmem": 8 * 2**30,
        "disk": 0,
        "maxdisk": 32 * 2**30,
        "diskread": 1000,
        "diskwrite": 2000,
        "netin": 10,
        "netout": 20,
        "uptime": 3600,
        "tags": "prod;ha",
    },
    {
        "type": "lxc",
        "vmid": 101,
        "name": "adguard",
        "node": "pve1",
        "status": "running",
        "cpu": 0.01,
        "maxcpu": 1,
        "mem": 2**28,
        "maxmem": 2**30,
        "disk": 2 * 2**30,
        "maxdisk": 8 * 2**30,
        "diskread": 0,
        "diskwrite": 0,
        "netin": 0,
        "netout": 0,
        "uptime": 100,
    },
    {
        "type": "qemu",
        "vmid": 102,
        "name": "win11",
        "node": "pve1",
        "status": "stopped",
        "maxcpu": 8,
        "maxmem": 16 * 2**30,
        "maxdisk": 128 * 2**30,
    },
    {
        "type": "lxc",
        "vmid": 103,
        "name": "casaos",
        "node": "pve1",
        "status": "running",
        "cpu": 0.2,
        "maxcpu": 2,
        "mem": 2**30,
        "maxmem": 4 * 2**30,
        "disk": 7 * 2**30,
        "maxdisk": 8 * 2**30,
    },
    {
        "type": "qemu",
        "vmid": 9000,
        "name": "tmpl",
        "node": "pve1",
        "status": "stopped",
        "template": 1,
    },
    {
        "type": "storage",
        "storage": "local-lvm",
        "node": "pve1",
        "id": "storage/pve1/local-lvm",
        "status": "available",
        "disk": 50 * 2**30,
        "maxdisk": 200 * 2**30,
        "content": "images,rootdir",
        "plugintype": "lvmthin",
        "shared": 0,
    },
    {
        "type": "storage",
        "storage": "pbs",
        "node": "pve1",
        "id": "storage/pve1/pbs",
        "status": "available",
        "disk": 1 * 2**40,
        "maxdisk": 4 * 2**40,
        "content": "backup",
        "plugintype": "pbs",
        "shared": 1,
    },
    {
        "type": "storage",
        "storage": "pbs",
        "node": "pve2",
        "id": "storage/pve2/pbs",
        "status": "unknown",
        "content": "backup",
        "plugintype": "pbs",
        "shared": 1,
    },
]

NODE_STATUS = {
    "cpu": 0.125,
    "wait": 0.0312,
    "loadavg": ["1.50", "1.20", "0.90"],
    "memory": {"total": 64 * 2**30, "used": 16 * 2**30, "free": 48 * 2**30},
    "swap": {"total": 8 * 2**30, "used": 0, "free": 8 * 2**30},
    "rootfs": {"total": 100 * 2**30, "used": 25 * 2**30, "avail": 75 * 2**30},
    "uptime": 90000,
    "pveversion": "pve-manager/9.0.10/deadbeef",
    "kversion": "Linux 6.14.11-2-pve",
    "cpuinfo": {"model": "12th Gen Intel(R) Core(TM) i5-12600H"},
}

FSINFO = {
    "result": [
        {
            "name": "sda2",
            "mountpoint": "/",
            "type": "ext4",
            "total-bytes": 30 * 2**30,
            "used-bytes": 12 * 2**30,
            "disk": [],
        },
        {
            "name": "sda1",
            "mountpoint": "/boot/efi",
            "type": "vfat",
            "total-bytes": 2**29,
            "used-bytes": 2**25,
            "disk": [],
        },
        {
            "name": "loop0",
            "mountpoint": "/snap/x",
            "type": "squashfs",
            "total-bytes": 2**27,
            "used-bytes": 2**27,
        },
    ]
}

OK_LOG = [
    "INFO: Starting Backup of VM 100 (qemu)",
    "INFO: Finished Backup of VM 100 (00:01:00)",
    "INFO: Starting Backup of VM 101 (lxc)",
    "INFO: Finished Backup of VM 101 (00:00:20)",
    "INFO: Starting Backup of VM 102 (qemu)",
    "INFO: Finished Backup of VM 102 (00:03:00)",
    "INFO: Backup job finished successfully",
    "TASK OK",
]


def _log(lines):
    return {"data": [{"n": i + 1, "t": t} for i, t in enumerate(lines)]}


def register(aioclient_mock, *, updates_forbidden=True):
    aioclient_mock.get(f"{BASE}/version", json={"data": {"version": "9.0.10"}})
    aioclient_mock.get(f"{BASE}/cluster/resources", json={"data": RESOURCES})
    aioclient_mock.get(
        f"{BASE}/cluster/status",
        json={
            "data": [
                {"type": "cluster", "name": "homelab"},
                {"type": "node", "name": "pve1"},
            ]
        },
    )
    aioclient_mock.get(f"{BASE}/nodes/pve1/status", json={"data": NODE_STATUS})
    for vmid, typ, extra in (
        (100, "qemu", {"agent": 1, "qmpstatus": "running"}),
        (101, "lxc", {}),
        (103, "lxc", {}),
    ):
        aioclient_mock.get(
            f"{BASE}/nodes/pve1/{typ}/{vmid}/status/current",
            json={
                "data": {
                    "status": "running",
                    "pressureiosome": 1.25,
                    "pressureiofull": 0.5,
                    "pressurecpusome": 3.0,
                    "pressurecpufull": 0.0,
                    "pressurememorysome": 0.0,
                    "pressurememoryfull": 0.0,
                    **extra,
                }
            },
        )
    aioclient_mock.get(
        f"{BASE}/nodes/pve1/qemu/100/agent/get-fsinfo", json={"data": FSINFO}
    )
    if updates_forbidden:
        aioclient_mock.get(f"{BASE}/nodes/pve1/apt/update", status=403)
    else:
        aioclient_mock.get(
            f"{BASE}/nodes/pve1/apt/update",
            json={
                "data": [
                    {
                        "Package": "pve-manager",
                        "OldVersion": "9.0.10",
                        "Version": "9.0.11",
                    }
                ]
            },
        )
    aioclient_mock.get(
        f"{BASE}/cluster/backup-info/not-backed-up",
        json={"data": [{"vmid": 103, "name": "casaos", "type": "lxc"}]},
    )
    aioclient_mock.get(
        f"{BASE}/nodes/pve1/tasks?typefilter=vzdump",
        json={
            "data": [
                {
                    "upid": UPID_BAD,
                    "node": "pve1",
                    "type": "vzdump",
                    "id": "",
                    "user": "root@pam",
                    "starttime": NOW - 3600,
                    "endtime": NOW - 2000,
                    "status": "job errors",
                },
                {
                    "upid": UPID_OK,
                    "node": "pve1",
                    "type": "vzdump",
                    "id": "",
                    "user": "root@pam",
                    "starttime": NOW - 86400 * 2,
                    "endtime": NOW - 86400 * 2 + 300,
                    "status": "OK",
                },
            ]
        },
    )
    aioclient_mock.get(f"{BASE}/nodes/pve1/tasks/{UPID_BAD}/log", json=_log(LOG))
    aioclient_mock.get(f"{BASE}/nodes/pve1/tasks/{UPID_OK}/log", json=_log(OK_LOG))
    register_guest_info(aioclient_mock)


AGENT_OSINFO = {
    "result": {
        "id": "debian",
        "pretty-name": "Debian GNU/Linux 12 (bookworm)",
        "kernel-release": "6.1.0-28-amd64",
    }
}
AGENT_NETWORK = {
    "result": [
        {
            "name": "lo",
            "hardware-address": "00:00:00:00:00:00",
            "ip-addresses": [
                {"ip-address": "127.0.0.1", "ip-address-type": "ipv4", "prefix": 8}
            ],
        },
        {
            "name": "docker0",
            "hardware-address": "02:42:ac:11:00:01",
            "ip-addresses": [
                {"ip-address": "172.17.0.1", "ip-address-type": "ipv4", "prefix": 16}
            ],
        },
        {
            "name": "eth0",
            "hardware-address": "bc:24:11:aa:bb:cc",
            "ip-addresses": [
                {
                    "ip-address": "fe80::be24:11ff:feaa:bbcc",
                    "ip-address-type": "ipv6",
                    "prefix": 64,
                },
                {"ip-address": "192.168.1.50", "ip-address-type": "ipv4", "prefix": 24},
            ],
        },
    ]
}


def register_guest_info(aioclient_mock, *, power=(100, 101, 102)):
    """Mock config, agent/LXC network info and permissions for the guests."""
    configs = {
        ("qemu", 100): {"onboot": 1, "ostype": "l26", "agent": "1"},
        ("lxc", 101): {"onboot": 1, "ostype": "debian", "hostname": "adguard"},
        ("qemu", 102): {"ostype": "win11"},
        ("lxc", 103): {"onboot": 0, "ostype": "ubuntu", "hostname": "casaos"},
    }
    for (typ, vmid), cfg in configs.items():
        aioclient_mock.get(f"{BASE}/nodes/pve1/{typ}/{vmid}/config", json={"data": cfg})
    aioclient_mock.get(
        f"{BASE}/nodes/pve1/qemu/100/agent/get-osinfo", json={"data": AGENT_OSINFO}
    )
    aioclient_mock.get(
        f"{BASE}/nodes/pve1/qemu/100/agent/network-get-interfaces",
        json={"data": AGENT_NETWORK},
    )
    aioclient_mock.get(
        f"{BASE}/nodes/pve1/lxc/101/interfaces",
        json={
            "data": [
                {"name": "lo", "hwaddr": "00:00:00:00:00:00", "inet": "127.0.0.1/8"},
                {
                    "name": "eth0",
                    "hwaddr": "bc:24:11:00:00:65",
                    "inet": "192.168.1.53/24",
                    "inet6": "fd00::53/64",
                },
            ]
        },
    )
    aioclient_mock.get(f"{BASE}/nodes/pve1/lxc/103/interfaces", json={"data": []})
    for vmid in (100, 101, 102, 103):
        privs = {"VM.Audit": 1, **({"VM.PowerMgmt": 1} if vmid in power else {})}
        aioclient_mock.get(
            f"{BASE}/access/permissions?path=/vms/{vmid}",
            json={"data": {f"/vms/{vmid}": privs}},
        )


async def test_pve_setup(hass: HomeAssistant, aioclient_mock) -> None:
    register(aioclient_mock)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Proxmox VE homelab",
        data={
            CONF_KIND: "pve",
            "host": "pve.local",
            "port": 8006,
            "verify_ssl": False,
            CONF_TOKEN_ID: "hass@pve!ha",
            CONF_TOKEN_SECRET: "secret",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    # auth header format
    _, _, _, headers = aioclient_mock.mock_calls[0]
    assert headers["Authorization"] == "PVEAPIToken=hass@pve!ha=secret"

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    def state(platform, unique_suffix):
        uid = f"{entry.entry_id}_{unique_suffix}"
        entity_id = ent_reg.async_get_entity_id(platform, DOMAIN, uid)
        assert entity_id, f"missing {platform} {uid}"
        return hass.states.get(entity_id)

    # devices: cluster, 2 nodes, 4 guests (template skipped)
    devices = dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
    names = sorted(d.name for d in devices)
    assert names == sorted(
        ["Proxmox VE homelab", "pve1", "pve2", "haos", "adguard", "win11", "casaos"]
    ), names

    # node metrics
    assert state("sensor", "node_pve1_cpu_usage").state == "12.5"
    assert state("sensor", "node_pve1_io_wait").state == "3.12"
    assert state("sensor", "node_pve1_memory_usage").state == "25.0"
    assert state("sensor", "node_pve1_root_disk_usage").state == "25.0"
    assert state("sensor", "node_pve1_load_1m").state == "1.5"
    assert state("binary_sensor", "node_pve1_online").state == "on"
    assert state("binary_sensor", "node_pve2_online").state == "off"
    # updates forbidden -> unavailable, not a crash
    assert state("sensor", "node_pve1_updates").state == "unavailable"
    assert state("binary_sensor", "node_pve1_updates_available").state == "unavailable"

    # guests
    assert state("sensor", "guest_100_cpu_usage").state == "5.0"
    assert state("sensor", "guest_100_memory_usage").state == "37.5"
    disk = state("sensor", "guest_100_disk_usage")
    assert disk.state == "39.4", (
        disk
    )  # (12 GiB + 32 MiB) / (30 GiB + 512 MiB), squashfs ignored
    assert disk.attributes["source"] == "guest-agent"
    assert disk.attributes["fullest_mountpoint"] == "/"
    assert state("sensor", "guest_101_disk_usage").state == "25.0"
    assert state("sensor", "guest_102_disk_usage").state == "unknown"
    assert state("sensor", "guest_100_io_pressure").state == "1.25"
    assert state("sensor", "guest_102_io_pressure").state == "0.0"
    assert state("binary_sensor", "guest_100_running").state == "on"
    assert state("binary_sensor", "guest_102_running").state == "off"
    assert state("sensor", "guest_100_status").state == "running"

    # backups: newest task is the failed one
    assert state("sensor", "guest_100_backup_status").state == "ok"
    assert state("sensor", "guest_101_backup_status").state == "warning"
    st102 = state("sensor", "guest_102_backup_status")
    assert st102.state == "failed"
    assert "got timeout" in st102.attributes["error"]
    assert state("binary_sensor", "guest_102_backup_problem").state == "on"
    assert state("binary_sensor", "guest_100_backup_problem").state == "off"
    # 103 is not in any job (and failed in the log)
    p103 = state("binary_sensor", "guest_103_backup_problem")
    assert p103.state == "on"
    assert any("not included" in r for r in p103.attributes["reasons"])
    last102 = state("sensor", "guest_102_last_backup")
    assert last102.state not in ("unknown", "unavailable")  # from the older OK task

    # cluster-level
    assert state("sensor", "cluster_guests_running").state == "3"
    assert state("sensor", "cluster_nodes_online").state == "1"
    assert state("sensor", "cluster_backup_failures").state == "2"
    assert state("binary_sensor", "cluster_backup_problem").state == "on"
    assert state("binary_sensor", "cluster_nodes_offline").state == "on"
    assert state("binary_sensor", "node_pve1_backup_job_failed").state == "on"

    # storage: shared pbs storage attached to cluster device, local on node
    s_pbs = state("sensor", "storage_shared/pbs_usage")
    assert s_pbs.state == "25.0"
    assert s_pbs.attributes["friendly_name"] == "Proxmox VE homelab Storage pbs usage"
    assert state("sensor", "storage_pve1/local-lvm_usage").state == "25.0"

    # diagnostics-friendly unload
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_pve_updates_and_reauth(hass: HomeAssistant, aioclient_mock) -> None:
    register(aioclient_mock, updates_forbidden=False)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Proxmox VE homelab",
        data={
            CONF_KIND: "pve",
            "host": "pve.local",
            "port": 8006,
            "verify_ssl": False,
            CONF_TOKEN_ID: "hass@pve!ha",
            CONF_TOKEN_SECRET: "secret",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ent_reg = er.async_get(hass)
    eid = ent_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_node_pve1_updates"
    )
    st = hass.states.get(eid)
    assert st.state == "1"
    assert st.attributes["packages"] == ["pve-manager: 9.0.10 -> 9.0.11"]

    # token revoked -> reauth flow
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}/cluster/resources", status=401)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)


async def test_pve_rates_second_poll(hass: HomeAssistant, aioclient_mock) -> None:
    register(aioclient_mock)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Proxmox VE homelab",
        data={
            CONF_KIND: "pve",
            "host": "pve.local",
            "port": 8006,
            "verify_ssl": False,
            CONF_TOKEN_ID: "hass@pve!ha",
            CONF_TOKEN_SECRET: "secret",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    # pretend 30 s passed and 30 MB were read
    vmid, (t0, node, counters) = 100, coordinator._counters[100]
    coordinator._counters[vmid] = (t0 - 30, node, counters)
    resources = [dict(r) for r in RESOURCES]
    for r in resources:
        if r.get("vmid") == 100:
            r["diskread"] = r["diskread"] + 30_000_000
    backup = [dict(r) for r in RESOURCES]
    RESOURCES[:] = resources
    try:
        aioclient_mock.clear_requests()
        register(aioclient_mock)
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    finally:
        RESOURCES[:] = backup
    rate = coordinator.data.guests[100]["diskread_rate"]
    assert 900_000 < rate < 1_100_000, rate
    assert coordinator.data.guests[100]["diskwrite_rate"] == 0.0
