# SPDX-FileCopyrightText: 2026 H2Lab
#
# SPDX-License-Identifier: Apache-2.0

import json
from types import SimpleNamespace

from dts_utils import Dts

from camelot.barbican.security import memory


VALID_PROJECT_DTS = """
/dts-v1/;

/ {
    #address-cells = <1>;
    #size-cells = <1>;
};
"""

VALID_DTS = """
/dts-v1/;

/ {
    #address-cells = <1>;
    #size-cells = <1>;

    flash0: flash@08000000 {
        compatible = "soc-nv-flash";
        reg = <0x08000000 0x10000>;
    };

    sram0: memory@20000000 {
        compatible = "soc-sram";
        reg = <0x20000000 0x10000>;
    };

    reserved-memory {
        #address-cells = <1>;
        #size-cells = <1>;
        ranges;

        tasks_code: tasks_code@08002000 {
            compatible = "sentry,memory-pool";
            reg = <0x08002000 0x2000>;
        };

        tasks_ram: tasks_ram@20002000 {
            compatible = "sentry,memory-pool";
            reg = <0x20002000 0x2000>;
        };
    };

    uart1: serial@40000000 {
        compatible = "vendor,uart";
        reg = <0x40000000 0x400>;
        status = "okay";
    };

    gpdma1: dma@40001000 {
        compatible = "vendor,dma";
        reg = <0x40001000 0x400>;
        status = "okay";
    };
};
"""

INVALID_DTS = """
/dts-v1/;

/ {
    #address-cells = <1>;
    #size-cells = <1>;

    flash0: flash@08000000 {
        compatible = "soc-nv-flash";
        reg = <0x08000000 0x10000>;
    };

    sram0: memory@20000000 {
        compatible = "soc-sram";
        reg = <0x20000000 0x10000>;
    };

    reserved-memory {
        #address-cells = <1>;
        #size-cells = <1>;
        ranges;

        kernel_ram: kernel_ram@20001000 {
            compatible = "sentry,memory-pool";
            reg = <0x20001000 0x1000>;
        };

        idle_ram: idle_ram@20001800 {
            compatible = "sentry,memory-pool";
            reg = <0x20001800 0x1000>;
        };

        misplaced_code: misplaced_code@20004000 {
            compatible = "sentry,memory-pool";
            reg = <0x20004000 0x1000>;
        };
    };

    uart1: serial@40000000 {
        compatible = "vendor,uart";
        reg = <0x40000000 0x400>;
        status = "okay";
    };

    broken_device: device {
        compatible = "vendor,device";
        status = "okay";
    };

    disabled_timer: timer@20001400 {
        compatible = "vendor,timer";
        reg = <0x20001400 0x800>;
        status = "disabled";
    };

    gpdma1: dma@40001000 {
        compatible = "vendor,dma";
        reg = <0x40001000 0x400>;
        sentry,owner = <0x1>;
        status = "okay";
    };

    dma2d: dma@40002000 {
        compatible = "vendor,dma2d";
        reg = <0x40002000 0x400>;
        sentry,owner = <0x1>;
        status = "okay";
    };
};
"""

VALID_LAYOUT = """
[
    {"name": "kernel text", "type": "text", "start_address": "0x08000000", "size": "0x1000"},
    {"name": "kernel ram", "type": "ram", "start_address": "0x20000000", "size": "0x1000"},
    {"name": "valid_app text", "type": "text", "start_address": "0x08002000", "size": "0x1000"},
    {"name": "valid_app ram", "type": "ram", "start_address": "0x20002000", "size": "0x1000"}
]
"""

INVALID_LAYOUT = """
[
    {"name": "kernel text", "type": "text", "start_address": "0x08000000", "size": "0x1000"},
    {"name": "kernel ram", "type": "ram", "start_address": "0x20000000", "size": "0x1000"},
    {"name": "invalid_app text", "type": "text", "start_address": "0x20008000", "size": "0x1000"},
    {"name": "invalid_app ram", "type": "ram", "start_address": "0x20000800", "size": "0x1000"}
]
"""

VALID_CONFIG = """
CONFIG_TASK_LABEL=0x1
CONFIG_CAP_DEV_BUSES=y
"""


def task_from_config(task_name: str, source: str) -> dict:
    config = dict(
        line.strip().split("=", 1)
        for line in source.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )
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


def analyze(tmp_path, project_source: str, dts_source: str, layout_source: str):
    project_dts_path = tmp_path / "project.dts"
    project_dts_path.write_text(project_source)
    processed_dts_path = tmp_path / "project.dts.pp"
    processed_dts_path.write_text(dts_source)
    project = SimpleNamespace(dts_path=project_dts_path)
    tasks = [task_from_config("test_app", VALID_CONFIG)]

    return memory.analyze(project, json.loads(layout_source), tasks, Dts(processed_dts_path))


class TestSecurityMemory:
    def test_valid_layout_and_devicetree_pass_all_memory_checks(self, tmp_path):
        findings = analyze(tmp_path, VALID_PROJECT_DTS, VALID_DTS, VALID_LAYOUT)

        assert findings == []

    def test_invalid_layout_and_devicetree_report_every_memory_check(self, tmp_path):
        findings = analyze(tmp_path, INVALID_DTS, INVALID_DTS, INVALID_LAYOUT)
        categories = {finding.category for finding in findings}

        assert categories == {
            "memory collision",
            "storage placement",
            "reserved-memory overlap",
            "peripheral reg override",
            "peripheral coherency",
            "dma restriction",
        }

        dma_findings = [finding for finding in findings if finding.category == "dma restriction"]
        assert {(finding.severity, "dma2d" in finding.message) for finding in dma_findings} == {
            ("error", False),
            ("warning", True),
        }
        assert any("broken_device" in finding.message for finding in findings)
        assert any(
            finding.category == "memory collision" and "disabled_timer" in finding.message
            for finding in findings
        )
        assert any(
            finding.category == "storage placement" and "misplaced_code" in finding.message
            for finding in findings
        )
        assert any(
            finding.category == "reserved-memory overlap"
            and "application region 'invalid_app" in finding.message
            for finding in findings
        )
