#!/usr/bin/env python3
"""Prepare an audited source archive and release assets, without publishing."""
import hashlib
import io
from pathlib import Path
import re
import shutil
import tarfile
import zipfile

root = Path(__file__).resolve().parents[1]
version = re.search(r'^version\s*=\s*(\S+)', (root/'manifest').read_text(), re.M).group(1)
prefix = 'HC620-Helper-'+version
output = root/'dist'
output.mkdir(exist_ok=True)
package = root/'hc620bind.fpk'
if not package.exists():
    raise SystemExit('先运行 scripts/build.sh，生成当前版本 FPK')
with tarfile.open(package) as fpk:
    manifest = fpk.extractfile('manifest').read().decode()
    packed_version = re.search(r'^version\s*=\s*(\S+)', manifest, re.M).group(1)
    if packed_version != version:
        raise SystemExit('FPK 版本不匹配，先重新构建')

root_files = ['LICENSE', 'THIRD_PARTY_NOTICES.md', 'DEPENDENCIES.md',
              'SECURITY.md', 'CONTRIBUTING.md', 'CHANGELOG.md', '.gitignore',
              'manifest', 'ICON.PNG', 'ICON_256.PNG']
source = [root/name for name in root_files]
for directory in ['app', 'cmd', 'config', 'wizard', 'scripts', 'tests', 'docs', 'licenses', 'screenshots', '.github']:
    for file in sorted((root/directory).rglob('*')):
        if file.name in {'README.md', 'HANDOFF.md', 'DEVELOPMENT.md', 'REVIEW.md', 'AGENTS.md'}:
            continue
        if not file.is_file() or file.is_symlink():
            continue
        relative = file.relative_to(root)
        if any(part in {'__pycache__', 'dev-data', 'bin', '.git', 'node_modules'} for part in relative.parts):
            continue
        if file.suffix in {'.fpk', '.zip', '.pyc', '.log', '.sqlite3'} or file.name.startswith('.env'):
            continue
        source.append(file)
source.append(root/'assets/hm-smr-helper-icon-master.png')
source = sorted(set(source))
archive = output/(prefix+'-source.zip')
with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as z:
    for file in source:
        if not file.is_file():
            raise SystemExit('源码清单文件缺失：'+str(file))
        z.write(file, prefix+'/'+file.relative_to(root).as_posix())
    z.writestr(prefix+'/wizard/', '')
release_fpk = output/(prefix+'-x86_64.fpk')
shutil.copyfile(package, release_fpk)
notes = root/('docs/RELEASE-v'+version+'.md')
if notes.exists():
    shutil.copyfile(notes, output/'RELEASE_NOTES.md')
with zipfile.ZipFile(archive) as z:
    for name in z.namelist():
        if Path(name).name in {'README.md', 'HANDOFF.md', 'DEVELOPMENT.md', 'REVIEW.md', 'AGENTS.md'}:
            raise SystemExit('源码包包含仅限本地的文档：'+name)
        if name.endswith(('.py', '.js', '.go', '.sh', '.md', '.json', '.yml')):
            text = z.read(name).decode('utf-8')
            if re.search(('/'+'Users/[^/]+|'+'VE'+'GP148Y|'+'VF'+'GGY8XD|'+r'gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]+|-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----'), text):
                raise SystemExit('发布包发现需检查的个人路径、真实样例或敏感信息：'+name)
assets = [archive, release_fpk]
checksums = ''.join(hashlib.sha256(file.read_bytes()).hexdigest()+'  '+file.name+'\n' for file in assets)
(output/'SHA256SUMS.txt').write_text(checksums)
print('Prepared '+str(archive))
print('Prepared '+str(release_fpk))
print('Files in source archive: '+str(len(source)))
print('No remote push or Release was performed.')
