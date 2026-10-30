from pathlib import Path

root = Path(SPECPATH).parent
gui = Analysis([str(root / 'release/gui_entry.py')], pathex=[str(root)],
               datas=[(str(root / 'assets'), 'assets')], hiddenimports=['Crypto.Cipher.AES'])
native = Analysis([str(root / 'native_host.py')], pathex=[str(root)],
                  datas=[(str(root / 'cloud_policy.json'), '.')])
gui_exe = EXE(PYZ(gui.pure), gui.scripts, exclude_binaries=True, name='FetchDock',
              console=False, icon=str(root / 'assets/app-icon.ico'))
native_exe = EXE(PYZ(native.pure), native.scripts, exclude_binaries=True,
                 name='FetchDockNative', console=True, icon=str(root / 'assets/app-icon.ico'))
COLLECT(gui_exe, native_exe, gui.binaries, native.binaries, gui.datas, native.datas,
        name='FetchDock')
