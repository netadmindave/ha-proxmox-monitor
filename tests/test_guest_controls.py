"""Per-guest info sensors and power controls."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.proxmox_monitor.const import (
    CONF_KIND,
    CONF_TOKEN_ID,
    CONF_TOKEN_SECRET,
    DOMAIN,
)
from custom_components.proxmox_monitor.coordinator import (
    parse_vmids,
    summarize_interfaces,
)
from tests.test_pve import AGENT_NETWORK, BASE, register

DATA = {
    CONF_KIND: "pve",
    "host": "pve.local",
    "port": 8006,
    "verify_ssl": False,
    CONF_TOKEN_ID: "hass@pve!ha",
    CONF_TOKEN_SECRET: "secret",
}
UPID = "UPID:pve1:00001234:0000ABCD:6780A1B2:qmstart:102:hass@pve!ha:"


async def _setup(hass, aioclient_mock, options=None, power=(100, 101, 102)):
    register(aioclient_mock)
    if power != (100, 101, 102):
        # later mocks don't override earlier ones: rebuild the permission mocks
        aioclient_mock._mocks = [
            m for m in aioclient_mock._mocks if "/access/permissions" not in str(m._url)
        ]
        for vmid in (100, 101, 102, 103):
            privs = {"VM.Audit": 1, **({"VM.PowerMgmt": 1} if vmid in power else {})}
            aioclient_mock.get(
                f"{BASE}/access/permissions?path=/vms/{vmid}",
                json={"data": {f"/vms/{vmid}": privs}},
            )
    entry = MockConfigEntry(
        domain=DOMAIN, title="Proxmox VE homelab", data=DATA, options=options or {}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entry.runtime_data._task_poll = 0.01
    return entry


def _eid(hass, entry, platform, suffix):
    return er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_{suffix}"
    )


def _state(hass, entry, platform, suffix):
    eid = _eid(hass, entry, platform, suffix)
    assert eid, f"missing {platform} {suffix}"
    return hass.states.get(eid)


def test_helpers() -> None:
    assert parse_vmids("100, 105 110;7") == {7, 100, 105, 110}
    assert parse_vmids("") == set()
    with pytest.raises(ValueError):
        parse_vmids("100, abc")
    with pytest.raises(ValueError):
        parse_vmids("0")
    summary = summarize_interfaces(AGENT_NETWORK)
    assert summary["primary_ip"] == "192.168.1.50"  # not docker0, not link-local
    assert "lo" not in summary["ip_addresses"]
    assert summary["mac_addresses"]["eth0"] == "bc:24:11:aa:bb:cc"
    v6only = summarize_interfaces(
        [{"name": "eth0", "inet6": "2001:db8::5/64 fe80::1/64"}]
    )
    assert v6only["primary_ip"] == "2001:db8::5"


async def test_info_and_stats(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)

    ip = _state(hass, entry, "sensor", "guest_100_ip_address")
    assert ip.state == "192.168.1.50"
    assert ip.attributes["addresses"]["docker0"] == ["172.17.0.1"]
    assert _state(hass, entry, "sensor", "guest_101_ip_address").state == "192.168.1.53"
    assert _state(hass, entry, "sensor", "guest_102_ip_address").state == "unknown"

    os_ = _state(hass, entry, "sensor", "guest_100_os")
    assert os_.state == "Debian GNU/Linux 12 (bookworm)"
    assert os_.attributes["kernel"] == "6.1.0-28-amd64"
    assert _state(hass, entry, "sensor", "guest_101_os").state == "Debian"
    assert (
        _state(hass, entry, "sensor", "guest_101_os").attributes["hostname"]
        == "adguard"
    )
    assert _state(hass, entry, "sensor", "guest_102_os").state.startswith("Windows 11")

    assert _state(hass, entry, "sensor", "guest_100_node").state == "pve1"
    assert _state(hass, entry, "sensor", "guest_100_vcpus").state == "4"
    assert float(_state(hass, entry, "sensor", "guest_100_memory_size").state) == 8.0
    assert float(_state(hass, entry, "sensor", "guest_102_disk_size").state) == 128.0
    assert _state(hass, entry, "binary_sensor", "guest_100_start_at_boot").state == "on"
    assert (
        _state(hass, entry, "binary_sensor", "guest_102_start_at_boot").state == "off"
    )
    assert _state(hass, entry, "binary_sensor", "guest_100_guest_agent").state == "on"
    assert _state(hass, entry, "binary_sensor", "guest_102_guest_agent").state == "off"
    assert _eid(hass, entry, "binary_sensor", "guest_101_guest_agent") is None

    # stats now on by default
    assert _state(hass, entry, "sensor", "guest_100_network_in").state not in (
        "unavailable",
        None,
    )
    assert _state(hass, entry, "sensor", "guest_100_memory_used").state != "unavailable"
    assert _state(hass, entry, "sensor", "guest_100_last_boot").state != "unknown"
    received = float(_state(hass, entry, "sensor", "guest_100_network_received").state)
    assert received == pytest.approx(10 / 2**30)  # 10 bytes, shown in GiB
    assert _eid(hass, entry, "sensor", "guest_101_swap_usage") is not None
    assert _eid(hass, entry, "sensor", "guest_100_swap_usage") is None


async def test_controls_off_by_default(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    reg = er.async_get(hass)
    domains = {e.domain for e in er.async_entries_for_config_entry(reg, entry.entry_id)}
    assert "button" not in domains
    assert "switch" not in domains
    # no POSTs and no permission lookups without controls
    assert not [c for c in aioclient_mock.mock_calls if c[0] == "POST"]
    assert not [
        c for c in aioclient_mock.mock_calls if "access/permissions" in str(c[1])
    ]


async def test_buttons_and_permissions(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(
        hass,
        aioclient_mock,
        options={"enable_controls": True, "protected_vmids": "103"},
        power=(100, 102),
    )
    # protected guest: no controls at all
    assert _eid(hass, entry, "button", "guest_103_start") is None
    assert _eid(hass, entry, "switch", "guest_103_power") is None
    # reset/pause/resume only for VMs, disabled by default
    assert _eid(hass, entry, "button", "guest_101_reset") is None
    reset = er.async_get(hass).async_get(_eid(hass, entry, "button", "guest_100_reset"))
    assert reset.disabled_by is not None

    # state-dependent availability
    assert _state(hass, entry, "button", "guest_100_start").state == "unavailable"
    assert _state(hass, entry, "button", "guest_100_shutdown").state != "unavailable"
    assert _state(hass, entry, "button", "guest_102_start").state != "unavailable"
    assert _state(hass, entry, "button", "guest_102_stop").state == "unavailable"
    assert _state(hass, entry, "switch", "guest_100_power").state == "on"
    assert _state(hass, entry, "switch", "guest_102_power").state == "off"

    # token can't power-manage 101: unavailable + repair issue naming it
    assert _state(hass, entry, "button", "guest_101_reboot").state == "unavailable"
    assert _state(hass, entry, "switch", "guest_101_power").state == "unavailable"
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"missing_power_permission_{entry.entry_id}"
    )
    assert issue is not None
    assert "101 adguard" in issue.translation_placeholders["guests"]

    # press Start on the stopped VM
    aioclient_mock.post(f"{BASE}/nodes/pve1/qemu/102/status/start", json={"data": UPID})
    aioclient_mock.get(
        f"{BASE}/nodes/pve1/tasks/{UPID}/status",
        json={"data": {"status": "stopped", "exitstatus": "OK", "upid": UPID}},
    )
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _eid(hass, entry, "button", "guest_102_start")},
        blocking=True,
    )
    posts = [c for c in aioclient_mock.mock_calls if c[0] == "POST"]
    assert len(posts) == 1
    assert str(posts[0][1]).endswith("/nodes/pve1/qemu/102/status/start")
    assert posts[0][3]["Authorization"] == "PVEAPIToken=hass@pve!ha=secret"


async def test_action_failures(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock, options={"enable_controls": True})
    upid = UPID.replace("qmstart:102", "qmreboot:100")
    aioclient_mock.post(
        f"{BASE}/nodes/pve1/qemu/100/status/reboot", json={"data": upid}
    )
    aioclient_mock.get(
        f"{BASE}/nodes/pve1/tasks/{upid}/status",
        json={"data": {"status": "stopped", "exitstatus": "VM quit/powerdown failed"}},
    )
    with pytest.raises(HomeAssistantError, match="powerdown failed"):
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": _eid(hass, entry, "button", "guest_100_reboot")},
            blocking=True,
        )

    # Proxmox refuses the request outright
    aioclient_mock.post(
        f"{BASE}/nodes/pve1/lxc/101/status/shutdown",
        status=500,
        text="CT is locked (backup)",
    )
    with pytest.raises(HomeAssistantError, match="locked"):
        await hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": _eid(hass, entry, "switch", "guest_101_power")},
            blocking=True,
        )
    # optimistic state rolled back
    assert _state(hass, entry, "switch", "guest_101_power").state == "on"

    # 403 -> clear permission message
    aioclient_mock.post(f"{BASE}/nodes/pve1/lxc/103/status/stop", status=403)
    with pytest.raises(HomeAssistantError) as err:
        await entry.runtime_data.async_guest_action(103, "stop")
    assert err.value.translation_key == "no_power_permission"

    # qemu-only action on a container is refused before calling Proxmox
    with pytest.raises(HomeAssistantError):
        await entry.runtime_data.async_guest_action(101, "reset")


async def test_disabling_controls_removes_entities(
    hass: HomeAssistant, aioclient_mock
) -> None:
    entry = await _setup(hass, aioclient_mock, options={"enable_controls": True})
    assert _eid(hass, entry, "button", "guest_100_start") is not None
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "enable_controls": False}
    )
    await hass.async_block_till_done()
    assert _eid(hass, entry, "button", "guest_100_start") is None
    assert _eid(hass, entry, "switch", "guest_100_power") is None
    assert _eid(hass, entry, "sensor", "guest_100_cpu_usage") is not None


async def test_info_refreshed_soon_after_action(
    hass: HomeAssistant, aioclient_mock
) -> None:
    entry = await _setup(hass, aioclient_mock)
    coordinator = entry.runtime_data
    aioclient_mock.mock_calls.clear()
    await coordinator.async_refresh()
    # normal fast cycle: no info calls
    assert not [
        c for c in aioclient_mock.mock_calls if str(c[1]).endswith("/interfaces")
    ]

    coordinator._info_due.add(101)  # what a power action schedules
    await coordinator.async_refresh()
    calls = [str(c[1]) for c in aioclient_mock.mock_calls]
    assert any(u.endswith("/lxc/101/interfaces") for u in calls)
    assert not any(u.endswith("/lxc/103/interfaces") for u in calls)
    assert coordinator.data.guests[101]["primary_ip"] == "192.168.1.53"
    assert coordinator.data.guests[100]["primary_ip"] == "192.168.1.50"  # kept
