# ki-talii — Project Context

## Panoramica
- Utility Python (CLI + GUI desktop Windows) che sincronizza gli eventi finestra attivi (`not-afk`) di **ActivityWatcher** su **Kimai** preservando gli intervalli orari reali.
- Branch attivo: `executable` (`v1.4.0`, base `f6153a3`). Presenti `requirements.txt`, `settings_manager.py`, `assets/`, `packaging/` e `.github/workflows/build_releases.yml`.
- Runtime rilevato: Python `3.14.7`. Nessuna suite di test automatizzati.

## Struttura e Moduli
- [config_loader.py](file:///C:/progetti/personali/ki-talii/config_loader.py): caricamento `.env` senza dipendenze esterne, parsing YAML (`config.yaml` con fallback a `config.example.yaml`), sostituzione ricorsiva `${VAR}`, override diretto da `os.environ` (`KIMAI_BASE_URL`, `KIMAI_TOKEN`, `KIMAI_USERNAME`, `ACTIVITYWATCHER_BASE_URL`).
- [aw_client.py](file:///C:/progetti/personali/ki-talii/aw_client.py): client REST ActivityWatcher (`/info`, `/buckets/`, `/query/`). Rileva automaticamente i primi bucket `aw-watcher-window_*` e `aw-watcher-afk_*`; esegue query canonica `flood()` + `filter_period_intersect()` sui soli periodi `not-afk`, ordinata per `timestamp`. Espone anche `query_active_window_events_for_dates(dates, on_progress)` per fetch multi-giorno riusando i bucket e saltando date future.
- [kimai_client.py](file:///C:/progetti/personali/ki-talii/kimai_client.py): client REST Kimai (`/version`, `/customers`, `/projects`, `/activities`, `GET/POST /timesheets`). Auth via `Authorization: Bearer <token>` + header opzionale `X-AUTH-USER`. `get_timesheets` usa paginazione automatica (`size=250`, `page=1..N`).
- [merger.py](file:///C:/progetti/personali/ki-talii/merger.py):
  - Dataclass `ClassifiedEvent` (`status`: `"matched" | "ignored" | "unmatched"`) e `TimesheetBlock` (`active_duration`, `total_span_seconds`, `sample_titles`, `apps`, `is_unmatched`, `is_manual`, `is_modified`, `custom_description`).
  - `EventClassifier`: filtra `ignored_apps` e `ignored_patterns` (regex case-insensitive), poi valuta `rules` in ordine (opzionale vincolo `apps`, match regex su `title` o `app`, oppure sola app se `patterns` vuoto).
  - `IntervalMerger`: tollera brevi eventi `ignored`/`unmatched` entro `max_gap_seconds` (default `300`) se si ritorna allo stesso `project_id` (gli `unmatched` intermedi vengono assorbiti nel blocco e nella `active_duration`); scarta blocchi con `active_duration < min_duration_seconds` (`120`); consolida blocchi contigui stesso progetto+attività (o entrambi `unmatched`) con gap `<= max_merge_gap_seconds` (`1800`).
- [sync.py](file:///C:/progetti/personali/ki-talii/sync.py): entrypoint CLI (`argparse`) con flag `--config`, `--date YYYY-MM-DD`, `--gui`, `--preview` (default), `--sync`, `--yes/-y`, `--list-kimai`, `--raw`. Contiene `process_day`, `print_blocks_table`, `sync_to_kimai`, `cmd_list_kimai`, `cmd_aw_raw`, `format_duration`.
- [gui.py](file:///C:/progetti/personali/ki-talii/gui.py): GUI desktop in CustomTkinter (`ModernAwToKimaiApp`, `ModernCalendarDialog`, `SettingsDialog`, `TimesheetBlockDialog`, `DayDetailDialog`). Tema Dark/Light persistito, selettore periodo **`Giorno / Settimana / Mese`**, navigazione adattiva, banner AW offline, 3 card metriche, worker thread con `queue.Queue` + polling `after(50)`. In `Giorno`: 2 tab (`Intervalli pronti per Kimai` e `Attività non riconosciute`), creazione (`+ Nuovo intervallo`), modifica (`✎`) con sync bidirezionale Inizio/Fine/Durata ed eliminazione (`🗑`) a sinistra di ogni riga. In `Settimana`/`Mese`: griglia riepilogativa giorno per giorno (progetti e durate aggregate) con checkbox di inclusione batch, filtro `Mostra giorni vuoti`, `Seleziona/Deseleziona tutti`, popup `DayDetailDialog` (`Vedi dettaglio`) che aggiorna live il riepilogo, e invio batch con progresso live e report errori per blocco.
- [avvia_interfaccia.bat](file:///C:/progetti/personali/ki-talii/avvia_interfaccia.bat): avvia `gui.py` con `pythonw` (fallback `python`).
- [fine_giornata.bat](file:///C:/progetti/personali/ki-talii/fine_giornata.bat): esegue `python sync.py --sync` con console UTF-8 (`chcp 65001`).
- [ki-talii.spec](file:///C:/progetti/personali/ki-talii/ki-talii.spec): spec PyInstaller onedir (`console=False`, `collect_all('customtkinter')`). Output presenti in `build/`, `dist/ki-talii/`, `packaging/windows/Output/ki-talii-setup-x64.exe`.
- Configurazione: [.env.example](file:///C:/progetti/personali/ki-talii/.env.example), [config.example.yaml](file:///C:/progetti/personali/ki-talii/config.example.yaml), [.gitignore](file:///C:/progetti/personali/ki-talii/.gitignore), [README.md](file:///C:/progetti/personali/ki-talii/README.md). I file reali `.env` e `config.yaml` esistono in locale e sono in `.gitignore`.

## Decisioni Tecniche e Convenzioni
- Versioning release: ad ogni nuova build dell'eseguibile incrementare `APP_VERSION` in [gui.py](file:///C:/progetti/personali/ki-talii/gui.py) e passare `/DMyAppVersion=<versione>` a `ISCC.exe` per `packaging/windows/installer.iss`.
- Deduplicazione su invio Kimai: un blocco viene saltato se esiste un timesheet lo stesso giorno con uguale `project` e `abs(ex_begin - b.start) < 120` secondi (non confronta `activity`).
- Descrizione inviata a Kimai: `"Finestre: " + "; ".join(b.sample_titles[:3])`; tag da `settings.tag` (default `"ActivityWatcher"` in codice, `"ki-talii"` in `config.example.yaml`).
- Fine linea misti: `CRLF` su `config_loader.py`, `merger.py`, `sync.py`, `gui.py`, `config.example.yaml`, `.gitignore`, `ki-talii.spec`, `README.md`; `LF` su `aw_client.py`, `kimai_client.py`, `.env.example`, `.bat`. Preservarli per file.

## Note e Criticità Note
- Duplicazione tra [sync.py](file:///C:/progetti/personali/ki-talii/sync.py) e [gui.py](file:///C:/progetti/personali/ki-talii/gui.py): `format_duration`, estrazione/classificazione/merge (`process_day`), deduplicazione e invio Kimai.
- [kimai_client.py](file:///C:/progetti/personali/ki-talii/kimai_client.py): forza la riscrittura `http://` -> `https://` in `__init__` (impedisce Kimai in HTTP locale).
- [ki-talii.spec](file:///C:/progetti/personali/ki-talii/ki-talii.spec): referenzia `assets/` e `assets/icon.ico`, non presenti nella root attuale; inoltre `build/`, `dist/`, `packaging/` e `ki-talii.spec` non sono in `.gitignore`.
- [config_loader.py](file:///C:/progetti/personali/ki-talii/config_loader.py): risolve `.env` e `config.yaml` tramite `__file__` (attenzione nei build frozen PyInstaller rispetto alla cartella di `sys.executable`).
- `sync.py` e `gui.py` inviano `begin`/`end` in formato naive `YYYY-MM-DDTHH:MM:SS` (ora locale) ma `is_duplicate` converte `ex["begin"]` con `.astimezone()`.
- `aw_client.py` seleziona il primo bucket window/afk trovato senza filtro hostname.
- `gui.py`: in caso di blocco `unmatched`, la durata mostrata usa `b.active_duration`; nei blocchi `matched` invia a Kimai lo span `b.start`..`b.end` mentre le metriche sommano `b.active_duration`.
