"""Prints the shared Python library that Golos.app can load, or fails if this Python does not fit."""
import os
import platform
import sys
import sysconfig

if not (3, 12) <= sys.version_info[:2] <= (3, 14) or platform.machine() != "arm64":
    sys.exit("need Python 3.12-3.14 for arm64")
if sysconfig.get_config_var("Py_GIL_DISABLED"):
    sys.exit("free-threaded Python is not supported")
name = sysconfig.get_config_var("LDLIBRARY") or ""
version = f"{sys.version_info[0]}.{sys.version_info[1]}"
candidates = [
    os.path.join(sysconfig.get_config_var("PYTHONFRAMEWORKPREFIX") or "/nonexistent", name),
    os.path.join(sys.base_prefix, "lib", f"libpython{version}.dylib"),
    os.path.join(sysconfig.get_config_var("LIBDIR") or "/nonexistent", f"libpython{version}.dylib"),
]
for path in candidates:
    if os.path.isfile(path) and not path.endswith(".a"):
        print(os.path.abspath(path))  # not realpath: Homebrew's real folders change with every update
        break
else:
    sys.exit("this Python has no shared library")
