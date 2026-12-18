# -*- mode: python ; coding: utf-8 -*-

from importlib.util import find_spec
from pathlib import Path

project_root = Path(SPECPATH).resolve().parents[1]

# ITK (used by the elastix worker) loads its wrapper modules lazily, by file
# path, so import analysis finds neither the generated ITK*Python.py modules
# nor their compiled extensions. Ship both as files in the itk folder.
itk_spec = find_spec('itk')
if itk_spec is None:
    raise SystemExit(
        "itk (from itk-elastix) is not installed in this Python environment. "
        "From preprocessing/, run: python -m pip install -c constraints-dev.txt -e . pyinstaller"
    )
itk_dir = Path(itk_spec.submodule_search_locations[0])
itk_datas = [(str(path), 'itk') for path in itk_dir.glob('*.py')]
itk_binaries = [(str(path), 'itk') for path in itk_dir.glob('*.pyd')]

a = Analysis(
    [str(project_root / 'src' / 'artemis_preprocessing' / '__main__.py')],
    pathex=[str(project_root / 'src')],
    binaries=itk_binaries,
    datas=itk_datas,
    hiddenimports=['pandas', 'pydicom', 'pynetdicom'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    # Keep the rest of the itk package (itk.support, ...) as .py files too, so
    # the lazy loader resolves paths relative to it consistently.
    module_collection_mode={'itk': 'py'},
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='artemis_preprocessing',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
