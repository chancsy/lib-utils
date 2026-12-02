# %% [markdown]
# # Winget Manager
# Search, install, update and uninstall Windows packages with **winget** (Windows Package Manager).
#
# - **Installed**: everything `winget list` reports (winget, Store, and programs it only finds on the PC), with the
#   newer version available, and - from the registry, no file scanning - install date, last change and size.
#   Date and size are what each installer wrote; some write neither (shown as —). Store / MSIX apps have no size.
#   **Admin** = installed for all users (update / uninstall shows a UAC prompt); **No admin needed** filters to the rest.
# - **Search / install**: `winget search` (name, id, moniker, tag, command), then install the selected packages.
# - **Settings**: switch winget's downloader to **WinINet** (the standard Windows Internet API) when Delivery
#   Optimization downloads fail or stall, and revert `settings.json` to its original afterwards.
# - Machine-wide installers ask for administrator rights themselves: a **UAC prompt** appears on the screen of
#   the PC running Jupyter, and winget waits for it.
#
# Run this notebook, or from code: `from utils.tools.winget_manager.winget_manager import show_gui; display(show_gui())`

# %%
import datetime
import html
import threading
import time
import traceback

from IPython.display import display

from utils.tools.winget_manager import (BACKUP_DIR, SETTINGS_PATH, SettingsError, WingetError, get_downloader,
                                        has_backup, install, list_installed, revert_settings, search, set_downloader,
                                        uninstall, upgrade, winget_version)

_GRAY, _GREEN, _ORANGE, _RED = '#888', '#2e7d32', '#e67e22', '#c0392b'
_INST_COLS = ('Name', 'Id', 'Version', 'Available', 'Source', 'Admin', 'Installed', 'Changed', 'Size')
_INST_GRID = 'minmax(140px,2fr) minmax(140px,2fr) 125px 125px 62px 50px 82px 112px 72px'
_SEARCH_COLS = ('Name', 'Id', 'Version', 'Match', 'Source', '')
_SEARCH_GRID = 'minmax(140px,2fr) minmax(140px,2fr) 125px minmax(120px,1.2fr) 62px 70px'
_SORTS = [('Name', 'name'), ('Updates first', 'updates'), ('Changed (newest first)', 'changed'),
          ('Installed (newest first)', 'installed'), ('Size (largest first)', 'size')]
_SOURCES = [('winget', 'winget'), ('msstore', 'msstore'), ('All sources', None)]
_SCOPES = [('Installer default', None), ('User', 'user'), ('Machine (admin)', 'machine')]
_CSS = ('<style>'
        '.wgm-row{display:grid;column-gap:8px;align-items:center;font-size:90%;line-height:1.35}'
        '.wgm-row>span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'
        '.wgm-mono{font-family:monospace}'
        '.wgm-r{text-align:right}'
        '</style>')


def _size(kb) -> str:
    if kb is None:
        return '—'
    return f'{kb / 1048576:.1f} GB' if kb >= 1048576 else f'{kb / 1024:.0f} MB' if kb >= 1024 else f'{kb} KB'


def _cell(text: str, title: str | None = None, color: str | None = None, cls: str = '') -> str:
    t = f' title="{html.escape(title if title is not None else text)}"'
    style = f' style="color:{color}"' if color else ''
    return f'<span class="{cls}"{t}{style}>{html.escape(text)}</span>'


def _row(grid: str, cells: list[str]) -> str:
    return f'<div class="wgm-row" style="grid-template-columns:{grid}">{"".join(cells)}</div>'


def _key(p) -> str:
    return f'{p.id}|{p.version}'


class _Table:
    """Checkbox + one HTML row per item; row widgets are created on first use and then reused."""

    def __init__(self, w, grid: str, columns, empty: str, on_change):
        self.w, self.grid, self.on_change = w, grid, on_change
        self.items, self.selected = [], set()
        self._syncing = False
        self.all_cb = w.Checkbox(value=False, width='26px', cb=self._toggle_all)
        self.header = w.HTML(_row(grid, [f'<b>{html.escape(c)}</b>' for c in columns]))
        self.empty = w.HTML(f'<i style="color:{_GRAY}">{html.escape(empty)}</i>')
        self.empty_pad = w.HTML()
        self._rows = []
        self.box = w.GridBox(layout={'grid_template_columns': '26px 1fr', 'grid_gap': '0 4px', 'width': '100%',
                                     'max_height': '520px', 'overflow_y': 'auto'})

    def _set(self, widget, value):
        self._syncing = True
        try:
            widget.value = value
        finally:
            self._syncing = False

    def _toggle_all(self, change):
        if self._syncing:
            return
        self.selected = {_key(p) for p in self.items} if change['new'] else set()
        for i, p in enumerate(self.items):
            self._set(self._rows[i][0], _key(p) in self.selected)
        self.on_change()

    def _toggled(self, i, change):
        if self._syncing or i >= len(self.items):
            return
        (self.selected.add if change['new'] else self.selected.discard)(_key(self.items[i]))
        self._set(self.all_cb, bool(self.items) and all(_key(p) in self.selected for p in self.items))
        self.on_change()

    def _row(self, i):
        while len(self._rows) <= i:
            n = len(self._rows)
            cb = self.w.Checkbox(value=False, width='26px')
            cb.observe(lambda ch, n=n: self._toggled(n, ch), 'value')
            self._rows.append((cb, self.w.HTML()))
        return self._rows[i]

    def show(self, items, render):
        """Show `items` (render(item) -> list of cell HTML); keeps the selection of items still shown."""
        self.items = list(items)
        keys = {_key(p) for p in self.items}
        self.selected &= keys
        children = [self.all_cb, self.header]
        for i, p in enumerate(self.items):
            cb, row = self._row(i)
            self._set(cb, _key(p) in self.selected)
            row.value = _row(self.grid, render(p))
            children += [cb, row]
        if not self.items:
            children += [self.empty_pad, self.empty]
        self._set(self.all_cb, bool(self.items) and keys <= self.selected)
        if tuple(children) != self.box.children:
            self.box.children = children

    def chosen(self):
        return [p for p in self.items if _key(p) in self.selected]


class WingetManagerGUI:
    def __init__(self):
        from utils.standalone.widget_utils import Widgets
        self.w = Widgets()
        self.w.show_widget_on_create = False
        self.pkgs = []              # Package list from the last load
        self.results = []           # SearchResult list
        self._busy = False
        self._armed = None          # uninstall keys awaiting the confirm click
        self._revert_armed = False
        self._search_req, self._search_t = None, 0.0
        self._version = ''
        self._loaded_at = None
        self._build()
        self._bg(self.reload, 'Load installed packages')

    # ── layout ────────────────────────────────────────────────────────────────
    def _build(self):
        w = self.w
        self.header = w.HTML()
        from utils.standalone.widget_utils import LogPanel
        self.logp = LogPanel(w)

        # installed
        self.filter_text = w.Text(desc='Filter:', width='300px', style={'description_width': '45px'},
                                  placeholder='name or id', continuous_update=True, cb=lambda ch: self._run(self.refresh))
        self.updates_cb = w.Checkbox(desc='Updates only', value=False, width='120px', cb=lambda ch: self._run(self.refresh))
        self.noadmin_cb = w.Checkbox(desc='No admin needed', value=False, width='150px', cb=lambda ch: self._run(self.refresh),
                                     tooltip='Only packages installed for this user (no UAC prompt to update / uninstall)')
        self.sort_dd = w.Dropdown(options=_SORTS, value='name', desc='Sort:', width='260px',
                                  style={'description_width': '40px'}, cb=lambda ch: self._run(self.refresh))
        self.reload_btn = w.Button(desc='Reload', icon='refresh', width='100px',
                                   cb=lambda _: self._bg(self.reload, 'Reload installed packages'))
        self.inst = _Table(w, _INST_GRID, _INST_COLS, '(no packages)', self._sel_changed)
        self.update_btn = w.Button(desc='Update selected', icon='arrow-up', width='150px', button_style='primary',
                                   cb=lambda _: self._run(self.update_selected),
                                   tooltip='winget upgrade each selected package to its latest version')
        self.uninstall_btn = w.Button(desc='Uninstall', icon='trash', width='170px',
                                      cb=lambda _: self._run(self.uninstall_selected),
                                      tooltip='winget uninstall the selected packages (click twice)')
        self.inst_note = w.HTML()
        tab_installed = w.VBox([
            w.HBox([self.filter_text, self.updates_cb, self.noadmin_cb, self.sort_dd, self.reload_btn]),
            self.inst.box,
            w.HBox([self.update_btn, self.uninstall_btn, self.inst_note]),
        ])

        # search / install
        self.query_text = w.Text(desc='Search:', width='360px', style={'description_width': '50px'},
                                 placeholder='name, id, moniker, tag or command - Enter to search',
                                 cb=lambda ch: self._search_request() if ch['new'].strip() else None)
        self.source_dd = w.Dropdown(options=_SOURCES, value='winget', desc='Source:', width='200px',
                                    style={'description_width': '50px'})
        self.search_btn = w.Button(desc='Search', icon='search', width='100px', cb=lambda _: self._search_request())
        self.search_tab = _Table(w, _SEARCH_GRID, _SEARCH_COLS, '(search for a package above)', lambda: None)
        self.scope_dd = w.Dropdown(options=_SCOPES, value=None, desc='Scope:', width='260px',
                                   style={'description_width': '45px'})
        self.install_btn = w.Button(desc='Install selected', icon='download', width='150px', button_style='success',
                                    cb=lambda _: self._run(self.install_selected))
        tab_search = w.VBox([
            w.HBox([self.query_text, self.source_dd, self.search_btn]),
            self.search_tab.box,
            w.HBox([self.install_btn, self.scope_dd]),
        ])

        # settings
        self.settings_html = w.HTML()
        self.wininet_btn = w.Button(desc='Use WinINet downloader', icon='exchange', width='210px',
                                    cb=lambda _: self._run(self.use_wininet),
                                    tooltip='Set network.downloader = "wininet" in settings.json (backs it up first)')
        self.revert_btn = w.Button(desc='Revert settings.json', icon='undo', width='190px',
                                   cb=lambda _: self._run(self.revert),
                                   tooltip='Write the settings.json saved before the first change back')
        self.settings_note = w.HTML()
        tab_settings = w.VBox([self.settings_html, w.HBox([self.wininet_btn, self.revert_btn, self.settings_note])])

        self.tabs = w.Tab(children=[tab_installed, tab_search, tab_settings])
        for i, t in enumerate(('Installed', 'Search / install', 'Settings')):
            self.tabs.set_title(i, t)
        self._actions = [self.reload_btn, self.update_btn, self.uninstall_btn, self.search_btn, self.install_btn]
        self.ui = w.VBox([w.HTML(_CSS), self.header, self.tabs, self.logp.widget])
        self._show_settings()
        self._show_header()

    # ── helpers ───────────────────────────────────────────────────────────────
    def log(self, msg: str, color: str | None = None):
        self.logp.log(msg, color)

    def _winget_line(self, text: str):
        if text.strip() not in ('-', '\\', '|', '/'):
            self.logp.line(text)

    def _show_progress(self, text: str):
        self.logp.progress(text)        # LogPanel limits the redraw rate

    def _run(self, fn, *args):
        try:
            fn(*args)
        except (WingetError, SettingsError, ValueError, OSError) as e:
            self.log(str(e), _RED)
        except Exception:
            self.log(traceback.format_exc(), _RED)

    def _bg(self, fn, title: str):
        """Run fn on a worker thread (winget calls take seconds to minutes), in its own log section; one at a time."""
        if self._busy:
            self.log('Busy - wait for the current winget command to finish.', _ORANGE)
            return
        self._busy = True
        for b in self._actions:
            b.disabled = True
        self.logp.section(title)

        def work():
            try:
                self._run(fn)
            finally:
                self.logp.end()
                self._busy = False
                for b in self._actions:
                    b.disabled = False
        threading.Thread(target=work, daemon=True).start()

    def _batch(self, items, verb: str, done: str, call):
        """call(item) for each item as one log step; a failure is logged and the batch goes on."""
        for i, it in enumerate(items, 1):
            label = f'[{i}/{len(items)}] {it.name} ({it.id}) ' + (
                f'{it.version} -> {it.available}' if verb == 'Update' else it.version)
            self.logp.step(label)
            try:
                call(it)
                self.logp.step_done(f'✔ {done}', _GREEN)
            except WingetError as e:
                self.logp.step_done(f'✘ {e.short}', _RED, ok=False)

    def _show_header(self):
        n_up = sum(p.has_upgrade for p in self.pkgs)
        parts = [f'winget {html.escape(self._version)}' if self._version else 'winget',
                 f'{len(self.pkgs)} installed package(s)',
                 (f'<b style="color:{_ORANGE}">{n_up} update(s) available</b>' if n_up else 'no updates'),
                 f'downloader <code>{html.escape(self._downloader())}</code>']
        if self._loaded_at:
            parts.append(f'loaded {self._loaded_at:%H:%M:%S}')
        self.header.value = ' · '.join(parts)

    @staticmethod
    def _downloader() -> str:
        try:
            return get_downloader()
        except (SettingsError, OSError) as e:
            return f'? ({e})'

    # ── installed ─────────────────────────────────────────────────────────────
    def reload(self):
        self._disarm()
        if not self._version:
            self._version = winget_version()
        t0 = time.perf_counter()
        self.pkgs = list_installed(on_progress=self._show_progress)
        self._loaded_at = datetime.datetime.now()
        self.log(f'{len(self.pkgs)} packages listed in {time.perf_counter() - t0:.1f} s.')
        self.refresh()
        self._show_header()

    def _shown(self):
        q = self.filter_text.value.strip().lower()
        items = [p for p in self.pkgs if (not q or q in p.name.lower() or q in p.id.lower())
                 and (not self.updates_cb.value or p.has_upgrade)
                 and (not self.noadmin_cb.value or p.needs_admin is False)]
        sort = self.sort_dd.value
        items.sort(key=lambda p: p.name.lower())
        oldest = datetime.datetime.min
        if sort == 'updates':
            items.sort(key=lambda p: not p.has_upgrade)
        elif sort == 'changed':
            items.sort(key=lambda p: p.changed or oldest, reverse=True)
        elif sort == 'installed':
            items.sort(key=lambda p: p.install_date or oldest.date(), reverse=True)
        elif sort == 'size':
            items.sort(key=lambda p: p.size_kb or -1, reverse=True)
        return items

    def _render_pkg(self, p) -> list[str]:
        if p.available:
            avail = _cell(p.available, color=_ORANGE)
        elif p.source:
            avail = _cell('up to date', f'latest in {p.source}', _GRAY)
        else:
            avail = _cell('—', 'not from a winget source: no update info', _GRAY)
        kind = {'arp': 'found in Programs and Features, not in a winget source',
                'msix': 'MSIX / Store app found on the PC, not in a winget source'}.get(p.kind, '')
        return [
            _cell(p.name, f'{p.name}\n{kind}'.strip()),
            _cell(p.id, cls='wgm-mono'),
            _cell(p.version, cls='wgm-mono'),
            avail,
            _cell(p.source or '—', color=None if p.source else _GRAY),
            {True: _cell('admin', 'Installed for all users: updating / uninstalling shows a UAC prompt', _ORANGE),
             False: _cell('no', 'Installed for this user only: no admin rights needed', _GRAY)}.get(
                p.needs_admin, _cell('?', 'Unknown: no registry entry matched')),
            _cell(f'{p.install_date:%Y-%m-%d}' if p.install_date else '—', 'InstallDate written by the installer',
                  None if p.install_date else _GRAY),
            _cell(f'{p.changed:%Y-%m-%d %H:%M}' if p.changed else '—',
                  f'registry entry last written (~ last install / update)\n{p.reg_key}' if p.changed else
                  'no registry entry matched', None if p.changed else _GRAY),
            _cell(_size(p.size_kb), 'EstimatedSize reported by the installer (not measured)',
                  None if p.size_kb else _GRAY, 'wgm-r'),
        ]

    def refresh(self):
        self.inst.show(self._shown(), self._render_pkg)
        self._sel_changed()

    def _sel_changed(self):
        self._disarm()
        sel = self.inst.chosen()
        n_up = sum(p.has_upgrade for p in sel)
        n_admin = sum(bool(p.needs_admin) for p in sel)
        admin = f', <span style="color:{_ORANGE}">{n_admin} need admin (UAC prompt)</span>' if n_admin else ''
        self.inst_note.value = (f'<span style="color:{_GRAY}">{len(sel)} selected, {n_up} with an update{admin}; '
                                f'showing {len(self.inst.items)} of {len(self.pkgs)}</span>')

    def _disarm(self):
        if self._armed is not None:
            self._armed = None
            self.uninstall_btn.description, self.uninstall_btn.button_style = 'Uninstall', ''

    def update_selected(self):
        sel = self.inst.chosen()
        if not sel:
            raise ValueError('Select at least one package to update.')
        todo = [p for p in sel if p.has_upgrade]
        if not todo:
            raise ValueError('None of the selected packages has an update available.')
        skipped = [p for p in sel if not p.has_upgrade]
        self._bg(lambda: self._update(todo, skipped), f'Update {len(todo)} package(s)')

    def _update(self, todo, skipped):
        if skipped:
            self.log(f'Skipped (no update available): {", ".join(p.name for p in skipped)}', _GRAY)
        try:
            self._batch(todo, 'Update', 'updated', lambda p: upgrade(
                p.id, p.source or None, on_line=self._winget_line, on_progress=self._show_progress))
        finally:
            self.reload()

    def uninstall_selected(self):
        if self._busy:
            raise ValueError('Busy - wait for the current winget command to finish.')
        sel = self.inst.chosen()
        if not sel:
            raise ValueError('Select at least one package to uninstall.')
        keys = [_key(p) for p in sel]
        if self._armed != keys:
            self._armed = keys
            self.uninstall_btn.description, self.uninstall_btn.button_style = f'Confirm uninstall ({len(sel)})', 'danger'
            self.inst_note.value = (f'<span style="color:{_ORANGE}">Click "Confirm uninstall" to remove: '
                                    f'{html.escape(", ".join(f"{p.name} {p.version}" for p in sel))}</span>')
            return
        self._disarm()
        self._bg(lambda: self._uninstall(sel), f'Uninstall {len(sel)} package(s)')

    def _uninstall(self, sel):
        try:
            self._batch(sel, 'Uninstall', 'uninstalled', lambda p: uninstall(
                p.id, p.version if p.duplicates > 1 else None, on_line=self._winget_line, on_progress=self._show_progress))
        finally:
            self.reload()

    # ── search / install ──────────────────────────────────────────────────────
    def _search_request(self):
        """Enter (or leaving the box) and the Search button both ask; the same query twice in a row runs once."""
        req = (self.query_text.value.strip(), self.source_dd.value)
        if req == self._search_req and (self._busy or time.monotonic() - self._search_t < 1.5):
            return
        self._search_req, self._search_t = req, time.monotonic()
        self._bg(self.do_search, f'Search "{req[0]}" ({req[1] or "all sources"})')

    def do_search(self):
        q = self.query_text.value.strip()
        self.results = search(q, self.source_dd.value, on_progress=self._show_progress)
        self._search_t = time.monotonic()
        installed = {p.id.lower() for p in self.pkgs}
        self.search_tab.show(self.results, lambda r: [
            _cell(r.name), _cell(r.id, cls='wgm-mono'), _cell(r.version, cls='wgm-mono'),
            _cell(r.match, color=_GRAY), _cell(r.source),
            _cell('installed', color=_GREEN) if r.id.lower() in installed else _cell('')])
        self.log(f'{len(self.results)} result(s)' + (' (the first 100)' if len(self.results) >= 100 else '') + '.')

    def install_selected(self):
        sel = self.search_tab.chosen()
        if not sel:
            raise ValueError('Select at least one search result to install.')
        scope = self.scope_dd.value
        self._bg(lambda: self._install(sel, scope), f'Install {len(sel)} package(s)')

    def _install(self, sel, scope):
        try:
            self._batch(sel, 'Install', 'installed', lambda r: install(
                r.id, r.source or None, scope=scope, on_line=self._winget_line, on_progress=self._show_progress))
        finally:
            self.reload()

    # ── settings ──────────────────────────────────────────────────────────────
    def _show_settings(self):
        dl = self._downloader()
        bak = has_backup()
        self.settings_html.value = (
            f'<code>{html.escape(SETTINGS_PATH)}</code><br>'
            f'network.downloader: <b>{html.escape(dl)}</b> '
            f'<span style="color:{_GRAY}">(default / do = Delivery Optimization; wininet = standard Windows Internet API)'
            '</span><br>'
            + (f'Original saved in <code>{html.escape(BACKUP_DIR)}</code> - <b>Revert</b> writes it back.' if bak else
               f'<span style="color:{_GRAY}">Not changed by this tool (no backup to revert to).</span>'))
        self.revert_btn.disabled = not bak
        self._show_header()

    def use_wininet(self):
        self._revert_disarm()
        self.logp.section('Settings: use the WinINet downloader')
        try:
            prev = set_downloader('wininet')
            self.log(f'settings.json: downloader {prev} -> wininet' if prev != 'wininet' else
                     'settings.json: downloader is already wininet.', _GREEN)
        finally:
            self.logp.end()
            self._show_settings()

    def _revert_disarm(self):
        self._revert_armed = False
        self.revert_btn.description, self.revert_btn.button_style = 'Revert settings.json', ''
        self.settings_note.value = ''

    def revert(self):
        force = self._revert_armed
        self._revert_disarm()
        try:
            dl = revert_settings(force=force)
        except SettingsError as e:
            if 'changed since' not in str(e):
                raise
            self._revert_armed = True
            self.revert_btn.description, self.revert_btn.button_style = 'Revert anyway', 'danger'
            self.settings_note.value = (f'<span style="color:{_ORANGE}">{html.escape(str(e))}. Click "Revert anyway" '
                                        'to restore the original regardless.</span>')
            return
        self.logp.section('Settings: revert settings.json')
        self.log(f'settings.json restored to the original (downloader {dl}).', _GREEN)
        self.logp.end()
        self._show_settings()


def show_gui():
    """Build the Winget Manager UI and return its top-level widget (for embedding, e.g. tools_launcher)."""
    return WingetManagerGUI().ui


# %%
if __name__ == '__main__':
    display(show_gui())
