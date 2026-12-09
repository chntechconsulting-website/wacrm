"""Test package bootstrap.

The real isolation bootstrap lives in ``backend/test_isolation.py`` and is also
installed from ``config.py`` because ``python -m unittest discover -s tests``
imports test modules as top-level modules and never executes this file. Calling
it here as well keeps ``python -m unittest tests.test_x`` safe when the test
package is imported before the application settings.
"""

import os
import sys

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from test_isolation import install_test_isolation  # noqa: E402

install_test_isolation(force=True)
