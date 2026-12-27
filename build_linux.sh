#!/bin/bash
# Compila Karaoke para Linux (lo usa GitHub Actions).
# Requiere VLC, python3-tk y python3-venv instalados con apt.
set -e
cd "$(dirname "$0")"

# Entorno virtual con acceso al tkinter del sistema.
python3 -m venv --system-site-packages .buildenv
.buildenv/bin/pip install python-vlc pyinstaller

# Copiar VLC dentro del programa: vlc_portable/lib + vlc_portable/plugins
# (es la estructura que karaoke.py busca al arrancar).
rm -rf vlc_portable
mkdir -p vlc_portable/lib
for f in /usr/lib/x86_64-linux-gnu/libvlc.so* /usr/lib/x86_64-linux-gnu/libvlccore.so*; do
  cp -L "$f" "vlc_portable/lib/$(basename "$f")"
done
cp -r /usr/lib/x86_64-linux-gnu/vlc/plugins vlc_portable/plugins

.buildenv/bin/python -m PyInstaller --noconfirm --onefile --windowed --name Karaoke \
  --add-data "vlc_portable:vlc_portable" karaoke.py

tar -czf Karaoke-linux.tar.gz -C dist Karaoke
