#!/usr/bin/env python3
"""Build without fnOS's optional root LICENSE agreement screen.

Keep the repository LICENSE untouched and ship all notices inside the app.
"""
import io
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

root = Path(__file__).resolve().parents[1]
fnpack = shutil.which(os.environ.get('FNPACK_BIN', 'fnpack'))
if not fnpack:
    raise SystemExit('未找到 fnpack，请通过 FNPACK_BIN 指定可执行文件。')

with tempfile.TemporaryDirectory(prefix='hc620-fpk-') as temporary:
    stage = Path(temporary)
    # fnOS treats top-level LICENSE as a mandatory installer agreement.
    for name in ['app', 'cmd', 'config', 'wizard']:
        shutil.copytree(root/name, stage/name,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store', 'dev-data'))
    for name in ['manifest', 'ICON.PNG', 'ICON_256.PNG']:
        shutil.copyfile(root/name, stage/name)
    subprocess.run([fnpack, 'build', '-d', str(stage)], cwd=stage, check=True)
    package = stage/'hc620bind.fpk'
    with tarfile.open(package) as fpk:
        if any(n.lstrip('./') == 'LICENSE' for n in fpk.getnames()):
            raise SystemExit('FPK 意外包含根目录 LICENSE，会触发许可确认页。')
        with tarfile.open(fileobj=io.BytesIO(fpk.extractfile('app.tgz').read())) as app:
            files = {(member.name[2:] if member.name.startswith('./') else member.name): member for member in app.getmembers()}
            for notice in (root/'app/www/licenses').iterdir():
                if not notice.is_file():
                    continue
                member = files.get('www/licenses/'+notice.name)
                if member is None or app.extractfile(member).read() != notice.read_bytes():
                    raise SystemExit('FPK 许可文本缺失或不一致：'+notice.name)
    shutil.copyfile(package, root/'hc620bind.fpk')
print('FPK 已校验：不含安装许可确认页，应用内保留完整许可与第三方声明。')
