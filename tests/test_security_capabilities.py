# SPDX-FileCopyrightText: 2026 H2Lab
#
# SPDX-License-Identifier: Apache-2.0

from camelot.barbican.security import capabilities


VALID_CONFIG = """
CONFIG_TASK_LABEL=0x1
CONFIG_CAP_DEV_BUSES=y
"""

INVALID_CONFIG = """
CONFIG_TASK_LABEL=0x2
CONFIG_CAP_DEV_BUSES=y
CONFIG_CAP_DEV_IO=y
CONFIG_CAP_DEV_DMA=y
CONFIG_CAP_SYS_POWER=y
CONFIG_CAP_CRY_KRNG=y
"""


def task_from_config(task_name: str, source: str) -> dict:
    config = {
        key: value
        for line in source.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
        for key, value in [line.strip().split("=", 1)]
    }
    enabled_capabilities = sorted(
        key.removeprefix("CONFIG_CAP_")
        for key, value in config.items()
        if key.startswith("CONFIG_CAP_") and value == "y"
    )
    return {
        "task_name": task_name,
        "label": config.get("CONFIG_TASK_LABEL", ""),
        "capabilities": ", ".join(enabled_capabilities),
    }


class TestSecurityCapabilities:
    def test_valid_configuration_passes_capability_checks(self):
        tasks = [task_from_config("valid_app", VALID_CONFIG)]

        assert capabilities.analyze(tasks) == []

    def test_invalid_configuration_reports_exclusion_and_trust_findings(self):
        tasks = [task_from_config("invalid_app", INVALID_CONFIG)]

        findings = capabilities.analyze(tasks)

        assert [(finding.severity, finding.category) for finding in findings] == [
            ("error", "capability exclusion"),
            ("error", "capability exclusion"),
            ("warning", "trusted capability"),
        ]
        assert "DEV_BUSES, DEV_IO cannot be granted together with SYS_POWER" in findings[0].message
        assert "cannot be granted together with DEV_DMA" in findings[1].message
        assert "CRY_KRNG, SYS_POWER" in findings[2].message
