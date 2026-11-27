# -*- mode: python ; coding: utf-8 -*-

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

spec_dir = Path(SPECPATH)
project_dir = spec_dir.parent.parent

datas = [(os.environ["CDT_BUILD_STATIC_DIR"], "app/static")]
# The SDK loads its endpoint catalog and CA bundles by filename.
datas += collect_data_files("aliyunsdkcore")
datas += collect_data_files("tzdata")

analysis = Analysis(
    [str(spec_dir / "entrypoint.py")],
    pathex=[str(project_dir)],
    datas=datas,
    # zoneinfo imports the region packages by name when loading bundled tzdata.
    hiddenimports=collect_submodules("tzdata"),
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], name="cdt-management", exclude_binaries=True, upx=False)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name="cdt-management", upx=False)
