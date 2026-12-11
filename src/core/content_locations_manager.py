# src/core/content_locations_manager.py
import json
import os

class ContentLocationsManager:
    """Gestiona la persistencia de carpetas configuradas para búsqueda de contenido"""
    
    def __init__(self, config_path="content_locations.json"):
        # Se guarda en %LOCALAPPDATA%\BusquedaCarpetas (junto a config.json y al índice).
        # Antes se guardaba junto al código: en el .exe eso es la carpeta temporal de
        # arranque de PyInstaller, que Windows borra al cerrar, y la lista se perdía.
        base = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser("~"), "BusquedaCarpetas")
        os.makedirs(base, exist_ok=True)
        self.config_path = os.path.join(base, config_path)
        legacy = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), config_path)
        if not os.path.exists(self.config_path) and os.path.exists(legacy):
            try:
                import shutil
                shutil.copy2(legacy, self.config_path)
            except OSError:
                pass
        self.locations = self._load()
        self._normalizar_rutas()

    def _normalizar_rutas(self):
        """Unifica '/' y '\\' en las rutas guardadas para no indexar dos veces lo mismo."""
        cambio = False
        vistas = set()
        limpias = []
        for loc in self.locations:
            norm = os.path.normpath(loc.get('path', ''))
            if norm != loc.get('path'):
                loc['path'] = norm
                cambio = True
            if os.path.normcase(norm) in vistas:
                cambio = True
                continue
            vistas.add(os.path.normcase(norm))
            limpias.append(loc)
        self.locations = limpias
        if cambio:
            self.save()

    def _load(self):
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, 'r', encoding='utf-8') as f:
                    locs = json.load(f)
                # Normalizar valores None para que se muestren correctamente en UI
                for loc in locs:
                    if not loc.get('last_indexed'):
                        loc['last_indexed'] = 'Nunca'
                    if not loc.get('last_duration'):
                        loc['last_duration'] = '-'
                return locs
            except:
                return []
        return []

    def save(self):
        try:
            with open(self.config_path, 'w', encoding='utf-8') as f:
                json.dump(self.locations, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[CONTENT] Error guardando config: {e}")

    def add_location(self, path, name):
        # Evitar duplicados (sin importar '/' o '\' ni mayúsculas)
        path = os.path.normpath(path)
        if any(os.path.normcase(loc['path']) == os.path.normcase(path) for loc in self.locations):
            return False
        
        self.locations.append({
            'path': path,
            'name': name,
            'enabled': True,
            'index_content': True,  # V.6.6 - Permite saltar extracción de texto
            'last_indexed': 'Nunca',
            'last_duration': '-'
        })
        self.save()
        return True

    def remove_location(self, path):
        self.locations = [loc for loc in self.locations if loc['path'] != path]
        self.save()

    def get_enabled_locations(self):
        return [loc for loc in self.locations if loc.get('enabled', True)]
