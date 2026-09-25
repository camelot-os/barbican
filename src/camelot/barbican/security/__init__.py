# SPDX-FileCopyrightText: 2026 H2Lab
#
# SPDX-License-Identifier: Apache-2.0

"""Security analysis checks for a barbican project, grouped by concern.

- :py:mod:`.memory` covers memory mapping related checks (collisions, storage
  placement, reserved-memory pools, peripheral coherency, devicetree ``reg`` overrides)
- :py:mod:`.capabilities` covers application capabilities exclusion rules

Both modules expose a single ``analyze(...)`` entry point returning a list of
:py:class:`SecurityFinding`, consumed by :py:mod:`..securitycheck`.
"""

from dataclasses import dataclass


@dataclass(kw_only=True, frozen=True)
class SecurityFinding:
    """A single security finding to be rendered in the report."""

    severity: str
    """One of ``error``, ``warning`` or ``info``."""

    category: str
    message: str
