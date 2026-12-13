"""Read-only parsers. Byte addresses use device-relative 512-byte sectors."""
import bisect
import re
import struct


def parse_superblock(raw):
    if len(raw) < 128 or struct.unpack_from('<I', raw)[0] != 0xF2F52010:
        raise ValueError('F2FS 超级块签名不匹配')
    block_log, seg_log, segs_sec = struct.unpack_from('<III', raw, 16)
    total_segs = struct.unpack_from('<I', raw, 68)[0]
    main = struct.unpack_from('<I', raw, 92)[0]
    # This release supports the 4 KiB / 2 MiB F2FS layout used by fnOS.
    if block_log != 12 or seg_log != 9 or not 0 < total_segs <= 8388608 or not segs_sec:
        raise ValueError('暂不支持此 F2FS 几何布局')
    return dict(block_size=4096, blocks_seg=512, segs_sec=segs_sec,
                total_segs=total_segs, main_sector=main * 8,
                uuid=raw[108:124].hex())


def parse_status(text):
    result = {}
    chunks = re.split(r'=====\[ partition info\(([^)]+)\)[^\n]*\n', text)
    for i in range(1, len(chunks), 2):
        name, body = chunks[i], chunks[i+1]
        def number(pattern):
            m = re.search(pattern, body, re.M)
            return int(m.group(1)) if m else None
        stats = dict(gc_calls=number(r'^GC calls:\s*(\d+)'),
                     gc_thread=number(r'^GC calls:.*gc_thread:\s*(\d+)'),
                     valid_blocks=number(r'^Utilization:.*?\((\d+) valid blocks'),
                     discard_blocks=number(r'^Utilization:.*?,\s*(\d+) discard blocks'),
                     dirty_segments=number(r'^  - Dirty:\s*(\d+)'),
                     prefree_segments=number(r'^  - Prefree:\s*(\d+)'),
                     free_segments=number(r'^  - Free:\s*(\d+)'),
                     current_sec=number(r'^Current Time Sec:\s*(\d+)'),
                     mounted_sec=number(r'^Current Time Sec:.*Mounted Time Sec:\s*(\d+)'),
                     checkpoint_calls=number(r'^CP calls:\s*(\d+)'))
        segs = re.findall(r'^  - (?:data|node) segments\s*:\s*(\d+)\s*\(BG:\s*(\d+)\)', body, re.M)
        stats['gc_segments'] = sum(int(a) for a, _ in segs) if len(segs) == 2 else None
        stats['bg_segments'] = sum(int(b) for _, b in segs) if len(segs) == 2 else None
        # Reclaimed counters are separate from the number of segments visited.
        reclaimed = re.search(r'  - Reclaimed segs\s*:(.*?)(?:\n\S|\Z)', body, re.S)
        vals = re.findall(r'^    - [^:]+:\s*(\d+)', reclaimed.group(1), re.M) if reclaimed else []
        stats['reclaimed_segments'] = sum(map(int, vals)) if vals else None
        stats['current_segments'] = [int(x) for x in re.findall(
            r'^  - (?:COLD\s+data|WARM\s+data|HOT\s+data|Dir\s+dnode|File\s+dnode|Indir\s+nodes):\s*(\d+)', body, re.M)]
        stats['current_segments_complete'] = len(stats['current_segments']) == 6
        stats['current_segments'] += [int(x) for x in re.findall(
            r'^  - (?:Pinned\s+file|ATGC\s+data):\s*(\d+)',body,re.M)]
        health=re.search(r'partition info\('+re.escape(name)+r'\)[^\n]*CP:\s*(\w+)',text)
        stats['checkpoint_health']=health.group(1) if health else 'Unknown'
        stats['unsafe_flags'] = sorted(set(re.findall(r'\b(?:need_fsck|cp_error|shutdown|cp_disabled|por_doing)\b', body, re.I)))
        result[name] = stats
    return result


def parse_mounts(text):
    disks = {}
    def decode(s):
        return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), s)
    for line in text.splitlines():
        parts = line.split(' - ', 1)
        if len(parts) != 2:
            continue
        left, right = parts[0].split(), parts[1].split()
        if len(left) < 6 or len(right) < 3 or right[0] != 'f2fs':
            continue
        source = decode(right[1])
        if not source.startswith('/dev/'):
            continue
        disk = disks.setdefault(source, dict(device=source, mounts=[], options=right[2]))
        mount = decode(left[4])
        if mount not in disk['mounts']:
            disk['mounts'].append(mount)
    return disks


ENTRY = re.compile(r'([0-5])\|\s*(\d+)')


def read_segments(lines, geometry, zones, progress=None):
    """Stream 6M+ segment records; retain just per-zone valid block totals."""
    starts = [z['start'] for z in zones]
    values = [0] * len(zones)
    count = 0
    main = geometry['main_sector']
    seg_sectors = geometry['blocks_seg'] * 8
    for line in lines:
        if '|' not in line or not line[:1].isdigit():
            continue
        first = re.match(r'^(\d+)\s+', line)
        if not first or int(first.group(1)) != count:
            raise ValueError('Segment 索引不连续，地图未更新')
        matches = ENTRY.findall(line)
        if not 1 <= len(matches) <= 10:
            raise ValueError('Segment 格式不受支持')
        for _, valid in matches:
            n = int(valid)
            if n > geometry['blocks_seg'] or count >= geometry['total_segs']:
                raise ValueError('Segment 数量或有效块越界')
            sector = main + count * seg_sectors
            zi = bisect.bisect_right(starts, sector) - 1
            if zi < 0 or sector + seg_sectors > zones[zi]['start'] + zones[zi]['len']:
                raise ValueError('Segment 与 Zone 边界不兼容')
            values[zi] += n
            count += 1
        if progress and count % 10000 == 0:
            progress(count, geometry['total_segs'])
    if count != geometry['total_segs']:
        raise ValueError('Segment 信息读取不完整')
    return values


def build_map(geometry, before, after, valid, current_segments):
    prior = {z['start']: z for z in before}
    rows = []
    end_main = geometry['main_sector'] + geometry['total_segs'] * 4096
    currents = {geometry['main_sector'] + n * 4096 for n in current_segments}
    for i, z in enumerate(after):
        if z['start'] < geometry['main_sector'] or z['start'] + z['len'] > end_main:
            continue  # Metadata and partial boundary zones are not main-area garbage.
        row = dict(z)
        row.update(valid_bytes=None, invalid_bytes=None, unwritten_bytes=None,
                   current=any(z['start'] <= s < z['start'] + z['len'] for s in currents), state='unknown')
        p = prior.get(z['start'])
        if z['type'] == 1:
            # Conventional zones have no meaningful sequential write pointer.
            # SIT can report their valid blocks, but capacity-valid is NOT
            # obsolete written data and must never be advertised as reclaimable.
            row['state']='conventional'
            row['capacity']=z['len']
            if valid is not None:
                v=valid[i]*4096
                if 0 <= v <= z['len']*512:row['valid_bytes']=v
            rows.append(row)
            continue
        if valid is not None and p and (p['wp'], p['cond'], p['capacity']) == (z['wp'], z['cond'], z['capacity']) and z['type'] == 2 and z['cond'] in (1, 2, 3, 4, 14):
            capacity = z['capacity'] * 512
            written = capacity if z['cond'] == 14 else (z['wp'] - z['start']) * 512
            v = valid[i] * 4096
            if 0 <= v <= written <= capacity:
                invalid = written - v
                row.update(valid_bytes=v, invalid_bytes=invalid, unwritten_bytes=capacity-written)
                row['state'] = 'empty' if written == 0 else ('invalid' if invalid else 'valid')
        # Physical zone conditions remain useful even when SIT information is missing.
        if valid is None and z['type'] == 2 and z['cond'] == 1 and row['valid_bytes'] is None:
            row['state'] = 'empty'
        rows.append(row)
    return rows


def gc_delta(old, new):
    keys = ('gc_calls', 'gc_thread', 'reclaimed_segments', 'gc_segments', 'bg_segments')
    if not old or any(old.get(k) is None or new.get(k) is None for k in ('gc_calls', 'reclaimed_segments')):
        return None
    if old.get('mounted_sec') != new.get('mounted_sec'):
        return None
    if new.get('current_sec', 0) < old.get('current_sec', 0):
        return None
    deltas = {}
    for k in keys:
        a, b = old.get(k), new.get(k)
        if a is None or b is None:
            deltas[k] = None
        elif b < a:
            return None
        else:
            deltas[k] = b-a
    return deltas
