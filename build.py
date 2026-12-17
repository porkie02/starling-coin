#!/usr/bin/env python3
"""Builds the desktop app for the system you run it on, into the builds folder.

    python -m pip install "PySide6-Essentials==6.8.*" cryptography pyinstaller
    python build.py

Run it on Windows for the Windows app and on Linux for the Linux app. A Linux app only
runs on systems as new as the one it was built on.
"""
import os
import shutil
import subprocess
import sys
import tarfile

import starlingcoin

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    os.chdir(HERE)
    name, work = f"starlingcoin-{starlingcoin.VERSION}", os.path.join(HERE, "build")
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "ERROR",
                    "--distpath", os.path.join(work, "out"), "--workpath", os.path.join(work, "tmp"),
                    "starlingcoin.spec"], check=True)
    folder = os.path.join(work, "out", name)
    for source, target in (("README.md", "README.txt"), ("LICENSE", "LICENSE.txt"),
                           ("THIRD-PARTY.txt", "THIRD-PARTY.txt")):
        shutil.copyfile(source, os.path.join(folder, target))
    os.makedirs("builds", exist_ok=True)
    if os.name == "nt":
        made = shutil.make_archive(os.path.join("builds", name + "-windows-x64"), "zip",
                                   os.path.join(work, "out"), name)
    else:
        made = os.path.join("builds", name + "-linux-x64.tar.gz")
        with tarfile.open(made, "w:gz") as t:
            t.add(folder, name)
    print("Built", made)


if __name__ == "__main__":
    main()
