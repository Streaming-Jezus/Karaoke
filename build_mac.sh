#!/bin/bash
# Compila Karaoke para Mac (lo usa GitHub Actions).
# Requiere VLC instalado en /Applications/VLC.app (brew install --cask vlc).
set -e
cd "$(dirname "$0")"

pip install python-vlc pyinstaller

# Copiar VLC dentro del programa: vlc_portable/lib + vlc_portable/plugins
# (es la estructura que karaoke.py busca al arrancar).
rm -rf vlc_portable
mkdir -p vlc_portable/lib
cp -R /Applications/VLC.app/Contents/MacOS/lib/. vlc_portable/lib/
cp -R /Applications/VLC.app/Contents/MacOS/plugins vlc_portable/plugins

python -m PyInstaller --noconfirm --windowed --name Karaoke \
  --add-data "vlc_portable:vlc_portable" karaoke.py
