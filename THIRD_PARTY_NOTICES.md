# Third-party notices

This project is licensed under the GNU General Public License v3 (see `LICENSE`).
The released exe bundles the components below.

## PySide6 and Qt 6.12.1

- Used: `PySide6-Essentials` 6.12.1 (the Qt for Python bindings) and the Qt 6.12.1
  libraries it ships (Qt Core, Gui and Widgets, with the platform, style and image
  format plug-ins).
- Licence: used under the **GNU GPL v3** (Qt and PySide6 are also available under a
  commercial licence and, for some modules, the LGPL; this project uses the GPL
  option).
- Source code: PySide6 at <https://pypi.org/project/PySide6/> (source distribution)
  and <https://code.qt.io/cgit/pyside/pyside-setup.git/>; Qt at
  <https://code.qt.io/cgit/qt/>. The project home is <https://www.qt.io/>.
- Because the exe bundles Qt under the GPL, the complete source of this project is
  in this repository under the same licence.

## PyInstaller 6.22.3

- Used only to build the exe in CI; its bootloader is included in the exe.
- Licence: GPL-2.0-or-later **with a special exception** that lets the bootloader
  be bundled into an executable of any licence.
- Source: <https://github.com/pyinstaller/pyinstaller>

## Python

- The exe contains the CPython 3.12 runtime, under the Python Software Foundation
  License: <https://docs.python.org/3/license.html>

This list is kept by hand. If a build adds or drops a component, update it.
