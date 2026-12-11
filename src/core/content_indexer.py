# src/core/content_indexer.py - Motor de Indexación V.9.0 (PERSISTENCE RELOADED)
import os
import sqlite3
import threading
import time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import logging

try:
    from pypdf import PdfReader
    import docx
    import openpyxl
except ImportError:
    PdfReader = None
    docx = None
    openpyxl = None

class ContentIndexer:
    def __init__(self, app=None):
        self.app = app
        app_data = os.environ.get('LOCALAPPDATA', os.environ.get('APPDATA', os.path.expanduser("~")))
        self.db_path = os.path.join(app_data, "BusquedaCarpetas", "content_index.db")
        self.db_lock = threading.Lock()
        self.stop_requested = False
        self._init_db()

    def _init_db(self):
        with self.db_lock:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            cursor.execute('PRAGMA journal_mode = WAL')
            cursor.execute('PRAGMA synchronous = NORMAL')
            cursor.execute('PRAGMA cache_size = -10000')
            cursor.execute('''CREATE TABLE IF NOT EXISTS file_metadata (
                path TEXT PRIMARY KEY, mtime REAL, indexed_at TIMESTAMP)''')
            cursor.execute('CREATE VIRTUAL TABLE IF NOT EXISTS content_fts USING fts5(path, content)')
            conn.commit()
            conn.close()

    def stop_indexing(self):
        self.stop_requested = True

    def _extract_text(self, file_path):
        try:
            ext = os.path.splitext(file_path)[1].lower()
            text = ""
            if ext == '.pdf' and PdfReader:
                reader = PdfReader(file_path)
                text = " ".join([p.extract_text() or "" for p in reader.pages[:10]])
            elif ext == '.docx' and docx:
                doc = docx.Document(file_path)
                text = " ".join([p.text for p in doc.paragraphs[:100] if p.text.strip()])
            elif ext == '.xlsx' and openpyxl:
                wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
                texts = []
                for sheet in list(wb.worksheets)[:2]:
                    for row in sheet.iter_rows(max_row=500, values_only=True):
                        if self.stop_requested: break
                        texts.extend([str(c) for c in row if c is not None])
                text = " ".join(texts)
            elif ext in ['.txt', '.py', '.sql', '.csv']:
                with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                    text = f.read(10000)
            return text.strip()
        except: return ""
    def _parse_advanced_query(self, query):
        """Traduce sintaxis estilo Google a sintaxis FTS5 válida"""
        import re
        if not query: return ""
        
        # 1. Tokenizar respetando comillas y prefijos (+, -)
        # Este regex captura: "frases exactas", términos con +/- o términos normales con wildcard
        tokens = re.findall(r'\"[^\"]+\"|[-+]\S+|\S+', query)
        
        parsed_parts = []
        for token in tokens:
            # Limpiar caracteres que rompen FTS5 si están al final
            token = token.rstrip('*+- ')
            if not token: continue

            # Caso NOT literal
            if token.upper() == "NOT":
                parsed_parts.append("NOT")
                continue
                
            # Caso Exclusión (-)
            if token.startswith("-"):
                term = token[1:]
                if term:
                    # En FTS5, el operador NOT requiere un término a la izquierda.
                    # Si es el primer token, lo manejaremos al final.
                    parsed_parts.append(f"NOT {term}")
                continue
                
            # Caso Obligatoriedad (+)
            if token.startswith("+"):
                term = token[1:]
                if term:
                    parsed_parts.append(term)
                continue
                
            # Término normal o frase
            # Términos con guión interno (radicados tipo "2022-464") rompen la sintaxis
            # de columna/exclusión de FTS5 si van sin comillas (ej: "no such column: 464").
            # Se envuelven en comillas para forzarlos a coincidencia de frase literal.
            if not (token.startswith('"') and token.endswith('"')) and ('-' in token or ':' in token):
                token = f'"{token}"'
            parsed_parts.append(token)
            
        # 2. Correcciones finales para FTS5
        if not parsed_parts: return ""
        
        # FTS5 no permite que NOT sea el primer término.
        # Si la consulta empieza con NOT, intentamos encontrar el primer término positivo y moverlo al inicio.
        if parsed_parts[0].startswith("NOT"):
            # Buscar el primer término que no sea un NOT
            first_pos = next((i for i, t in enumerate(parsed_parts) if not t.startswith("NOT")), None)
            if first_pos is not None:
                # Mover el término positivo al inicio
                pos_term = parsed_parts.pop(first_pos)
                parsed_parts.insert(0, pos_term)
            else:
                # Si TODO es negativo, FTS5 no puede procesarlo solo. 
                # Podríamos ignorar el primer NOT o dejarlo fallar.
                # Aquí simplemente quitamos el prefijo NOT para que busque algo.
                parsed_parts[0] = parsed_parts[0].replace("NOT ", "")

        return " ".join(parsed_parts)

    def search(self, query, search_field=None, extension=None):
        """Busca texto/nombres y devuelve resultados en el formato esperado por la UI"""
        if not query: return []
        if search_field == "path":
            return self._search_by_name(query, extension)
        try:
            with self.db_lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                # Búsqueda AVANZADA por CONTENIDO
                advanced_query = self._parse_advanced_query(query)
                final_match = f"content:({advanced_query})"
                
                sql = """
                    SELECT f.path, snippet(content_fts, 1, '<b>', '</b>', '...', 64), m.mtime 
                    FROM content_fts f
                    LEFT JOIN file_metadata m ON f.path = m.path
                    WHERE f.content_fts MATCH ?
                """
                params = [final_match]
                
                if extension and extension != "all":
                    sql += " AND f.path LIKE ?"
                    params.append(f"%{extension}")
                
                sql += " ORDER BY rank LIMIT 10000"
                
                try:
                    cursor.execute(sql, params)
                except sqlite3.OperationalError:
                    # Fallback a búsqueda simple
                    simple_query = query.replace('"', '').replace('*', '')
                    sql_fallback = """
                        SELECT f.path, snippet(content_fts, 1, '<b>', '</b>', '...', 64), m.mtime 
                        FROM content_fts f
                        LEFT JOIN file_metadata m ON f.path = m.path
                        WHERE f.content_fts MATCH ?
                    """
                    params_fallback = [f"content:{simple_query}*"]
                    if extension and extension != "all":
                        sql_fallback += " AND f.path LIKE ?"
                        params_fallback.append(f"%{extension}")
                    sql_fallback += " ORDER BY rank LIMIT 10000"
                    cursor.execute(sql_fallback, params_fallback)

                rows = cursor.fetchall()
                conn.close()
                
                results = []
                seen = set()
                for path, snippet, mtime in rows:
                    is_folder = (snippet == "[FOLDER]")
                    norm_path = os.path.normpath(path)
                    key = os.path.normcase(norm_path)
                    if key in seen:
                        continue  # Misma ruta repetida en el índice
                    seen.add(key)
                    results.append({
                        'name': os.path.basename(norm_path),
                        'path': norm_path,
                        'abs_path': norm_path,
                        'snippet': snippet if not is_folder else "",
                        'is_folder': is_folder,
                        'mtime': mtime
                    })
                return results
        except Exception as e:
            print(f"[SEARCH] Error: {e}")
            return []

    def _search_by_name(self, query, extension=None):
        """Busca archivos/carpetas cuyo NOMBRE contiene `query` (fase Nitro).

        Usa solo la tabla simple de rutas (file_metadata), sin tocar el texto de los
        documentos. Las carpetas se guardan con mtime = 0.
        """
        try:
            with self.db_lock:
                conn = sqlite3.connect(self.db_path)
                sql = "SELECT path, mtime FROM file_metadata WHERE path LIKE ?"
                params = [f"%{query}%"]
                if extension and extension != "all":
                    sql += " AND path LIKE ?"
                    params.append(f"%{extension}")
                rows = conn.execute(sql + " ORDER BY path", params).fetchall()
                conn.close()
        except Exception as e:
            print(f"[SEARCH] Error búsqueda por nombre: {e}")
            return []

        q = query.lower()
        results, seen = [], set()
        for path, mtime in rows:
            norm_path = os.path.normpath(path)
            name = os.path.basename(norm_path)
            if q not in name.lower():
                continue  # Coincidía en una carpeta superior, no en el nombre
            key = os.path.normcase(norm_path)
            if key in seen:
                continue
            seen.add(key)
            results.append({
                'name': name,
                'path': norm_path,
                'abs_path': norm_path,
                'snippet': "",
                'is_folder': not mtime,
                'mtime': mtime,
            })
            if len(results) >= 10000:
                break
        return results

    def repair_index(self, exclude_prefixes=(), progress=print):
        """Limpia el índice: quita rutas excluidas, unifica '/' y '\\', elimina texto
        duplicado y entradas de texto sin archivo. Devuelve un resumen."""
        resumen = {}
        with self.db_lock:
            conn = sqlite3.connect(self.db_path)
            cur = conn.cursor()

            # 1. Quitar ubicaciones excluidas (ambos separadores)
            quitados = 0
            for pref in exclude_prefixes:
                pref = os.path.normpath(pref)
                for variante in {pref, pref.replace('\\', '/')}:
                    like = variante.rstrip('\\/') + '%'
                    quitados += cur.execute("DELETE FROM file_metadata WHERE path LIKE ?", (like,)).rowcount
                    cur.execute("DELETE FROM content_fts WHERE path LIKE ?", (like,))
            resumen['excluidos'] = quitados
            progress(f"Excluidos: {quitados}")

            # 2. Unificar separadores en file_metadata
            normalizados = 0
            for path, mtime, at in cur.execute(
                    "SELECT path, mtime, indexed_at FROM file_metadata WHERE path LIKE '%/%'").fetchall():
                norm = os.path.normpath(path)
                cur.execute("DELETE FROM file_metadata WHERE path = ?", (path,))
                cur.execute("INSERT OR IGNORE INTO file_metadata VALUES (?, ?, ?)", (norm, mtime, at))
                normalizados += 1
            # ... y en el texto indexado
            for rowid, path in cur.execute(
                    "SELECT rowid, path FROM content_fts WHERE path LIKE '%/%'").fetchall():
                cur.execute("UPDATE content_fts SET path = ? WHERE rowid = ?", (os.path.normpath(path), rowid))
            resumen['normalizados'] = normalizados
            progress(f"Rutas con '/' unificadas: {normalizados}")

            # 3. Texto duplicado: conservar solo la versión más reciente de cada ruta
            dup = cur.execute("""DELETE FROM content_fts WHERE rowid NOT IN
                                 (SELECT max(rowid) FROM content_fts GROUP BY path)""").rowcount
            resumen['texto_duplicado'] = dup
            progress(f"Texto duplicado eliminado: {dup}")

            # 4. Texto de archivos que ya no están en la lista de rutas
            huerfanos = cur.execute("""DELETE FROM content_fts WHERE path NOT IN
                                       (SELECT path FROM file_metadata)""").rowcount
            resumen['texto_huerfano'] = huerfanos
            progress(f"Texto huérfano eliminado: {huerfanos}")

            conn.commit()
            progress("Compactando índice...")
            cur.execute("INSERT INTO content_fts(content_fts) VALUES('optimize')")
            conn.commit()
            conn.execute("VACUUM")
            resumen['archivos'] = cur.execute("SELECT count(*) FROM file_metadata").fetchone()[0]
            conn.close()
        return resumen

    def get_index_stats(self):
        try:
            with self.db_lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                cursor.execute("SELECT COUNT(*) FROM file_metadata")
                total = cursor.fetchone()[0]
                conn.close()
                return {'total_files': total}
        except: return {'total_files': 0}

    def _purge_deleted_files(self, folder_path, progress_callback=None):
        """Elimina del índice archivos/carpetas que ya no existen en disco"""
        search_path = os.path.normpath(folder_path)
        prefix_match = search_path + os.sep
        
        try:
            with self.db_lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                cursor.execute("SELECT path FROM file_metadata WHERE path = ? OR path LIKE ?", 
                               (search_path, prefix_match + '%',))
                indexed_paths = [row[0] for row in cursor.fetchall()]
                conn.close()
            
            orphans = [p for p in indexed_paths if not os.path.exists(p)]
            
            if orphans:
                if progress_callback:
                    progress_callback(f"Limpiando {len(orphans)} entradas huérfanas...", 0)
                with self.db_lock:
                    conn = sqlite3.connect(self.db_path)
                    cursor = conn.cursor()
                    for p in orphans:
                        cursor.execute("DELETE FROM file_metadata WHERE path = ?", (p,))
                        cursor.execute("DELETE FROM content_fts WHERE path = ?", (p,))
                    conn.commit()
                    conn.close()
                print(f"[CONTENT] Purgados {len(orphans)} archivos huérfanos de {os.path.basename(folder_path)}")
            
            return len(orphans)
        except Exception as e:
            print(f"[CONTENT] Error purgado huérfanos: {e}")
            return 0

    def _write_fts(self, cursor, batch_fts, existing_metadata):
        """Inserta texto en el índice reemplazando (no duplicando) el de archivos ya indexados."""
        ya_estaban = [p for p, _ in batch_fts if p in existing_metadata]
        for i in range(0, len(ya_estaban), 500):
            chunk = ya_estaban[i:i + 500]
            cursor.execute(f"DELETE FROM content_fts WHERE path IN ({','.join('?' * len(chunk))})", chunk)
        cursor.executemany("INSERT INTO content_fts (path, content) VALUES (?, ?)", batch_fts)

    def index_folder(self, folder_path, progress_callback=None, skip_content=False):
        self.stop_requested = False
        folder_path = os.path.normpath(folder_path)  # Evita rutas mixtas 'D:/...\\...'
        folder_name = os.path.basename(folder_path)
        
        # Purgar archivos borrados antes de indexar (Limpieza de resultados fantasma)
        self._purge_deleted_files(folder_path, progress_callback)
        
        try:
            files_to_index = []
            folders_to_index = []
            supported_exts = {'.pdf', '.docx', '.xlsx', '.txt', '.py', '.sql', '.csv'}
            
            # Asegurar que la ruta termine en separador para el LIKE, evitando colisiones con carpetas de nombre similar
            # Ejemplo: "C:\Carpeta" no debe machear "C:\Carpeta2"
            search_path = os.path.normpath(folder_path)
            prefix_match = search_path + os.sep
            
            with self.db_lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                # Buscamos la carpeta exacta O cualquier cosa que empiece por la carpeta + separador
                cursor.execute("SELECT path, mtime FROM file_metadata WHERE path = ? OR path LIKE ?", (search_path, prefix_match + '%',))
                existing_metadata = {row[0]: row[1] for row in cursor.fetchall()}
                conn.close()

            if progress_callback: progress_callback(f"Escaneando {folder_name}...", 0)

            for root, dirs, files in os.walk(folder_path):
                if self.stop_requested: break
                
                # RELECTAR CARPETAS
                for d in dirs:
                    if d.startswith('.') or d.startswith('~$'): continue
                    dir_path = os.path.normpath(os.path.join(root, d))
                    if dir_path not in existing_metadata:
                        folders_to_index.append(dir_path)
                
                # RECOLECTAR ARCHIVOS
                for f in files:
                    if f.startswith('~$') or f.startswith('.~'): continue
                    ext = os.path.splitext(f)[1].lower()
                    if ext in supported_exts:
                        full_path = os.path.normpath(os.path.join(root, f))
                        try:
                            mtime = os.path.getmtime(full_path)
                            if full_path not in existing_metadata or abs(existing_metadata[full_path] - mtime) > 0.1:
                                files_to_index.append((full_path, mtime))
                        except: continue

            total_files = len(files_to_index)
            total_folders = len(folders_to_index)
            
            if total_files == 0 and total_folders == 0:
                if progress_callback: progress_callback(f"Terminado: {folder_name} (0 cambios detectados)", 100)
                print(f"[CONTENT] Nada nuevo que indexar en {folder_name}")
                return True

            # --- PASO 1: GUARDAR CARPETAS (Súper rápido) ---
            if folders_to_index:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                cursor.execute('PRAGMA journal_mode = WAL')
                cursor.execute('PRAGMA synchronous = OFF')
                
                batch_meta = []
                batch_fts = []
                for i, p in enumerate(folders_to_index):
                    batch_meta.append((p, 0, datetime.now().isoformat()))
                    batch_fts.append((p, "[FOLDER]"))
                    if len(batch_meta) >= 500:
                        with self.db_lock:
                            cursor.executemany("INSERT OR REPLACE INTO file_metadata VALUES (?, ?, ?)", batch_meta)
                            self._write_fts(cursor, batch_fts, existing_metadata)
                            conn.commit()
                        batch_meta, batch_fts = [], []
                        if progress_callback: progress_callback(f"Carpetas: {i}/{total_folders}", 0)
                
                if batch_meta:
                    with self.db_lock:
                        cursor.executemany("INSERT OR REPLACE INTO file_metadata VALUES (?, ?, ?)", batch_meta)
                        self._write_fts(cursor, batch_fts, existing_metadata)
                        conn.commit()
                conn.close()

            # --- PASO 2: GUARDAR ARCHIVOS ---
            if total_files > 0:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                cursor.execute('PRAGMA journal_mode = WAL')
                cursor.execute('PRAGMA synchronous = OFF')

                if skip_content:
                    batch_meta, batch_fts = [], []
                    for i, (path, mtime) in enumerate(files_to_index):
                        if self.stop_requested: break
                        batch_meta.append((path, mtime, datetime.now().isoformat()))
                        batch_fts.append((path, ""))
                        if len(batch_meta) >= 500:
                            with self.db_lock:
                                cursor.executemany("INSERT OR REPLACE INTO file_metadata VALUES (?, ?, ?)", batch_meta)
                                self._write_fts(cursor, batch_fts, existing_metadata)
                                conn.commit()
                            batch_meta, batch_fts = [], []
                            if progress_callback: progress_callback(f"Archivos: {i}/{total_files}", (i/total_files)*100)
                    if batch_meta:
                        with self.db_lock:
                            cursor.executemany("INSERT OR REPLACE INTO file_metadata VALUES (?, ?, ?)", batch_meta)
                            self._write_fts(cursor, batch_fts, existing_metadata)
                            conn.commit()
                else:
                    # Indexación con contenido (Hilos)
                    processed = 0
                    batch_meta, batch_fts = [], []
                    with ThreadPoolExecutor(max_workers=12) as executor:
                        futures = {executor.submit(self._extract_text, item[0]): item for item in files_to_index}
                        for future in as_completed(futures):
                            if self.stop_requested: break
                            path, mtime = futures[future]
                            content = future.result() or ""
                            processed += 1
                            batch_meta.append((path, mtime, datetime.now().isoformat()))
                            batch_fts.append((path, content))
                            if len(batch_meta) >= 250:
                                with self.db_lock:
                                    cursor.executemany("INSERT OR REPLACE INTO file_metadata VALUES (?, ?, ?)", batch_meta)
                                    self._write_fts(cursor, batch_fts, existing_metadata)
                                    conn.commit()
                                batch_meta, batch_fts = [], []
                                if progress_callback: progress_callback(f"Contenido: {processed}/{total_files}", (processed/total_files)*100)
                    if batch_meta:
                        with self.db_lock:
                            cursor.executemany("INSERT OR REPLACE INTO file_metadata VALUES (?, ?, ?)", batch_meta)
                            self._write_fts(cursor, batch_fts, existing_metadata)
                            conn.commit()
                conn.close()

            return not self.stop_requested
        except Exception as e:
            print(f"[CONTENT] Error: {e}")
            return False

    def clear_all_index(self):
        """Borra el índice de forma robusta, manejando bloqueos de archivo"""
        try:
            # Intentar borrado físico (más limpio)
            physical_delete_success = True
            if os.path.exists(self.db_path):
                for suffix in ['', '-wal', '-shm']:
                    path = self.db_path + suffix
                    if os.path.exists(path):
                        try:
                            os.remove(path)
                        except:
                            physical_delete_success = False
            
            # Si el borrado físico falló (archivo bloqueado por servidor web, etc),
            # procedemos con un borrado lógico vía SQL que siempre funciona si hay conexión.
            if not physical_delete_success and os.path.exists(self.db_path):
                try:
                    with self.db_lock:
                        conn = sqlite3.connect(self.db_path)
                        cursor = conn.cursor()
                        # Borrar contenido de las tablas sin destruir el esquema
                        cursor.execute("DELETE FROM file_metadata")
                        cursor.execute("DELETE FROM content_fts")
                        # Opcional: Reducir tamaño del archivo en disco
                        cursor.execute("VACUUM")
                        conn.commit()
                        conn.close()
                    print("[CONTENT] Índice vaciado mediante SQL (Borrado lógico)")
                except Exception as e:
                    print(f"[CONTENT] Error en borrado lógico: {e}")
                    # Si esto también falla, entonces sí devolvemos False
                    if not physical_delete_success: return False

            # Asegurar que las tablas existan
            self._init_db()
            return True
        except Exception as e:
            print(f"[CONTENT] Error crítico borrando índice: {e}")
            return False

    def purge_location(self, folder_path):
        try:
            search_path = os.path.normpath(folder_path)
            prefix_match = search_path + os.sep
            with self.db_lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                # Eliminar la carpeta exacta O cualquier contenido bajo ella
                cursor.execute("DELETE FROM file_metadata WHERE path = ? OR path LIKE ?", (search_path, prefix_match + '%',))
                cursor.execute("DELETE FROM content_fts WHERE path = ? OR path LIKE ?", (search_path, prefix_match + '%',))
                conn.commit()
                conn.close()
            return True
        except: return False
