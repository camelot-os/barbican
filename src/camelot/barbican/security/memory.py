# SPDX-FileCopyrightText: 2026 H2Lab
#
# SPDX-License-Identifier: Apache-2.0

"""Memory mapping security checks.

Detects, from the project devicetree and the ``dumpspecs`` memory layout:

- memory collisions between software regions, devicetree memory zones and devicetree
  peripherals (active or not)
- software regions and reserved-memory pools placed outside of a compatible storage
  device (RAM must sit in an ``sram`` compatible node, TEXT in a
  ``flash``/``nv-flash``/``nvm`` one)
- overlapping reserved-memory pools, and applications encroaching on a reserved-memory
  pool that is not their own
- unexpected ``reg`` overrides in the project owned devicetree file, and peripheral
  coherency for applications with device access capabilities
- DMA peripherals (``sentry,owner`` tagged) mapped to an application instead of the
  kernel; ``dma2d`` is downgraded to a warning
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

from dts_utils import Dts

from ..project import Project
from . import SecurityFinding
from .capabilities import BUS_IO_CAPABILITIES

# Node labels/compatibles that are memory banks (RAM/Flash), not peripherals, and are
# therefore allowed to declare/override a "reg" property in the project devicetree.
_MEMORY_BANK_LABELS = frozenset({"flash0", "sram0"})
_MEMORY_ZONE_COMPATIBLE = "sentry,memory-pool"
_RESERVED_MEMORY_NODE_NAME = "reserved-memory"

# Substrings looked up (case-insensitive) in a node "compatible" to classify it as
# volatile (sram) or non-volatile (flash/nv-flash/nvm) storage.
_SRAM_COMPATIBLE_HINTS = ("sram",)
_NVM_COMPATIBLE_HINTS = ("flash", "nvm")

# Substring (case-insensitive) looked up in a node name/label/compatible to identify a
# DMA controller/engine (e.g. "gpdma1", "dma2d").
_DMA_NAME_HINT = "dma"
_DMA2D_NAME_HINT = "dma2d"

# Devicetree property tagging the task a peripheral is mapped to. Its absence means the
# peripheral is only accessible to the kernel.
_OWNER_PROPERTY_NAME = "sentry,owner"

# Name hint identifying the generic applications memory pool (tasks_code/tasks_ram),
# as opposed to the kernel/idle dedicated ones.
_TASK_POOL_NAME_HINT = "tasks"


@dataclass(kw_only=True, frozen=True)
class MemoryEntry:
    """A single memory span considered for collision detection."""

    origin: str
    """Where this entry comes from: ``software``, ``memory-bank``, ``reserved-memory``
    or ``peripheral``."""

    name: str
    start_address: int
    size: int

    @property
    def end_address(self) -> int:
        return self.start_address + self.size - 1


# Build the list of software defined memory regions (kernel, idle and applications) as
# generic memory entries so they can be compared against devicetree declared spans.
def __collect_software_regions(regions: List[Dict]) -> List[MemoryEntry]:
    entries = []

    for region in regions:
        entries.append(
            MemoryEntry(
                origin="software",
                name=f"{region['name']} ({region['type']})",
                start_address=int(region["start_address"], 16),
                size=int(region["size"], 16),
            )
        )

    return entries


# Devicetree "compatible" property can be a single string or a list of strings
# depending on the number of values; normalize it to a list for uniform lookups.
def __node_compatible(node) -> List[str]:
    compatible = node.compatible or []
    return compatible if isinstance(compatible, list) else [compatible]


# Build the list of memory entries declared in the project devicetree, splitting memory
# banks (flash/sram), reserved-memory pools, from actual peripherals. Inactive
# peripherals are kept on purpose: a collision on a disabled node is still a design flaw.
def __collect_devicetree_entries(dts: Dts) -> List[MemoryEntry]:
    entries = []

    for node in dts.get_mappable():
        reg = node.reg
        start_address, size = reg[0], reg[1]
        compatible = [c.lower() for c in __node_compatible(node)]
        name = node.label or node.name

        if _MEMORY_ZONE_COMPATIBLE in compatible:
            origin = "reserved-memory"
        elif name in _MEMORY_BANK_LABELS or any(
            hint in c for hint in _SRAM_COMPATIBLE_HINTS + _NVM_COMPATIBLE_HINTS for c in compatible
        ):
            origin = "memory-bank"
        else:
            origin = "peripheral"

        entries.append(
            MemoryEntry(
                origin=origin,
                name=name,
                start_address=start_address,
                size=size,
            )
        )

    return entries


# Classify devicetree memory banks as volatile (sram) or non-volatile (flash/nv-flash/nvm)
# storage, so software regions can be checked against the appropriate one.
def __classify_storage_banks(dts: Dts) -> tuple:
    sram_banks: List[MemoryEntry] = []
    nvm_banks: List[MemoryEntry] = []

    for node in dts.get_mappable():
        reg = node.reg
        compatible = [c.lower() for c in __node_compatible(node)]
        entry = MemoryEntry(
            origin="memory-bank",
            name=node.label or node.name,
            start_address=reg[0],
            size=reg[1],
        )

        if any(hint in c for hint in _SRAM_COMPATIBLE_HINTS for c in compatible):
            sram_banks.append(entry)
        elif any(hint in c for hint in _NVM_COMPATIBLE_HINTS for c in compatible):
            nvm_banks.append(entry)

    return sram_banks, nvm_banks


# Describe the valid bounds a region/pool should have fit within, for use in error
# messages when a storage placement check fails.
def __format_bank_bounds(banks: List[MemoryEntry]) -> str:
    if not banks:
        return "none declared in the devicetree"
    return ", ".join(
        f"'{bank.name}' (0x{bank.start_address:08X}-0x{bank.end_address:08X})" for bank in banks
    )


# Verify that every software region (kernel, idle, applications) is fully contained in a
# storage device of the expected kind: RAM regions in an sram bank, TEXT regions in a
# flash/nv-flash/nvm bank.
def __check_region_storage(
    regions: List[Dict], sram_banks: List[MemoryEntry], nvm_banks: List[MemoryEntry]
) -> List[SecurityFinding]:
    findings = []

    for region in regions:
        start_address = int(region["start_address"], 16)
        size = int(region["size"], 16)
        end_address = start_address + size - 1
        region_type = region["type"].lower()

        if region_type == "ram":
            banks, storage_kind = sram_banks, "SRAM"
        elif region_type == "text":
            banks, storage_kind = nvm_banks, "flash/NVM"
        else:
            continue

        if any(
            bank.start_address <= start_address and bank.end_address >= end_address
            for bank in banks
        ):
            continue

        findings.append(
            SecurityFinding(
                severity="error",
                category="storage placement",
                message=(
                    f"'{region['name']}' ({region_type.upper()}, "
                    f"0x{start_address:08X}-0x{end_address:08X}) is not located in a valid "
                    f"{storage_kind} memory device; expected to fit within: "
                    f"{__format_bank_bounds(banks)}"
                ),
            )
        )

    return findings


# Reserved-memory pools are expected to strictly partition memory: unlike other entries,
# any overlap between two pools (even full containment) is a configuration error.
def __check_reserved_memory_overlaps(reserved_entries: List[MemoryEntry]) -> List[SecurityFinding]:
    findings = []
    ordered = sorted(reserved_entries, key=lambda e: e.start_address)

    for i, entry in enumerate(ordered):
        for other in ordered[i + 1 :]:
            if other.start_address > entry.end_address:
                break

            findings.append(
                SecurityFinding(
                    severity="error",
                    category="reserved-memory overlap",
                    message=(
                        f"reserved-memory pool '{entry.name}' "
                        f"(0x{entry.start_address:08X}-0x{entry.end_address:08X}) "
                        f"overlaps pool '{other.name}' "
                        f"(0x{other.start_address:08X}-0x{other.end_address:08X})"
                    ),
                )
            )

    return findings


# Applications must only be placed in the generic tasks memory pool: any intersection
# with another reserved-memory pool (e.g. the kernel's or idle's own one) is a boundary
# violation, even if the application region happens to be fully contained in it.
def __check_application_vs_reserved_memory(
    software_entries: List[MemoryEntry], reserved_entries: List[MemoryEntry]
) -> List[SecurityFinding]:
    findings = []
    app_entries = [e for e in software_entries if not e.name.startswith(("kernel ", "idle "))]

    for app in app_entries:
        for pool in reserved_entries:
            if pool.start_address > app.end_address or pool.end_address < app.start_address:
                continue

            if _TASK_POOL_NAME_HINT in pool.name.lower():
                continue

            findings.append(
                SecurityFinding(
                    severity="error",
                    category="reserved-memory overlap",
                    message=(
                        f"application region '{app.name}' "
                        f"(0x{app.start_address:08X}-0x{app.end_address:08X}) overlaps "
                        f"reserved-memory pool '{pool.name}' "
                        f"(0x{pool.start_address:08X}-0x{pool.end_address:08X}), "
                        "which is not the applications pool"
                    ),
                )
            )

    return findings


# Reserved-memory pool name suffix ('_ram'/'_code' by convention) telling which kind of
# storage it is expected to sit in; returns "" when it cannot be determined.
def __reserved_memory_kind(name: str) -> str:
    lowered = name.lower()
    if "ram" in lowered:
        return "ram"
    if "code" in lowered:
        return "text"
    return ""


# A task's RAM pool must sit in a volatile (sram) memory device, its code pool in a
# non-volatile (flash/nv-flash/nvm) one, exactly like the software regions it holds.
def __check_reserved_memory_storage(
    reserved_entries: List[MemoryEntry], sram_banks: List[MemoryEntry], nvm_banks: List[MemoryEntry]
) -> List[SecurityFinding]:
    findings = []

    for pool in reserved_entries:
        kind = __reserved_memory_kind(pool.name)
        if kind == "ram":
            banks, storage_kind = sram_banks, "SRAM"
        elif kind == "text":
            banks, storage_kind = nvm_banks, "flash/NVM"
        else:
            continue

        if any(
            bank.start_address <= pool.start_address and bank.end_address >= pool.end_address
            for bank in banks
        ):
            continue

        findings.append(
            SecurityFinding(
                severity="error",
                category="storage placement",
                message=(
                    f"reserved-memory pool '{pool.name}' "
                    f"(0x{pool.start_address:08X}-0x{pool.end_address:08X}) is not fully contained "
                    f"in a valid {storage_kind} memory device; expected to fit within: "
                    f"{__format_bank_bounds(banks)}"
                ),
            )
        )

    return findings


# Detect overlapping memory entries regardless of their origin. O(n^2) sweep sorted by
# start address, break as soon as no overlap is possible.
#
# An entry fully containing another one is deliberate address space partitioning (e.g. a
# task/pool placed inside a RAM bank, or a peripheral bus node spanning several
# sub-peripherals) and is not reported. Only genuine, partial overlaps are collisions.
#
# memory-bank vs reserved-memory pairs are skipped here: they are covered by the more
# precise, dedicated __check_reserved_memory_storage check.
def __detect_memory_collisions(entries: List[MemoryEntry]) -> List[SecurityFinding]:
    findings = []
    ordered = sorted(entries, key=lambda e: e.start_address)

    for i, entry in enumerate(ordered):
        for other in ordered[i + 1 :]:
            if other.start_address > entry.end_address:
                break

            if {entry.origin, other.origin} == {"memory-bank", "reserved-memory"}:
                continue

            entry_contains_other = (
                entry.start_address <= other.start_address
                and entry.end_address >= other.end_address
            )
            other_contains_entry = (
                other.start_address <= entry.start_address
                and other.end_address >= entry.end_address
            )
            if entry_contains_other or other_contains_entry:
                continue

            findings.append(
                SecurityFinding(
                    severity="error",
                    category="memory collision",
                    message=(
                        f"[{entry.origin}] '{entry.name}' "
                        f"(0x{entry.start_address:08X}-0x{entry.end_address:08X}) overlaps "
                        f"[{other.origin}] '{other.name}' "
                        f"(0x{other.start_address:08X}-0x{other.end_address:08X})"
                    ),
                )
            )

    return findings


# Heuristically scan the raw project devicetree source (not its includes) for "reg"
# properties assigned outside of a memory bank / reserved-memory node definition. A
# peripheral address must come from the vendor devicetree include, never be overridden
# from the project itself, as this could be used to alias/spoof a peripheral address.
#
# This is a lightweight line based scan, not a full preprocessor/parser: dtlib merges
# every included file so it cannot tell which file actually declared a given property.
def __scan_dts_reg_overrides(dts_path: Path) -> List[SecurityFinding]:
    label_re = re.compile(r"^&([A-Za-z_][\w]*)\s*\{")
    node_re = re.compile(r"^(?:([A-Za-z_][\w]*)\s*:\s*)?([A-Za-z_][\w@,.\-]*)\s*\{")
    reg_re = re.compile(r"^\s*reg\s*=")

    findings = []
    stack: List[tuple] = []  # (name, is_memory_scope)

    for lineno, raw_line in enumerate(dts_path.read_text().splitlines(), start=1):
        line = raw_line.split("//", 1)[0].strip()
        if not line:
            continue

        open_count = line.count("{")
        close_count = line.count("}")

        label_match = label_re.match(line)
        node_match = None if label_match else node_re.match(line)

        if label_match:
            label = label_match.group(1)
            stack.append((label, label in _MEMORY_BANK_LABELS))
        elif node_match:
            name = node_match.group(2)
            parent_is_memory = stack[-1][1] if stack else False
            is_memory_scope = name == _RESERVED_MEMORY_NODE_NAME or parent_is_memory
            stack.append((name, is_memory_scope))
        elif open_count and not close_count:
            # anonymous block (e.g. pinctrl subnode), inherit the parent scope
            stack.append((None, stack[-1][1] if stack else False))

        if reg_re.match(line) and stack and not stack[-1][1]:
            owner = stack[-1][0] or "<anonymous>"
            findings.append(
                SecurityFinding(
                    severity="error",
                    category="peripheral reg override",
                    message=(
                        f"'{owner}' overrides a 'reg' property in the project devicetree "
                        f"({dts_path.name}:{lineno}); peripheral addresses must only come "
                        "from the vendor devicetree"
                    ),
                )
            )

        for _ in range(close_count):
            if stack:
                stack.pop()

    return findings


# Verify that active peripherals declared in the devicetree are coherent, i.e. they
# expose a valid memory-mapped address. There is currently no per-application device
# list in the project configuration (device access is granted via the generic
# CAP_DEV_BUSES/CAP_DEV_IO capabilities), so this check is done project wide and only
# reported when at least one application actually holds one of these capabilities.
def __check_application_devices(tasks: List[Dict], dts: Dts) -> List[SecurityFinding]:
    device_capable_tasks = [
        task["task_name"]
        for task in tasks
        if BUS_IO_CAPABILITIES & {c.strip() for c in task["capabilities"].split(",") if c.strip()}
    ]

    if not device_capable_tasks:
        return []

    findings = []
    mappable_names = {(node.label or node.name) for node in dts.get_mappable()}

    for node in dts.get_active_nodes():
        node_name = node.label or node.name
        if node_name in mappable_names:
            continue

        findings.append(
            SecurityFinding(
                severity="warning",
                category="peripheral coherency",
                message=(
                    f"peripheral '{node_name}' is active (status = \"okay\") but does not "
                    "expose a valid memory-mapped 'reg' address; applications "
                    f"({', '.join(sorted(device_capable_tasks))}) with device access "
                    "capabilities may reach an inconsistent device"
                ),
            )
        )

    return findings


# Name of the application a peripheral's "sentry,owner" label refers to, falling back
# to the raw label value when it does not match any known task.
def __task_name_for_label(tasks: List[Dict], owner: int) -> str:
    for task in tasks:
        label = task.get("label", "")
        try:
            if label and int(label, 16) == owner:
                return task["task_name"]
        except ValueError:
            continue
    return f"0x{owner:08X}"


# The CAP_DEV_DMA capability only grants indirect DMA transfers through the kernel
# provided service: a DMA controller must never be directly memory-mapped to an
# application (i.e. carry a "sentry,owner" property), only the kernel may access it
# directly. dma2d (2D graphics DMA) is downgraded to a warning, being less sensitive
# than a generic DMA engine.
def __check_dma_peripheral_mapping(tasks: List[Dict], dts: Dts) -> List[SecurityFinding]:
    findings = []

    for node in dts.get_mappable():
        name = node.label or node.name
        compatible = [c.lower() for c in __node_compatible(node)]

        if _DMA_NAME_HINT not in name.lower() and not any(_DMA_NAME_HINT in c for c in compatible):
            continue

        owner = getattr(node, _OWNER_PROPERTY_NAME)
        if owner is None:
            continue  # no owner: kernel-only peripheral, allowed

        severity = "warning" if _DMA2D_NAME_HINT in name.lower() else "error"
        owner_name = __task_name_for_label(tasks, owner)

        findings.append(
            SecurityFinding(
                severity=severity,
                category="dma restriction",
                message=(
                    f"peripheral '{name}' is a DMA controller mapped to application "
                    f"'{owner_name}'; CAP_DEV_DMA only grants indirect DMA transfers through "
                    "the kernel service, a DMA peripheral must only be accessible to the kernel"
                ),
            )
        )

    return findings


# Run every memory-mapping related security check and return the findings.
def analyze(
    project: Project, regions: List[Dict], tasks: List[Dict], dts: Dts
) -> List[SecurityFinding]:
    findings: List[SecurityFinding] = []

    software_entries = __collect_software_regions(regions)
    devicetree_entries = __collect_devicetree_entries(dts)
    findings.extend(__detect_memory_collisions(software_entries + devicetree_entries))

    reserved_entries = [e for e in devicetree_entries if e.origin == "reserved-memory"]
    findings.extend(__check_reserved_memory_overlaps(reserved_entries))
    findings.extend(__check_application_vs_reserved_memory(software_entries, reserved_entries))

    sram_banks, nvm_banks = __classify_storage_banks(dts)
    findings.extend(__check_region_storage(regions, sram_banks, nvm_banks))
    findings.extend(__check_reserved_memory_storage(reserved_entries, sram_banks, nvm_banks))

    findings.extend(__scan_dts_reg_overrides(project.dts_path))
    findings.extend(__check_application_devices(tasks, dts))
    findings.extend(__check_dma_peripheral_mapping(tasks, dts))

    return findings
