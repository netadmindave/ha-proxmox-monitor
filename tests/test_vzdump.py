"""vzdump log parser."""

from custom_components.proxmox_monitor.vzdump import parse_vzdump_log

LOG = """INFO: starting new backup job: vzdump --all 1 --storage pbs --mode snapshot
INFO: Starting Backup of VM 100 (qemu)
INFO: Backup started at 2026-10-09 02:00:02
INFO: status = running
INFO: creating Proxmox Backup Server archive 'vm/100/2026-10-09T06:00:02Z'
INFO: backup is sparse: 12.00 GiB (37%) total zero data
INFO: transferred 32.00 GiB in 95 seconds (344.9 MiB/s)
INFO: Finished Backup of VM 100 (00:01:40)
INFO: Backup finished at 2026-10-09 02:01:42
INFO: Starting Backup of VM 101 (lxc)
INFO: Backup started at 2026-10-09 02:01:42
WARN: some file changed during read
INFO: Finished Backup of VM 101 (00:00:30)
INFO: Starting Backup of VM 102 (qemu)
ERROR: VM 102 qmp command 'backup' failed - got timeout
INFO: aborting backup job
ERROR: Backup of VM 102 failed - VM 102 qmp command 'backup' failed - got timeout
INFO: Failed at 2026-10-09 02:12:00
INFO: Starting Backup of VM 103 (lxc)
INFO: Backup job finished with errors
TASK ERROR: job errors""".splitlines()


def test_parse_finished_task():
    res = parse_vzdump_log(LOG, task_finished=True)
    assert set(res.guests) == {100, 101, 102, 103}
    assert res.guests[100].status == "ok"
    assert res.guests[100].duration == "00:01:40"
    assert res.guests[100].size == "32.00 GiB"
    assert res.guests[100].target == "vm/100/2026-10-09T06:00:02Z"
    assert res.guests[101].status == "warning"
    assert res.guests[101].warnings == ["some file changed during read"]
    assert res.guests[102].status == "failed"
    assert "got timeout" in res.guests[102].error
    assert res.guests[103].status == "failed"  # never finished


def test_parse_running_task():
    res = parse_vzdump_log(LOG[:12], task_finished=False)
    assert res.guests[100].status == "ok"
    assert res.guests[101].status == "running"
