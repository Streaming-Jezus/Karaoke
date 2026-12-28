#!/usr/bin/env python3
"""
Karaoke de escritorio con VLC.
Reproduce audio y vídeo (MP3, WAV, OGG, MP4, MKV...) con el motor de VLC
y muestra la letra sincronizada de un archivo .lrc con el mismo nombre.

Uso con Python: instala VLC y ejecuta  pip install python-vlc  y luego karaoke.py.
Para crear un programa independiente en Windows (sin instalar nada en el PC
del usuario), usa build_windows.bat junto con la carpeta vlc_portable.
"""
import ctypes
import glob
import os
import re
import sys
import json
import queue
import shutil
import subprocess
import tempfile
import threading
import tkinter as tk
import urllib.request
from tkinter import filedialog, messagebox


def _app_dir():
    """Carpeta del programa (en el .exe empaquetado, la carpeta interna de PyInstaller)."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _use_bundled_vlc():
    """Si la carpeta vlc_portable viene con el programa, usa esa copia de VLC."""
    vlc_dir = os.path.join(_app_dir(), "vlc_portable")
    if not os.path.isdir(vlc_dir):
        return
    if sys.platform.startswith("win"):
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(vlc_dir)
        os.environ["PYTHON_VLC_LIB_PATH"] = os.path.join(vlc_dir, "libvlc.dll")
        os.environ["PATH"] = vlc_dir + os.pathsep + os.environ.get("PATH", "")
    else:
        lib_dir = os.path.join(vlc_dir, "lib")
        # libvlccore debe cargarse antes que libvlc para que libvlc la encuentre
        for core in glob.glob(os.path.join(lib_dir, "libvlccore*")):
            try:
                ctypes.CDLL(core, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass
        libs = glob.glob(os.path.join(lib_dir, "libvlc.*"))
        if libs:
            os.environ["PYTHON_VLC_LIB_PATH"] = libs[0]
    plugins = os.path.join(vlc_dir, "plugins")
    os.environ["PYTHON_VLC_MODULE_PATH"] = plugins
    os.environ["VLC_PLUGIN_PATH"] = plugins
    return plugins


BUNDLED_PLUGINS = _use_bundled_vlc()  # debe ejecutarse antes de importar vlc

try:
    import vlc
except Exception as err:
    _root = tk.Tk()
    _root.withdraw()
    messagebox.showerror("Karaoke", f"No se pudo cargar VLC:\n{err}")
    raise SystemExit(1)

BG = "#111111"
AUDIO_EXTS = (".mp3", ".wav", ".ogg", ".flac", ".m4a")

VERSION = "0"  # la compilación automática pone aquí su número
UPDATE_REPO = "TU_USUARIO/karaoke"  # la compilación automática lo rellena
MEDIA_TYPES = [
    ("Audio y vídeo", "*.mp3 *.wav *.ogg *.flac *.m4a *.mp4 *.mkv *.avi *.webm"),
    ("Todos", "*.*"),
]
LRC_TAG = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
PLAYING_STATES = (vlc.State.Opening, vlc.State.Buffering, vlc.State.Playing)
ACTIVE_STATES = PLAYING_STATES + (vlc.State.Paused,)


def _update_asset_name():
    """Nombre del archivo de compilación que corresponde a este sistema."""
    if sys.platform.startswith("win"):
        return "Karaoke-windows.exe"
    if sys.platform == "darwin":
        return "Karaoke-mac.zip"
    return "Karaoke-linux.tar.gz"


def _srt_time(sec):
    """Convierte segundos al formato de tiempo de los subtítulos SRT."""
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_lrc(path):
    """Devuelve una lista [(segundos, texto)] ordenada por tiempo."""
    lines = []
    with open(path, encoding="utf-8", errors="ignore") as f:
        for raw in f:
            text = LRC_TAG.sub("", raw).strip()
            for minutes, seconds in LRC_TAG.findall(raw):
                lines.append((int(minutes) * 60 + float(seconds), text))
    lines.sort(key=lambda item: item[0])
    return lines


def fmt_time(seconds):
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}:{secs:02d}"


def _vlc_diagnostics():
    """Describe qué parte de la copia de VLC se encuentra, para poder depurar."""
    base = _app_dir()
    vlc_dir = os.path.join(base, "vlc_portable")
    plugins = os.path.join(vlc_dir, "plugins")
    n_plugins = len(glob.glob(os.path.join(plugins, "**", "*.dll"), recursive=True))
    libvlc = os.path.isfile(os.path.join(vlc_dir, "libvlc.dll"))
    return (f"Carpeta del programa:\n{base}\n\n"
            f"Existe vlc_portable: {os.path.isdir(vlc_dir)}\n"
            f"Existe libvlc.dll: {libvlc}\n"
            f"Plugins encontrados: {n_plugins}")


def _create_vlc_instance():
    options = ["--no-video-title-show", "--avcodec-hw=none"]  # decodificación por software: más estable
    if BUNDLED_PLUGINS:
        options.append(f"--plugin-path={BUNDLED_PLUGINS}")
    instance = vlc.Instance(*options)
    if instance is None:
        raise RuntimeError("VLC no pudo iniciarse.\n\n" + _vlc_diagnostics())
    return instance


class Karaoke:
    def __init__(self, root):
        self.root = root
        self.queue = []      # rutas de los archivos en cola
        self.current = -1    # posición en la cola del archivo cargado
        self.lyrics = []

        self.instance = _create_vlc_instance()
        self.player = self.instance.media_player_new()
        self.player.audio_set_volume(80)

        root.title(f"Karaoke (compilación {VERSION})")
        root.geometry("1040x660")
        root.minsize(760, 520)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)

        self._build_ui()
        self.fullscreen = False
        self.video_mode = False
        self.current_is_audio = False
        self.want_vlc_fullscreen = False  # pantalla completa de VLC pendiente de aplicar
        root.bind("<F11>", self.toggle_fullscreen)
        root.bind("<Escape>", self.exit_fullscreen)
        root.bind("<space>", self._space_key)
        root.bind("<n>", self._next_key)
        root.bind("<N>", self._next_key)
        self._tick()
        self.update_queue = queue.Queue()
        if VERSION != "0" and "TU_USUARIO" not in UPDATE_REPO:
            threading.Thread(target=self._check_update, daemon=True).start()
            self.root.after(200, self._poll_update)

    # ---------- interfaz ----------
    def _build_ui(self):
        top = self.top_bar = tk.Frame(self.root, bg=BG)
        top.pack(side="top", fill="x", padx=12, pady=10)
        tk.Button(top, text="Añadir archivos", command=self.add_files).pack(side="left")
        tk.Button(top, text="Cargar letra (.lrc)", command=self.pick_lrc).pack(side="left", padx=6)
        tk.Button(top, text="Pantalla completa", command=self.toggle_fullscreen).pack(side="left", padx=6)
        tk.Button(top, text="Solo vídeo", command=self.toggle_video_mode).pack(side="left", padx=6)
        self.title_var = tk.StringVar(value="Añade canciones o vídeos para empezar")
        tk.Label(top, textvariable=self.title_var, bg=BG, fg="#aaaaaa").pack(side="left", padx=10)

        bottom = self.bottom_bar = tk.Frame(self.root, bg=BG)
        bottom.pack(side="bottom", fill="x", padx=12, pady=12)
        self.play_btn = tk.Button(bottom, text="Reproducir", width=11, command=self.toggle_play)
        self.play_btn.pack(side="left")
        tk.Button(bottom, text="Parar", width=8, command=self.stop).pack(side="left", padx=6)
        tk.Button(bottom, text="Siguiente", width=9, command=self.next_item).pack(side="left")
        self.time_var = tk.StringVar(value="0:00")
        tk.Label(bottom, textvariable=self.time_var, bg=BG, fg="#ffffff",
                 font=("Helvetica", 14)).pack(side="left", padx=14)
        tk.Label(bottom, text="Volumen", bg=BG, fg="#ffffff").pack(side="left", padx=(20, 4))
        volume = tk.Scale(bottom, from_=0, to=100, orient="horizontal", length=160,
                          bg=BG, fg="#ffffff", highlightthickness=0,
                          command=lambda v: self.player.audio_set_volume(int(float(v))))
        volume.set(80)
        volume.pack(side="left")

        side = self.side_panel = tk.Frame(self.root, bg=BG)
        side.pack(side="right", fill="y", padx=(0, 12), pady=(0, 6))
        tk.Label(side, text="Cola", bg=BG, fg="#ffffff",
                 font=("Helvetica", 14, "bold")).pack(anchor="w")
        self.visible = []
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refresh_queue())
        tk.Label(side, text="Buscar canción", bg=BG, fg="#ffffff").pack(anchor="w")
        search = tk.Entry(side, textvariable=self.search_var, width=30, bg="#222222",
                          fg="#ffffff", insertbackground="#ffffff", relief="flat")
        search.pack(fill="x", pady=(0, 6))
        search.bind("<Return>", self._play_first_match)
        self.listbox = tk.Listbox(side, width=30, bg="#222222", fg="#ffffff",
                                  selectbackground="#555555", highlightthickness=0,
                                  activestyle="none")
        self.listbox.pack(fill="y", expand=True)
        self.listbox.bind("<Double-Button-1>", self._play_selected)
        tk.Button(side, text="Quitar seleccionada", command=self.remove_selected).pack(fill="x", pady=(6, 0))

        center = self.center = tk.Frame(self.root, bg=BG)
        center.pack(expand=True, fill="both", padx=20, pady=(0, 6))

        # La letra va debajo del vídeo
        lyrics = self.lyrics_frame = tk.Frame(center, bg=BG)
        lyrics.pack(side="bottom", fill="x", pady=(8, 0))
        self.prev_var, self.cur_var, self.next_var = tk.StringVar(), tk.StringVar(), tk.StringVar()
        tk.Label(lyrics, textvariable=self.prev_var, bg=BG, fg="#666666",
                 font=("Helvetica", 18), wraplength=780).pack(pady=2)
        tk.Label(lyrics, textvariable=self.cur_var, bg=BG, fg="#ffd400",
                 font=("Helvetica", 30, "bold"), wraplength=780).pack(pady=8)
        tk.Label(lyrics, textvariable=self.next_var, bg=BG, fg="#666666",
                 font=("Helvetica", 18), wraplength=780).pack(pady=2)

        # Zona donde VLC dibuja el vídeo
        self.video = tk.Frame(center, bg="black")
        self.video.bind("<Configure>", self._fit_video)

    # ---------- cola ----------
    def add_files(self):
        paths = filedialog.askopenfilenames(title="Elige canciones o vídeos", filetypes=MEDIA_TYPES)
        if not paths:
            return
        first_new = len(self.queue)
        self.queue.extend(paths)
        self._refresh_queue()
        if self.current == -1:
            self._load(first_new)

    def _refresh_queue(self):
        texto = self.search_var.get().strip().lower()
        self.visible = []  # posiciones en la cola que se ven en la lista
        self.listbox.delete(0, "end")
        for i, path in enumerate(self.queue):
            name = os.path.splitext(os.path.basename(path))[0]
            if texto and texto not in name.lower():
                continue
            self.visible.append(i)
            self.listbox.insert("end", ("▶ " if i == self.current else "   ") + name)
        if self.current in self.visible:
            self.listbox.see(self.visible.index(self.current))

    def _play_selected(self, _event=None):
        sel = self.listbox.curselection()
        if sel:
            self._load(self.visible[sel[0]], autoplay=True)

    def _play_first_match(self, _event=None):
        if self.visible:
            self._load(self.visible[0], autoplay=True)

    def remove_selected(self):
        sel = self.listbox.curselection()
        if not sel:
            return
        idx = self.visible[sel[0]]
        if idx == self.current:
            self.stop()
            self.current = -1
            self.lyrics = []
            self.title_var.set("Añade canciones o vídeos para empezar")
        elif idx < self.current:
            self.current -= 1
        del self.queue[idx]
        self._refresh_queue()

    def next_item(self):
        if self.current + 1 < len(self.queue):
            self._load(self.current + 1, autoplay=self.player.get_state() in ACTIVE_STATES)

    def _load(self, index, autoplay=False):
        """Carga el archivo de la cola en la posición index (y lo reproduce si autoplay)."""
        self.player.stop()
        self.current = index
        path = self.queue[index]
        self.title_var.set(os.path.splitext(os.path.basename(path))[0])
        self.lyrics = []
        lrc = os.path.splitext(path)[0] + ".lrc"
        if os.path.exists(lrc):
            self.load_lyrics(lrc)
        self.current_is_audio = path.lower().endswith(AUDIO_EXTS)
        self.want_vlc_fullscreen = self.video_mode and not self.current_is_audio
        self.player.set_media(self._make_media(path))
        self._update_lyrics_strip()
        self._refresh_queue()
        if autoplay:
            self._play()

    # ---------- letra ----------
    def pick_lrc(self):
        path = filedialog.askopenfilename(
            title="Elige la letra",
            filetypes=[("Letra sincronizada", "*.lrc"), ("Todos", "*.*")])
        if path:
            self.load_lyrics(path)
            if self.current != -1 and not self.current_is_audio:
                # con vídeo la letra va sobre la imagen: hay que volver a preparar el vídeo
                playing = self.player.get_state() in ACTIVE_STATES
                self.player.stop()
                self.player.set_media(self._make_media(self.queue[self.current]))
                if playing:
                    self._play()

    def load_lyrics(self, path):
        try:
            self.lyrics = parse_lrc(path)
        except OSError as err:
            messagebox.showerror("Error", f"No se pudo leer la letra:\n{err}")
            return
        if not self.lyrics:
            messagebox.showwarning("Letra", "No encontré líneas con tiempo, como [00:12.00].")

    # ---------- reproducción ----------
    def _attach_video(self):
        """Indica a VLC en qué ventana dibujar el vídeo."""
        handle = self.video.winfo_id()
        if sys.platform.startswith("win"):
            self.player.set_hwnd(handle)
        elif sys.platform == "darwin":
            self.player.set_nsobject(handle)
        else:
            self.player.set_xwindow(handle)

    def _play(self):
        self.player.play()

    def toggle_play(self):
        if self.current == -1:
            if self.queue:
                self._load(0, autoplay=True)
            return
        state = self.player.get_state()
        if state == vlc.State.Paused:
            self.player.set_pause(0)
        elif state in PLAYING_STATES:
            self.player.set_pause(1)
        else:
            self._play()

    def stop(self):
        self.player.stop()

    # ---------- bucle de actualización ----------
    def _tick(self):
        # VLC puede rechazar la pantalla completa si su ventana aún no existe: se reintenta
        if self.want_vlc_fullscreen and not self.current_is_audio \
                and self.player.get_state() in PLAYING_STATES:
            self.player.set_fullscreen(True)
            if self.player.get_fullscreen():
                self.want_vlc_fullscreen = False
        state = self.player.get_state()
        if state == vlc.State.Error:
            # error de reproducción: se detiene sin avanzar, para no abrir ventanas en cadena
            self.stop()
        elif state == vlc.State.Ended:
            # terminó: pasa al siguiente de la cola
            if self.current + 1 < len(self.queue):
                self._load(self.current + 1, autoplay=True)
            else:
                self.stop()
        t = max(self.player.get_time(), 0) / 1000
        self.time_var.set(fmt_time(t))
        self.play_btn.config(text="Pausa" if self.player.get_state() in PLAYING_STATES else "Reproducir")
        self._show_lyrics(t)
        self.root.after(100, self._tick)

    def _show_lyrics(self, t):
        if not self.lyrics:
            self.prev_var.set("")
            self.cur_var.set("Sin letra: pulsa «Cargar letra (.lrc)»"
                             if self.current != -1 and not self.video_mode else "")
            self.next_var.set("")
            return
        i = -1  # índice de la línea actual
        for idx, (when, _) in enumerate(self.lyrics):
            if when <= t:
                i = idx
            else:
                break
        self.prev_var.set(self.lyrics[i - 1][1] if i >= 1 else "")
        self.cur_var.set(self.lyrics[i][1] if i >= 0 else "♪")
        self.next_var.set(self.lyrics[i + 1][1] if i + 1 < len(self.lyrics) else "")

    def _make_media(self, path):
        """Crea el medio de VLC; en vídeos añade la letra como subtítulos sobre la imagen."""
        media = self.instance.media_new(path)
        if self.lyrics and not self.current_is_audio:
            sub = self._write_subtitles()
            if sub:
                media.add_option(f":sub-file={sub}")
        return media

    def _write_subtitles(self):
        """Crea un archivo .srt con la letra para que VLC la muestre sobre el vídeo."""
        items = [(t, txt) for t, txt in self.lyrics if txt]
        if not items:
            return None
        blocks = []
        for i, (start, text) in enumerate(items):
            end = items[i + 1][0] if i + 1 < len(items) else start + 5
            blocks.append(f"{i + 1}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
        fd, path = tempfile.mkstemp(suffix=".srt")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(blocks))
        return path

    def _update_lyrics_strip(self):
        """La franja de letra solo se usa con audio; con vídeo la letra va sobre la imagen."""
        if self.current_is_audio or self.current == -1:
            self.lyrics_frame.pack(side="bottom", fill="x", pady=(8, 0))
        else:
            self.lyrics_frame.pack_forget()

    def toggle_fullscreen(self, _event=None):
        if self.video_mode:
            self.set_video_mode(False)
        else:
            self.set_fullscreen(not self.fullscreen)

    def exit_fullscreen(self, _event=None):
        if self.video_mode:
            self.set_video_mode(False)
        else:
            self.set_fullscreen(False)

    def _resize_vlc_child(self, w, h):
        """En Windows, ajusta la ventana que VLC dibuja dentro del marco al tamaño actual del marco."""
        if not sys.platform.startswith("win"):
            return
        user32 = ctypes.windll.user32
        user32.GetWindow.restype = ctypes.c_void_p
        user32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.MoveWindow.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_bool]
        child = user32.GetWindow(self.video.winfo_id(), 5)  # 5 = GW_CHILD
        if child:
            user32.MoveWindow(child, 0, 0, w, h, True)

    def _fit_video(self, event=None):
        """Mantiene el vídeo del tamaño del marco; en modo vídeo además recorta los bordes."""
        if event is None or event.width <= 0 or event.height <= 0:
            return
        self._resize_vlc_child(event.width, event.height)
        if self.video_mode:
            self.player.video_set_crop_geometry(f"{event.width}:{event.height}")

    def toggle_video_mode(self, _event=None):
        self.set_video_mode(not self.video_mode)

    def set_video_mode(self, on):
        """Modo vídeo: oculta los controles y deja el vídeo a pantalla completa."""
        self.video_mode = on
        self.want_vlc_fullscreen = on
        self.player.set_fullscreen(on)
        if on:
            self.top_bar.pack_forget()
            self.bottom_bar.pack_forget()
            self.side_panel.pack_forget()
            self.center.pack_configure(padx=0, pady=0)
            self.set_fullscreen(True)
            self.root.focus_set()
        else:
            self.center.pack_configure(padx=20, pady=(0, 6))
            self.top_bar.pack(side="top", fill="x", padx=12, pady=10, before=self.center)
            self.bottom_bar.pack(side="bottom", fill="x", padx=12, pady=12, before=self.center)
            self.side_panel.pack(side="right", fill="y", padx=(0, 12), pady=(0, 6), before=self.center)
            self.player.video_set_crop_geometry(None)
            self.set_fullscreen(False)

    def _space_key(self, _event=None):
        if self.video_mode:
            self.toggle_play()
            return "break"

    def _next_key(self, _event=None):
        if self.video_mode:
            self.next_item()
            return "break"

    def set_fullscreen(self, on):
        self.fullscreen = on
        self.root.attributes("-fullscreen", on)

    # ---------- actualizaciones ----------
    def _check_update(self):
        """Hilo en segundo plano: busca en GitHub una compilación más nueva."""
        try:
            url = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
            req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.load(resp)
            latest = int(data["tag_name"].rsplit("-", 1)[-1])
            if latest <= int(VERSION):
                return
            wanted = _update_asset_name()
            for asset in data["assets"]:
                if asset["name"] == wanted:
                    self.update_queue.put({"tipo": "nueva", "latest": latest,
                                           "url": asset["browser_download_url"],
                                           "name": wanted})
                    return
        except Exception:
            pass  # sin conexión o sin compilaciones nuevas: no molesta al usuario

    def _poll_update(self):
        """Revisa cada 200 ms los mensajes del hilo de actualización."""
        try:
            msg = self.update_queue.get_nowait()
        except queue.Empty:
            pass
        else:
            self._handle_update_msg(msg)
        self.root.after(200, self._poll_update)

    def _handle_update_msg(self, msg):
        if msg["tipo"] == "nueva":
            if messagebox.askyesno("Karaoke", f"Hay una versión nueva (compilación {msg['latest']}).\n"
                                              "¿Quieres descargarla ahora?"):
                threading.Thread(target=self._download_update, args=(msg,), daemon=True).start()
        elif msg["tipo"] == "descargada":
            self._install_update(msg["path"])
        elif msg["tipo"] == "error":
            messagebox.showerror("Karaoke", msg["texto"])

    def _download_update(self, msg):
        """Hilo en segundo plano: descarga la nueva compilación."""
        try:
            if sys.platform.startswith("win"):
                folder = tempfile.gettempdir()
            else:
                folder = os.path.join(os.path.expanduser("~"), "Downloads")
            os.makedirs(folder, exist_ok=True)
            dest = os.path.join(folder, msg["name"])
            with urllib.request.urlopen(msg["url"], timeout=60) as resp, open(dest, "wb") as f:
                shutil.copyfileobj(resp, f)
            self.update_queue.put({"tipo": "descargada", "path": dest})
        except Exception as err:
            self.update_queue.put({"tipo": "error",
                                   "texto": f"No se pudo descargar la actualización:\n{err}"})

    def _install_update(self, path):
        if sys.platform.startswith("win") and getattr(sys, "frozen", False):
            # Windows no deja reemplazar un .exe abierto: un script lo cambia al cerrar el programa
            current = sys.executable
            bat = os.path.join(tempfile.gettempdir(), "karaoke_update.bat")
            with open(bat, "w", encoding="utf-8") as f:
                f.write("@echo off\n"
                        "ping -n 4 127.0.0.1 >nul\n"
                        f'move /y "{path}" "{current}"\n'
                        f'start "" "{current}"\n'
                        'del "%~f0"\n')
            subprocess.Popen(["cmd", "/c", bat], creationflags=subprocess.CREATE_NO_WINDOW)
            self.close()
        else:
            messagebox.showinfo("Karaoke", f"La actualización se ha descargado en:\n{path}\n\n"
                                "Ciérrala y sustituye el programa por esta versión.")
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.Popen([opener, os.path.dirname(path)])

    def close(self):
        self.player.stop()
        self.player.release()
        self.instance.release()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    try:
        Karaoke(root)
    except RuntimeError as err:
        messagebox.showerror("Karaoke", str(err))
        root.destroy()
        raise SystemExit(1)
    root.mainloop()
