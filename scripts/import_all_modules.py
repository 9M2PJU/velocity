"""Import every module under app/ inside a built image; exit 1 on any failure.

The app imports optional backends lazily, so a module that cannot import inside
the image (v1.2.0's history_pg, #118) never stops the server booting: the smoke
passes and the feature silently does nothing. This finds that class directly.
"""

import importlib
import pkgutil
import sys

import app

bad = []
for m in pkgutil.walk_packages(app.__path__, "app."):
    try:
        importlib.import_module(m.name)
    except BaseException as e:  # noqa: BLE001 — report every failure, not the first
        bad.append(f"{m.name}: {type(e).__name__}: {e}")
print("\n".join(bad) or "all app modules import")
sys.exit(1 if bad else 0)
