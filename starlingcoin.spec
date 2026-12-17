# Packages the desktop wallet and the server program into one folder.
# Build on the system you're targeting:  pyinstaller --noconfirm starlingcoin.spec
import os
import sys

from PySide6.QtGui import QGuiApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, SPECPATH)
import mascot
import starlingcoin

app = QGuiApplication([])
os.makedirs(os.path.join(SPECPATH, "build"), exist_ok=True)
icon = os.path.join(SPECPATH, "build", "icon.ico" if os.name == "nt" else "icon.png")
if os.name == "nt":
    mascot.save_ico(icon)
else:
    assert mascot.picture(256).save(icon)

data = [(name, ".") for name in ("network.json", "seeds.txt", "wordlist.txt", "LICENSE")]
skip = ["tkinter", "unittest", "pydoc", "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick"]


def analyse(script):
    return Analysis([script], pathex=[SPECPATH], datas=data, excludes=skip)


def program(a, name, console):
    # Drop large Qt files this wallet never uses.
    unused = ("opengl32sw", "Qt6Pdf", "Qt6Quick", "Qt6Qml", "Qt6Network", "Qt6VirtualKeyboard",
              "qtvirtualkeyboard", "/tls/", "/networkinformation/", "qpdf",
              "platformthemes/", "plugins/generic/", "wayland", "wlshell", "eglfs", "linuxfb", "/libqvnc", "vkkhrdisplay", "libgtk",
              "libgdk", "libatk", "libatspi", "libpango", "libcairo", "libpixman", "libharfbuzz",
              "libepoxy", "libgio-", "libkrb5", "libgssapi", "libk5crypto", "libkrb5support", "libcom_err",
              "libxcomposite", "libxdamage", "libxinerama", "libdatrie", "libfribidi", "libgraphite",
              "libjpeg.so", "libkeyutils", "libthai")
    keep = lambda entry: not any(u.lower() in "/" + entry[0].replace("\\", "/").lower() for u in unused)
    a.binaries = [b for b in a.binaries if keep(b)]
    a.datas = [d for d in a.datas if "translations" not in d[0]]
    return EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name=name, console=console,
               icon=icon if os.name == "nt" else None, strip=os.name != "nt", upx=False, contents_directory="app")


qt, server = analyse("starlingcoin_qt.py"), analyse("starlingcoind.py")
qt_exe, server_exe = program(qt, "starlingcoin-qt", False), program(server, "starlingcoind", True)
COLLECT(qt_exe, qt.binaries, qt.datas, server_exe, server.binaries, server.datas,
        name=f"starlingcoin-{starlingcoin.VERSION}", strip=os.name != "nt", upx=False)
