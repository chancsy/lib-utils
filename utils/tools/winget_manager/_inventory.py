"""Installed packages: `winget list` joined with install date and size from the registry (no file scanning).

Where the extra columns come from (all registry reads, ~20 ms for every entry together):
- ARP (Programs and Features) entries, HKLM 64- and 32-bit views and HKCU ...\\Uninstall\\<key>:
  `InstallDate` (YYYYMMDD, written by the installer; missing for some), `EstimatedSize` (KB, reported by the
  installer, not measured; missing or stale for some) and the key's last-write time.
- MSIX / Store apps: the AppModel repository key of the package (HKCU) - its last-write time. No size.

A winget row is joined to its registry entry by:
- `ARP\\<scope>\\<arch>\\<key>` / `MSIX\\<full name>` ids (not in the winget catalog): the id is the key.
- winget-catalog ids: ARP entry with the same DisplayName (preferring the same DisplayVersion), else an MSIX
  package with the same version. Rows that match neither keep blank date / size.
"""
import datetime
import winreg
from collections import defaultdict
from dataclasses import dataclass

from . import _winget

_UNINSTALL = r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
_APPX = r'Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages'
_ARP_VIEWS = [  # (winget scope\arch label(s), hive, registry view)
    (('Machine\\X64',), winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
    (('Machine\\X86',), winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
    (('User\\X64', 'User\\X86'), winreg.HKEY_CURRENT_USER, 0),
]


@dataclass
class Package:
    name: str
    id: str
    version: str
    available: str = ''          # newer version in the source; '' = up to date, or not from a source
    source: str = ''             # 'winget', 'msstore', or '' (found on the PC only, not in a source)
    kind: str = ''               # 'catalog' (has a source id), 'arp' or 'msix'
    install_date: datetime.date | None = None    # ARP InstallDate
    changed: datetime.datetime | None = None     # registry key last write (local time): ~ last install / update
    size_kb: int | None = None                   # ARP EstimatedSize
    reg_key: str = ''            # registry entry the extra columns came from
    duplicates: int = 1          # rows with this id (same id installed more than once, e.g. x64 + x86)

    @property
    def has_upgrade(self) -> bool:
        return bool(self.available)

    @property
    def scope(self) -> str:
        """'machine' (installed for all users: updating / uninstalling needs admin rights), 'user', or ''
        (unknown). From the registry hive of its entry (HKLM / HKCU), the ARP\\Machine / ARP\\User id, and
        MSIX packages, which are per user. Matched `winget list --details` "Installed Scope" on every package
        checked; an installer may still ask for admin rights on its own."""
        if self.kind == 'msix' or self.reg_key.startswith('HKCU\\'):
            return 'user'
        if self.reg_key.startswith('HKLM\\'):
            return 'machine'
        if self.kind == 'arp':
            return 'machine' if self.id.startswith('ARP\\Machine\\') else 'user' if self.id.startswith('ARP\\User\\') else ''
        return ''

    @property
    def needs_admin(self) -> bool | None:
        return {'machine': True, 'user': False}.get(self.scope)


def _filetime(ft: int) -> datetime.datetime:
    utc = datetime.datetime(1601, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(microseconds=ft // 10)
    return utc.astimezone().replace(tzinfo=None)


def _value(key, name):
    try:
        return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def _date(s) -> datetime.date | None:
    if not isinstance(s, str):
        return None
    s = s.strip()
    for fmt in ('%Y%m%d', '%Y-%m-%d', '%m/%d/%Y', '%d/%m/%Y'):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


@dataclass
class _Arp:
    path: str
    name: str
    version: str
    install_date: datetime.date | None
    size_kb: int | None
    changed: datetime.datetime


def read_arp() -> tuple[dict[str, _Arp], dict[str, list[_Arp]]]:
    """({'machine\\x64\\<key>': entry, ...} lower-case, {display name lower: [entries]})."""
    by_key, by_name = {}, defaultdict(list)
    for labels, hive, view in _ARP_VIEWS:
        hive_name = 'HKLM' if hive == winreg.HKEY_LOCAL_MACHINE else 'HKCU'
        try:
            root = winreg.OpenKey(hive, _UNINSTALL, 0, winreg.KEY_READ | view)
        except OSError:
            continue
        with root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                sub = winreg.EnumKey(root, i)
                try:
                    with winreg.OpenKey(root, sub) as k:
                        size = _value(k, 'EstimatedSize')
                        e = _Arp(f'{hive_name}\\{_UNINSTALL}\\{sub}' + (' (32-bit view)' if view == winreg.KEY_WOW64_32KEY else ''),
                                 _value(k, 'DisplayName') or '', _value(k, 'DisplayVersion') or '',
                                 _date(_value(k, 'InstallDate')), size if isinstance(size, int) and size > 0 else None,
                                 _filetime(winreg.QueryInfoKey(k)[2]))
                except OSError:
                    continue
                for label in labels:
                    by_key[f'{label}\\{sub}'.lower()] = e
                if e.name:
                    by_name[e.name.lower()].append(e)
    return by_key, by_name


def read_appx() -> dict[str, tuple[str, datetime.datetime]]:
    """{package full name lower: (full name, key last write)} for the current user's MSIX packages."""
    out = {}
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _APPX)
    except OSError:
        return out
    with root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            sub = winreg.EnumKey(root, i)
            try:
                with winreg.OpenKey(root, sub) as k:
                    out[sub.lower()] = (sub, _filetime(winreg.QueryInfoKey(k)[2]))
            except OSError:
                pass
    return out


def enrich(pkgs: list[Package]) -> None:
    """Fill install_date / changed / size_kb / reg_key from the registry, in place."""
    arp_key, arp_name = read_arp()
    appx = read_appx()
    appx_by_ver = defaultdict(list)
    for low, (full, t) in appx.items():
        parts = full.split('_')
        if len(parts) >= 2:
            appx_by_ver[parts[1]].append((full, t))

    def use_arp(p, e):
        p.install_date, p.size_kb, p.changed, p.reg_key = e.install_date, e.size_kb, e.changed, e.path

    def use_appx(p, full, t):
        p.changed, p.reg_key = t, f'HKCU\\{_APPX}\\{full}'

    for p in pkgs:
        if p.kind == 'arp':
            e = arp_key.get(p.id[4:].lower())
            if e:
                use_arp(p, e)
        elif p.kind == 'msix':
            hit = appx.get(p.id[5:].lower())
            if hit:
                use_appx(p, *hit)
        else:
            cands = arp_name.get(p.name.lower(), [])
            cands = [e for e in cands if e.version == p.version] or cands
            if cands:
                use_arp(p, cands[0])
            elif appx_by_ver.get(p.version):
                use_appx(p, *appx_by_ver[p.version][0])


def list_installed(on_progress=None) -> list[Package]:
    """Every package `winget list` reports, with date / size columns from the registry where available."""
    pkgs = []
    for r in _winget.list_raw(on_progress):
        pid = r.get('Id', '')
        kind = 'arp' if pid.startswith('ARP\\') else 'msix' if pid.startswith('MSIX\\') else 'catalog'
        pkgs.append(Package(r.get('Name', ''), pid, r.get('Version', ''), r.get('Available', ''),
                            r.get('Source', ''), kind))
    counts = defaultdict(int)
    for p in pkgs:
        counts[p.id.lower()] += 1
    for p in pkgs:
        p.duplicates = counts[p.id.lower()]
    enrich(pkgs)
    return pkgs
