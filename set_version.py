"""Pone el número de compilación y el repositorio en karaoke.py (lo usa GitHub Actions)."""
import re
import sys

build, repo = sys.argv[1], sys.argv[2]
with open("karaoke.py", encoding="utf-8") as f:
    src = f.read()
src = re.sub(r'^VERSION = .*$', f'VERSION = "{build}"', src, count=1, flags=re.M)
src = re.sub(r'^UPDATE_REPO = .*$', f'UPDATE_REPO = "{repo}"', src, count=1, flags=re.M)
with open("karaoke.py", "w", encoding="utf-8") as f:
    f.write(src)
print(f"Compilación {build} para {repo}")
