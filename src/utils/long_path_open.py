"""Apertura de archivos/carpetas con soporte para rutas largas (> 260 caracteres) en Windows.

os.startfile / ShellExecute fallan con WinError 122 ("El área de datos transferida a una
llamada del sistema es demasiado pequeña") cuando la ruta completa supera MAX_PATH (260).
El Shell de Windows no admite rutas largas aunque LongPathsEnabled esté activo.

Si la ruta tiene 260 caracteres o más, se abre directamente por una ruta corta:
1. Ruta corta 8.3 (GetShortPathNameW), si el volumen la soporta.
2. Unión de directorio (junction) en %LOCALAPPDATA%\\BusquedaCarpetas\\rutas\\<hash> que
   apunta a la carpeta padre, y apertura a través de ella. Solo es un enlace (0 bytes), no
   copia nada: si el archivo se edita, se guarda en el original.
"""
import hashlib
import os
import subprocess
import sys
import tempfile

MAX_PATH = 260
_CREATE_NO_WINDOW = 0x08000000


def _short_path(path):
    """Devuelve la ruta corta 8.3 o None si no está disponible."""
    try:
        import ctypes
        from ctypes import wintypes

        GetShortPathNameW = ctypes.windll.kernel32.GetShortPathNameW
        GetShortPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        GetShortPathNameW.restype = wintypes.DWORD

        long_prefixed = path if path.startswith('\\\\?\\') else '\\\\?\\' + os.path.abspath(path)
        needed = GetShortPathNameW(long_prefixed, None, 0)
        if not needed:
            return None
        buf = ctypes.create_unicode_buffer(needed)
        if not GetShortPathNameW(long_prefixed, buf, needed):
            return None
        short = buf.value
        if short.startswith('\\\\?\\'):
            short = short[4:]
        if len(short) < MAX_PATH and short != path:
            return short
    except Exception:
        pass
    return None


def _junction_for(folder):
    """Crea (o reutiliza) una unión corta en %TEMP% que apunta a `folder`."""
    # Carpeta propia de la app (fuera de %TEMP%, para que los limpiadores no la recorran)
    base = os.path.join(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir(),
                        'BusquedaCarpetas', 'rutas')
    os.makedirs(base, exist_ok=True)
    link = os.path.join(base, hashlib.md5(folder.lower().encode('utf-8')).hexdigest()[:8])

    if os.path.lexists(link):
        try:
            if os.path.normcase(os.path.realpath(link)) == os.path.normcase(os.path.realpath(folder)):
                return link
        except OSError:
            pass
        try:
            os.rmdir(link)  # Quita solo la unión, nunca el contenido del destino
        except OSError:
            return None

    result = subprocess.run(
        ['cmd', '/c', 'mklink', '/J', link, folder],
        capture_output=True, creationflags=_CREATE_NO_WINDOW,
    )
    return link if result.returncode == 0 and os.path.isdir(link) else None


def _open_via_junction(path):
    """Abre `path` a través de una unión corta. Devuelve True si lo logró."""
    try:
        path = os.path.abspath(path)
        if os.path.isdir(path):
            link = _junction_for(path)
            target = link
        else:
            parent, name = os.path.split(path)
            link = _junction_for(parent)
            target = os.path.join(link, name) if link else None
        if not target or len(target) >= MAX_PATH or not os.path.exists(target):
            return False
        os.startfile(target)
        return True
    except Exception:
        return False


def open_path(path):
    """Abre un archivo o carpeta con la aplicación predeterminada (rutas largas incluidas).

    Lanza la excepción original si ningún método funciona.
    """
    if sys.platform != 'win32':
        opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
        subprocess.Popen([opener, path])
        return

    path = os.path.normpath(path)

    # Ruta larga: NO intentar primero la ruta original. Con algunos visores (p. ej. Nitro
    # ya abierto, vía DDE) os.startfile "tiene éxito" pero el visor recibe la ruta larga
    # y muestra "no se ha podido abrir". Se usa directamente una ruta corta equivalente.
    if len(path) >= MAX_PATH:
        short = _short_path(path)
        if short:
            try:
                os.startfile(short)
                return
            except OSError:
                pass
        if _open_via_junction(path):
            return

    os.startfile(path)
