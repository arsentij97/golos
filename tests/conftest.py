import os
import tempfile

# Keep tests away from the real settings and history.
os.environ["GOLOS_HOME"] = tempfile.mkdtemp(prefix="golos-test-")

# No real windows during tests. Must be set before any test module creates the application.
if not os.environ.get("GOLOS_REAL_WINDOWS") and not os.environ.get("GOLOS_DESKTOP_TESTS"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
