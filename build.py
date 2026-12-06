#!/usr/bin/env python3
"""Cross-platform build + packaging. Works the same on Windows, macOS and Linux.

    python build.py              # build into dist/
    python build.py --package    # also create the release archive for this OS
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")
APP = "TekServeLocal"


def run(*cmd: str) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)


def build() -> None:
    try:
        import PyInstaller  # noqa: F401
        import customtkinter  # noqa: F401
        import tkinter  # noqa: F401
    except ImportError as exc:
        sys.exit(f"Missing build dependency ({exc}).\nRun: pip install -r requirements-build.txt "
                 "(Linux also needs: sudo apt install python3-tk)")
    for folder in ("build", "dist"):
        shutil.rmtree(os.path.join(ROOT, folder), ignore_errors=True)
    run(sys.executable, "-m", "PyInstaller", "tekserve_local.spec", "--noconfirm", "--clean")


def package() -> str:
    """Archive names match the download links in the README."""
    if sys.platform == "win32":
        out = os.path.join(DIST, "TekServeLocal-Windows.zip")
        folder = os.path.join(DIST, APP)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            for base, _, files in os.walk(folder):
                for name in files:
                    path = os.path.join(base, name)
                    zf.write(path, os.path.relpath(path, DIST))
    elif sys.platform == "darwin":
        out = os.path.join(DIST, "TekServeLocal-Mac.zip")
        # ditto preserves symlinks, permissions and resource forks inside the .app bundle
        run("ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", os.path.join(DIST, f"{APP}.app"), out)
    else:
        out = os.path.join(DIST, "TekServeLocal-Linux.tar.gz")
        with tarfile.open(out, "w:gz") as tar:
            tar.add(os.path.join(DIST, APP), arcname=APP)
    print(f"Created {out}")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--package", action="store_true", help="also create the release archive")
    args = parser.parse_args()
    os.chdir(ROOT)
    build()
    if args.package:
        package()


if __name__ == "__main__":
    main()
