"""Extract the official eSpeak NG MSI without running its installer.

Run explicitly: python -m newsroom.media_fallback. Uses Windows MSI read APIs
and expand.exe only; it never installs a Python environment or system package.
"""
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import subprocess
import urllib.request

URL = 'https://github.com/espeak-ng/espeak-ng/releases/download/1.52.0/espeak-ng.msi'
SHA256 = '7f673c709ea5dd579d3b5ebb98688cc575328a6ab7438d2bc405b88cedaeafb9'


def extract(target: Path):
    target.mkdir(parents=True, exist_ok=True)
    msi = target / 'espeak-ng.msi'
    if not msi.exists() or msi.stat().st_size != 12765862:
        temporary = target / 'download.partial'
        urllib.request.urlretrieve(URL, temporary)
        if temporary.stat().st_size != 12765862:
            raise RuntimeError('Incomplete upstream MSI download; retry setup.')
        temporary.replace(msi)
    if hashlib.sha256(msi.read_bytes()).hexdigest() != SHA256:
        raise RuntimeError('eSpeak NG MSI checksum mismatch; extraction refused.')
    dll = ctypes.WinDLL('msi')
    uint_pointer = ctypes.POINTER(wintypes.UINT)
    dll.MsiOpenDatabaseW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, uint_pointer]
    dll.MsiDatabaseOpenViewW.argtypes = [wintypes.UINT, wintypes.LPCWSTR, uint_pointer]
    dll.MsiViewExecute.argtypes = [wintypes.UINT, wintypes.UINT]
    dll.MsiViewFetch.argtypes = [wintypes.UINT, uint_pointer]
    dll.MsiRecordGetStringW.argtypes = [wintypes.UINT, wintypes.UINT, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    dll.MsiRecordReadStream.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    dll.MsiCloseHandle.argtypes = [wintypes.UINT]
    handle = wintypes.UINT()
    def check(code):
        if code:
            raise OSError(f'Windows MSI read error {code}')
    check(dll.MsiOpenDatabaseW(str(msi.resolve()), None, ctypes.byref(handle)))
    def rows(query):
        view = wintypes.UINT()
        check(dll.MsiDatabaseOpenViewW(handle, query, ctypes.byref(view)))
        check(dll.MsiViewExecute(view, 0))
        try:
            while True:
                record = wintypes.UINT()
                code = dll.MsiViewFetch(view, ctypes.byref(record))
                if code == 259:
                    break
                check(code)
                yield record
                dll.MsiCloseHandle(record)
        finally:
            dll.MsiCloseHandle(view)
    def value(record, column):
        length = wintypes.DWORD(8192)
        buffer = ctypes.create_unicode_buffer(8193)
        check(dll.MsiRecordGetStringW(record, column, buffer, ctypes.byref(length)))
        return buffer.value
    files = {}
    for record in rows('SELECT `File`, `FileName`, `Component_` FROM `File`'):
        files[value(record,1)] = (value(record,2).split('|')[-1], value(record,3))
    directories = {}
    for record in rows('SELECT `Directory`, `Directory_Parent`, `DefaultDir` FROM `Directory`'):
        directories[value(record,1)] = (value(record,2), value(record,3).split('|')[-1].split(':')[0])
    components = {}
    for record in rows('SELECT `Component`, `Directory_` FROM `Component`'):
        components[value(record,1)] = value(record,2)
    raw = target / '_cabinet'
    raw.mkdir(exist_ok=True)
    for record in rows('SELECT `Name`, `Data` FROM `_Streams`'):
        name = value(record,1)
        if not name.lower().endswith('.cab'):
            continue
        cab = target / Path(name).name
        with cab.open('wb') as output:
            while True:
                buffer = ctypes.create_string_buffer(65536)
                size = wintypes.DWORD(65536)
                check(dll.MsiRecordReadStream(record, 2, buffer, ctypes.byref(size)))
                if not size.value:
                    break
                output.write(buffer.raw[:size.value])
        subprocess.run(['expand.exe', '-F:*', str(cab.resolve()), str(raw.resolve())], check=True, capture_output=True)
    dll.MsiCloseHandle(handle)
    for key, (filename, component) in files.items():
        source = raw / key
        if not source.exists():
            continue
        parts, directory = [], components[component]
        while directory in directories:
            parent, label = directories[directory]
            if label not in ('.', 'SourceDir', 'PFiles64', 'ProgramFiles64Folder'):
                parts.insert(0, label)
            directory = parent
        destination = target.joinpath(*parts, filename)
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.replace(destination)
    receipt = dict(url=URL, sha256=hashlib.sha256(msi.read_bytes()).hexdigest(), executable=[str(p) for p in target.glob('**/espeak-ng.exe')], license='GPL-3.0-or-later', license_url='https://github.com/espeak-ng/espeak-ng/blob/1.52.0/COPYING')
    (target/'download_receipt.json').write_text(json.dumps(receipt, indent=2), 'utf-8')
    return receipt


if __name__ == '__main__':
    print(json.dumps(extract(Path(__file__).resolve().parents[1]/'tools'/'espeak-ng'), indent=2))
