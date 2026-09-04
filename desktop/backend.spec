# PyInstaller specification for the Windows desktop sidecar.
from pathlib import Path

from PyInstaller.building.build_main import Analysis, COLLECT, EXE, PYZ
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata


project_root = Path(SPEC).resolve().parents[1]
entrypoint = project_root / "desktop" / "backend_entry.py"

packages = [
    "server",
    "app",
    "fastapi",
    "uvicorn",
    "pydantic",
    "pydantic_settings",
    "pydantic_ai",
    "pydantic_graph",
    "sqlmodel",
    "sqlalchemy",
    "apscheduler",
    "ddgs",
    "keyring",
    "jieba",
    "httpx",
    "bs4",
]
hiddenimports = []
datas = []
for package in packages:
    hiddenimports.extend(collect_submodules(package))
    datas.extend(collect_data_files(package, include_py_files=False))
    try:
        datas.extend(copy_metadata(package, recursive=True))
    except Exception:
        # Some packages do not expose importlib metadata under the same name.
        pass

for filename in (
    "server/data.json",
    "server/official_source_manifest.usgs.json",
    "server/natural_gas_pipelines.json",
    "server/resources/stopwords/zh.txt",
    "server/resources/stopwords/en.txt",
    "server/resources/stopwords/countries_zh.txt",
    "server/resources/stopwords/countries_en.txt",
    "server/resources/stopwords/NOTICE.md",
    "server/resources/stopwords/LICENSE-zh.txt",
    "server/resources/stopwords/LICENSE-en.txt",
    "server/resources/stopwords/LICENSE-country-list.txt",
):
    source = project_root / filename
    if source.is_file():
        datas.append((str(source), str(Path(filename).parent)))

static_root = project_root / "app" / "static"
if static_root.is_dir():
    datas.append((str(static_root), "app/static"))

analysis = Analysis(
    [str(entrypoint)],
    pathex=[str(project_root)],
    binaries=[],
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "jupyter", "notebook"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(analysis.pure)
executable = EXE(
    pyz,
    analysis.scripts,
    exclude_binaries=True,
    name="wuziditu-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)
COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    analysis.zipfiles,
    name="wuziditu-backend",
)
