# SPDX-FileCopyrightText: 2026 H2Lab
#
# SPDX-License-Identifier: Apache-2.0

"""Security analysis of a barbican project configuration.

This module inspects the specs dictionary produced by :py:mod:`.cmd_dumpspecs` (memory
regions and per-application task configuration) together with the project devicetree,
delegating the actual checks to the :py:mod:`.security` package:

- :py:mod:`.security.memory` for memory mapping related checks (collisions, storage
  placement, reserved-memory pools, peripheral coherency, devicetree ``reg`` overrides)
- :py:mod:`.security.capabilities` for application capabilities exclusion rules

The report is rendered with `rich` and is meant to complete the ``dumpspecs`` command
output with a dedicated security oriented section.
"""

from typing import Dict, List

import rich.console
from rich import box
from rich.table import Table

from dts_utils import Dts

from .project import Project
from .security import SecurityFinding
from .security import capabilities, memory

_SEVERITY_STYLE = {
    "error": "bold red",
    "warning": "bold yellow",
    "info": "cyan",
    "pass": "bold green",
}

# All check categories run by this module, in report order. A category with no finding
# is rendered as a single "PASS" row.
_CHECK_CATEGORIES = (
    "memory collision",
    "storage placement",
    "reserved-memory overlap",
    "peripheral reg override",
    "peripheral coherency",
    "dma restriction",
    "capability exclusion",
    "trusted capability",
)

# Human readable description of what each check category verifies, shown in a legend
# table ahead of the findings.
_CATEGORY_DESCRIPTIONS = {
    "memory collision": (
        "no overlap between software regions, devicetree memory zones and devicetree "
        "peripherals (active or not)"
    ),
    "storage placement": (
        "software regions and reserved-memory pools must fully fit in a compatible "
        "storage device: RAM in an 'sram' one, TEXT in a 'flash'/'nv-flash'/'nvm' one"
    ),
    "reserved-memory overlap": (
        "reserved-memory pools must not overlap each other, and an application must not "
        "encroach on a reserved-memory pool that is not its own"
    ),
    "peripheral reg override": (
        "the project devicetree must not override a peripheral address via 'reg'; "
        "peripheral addresses must only come from the vendor devicetree"
    ),
    "peripheral coherency": (
        "active peripherals must expose a valid memory-mapped address for applications "
        "with device access capabilities"
    ),
    "dma restriction": (
        "a DMA controller must never be mapped to an application, only to the kernel; "
        "'dma2d' is downgraded to a warning"
    ),
    "capability exclusion": (
        "cap_dev_buses/cap_dev_io are mutually exclusive with cap_sys_* and with other "
        "cap_dev_* capabilities"
    ),
    "trusted capability": (
        "cap_sys_* and cap_cry_krng must only be granted to a trusted application"
    ),
}


# Rendering of the legend table describing every check category before the findings.
def __render_category_legend(console: "rich.console.Console") -> None:
    table = Table(
        title="Security Checks",
        box=box.ROUNDED,
        header_style="bold magenta",
        show_lines=True,
    )

    table.add_column("Category")
    table.add_column("Description")

    for category in _CHECK_CATEGORIES:
        table.add_row(category, _CATEGORY_DESCRIPTIONS.get(category, ""))

    console.print(table)


# Rendering of the security findings using rich, following the same table style as the
# rest of the dumpspecs report. Every check category is shown, reporting "PASS" when it
# did not raise any finding.
def __render_report(findings: List[SecurityFinding], console: "rich.console.Console") -> None:
    table = Table(
        title="Security Analysis",
        box=box.ROUNDED,
        header_style="bold magenta",
        show_lines=True,
    )

    table.add_column("Status", justify="center")
    table.add_column("Category")
    table.add_column("Details")

    order = {"error": 0, "warning": 1, "info": 2}
    findings_by_category: Dict[str, List[SecurityFinding]] = {}
    for finding in findings:
        findings_by_category.setdefault(finding.category, []).append(finding)

    # keep known categories first, then any unexpected one so nothing is silently dropped
    categories = list(_CHECK_CATEGORIES)
    categories.extend(c for c in findings_by_category if c not in categories)

    for category in categories:
        category_findings = sorted(
            findings_by_category.get(category, []), key=lambda f: order.get(f.severity, 99)
        )

        if not category_findings:
            pass_style = _SEVERITY_STYLE["pass"]
            table.add_row(f"[{pass_style}]PASS[/{pass_style}]", category, "no issue detected")
            continue

        for finding in category_findings:
            style = _SEVERITY_STYLE.get(finding.severity, "white")
            table.add_row(
                f"[{style}]{finding.severity.upper()}[/{style}]",
                finding.category,
                finding.message,
            )

    console.print(table)


def run(specs: Dict, console: "rich.console.Console") -> None:
    """Analyze the security of a project configuration and render a report.

    Parameters
    ----------
    specs: Dict
        specs dictionary as produced by :py:mod:`.cmd_dumpspecs`, must contain a
        ``project`` (:py:class:`.Project`), ``regions`` (memory layout) and ``tasks``
        (per-application capabilities) entries.
    console: rich.console.Console
        console instance used for rendering, shared with the caller so that the security
        report is consistent with the rest of the dumpspecs output.
    """
    project: Project = specs["project"]
    regions: List[Dict] = specs["regions"]
    tasks: List[Dict] = specs["tasks"]

    # devicetree must be preprocessed (CPP directives, macros) before being handed to
    # dtlib, same preprocessed file as used by the gen_memory_layout internal command.
    preprocessed_dts_path = project.path.sysroot_data_dir / f"{project.dts_path.name}.pp"

    try:
        dts = Dts(preprocessed_dts_path.resolve(strict=True))
    except OSError as e:
        console.print(f"[bold red]Error:[/bold red] unable to open project devicetree: {e}")
        return

    __render_category_legend(console)

    findings: List[SecurityFinding] = []
    findings.extend(memory.analyze(project, regions, tasks, dts))
    findings.extend(capabilities.analyze(tasks))

    __render_report(findings, console)
