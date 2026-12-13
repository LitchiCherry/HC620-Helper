"""Read-only running-build identification; no version-only claims of a fix."""
import hashlib
import json
from pathlib import Path
import platform
import sys

CATALOG = Path(__file__).with_name('verified-kernels.json')


def identify():
    evidence = dict(system=sys.platform, architecture=platform.machine(),
                    release=platform.release(), version=platform.version())
    for key, path in [('kernel_notes_sha256', '/sys/kernel/notes'),
                      ('f2fs_notes_sha256', '/sys/module/f2fs/notes/.note.gnu.build-id')]:
        try:
            raw=Path(path).read_bytes()
            if raw:evidence[key]=hashlib.sha256(raw).hexdigest()
        except OSError:pass
    try:evidence['f2fs_srcversion']=Path('/sys/module/f2fs/srcversion').read_text().strip()
    except OSError:pass
    evidence['f2fs_module_loaded']=Path('/sys/module/f2fs/initstate').exists()
    return evidence


def evaluate(evidence, records):
    result=dict(status='unknown', label='暂无法确认修复', allowed=False,
                reason='未确认此构建是否包含相关修复；已开放手动整理，但不代表安全验证通过。整理中断电可能存在文件系统一致性风险。',
                cve='CVE-2026-46175', evidence=evidence,
                source='https://git.kernel.org/stable/c/8be551f538dc5b64183e27bd45a7a0795263f760')
    if evidence.get('system')!='linux' or evidence.get('architecture')!='x86_64':return result
    result['allowed']=True  # Unknown patch state is advisory, as requested by the user.
    for record in records:
        match=record.get('match',{})
        # Bind the running kernel, and the running module if separately loaded.
        required={'release','version','kernel_notes_sha256','f2fs_module_loaded'}
        if evidence.get('f2fs_module_loaded'):required.add('f2fs_notes_sha256')
        if not required.issubset(match) or not record.get('source'):continue
        if any(not match.get(k) for k in required-{'f2fs_module_loaded'}):continue
        if not all(evidence.get(k)==v for k,v in match.items()):continue
        status=record.get('status')
        if status not in ('fixed','affected'):continue
        result.update(status=status,allowed=status=='fixed',
                      label='已确认修复' if status=='fixed' else '已确认受影响',
                      reason='当前运行构建匹配已核实的修复记录。' if status=='fixed' else '当前运行构建匹配受影响记录，请更新飞牛系统。',
                      source=record['source'])
        break
    return result


def inspect():
    try:
        records=json.loads(CATALOG.read_text())['builds']
        if not isinstance(records,list):raise ValueError('invalid catalog')
    except (OSError,ValueError,KeyError,TypeError):records=[]
    return evaluate(identify(),records)
