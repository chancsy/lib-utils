"""Winget Manager - search, install, update and uninstall packages with winget (Windows Package Manager).

UI: winget_manager.py (jupytext py:percent; run it in Jupyter, or call show_gui()).

API (each call runs winget.exe once; install / upgrade / uninstall raise WingetError on failure):
    list_installed()                    # -> [Package]: name, id, version, available, source, install_date, changed, size_kb
    search('7zip')                      # -> [SearchResult]: name, id, version, match, source
    install('7zip.7zip'); upgrade('7zip.7zip'); uninstall('7zip.7zip')
    get_downloader(); set_downloader('wininet'); revert_settings()    # winget settings.json network.downloader
"""
from ._inventory import Package, enrich, list_installed
from ._settings import (BACKUP_DIR, DOWNLOADERS, SETTINGS_PATH, SettingsError, get_downloader, has_backup,
                        revert_settings, set_downloader)
from ._winget import SearchResult, WingetError, install, run, search, uninstall, upgrade


def winget_version() -> str:
    """e.g. 'v1.29.380'."""
    return run(['--version'])[1][0].strip()
