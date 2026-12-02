# Winget Manager

A Jupyter UI plus API to search, install, update and uninstall packages with winget (Windows Package Manager), and to switch winget's downloader to WinINet.

```python
from utils.tools.winget_manager.winget_manager import show_gui
display(show_gui())                                   # or run winget_manager.py as a notebook

from utils.tools import winget_manager as wm          # no UI
wm.list_installed()                                   # -> [Package]
wm.search('7zip'); wm.install('7zip.7zip'); wm.upgrade('7zip.7zip'); wm.uninstall('7zip.7zip')
wm.set_downloader('wininet'); wm.revert_settings()
```

## Files

- `_winget.py`: runs `winget.exe` (no console window, stdin closed, `--disable-interactivity --accept-source-agreements`) and parses its table output by the header's column positions (by display width, so wide characters keep the columns aligned). Output is streamed: finished lines to `on_line`, `\r`-overwritten progress text to `on_progress`. A non-zero exit raises `WingetError` with the hex code and the last output lines.
- `_inventory.py`: `list_installed()` = `winget list` + registry columns (see below).
- `_settings.py`: reads and edits `network.downloader` in winget's `settings.json`, and reverts it.
- `winget_manager.py`: the UI (jupytext py:percent, paired to `_jupytext-sync-ipynb/`); `show_gui()` returns the widget.

## Installed list: where each column comes from

One `winget list` run (about 1.3 s for ~150 packages) plus registry reads (about 20 ms in total). No file sizes are counted and no per-package winget calls are made.

| Column | Source | Coverage |
|---|---|---|
| Name, Id, Version, Source | `winget list` | every row |
| Available | `winget list` (filled only when a newer version is in the source) | rows with a source (`winget`, `msstore`). Rows without a source (`ARP\...`, `MSIX\...` ids) show —: winget can't update them |
| Installed | ARP `InstallDate` (written by the installer; some installers rewrite it on update) | ARP entries that have it; never for MSIX / Store apps |
| Changed | last-write time of the registry entry (ARP uninstall key, or the MSIX AppModel repository key): roughly the last install / update | every row matched to a registry entry |
| Size | ARP `EstimatedSize` (reported by the installer, not measured, may be stale) | ARP entries that have it; never for MSIX / Store apps |
| Admin | registry hive of the matched entry: HKLM = installed for all users (update / uninstall shows a UAC prompt), HKCU or MSIX = this user only (no admin rights); for unmatched `ARP\Machine` / `ARP\User` ids, the id | every row matched to a registry entry; `?` otherwise. Agreed with `winget list --details` "Installed Scope" on all 12 packages checked. An installer may still ask for admin rights on its own |

**No admin needed** shows only the `no` rows, e.g. to update everything that can finish without a UAC prompt.

A row is matched to its registry entry by its id for `ARP\<scope>\<arch>\<key>` and `MSIX\<full name>` ids; for catalog ids, by ARP DisplayName (preferring the same DisplayVersion), else by an MSIX package with the same version.

## Actions

- **Update selected:** `winget upgrade --id <id> --exact` for each selected package that has an update (others are skipped), one at a time.
- **Uninstall:** two clicks. `winget uninstall --id <id> --exact`, plus `--version` when the same id is installed more than once.
- **Install selected** (Search tab): `winget install --id <id> --exact --source <source>`, optional `--scope user|machine`.
- Machine-wide installers start their own UAC prompt on the screen of the PC running Jupyter; winget waits for it.
- One winget command runs at a time (on a worker thread, so the UI stays responsive); the list reloads after each batch.

## Log

`LogPanel` from `standalone/widget_utils`: one terminal-like box; every action adds a header line, then its messages, winget's output (indented) and one result line per package, appended at the bottom. The progress line (download bar) sits below the box. **Autoscroll** (default on) keeps the box at its last line; off, new lines are still added, and once the box is scrolled up the view stays where it is (to read or select text) while they arrive below. The newest 3000 lines are kept; **Clear log** (above the box, next to Autoscroll) empties it.

## settings.json downloader

`%LOCALAPPDATA%\Packages\Microsoft.DesktopAppInstaller_8wekyb3d8bbwe\LocalState\settings.json` (JSON with comments). `network.downloader`: `default` / `do` = Delivery Optimization, `wininet` = the standard Windows Internet API.

- **Use WinINet downloader:** edits only the `downloader` value in the text (adds it, or the `network` object, if missing), so comments and layout are kept. Before the first change the original file is copied to `%LOCALAPPDATA%\winget_manager\settings.json.bak`.
- **Revert settings.json:** writes that original back byte-identical and deletes the backup. If the file was changed after this tool wrote it, it asks for a second click (**Revert anyway**), since reverting drops that change.
