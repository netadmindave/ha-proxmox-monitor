"""End-to-end test of the PBS side with a mocked API."""

from __future__ import annotations

import time

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.proxmox_monitor.const import (
    CONF_KIND,
    CONF_TOKEN_ID,
    CONF_TOKEN_SECRET,
    DOMAIN,
)

BASE = "https://pbs.local:8007/api2/json"
NOW = int(time.time())


def register(aioclient_mock):
    aioclient_mock.get(
        f"{BASE}/version", json={"data": {"version": "4.0", "release": "14"}}
    )
    aioclient_mock.get(
        f"{BASE}/nodes/localhost/status",
        json={
            "data": {
                "cpu": 0.031,
                "wait": 0.0105,
                "loadavg": [0.3, 0.2, 0.1],
                "memory": {"total": 16 * 2**30, "used": 4 * 2**30, "free": 12 * 2**30},
                "swap": {"total": 0, "used": 0, "free": 0},
                "root": {"total": 64 * 2**30, "used": 8 * 2**30, "avail": 56 * 2**30},
                "uptime": 12345,
                "kversion": "Linux 6.14",
                "cpuinfo": {"model": "Xeon"},
            }
        },
    )
    aioclient_mock.get(
        f"{BASE}/status/datastore-usage",
        json={
            "data": [
                {
                    "store": "main",
                    "total": 4 * 2**40,
                    "used": 3.8 * 2**40,
                    "avail": 0.2 * 2**40,
                    "estimated-full-date": NOW + 86400 * 30,
                    "gc-status": {
                        "index-data-bytes": 10 * 2**40,
                        "disk-bytes": 2 * 2**40,
                        "pending-bytes": 2**30,
                        "removed-bytes": 2**31,
                    },
                },
                {
                    "store": "offsite",
                    "total": 8 * 2**40,
                    "used": 1 * 2**40,
                    "avail": 7 * 2**40,
                    "estimated-full-date": 0,
                },
            ]
        },
    )
    aioclient_mock.get(
        f"{BASE}/nodes/localhost/apt/update",
        json={
            "data": [
                {
                    "Package": "proxmox-backup-server",
                    "OldVersion": "4.0.13",
                    "Version": "4.0.14",
                }
            ]
        },
    )
    # store-specific task queries first (mocker matches query subsets in order)
    aioclient_mock.get(
        f"{BASE}/nodes/localhost/tasks?store=main",
        json={
            "data": [
                {
                    "upid": "UPID:pbs:1",
                    "worker_type": "verificationjob",
                    "worker_id": "main:v-1",
                    "starttime": NOW - 7200,
                    "endtime": NOW - 7000,
                    "status": "verification failed - please check the log for details",
                    "user": "root@pam",
                },
            ]
        },
    )
    aioclient_mock.get(f"{BASE}/nodes/localhost/tasks?store=offsite", json={"data": []})
    aioclient_mock.get(
        f"{BASE}/nodes/localhost/tasks",
        json={
            "data": [
                {
                    "upid": "UPID:pbs:1",
                    "worker_type": "verificationjob",
                    "worker_id": "main:v-1",
                    "starttime": NOW - 7200,
                    "endtime": NOW - 7000,
                    "status": "verification failed - please check the log for details",
                    "user": "root@pam",
                },
                {
                    "upid": "UPID:pbs:2",
                    "worker_type": "backup",
                    "worker_id": "offsite:vm/100",
                    "starttime": NOW - 600,
                    "endtime": NOW - 500,
                    "status": "WARNINGS: 1",
                    "user": "hass@pbs",
                },
            ]
        },
    )
    aioclient_mock.get(
        f"{BASE}/admin/datastore/main/namespace",
        json={"data": [{"ns": ""}, {"ns": "pve1"}]},
    )
    aioclient_mock.get(
        f"{BASE}/admin/datastore/offsite/namespace", json={"data": [{"ns": ""}]}
    )
    aioclient_mock.get(
        f"{BASE}/admin/datastore/main/snapshots?ns=pve1",
        json={
            "data": [
                {
                    "backup-type": "vm",
                    "backup-id": "100",
                    "backup-time": NOW - 3600,
                    "verification": {"state": "ok", "upid": "x"},
                    "files": [],
                },
                {
                    "backup-type": "vm",
                    "backup-id": "100",
                    "backup-time": NOW - 90000,
                    "verification": {"state": "failed", "upid": "y"},
                    "files": [],
                },
                {
                    "backup-type": "ct",
                    "backup-id": "101",
                    "backup-time": NOW - 4000,
                    "files": [],
                },
            ]
        },
    )
    aioclient_mock.get(f"{BASE}/admin/datastore/main/snapshots", json={"data": []})
    aioclient_mock.get(
        f"{BASE}/admin/datastore/offsite/snapshots",
        json={
            "data": [
                {
                    "backup-type": "vm",
                    "backup-id": "100",
                    "backup-time": NOW - 500,
                    "verification": {"state": "ok", "upid": "z"},
                    "files": [],
                }
            ]
        },
    )
    aioclient_mock.get(
        f"{BASE}/admin/gc",
        json={
            "data": [
                {
                    "store": "main",
                    "last-run-state": "OK",
                    "last-run-endtime": NOW - 40000,
                    "next-run": NOW + 40000,
                },
                {
                    "store": "offsite",
                    "last-run-state": "TASK ERROR: datastore is locked",
                },
            ]
        },
    )
    aioclient_mock.get(
        f"{BASE}/admin/verify",
        json={
            "data": [
                {
                    "id": "v-1",
                    "store": "main",
                    "last-run-state": "verification failed - please check the log for details",
                }
            ]
        },
    )
    aioclient_mock.get(f"{BASE}/admin/sync", status=403)
    aioclient_mock.get(f"{BASE}/admin/prune", json={"data": []})


async def test_pbs_setup(hass: HomeAssistant, aioclient_mock) -> None:
    register(aioclient_mock)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Proxmox Backup Server pbs.local",
        data={
            CONF_KIND: "pbs",
            "host": "pbs.local",
            "port": 8007,
            "verify_ssl": False,
            CONF_TOKEN_ID: "hass@pbs!ha",
            CONF_TOKEN_SECRET: "secret",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    _, _, _, headers = aioclient_mock.mock_calls[0]
    assert headers["Authorization"] == "PBSAPIToken hass@pbs!ha:secret"

    ent_reg = er.async_get(hass)

    def state(platform, suffix):
        eid = ent_reg.async_get_entity_id(
            platform, DOMAIN, f"{entry.entry_id}_{suffix}"
        )
        assert eid, suffix
        return hass.states.get(eid)

    assert state("sensor", "server_cpu_usage").state == "3.1"
    assert state("sensor", "server_io_wait").state == "1.05"
    assert state("sensor", "server_memory_usage").state == "25.0"
    assert state("sensor", "server_root_disk_usage").state == "12.5"
    assert state("sensor", "server_updates").state == "1"
    assert state("binary_sensor", "server_updates_available").state == "on"
    assert state("sensor", "server_pbs_version").state == "4.0-14"
    failed = state("sensor", "server_failed_tasks")
    assert failed.state == "1"
    assert failed.attributes["warnings"] == 1

    assert state("sensor", "datastore_main_usage").state == "95.0"
    assert state("sensor", "datastore_main_dedup_factor").state == "5.0"
    assert state("sensor", "datastore_main_snapshots").state == "3"
    assert state("sensor", "datastore_main_snapshots").attributes["groups"] == 2
    assert state("sensor", "datastore_main_failed_verifications").state == "1"
    assert state("sensor", "datastore_main_task_errors").state == "1"
    assert state("sensor", "datastore_main_gc_status").state == "ok"
    assert state("sensor", "datastore_main_estimated_full").state not in (
        "unknown",
        "unavailable",
    )
    assert state("sensor", "datastore_offsite_estimated_full").state == "unknown"
    assert state("sensor", "datastore_offsite_gc_status").state == "error"

    main_problem = state("binary_sensor", "datastore_main_problem")
    assert main_problem.state == "on"
    reasons = main_problem.attributes["reasons"]
    assert any("usage" in r for r in reasons)
    assert any("verification" in r for r in reasons)
    assert any("verify job v-1 failed" in r for r in reasons)
    off_problem = state("binary_sensor", "datastore_offsite_problem")
    assert off_problem.state == "on"  # gc failed
    assert state("binary_sensor", "server_backup_problem").state == "on"

    assert await hass.config_entries.async_unload(entry.entry_id)
