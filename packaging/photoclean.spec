# Optional: a standalone app that needs no Python. Build it on the system it is for:
#   pip install pyinstaller && pyinstaller packaging/photoclean.spec
from PyInstaller.utils.hooks import collect_all, collect_data_files

datas = collect_data_files("photoclean")
binaries, hidden = [], []
for name in ("open_clip", "pillow_heif", "faiss"):
    d, b, h = collect_all(name)
    datas += d
    binaries += b
    hidden += h

a = Analysis(["launch.py"], datas=datas, binaries=binaries, hiddenimports=hidden)
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="photoclean", console=True)
coll = COLLECT(exe, a.binaries, a.datas, name="photoclean")
