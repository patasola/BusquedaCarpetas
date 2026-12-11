## Approach
- Read existing files before writing. Don't re-read unless changed.
- Thorough in reasoning, concise in output.
- Skip files over 100KB unless required.
- No sycophantic openers or closing fluff.
- No emojis or em-dashes.
- Do not guess APIs, versions, flags, commit SHAs, or package names. Verify by reading code or docs before asserting.

## Project context
- Desktop app "Busqueda Rapida de Carpetas" for Juzgado 17 Laboral del Circuito de Bogota. Windows only.
- Language: Python 3.12 with tkinter / ttk for the GUI. Entry point: `main.py`.
- Code lives in `src/` (`core/`, `managers/`, `utils/`, `ui/`). Code comments, docstrings and UI text are in Spanish; keep them that way.

## Build
- `build.bat`: interactive menu (1 = clean EXE without console, 2 = debug EXE with console, 3 = run app).
- `scripts/build_exe.py`: PyInstaller `--onefile` build done in a temp copy of the project. Add `--console` for the debug build.
- Output: `dist/BusquedaRápidaCarpetas.exe` (`dist/` is gitignored). Close the running app before building or the copy to `dist/` fails with a permission error.

## Database
- ODBC DSN `csjsql` with Windows authentication (`Trusted_Connection=yes`, no user/password). See `src/core/database_manager.py`.
- Parties table: `T112DRSUJEPROC`. Party type codes: `0001` = demandante, `0002` = demandado.

## Radicado format
- Court prefix: `110013105017`.
- Full radicado: `110013105017` + year (4 digits) + case number (5 digits) + `00`. Built in `src/managers/search_coordinator.py`.
