# SPDX-FileCopyrightText: 2026 H2Lab
#
# SPDX-License-Identifier: Apache-2.0

"""Application capabilities security checks.

Enforces the capability exclusion rules:

- ``cap_dev_buses``/``cap_dev_io`` are mutually exclusive with ``cap_sys_*``
- ``cap_dev_buses``/``cap_dev_io`` are mutually exclusive with other ``cap_dev_*``
- ``cap_sys_*`` and ``cap_cry_krng`` must only be granted to a trusted application
"""

from typing import Dict, List

from . import SecurityFinding

# Capabilities granting generic access to the device bus / io address space. Also used
# by :py:mod:`.memory` to decide whether the peripheral coherency check is relevant.
BUS_IO_CAPABILITIES = frozenset({"DEV_BUSES", "DEV_IO"})

# Capability name prefixes used for exclusion rules.
_SYS_CAPABILITY_PREFIX = "SYS_"
_DEV_CAPABILITY_PREFIX = "DEV_"

# Capabilities that must only be granted to a trusted application.
_TRUSTED_ONLY_CAPABILITIES = frozenset({"CRY_KRNG"})


# Enforce the capability exclusion rules for every application task.
def analyze(tasks: List[Dict]) -> List[SecurityFinding]:
    findings = []

    for task in tasks:
        capabilities = {c.strip() for c in task["capabilities"].split(",") if c.strip()}
        task_name = task["task_name"]

        has_bus_io = bool(BUS_IO_CAPABILITIES & capabilities)
        sys_capabilities = {c for c in capabilities if c.startswith(_SYS_CAPABILITY_PREFIX)}
        other_dev_capabilities = {
            c
            for c in capabilities
            if c.startswith(_DEV_CAPABILITY_PREFIX) and c not in BUS_IO_CAPABILITIES
        }

        if has_bus_io and sys_capabilities:
            findings.append(
                SecurityFinding(
                    severity="error",
                    category="capability exclusion",
                    message=(
                        f"task '{task_name}': "
                        f"{', '.join(sorted(BUS_IO_CAPABILITIES & capabilities))} "
                        f"cannot be granted together with {', '.join(sorted(sys_capabilities))}"
                    ),
                )
            )

        if has_bus_io and other_dev_capabilities:
            findings.append(
                SecurityFinding(
                    severity="error",
                    category="capability exclusion",
                    message=(
                        f"task '{task_name}': "
                        f"{', '.join(sorted(BUS_IO_CAPABILITIES & capabilities))} "
                        "cannot be granted together with "
                        f"{', '.join(sorted(other_dev_capabilities))}"
                    ),
                )
            )

        trusted_only = sys_capabilities | (capabilities & _TRUSTED_ONLY_CAPABILITIES)
        if trusted_only:
            findings.append(
                SecurityFinding(
                    severity="warning",
                    category="trusted capability",
                    message=(
                        f"task '{task_name}' holds {', '.join(sorted(trusted_only))}: "
                        "these capabilities must only be granted to a trusted application, "
                        "please confirm this task is trusted"
                    ),
                )
            )

    return findings
