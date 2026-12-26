#!/usr/bin/env python3
"""Rebuild an existing unsigned HC620 FPK container from current source.

Explicit fallback for an unavailable fnpack; never signs a package. Requires
an intact unsigned baseline and a freshly cross-compiled Linux amd64 server.
"""
import argparse
import gzip
import hashlib
import io
import os
from pathlib import Path
import re
import tarfile
import tempfile

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--base', required=True, type=Path, help='Existing unsigned HC620 FPK')
args = parser.parse_args()

with tarfile.open(args.base) as base:
    allowed = {'app.tgz', 'manifest', 'ICON.PNG', 'ICON_256.PNG', 'cmd', 'config', 'wizard'}
    if any(m.name.split('/')[0] not in allowed for m in base.getmembers()):
        raise SystemExit('基线包含未知或签名内容，请改用官方 fnpack。')
    manifest = base.extractfile('manifest').read().decode()
    if not re.search(r'^appname\s*=\s*hc620bind\s*$', manifest, re.M):
        raise SystemExit('基线不是 HC620 Helper。')
    checksum = re.search(r'^checksum\s*=\s*([0-9a-f]{32})\s*$', manifest, re.M)
    if not checksum or hashlib.md5(base.extractfile('app.tgz').read()).hexdigest() != checksum[1]:
        raise SystemExit('基线 FPK 内容校验失败。')

binary = (root/'app/server/bin/automount-server').read_bytes()
if binary[:6] != b'\x7fELF\x02\x01' or binary[18:20] != b'\x3e\x00':
    raise SystemExit('请先交叉编译 Linux amd64 服务端。')
current_manifest = (root/'manifest').read_text()
version = re.search(r'^version\s*=\s*(\S+)', current_manifest, re.M)[1]
if version.encode() not in binary:
    raise SystemExit('服务二进制中未找到当前版本，请重新构建。')

def add_tree(archive, directory, name):
    if name == 'wizard' and not directory.exists():
        entry = tarfile.TarInfo(name)
        entry.type, entry.mode = tarfile.DIRTYPE, 0o755
        archive.addfile(entry)
        return
    for path in [directory, *sorted(directory.rglob('*'))]:
        relative = path.relative_to(directory)
        if any(p in {'__pycache__', 'dev-data'} for p in relative.parts) or path.name == '.DS_Store' or path.suffix == '.pyc':
            continue
        if path.is_symlink():
            raise ValueError('拒绝打包符号链接：'+str(path))
        def canonical(info):
            info.uid = info.gid = 0
            info.uname = info.gname = ''
            info.mtime = 0
            info.mode = 0o755 if info.isdir() or info.name.startswith('cmd/') or info.name == 'server/bin/automount-server' else 0o644
            return info
        archive.add(path, arcname=str(Path(name)/relative), recursive=False, filter=canonical)

def add_bytes(archive, name, data):
    entry = tarfile.TarInfo(name)
    entry.size, entry.mode = len(data), 0o644
    archive.addfile(entry, io.BytesIO(data))

app_buffer = io.BytesIO()
with gzip.GzipFile(fileobj=app_buffer, mode='wb', mtime=0) as compressed:
    with tarfile.open(fileobj=compressed, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        for path in sorted((root/'app').iterdir()):
            if path.name == '.DS_Store': continue
            if not path.is_dir():
                raise ValueError('app 根目录出现未知文件：'+str(path))
            add_tree(archive, path, path.name)
        add_tree(archive, root/'config', 'config')
app_bytes = app_buffer.getvalue()
current_manifest = re.sub(r'^checksum\s*=.*\n?', '', current_manifest, flags=re.M).rstrip()
current_manifest += '\nchecksum='+hashlib.md5(app_bytes).hexdigest()+'\n'

output_buffer = io.BytesIO()
with gzip.GzipFile(fileobj=output_buffer, mode='wb', mtime=0) as compressed:
    with tarfile.open(fileobj=compressed, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        add_bytes(archive, 'app.tgz', app_bytes)
        for name in ['cmd', 'config', 'wizard']:
            add_tree(archive, root/name, name)
        for name in ['ICON.PNG', 'ICON_256.PNG']:
            add_bytes(archive, name, (root/name).read_bytes())
        add_bytes(archive, 'manifest', current_manifest.encode())
output = output_buffer.getvalue()
with tarfile.open(fileobj=io.BytesIO(output)) as archive:
    assert 'LICENSE' not in archive.getnames()
    with tarfile.open(fileobj=io.BytesIO(archive.extractfile('app.tgz').read())) as app:
        assert app.extractfile('server/bin/automount-server').read() == binary
        for notice in (root/'app/www/licenses').iterdir():
            if notice.is_file():
                assert app.extractfile('www/licenses/'+notice.name).read() == notice.read_bytes()

with tempfile.NamedTemporaryFile(dir=root, suffix='.fpk.tmp', delete=False) as handle:
    temporary = Path(handle.name)
    try:
        handle.write(output)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(temporary, root/'hc620bind.fpk')
    finally:
        if temporary.exists(): temporary.unlink()
print('已从当前源码生成未签名 FPK，版本 '+version+'，SHA256 '+hashlib.sha256(output).hexdigest())
