"""Parse Proxmox VE vzdump task logs into per-guest backup results.

Reading the backup *archives* on a storage needs Datastore.AllocateSpace and
VM.Backup, so a read-only token sees an empty list. The vzdump task logs are
readable with plain Sys.Audit and contain everything we need:

    INFO: Starting Backup of VM 100 (qemu)
    ...
    INFO: Finished Backup of VM 100 (00:01:23)
    INFO: Starting Backup of VM 101 (lxc)
    ERROR: Backup of VM 101 failed - unable to open file ...
    INFO: Backup job finished with errors
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

RE_START = re.compile(r"Starting Backup of VM (\d+) \((qemu|lxc)\)")
RE_FINISH = re.compile(r"Finished Backup of VM (\d+) \(([\d:]+)\)")
RE_FAIL = re.compile(r"Backup of VM (\d+) failed - (.*)$")
RE_ARCHIVE_SIZE = re.compile(r"archive file size: (.+)$")
RE_PBS_TRANSFER = re.compile(r"transferred (.+?) in \d+ seconds")
RE_TARGET = re.compile(r"creating (?:Proxmox Backup Server )?archive '([^']+)'")
RE_ERROR = re.compile(r"^(?:ERROR|err): (.*)$")
RE_WARN = re.compile(r"^(?:WARN|WARNING|warn): (.*)$")


@dataclass
class GuestBackupResult:
    """Outcome of one guest inside one vzdump task."""

    vmid: int
    guest_type: str | None = None
    status: str = "running"  # running | ok | warning | failed
    error: str | None = None
    duration: str | None = None
    size: str | None = None
    target: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class VzdumpTaskResult:
    """Parsed content of one vzdump task log."""

    guests: dict[int, GuestBackupResult] = field(default_factory=dict)
    job_errors: list[str] = field(default_factory=list)


def _strip(line: str) -> str:
    return line.rstrip("\r\n")


def parse_vzdump_log(lines: list[str], task_finished: bool) -> VzdumpTaskResult:
    """Turn the lines of a vzdump task log into per-guest results.

    `task_finished` tells us whether a guest that started but never finished
    should be reported as failed (task died) or still running.
    """
    result = VzdumpTaskResult()
    current: GuestBackupResult | None = None

    for raw in lines:
        line = _strip(raw)

        if m := RE_START.search(line):
            vmid = int(m.group(1))
            current = GuestBackupResult(vmid=vmid, guest_type=m.group(2))
            result.guests[vmid] = current
            continue

        if m := RE_FINISH.search(line):
            vmid = int(m.group(1))
            res = result.guests.setdefault(vmid, GuestBackupResult(vmid=vmid))
            res.duration = m.group(2)
            if res.status != "failed":
                res.status = "warning" if res.warnings else "ok"
            current = None
            continue

        if m := RE_FAIL.search(line):
            vmid = int(m.group(1))
            res = result.guests.setdefault(vmid, GuestBackupResult(vmid=vmid))
            res.status = "failed"
            res.error = m.group(2).strip() or res.error or "unknown error"
            current = None
            continue

        if current is not None:
            if m := RE_ARCHIVE_SIZE.search(line):
                current.size = m.group(1).strip()
            elif m := RE_PBS_TRANSFER.search(line):
                current.size = current.size or m.group(1).strip()
            elif m := RE_TARGET.search(line):
                current.target = m.group(1)
            elif m := RE_WARN.match(line):
                current.warnings.append(m.group(1).strip())
            elif m := RE_ERROR.match(line):
                # first error inside a guest section is usually the cause
                current.error = current.error or m.group(1).strip()
            continue

        # Outside any guest section
        if m := RE_ERROR.match(line):
            msg = m.group(1).strip()
            if msg and not msg.startswith("Backup of VM"):
                result.job_errors.append(msg)

    if task_finished:
        for res in result.guests.values():
            if res.status == "running":
                res.status = "failed"
                res.error = res.error or "backup did not finish (task ended)"

    return result
