import sys
from pathlib import Path

root = Path(SPECPATH).parent
gui = Analysis([str(root / 'release/gui_entry.py')], pathex=[str(root)],
               datas=[(str(root / 'fetchdock/assets'), 'fetchdock/assets')],
               binaries=[(str(Path(sys.base_prefix) / 'python3.dll'), '.')],
               hiddenimports=['Crypto.Cipher.AES', 'asyncio', 'http.cookies'], excludes=['curl_cffi'])
native = Analysis([str(root / 'native_host.py')], pathex=[str(root)],
                  datas=[(str(root / 'fetchdock/cloud_policy.json'), 'fetchdock')])
gui_exe = EXE(PYZ(gui.pure), gui.scripts, exclude_binaries=True, name='FetchDock',
              console=False, icon=str(root / 'fetchdock/assets/app-icon.ico'))
native_exe = EXE(PYZ(native.pure), native.scripts, exclude_binaries=True,
                 name='FetchDockNative', console=True, icon=str(root / 'fetchdock/assets/app-icon.ico'))
COLLECT(gui_exe, native_exe, gui.binaries, native.binaries, gui.datas, native.datas,
        name='FetchDock')
