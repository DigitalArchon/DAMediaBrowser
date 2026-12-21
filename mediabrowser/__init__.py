# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
# No telemetry, and nothing that can turn it on (no_telemetry.py): sealed first, before
# anything outside the standard library is imported, by every way the app is started -
# the window, a helper, the AppImage - since each imports this package first.
from . import no_telemetry

no_telemetry.seal()

# Privacy Mode's end-to-end encryption client, run from source, goes ahead of
# everything else on the path, before anything imports cryptography: see
# core/vendored.py.
from mediabrowser.core import vendored as _vendored  # noqa: E402

_vendored.activate()
