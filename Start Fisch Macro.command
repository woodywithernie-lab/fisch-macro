#!/bin/bash
# Double-click this file to open Fisch Macro. The first time on a Mac it also sets itself up.
cd "$(dirname "$0")" || exit 1
done_with() { echo; read -n 1 -s -r -p "Press any key to close this window."; echo; exit "$1"; }
if ! .venv/bin/python -c "import mss, pynput, Quartz, AppKit, ApplicationServices" 2>/dev/null; then
  if ! xcode-select -p >/dev/null 2>&1; then
    xcode-select --install
    echo "macOS is asking to install its Command Line Tools. Click Install, wait until it is done,"
    echo "then open this file again."
    done_with 1
  fi
  echo "Setting up. This happens once and needs the internet."
  /usr/bin/python3 -m venv --clear .venv &&
  .venv/bin/python -m pip install --quiet --upgrade pip &&
  .venv/bin/python -m pip install --quiet "mss==10.2.0" "pynput==1.8.2" "pyobjc-framework-Cocoa==11.1" \
    "pyobjc-framework-Quartz==11.1" "pyobjc-framework-ApplicationServices==11.1" ||
  { echo "Setting up failed. The message above says why."; done_with 1; }
fi
.venv/bin/python fisch_app.py || done_with 1
