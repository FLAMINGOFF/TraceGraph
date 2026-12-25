"""Freeze the current host's Python engine for Tauri externalBin."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
target = next(s.split(': ', 1)[1] for s in subprocess.check_output(
    ['rustc','-vV'], text=True).splitlines() if s.startswith('host: '))
out = root / 'desktop' / 'src-tauri' / 'binaries'
out.mkdir(parents=True, exist_ok=True)
stage = root / 'build' / 'engine'
stage.mkdir(parents=True, exist_ok=True)
suffix = '.exe' if os.name == 'nt' else ''
subprocess.run([sys.executable, '-m', 'PyInstaller', '--onefile', '--noconfirm',
                '--name', 'tracegraph-engine', '--paths', str(root),
                '--distpath', str(stage / 'dist'), '--workpath', str(stage / 'tmp'),
                '--specpath', str(stage), '--hidden-import=_duckdb',
                '--collect-all=pyarrow', '--collect-all=evtx', '--collect-data=docx',
                '--collect-data=reportlab', '--hidden-import=nacl._sodium', '--collect-submodules=duckdb',
                str(root / 'tools' / 'engine_entry.py')], cwd=root, check=True)
dest = out / ('tracegraph-engine-' + target + suffix)
shutil.copy2(stage / 'dist' / ('tracegraph-engine'+suffix), dest)
print(dest.name)
