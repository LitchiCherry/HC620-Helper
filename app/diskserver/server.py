#!/usr/bin/env python3
"""HM-SMR observer with explicit user-requested filesystem GC; no raw resets."""
import argparse
import collections
import contextlib
import datetime
import fcntl
import hashlib
import http.server
import json
import logging
import os
from pathlib import Path
import queue
import re
import secrets
import signal
import socket
import socketserver
import sqlite3
import stat
import struct
import sys
import threading
import time
import urllib.parse
import zlib

from model import parse_mounts, parse_status, parse_superblock, read_segments, build_map, gc_delta
from gc_engine import GCEngine, NativeGC

VERSION = '1.1.7'
PREFIX = '/app/hc620bind/disk'
INTERVALS = (0, 300, 600, 1800, 3600)
NAME = re.compile(r'^[a-zA-Z0-9_.-]{1,64}$')


def validate_disk_order(value):
    if not isinstance(value, list) or len(value) > 128:
        raise ValueError('磁盘排序格式无效，最多支持 128 块磁盘')
    if any(not isinstance(key, str) or not NAME.fullmatch(key) for key in value):
        raise ValueError('磁盘标识无效')
    if len(set(value)) != len(value):
        raise ValueError('磁盘排序包含重复标识')
    return list(value)


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


def read_text(path, default=''):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


def atomic_json(path, data):
    tmp = path.with_suffix('.tmp')
    raw = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()
    with open(tmp, 'wb') as f:
        os.chmod(tmp, 0o600)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def report_zones(device):
    """Linux BLKREPORTZONE only. All descriptors use 512-byte sectors."""
    zones = []
    fd = os.open(device, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        if not stat.S_ISBLK(os.fstat(fd).st_mode):
            raise ValueError('不是块设备')
        cursor = 0
        for _ in range(4096):
            buf = bytearray(16 + 64 * 1024)
            struct.pack_into('=QII', buf, 0, cursor, 1024, 0)
            fcntl.ioctl(fd, 0xc0101282, buf, True)  # _IOWR(0x12,130,struct blk_zone_report)
            count, flags = struct.unpack_from('=II', buf, 8)
            if count > 1024:
                raise ValueError('Zone 报告长度异常')
            if not count:
                break
            for n in range(count):
                off = 16 + n * 64
                start, length, wp = struct.unpack_from('=QQQ', buf, off)
                typ, cond = buf[off+24], buf[off+25]
                cap = struct.unpack_from('=Q', buf, off+32)[0] if flags & 1 else length
                if typ == 1:cap = length
                if not length or start < cursor or cap > length:
                    raise ValueError('Zone 报告边界异常')
                zones.append(dict(index=len(zones), start=start, len=length, capacity=cap,
                                  wp=wp, type=typ, cond=cond))
                cursor = start + length
            if count < 1024:
                break
        else:
            raise ValueError('Zone 数量超出支持范围')
    finally:
        os.close(fd)
    if not zones:
        raise ValueError('设备未返回 Zone 信息')
    return zones


def geometry_for(device):
    # Only called during an explicit/automatic map refresh, not the 10s poll.
    with open(device, 'rb', buffering=0) as f:
        for offset in (1024, 5120):
            f.seek(offset)
            raw = f.read(128)
            try:
                return parse_superblock(raw)
            except ValueError:
                pass
    raise ValueError('无法读取受支持的 F2FS 超级块')


def discover():
    disks = []
    mounted = parse_mounts(Path('/proc/self/mountinfo').read_text())
    candidates = {os.path.realpath(source): dict(entry) for source, entry in mounted.items()}
    # Scan kernel block devices, not a fixed list of /dev/sd letters. Include
    # unmounted HM/HA devices so users can still inspect physical zone states.
    for sysdir in Path('/sys/class/block').iterdir():
        if not (sysdir/'partition').exists() and read_text(sysdir/'queue/zoned') == 'host-managed':
            device = '/dev/'+sysdir.name
            candidates.setdefault(device, dict(device=device, mounts=[], options=''))
    for source, entry in candidates.items():
        device = os.path.realpath(source)
        name = os.path.basename(device)
        if not NAME.fullmatch(name):
            continue
        sysdir = Path('/sys/class/block') / name
        f2fs_dir = Path('/sys/fs/f2fs') / name
        has_f2fs = f2fs_dir.is_dir()
        model = read_text(sysdir / 'device/model', 'F2FS 存储设备')
        wwid = read_text(sysdir / 'device/wwid') or read_text(sysdir / 'wwid')
        serial = read_text(sysdir / 'device/serial')
        devno = read_text(sysdir / 'dev')
        udev = read_text(Path('/run/udev/data') / ('b'+devno))
        m = re.search(r'^E:ID_SERIAL_SHORT=(.+)$', udev, re.M)
        if not serial and m:
            serial = m.group(1)
        ident = wwid or serial or ('device:'+device)
        key = hashlib.sha256(ident.encode()).hexdigest()[:24]
        zoned = read_text(sysdir / 'queue/zoned', 'unknown')
        if zoned != 'host-managed':
            continue
        whole = not (sysdir / 'partition').exists()
        size = read_text(sysdir / 'size', '0')
        capacity = int(size) * 512 if size.isdigit() else 0
        entry.update(id=key, name=name, device=device, model=model, serial=serial, wwid=wwid,
                     stable_identity=bool(wwid or serial), zoned=zoned, capacity=capacity,
                     supported=whole and zoned == 'host-managed',
                     has_f2fs=has_f2fs, filesystem='F2FS' if has_f2fs else '未挂载 F2FS')
        entry['label'] = next((os.path.basename(p) for p in entry['mounts'] if p.startswith('/vol00/')), name)
        entry['background_gc'] = has_f2fs and 'background_gc=off' not in entry['options'].split(',')
        entry['session_inode'] = f2fs_dir.stat().st_ino if has_f2fs else 0
        disks.append(entry)
    return sorted(disks, key=lambda d: d['name'])


def summary(rows):
    totals = dict(valid_bytes=0, invalid_bytes=0, unwritten_bytes=0, empty_zones=0,
                  invalid_zones=0, unknown_zones=0, total_zones=len(rows), complete=True,
                  conventional_zones=0,conventional_capacity_bytes=0,conventional_valid_bytes=0,
                  sequential_zones=0,sequential_unknown_zones=0,invalid_complete=True,unwritten_complete=True)
    for row in rows:
        if row.get('valid_bytes') is not None:totals['valid_bytes']+=row['valid_bytes']
        if row.get('type') == 1 or row['state']=='conventional':
            totals['conventional_zones']+=1
            totals['conventional_capacity_bytes']+=row['len']*512
            if row.get('valid_bytes') is not None:totals['conventional_valid_bytes']+=row['valid_bytes']
            else:totals['complete']=False
            continue
        if row.get('type') == 2:
            totals['sequential_zones']+=1
            missing=False
            for key,flag in (('invalid_bytes','invalid_complete'),('unwritten_bytes','unwritten_complete')):
                if row[key] is None:
                    totals[flag]=False
                    missing=True
                else:totals[key]+=row[key]
            if missing:totals['sequential_unknown_zones']+=1
            if missing or row.get('valid_bytes') is None:totals['complete']=False
        else:
            # Unknown zone types cannot silently make totals look complete.
            totals['invalid_complete']=False
            totals['unwritten_complete']=False
            totals['complete']=False
        if row['state'] in ('empty', 'invalid', 'unknown'):
            totals[row['state']+'_zones'] += 1
    return totals


def buckets(rows, max_cells=640):
    stride = max(1, (len(rows)+max_cells-1)//max_cells)
    cells = []
    for start in range(0, len(rows), stride):
        sub = rows[start:start+stride]
        cnt = dict(collections.Counter(r['state'] for r in sub))
        current = any(r['current'] for r in sub)
        state = 'unknown' if cnt.get('unknown') else ('invalid' if cnt.get('invalid') else ('valid' if cnt.get('valid') else ('conventional' if cnt.get('conventional') else 'empty')))
        cells.append(dict(first=sub[0]['index'], last=sub[-1]['index'], count=len(sub), state=state,
                          current=current, states=cnt,
                          invalid_bytes=sum(r['invalid_bytes'] or 0 for r in sub)))
    return cells


class SharedOperationLock:
    """Serialize map/GC workers and mount changes in the host process."""
    def __init__(self, path=None):
        self.local = threading.Lock()
        self.path = path
        self.fd = None
    def __enter__(self):
        self.local.acquire()
        try:
            if self.path:
                self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
                fcntl.flock(self.fd, fcntl.LOCK_EX)
            return self
        except BaseException:
            if self.fd is not None: os.close(self.fd)
            self.fd = None
            self.local.release()
            raise
    def __exit__(self, *_):
        try:
            if self.fd is not None:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
                os.close(self.fd)
                self.fd = None
        finally:
            self.local.release()


class Monitor:
    def __init__(self, data, fixture=None):
        self.dir = Path(data)
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.operation_lock = SharedOperationLock(os.environ.get('HM_OPERATION_LOCK'))
        self.save_lock = threading.Lock()
        self.disks = {}
        self.maps = {}
        self.jobs = {}
        self.previous = {}
        self.history = []
        self.settings = {'interval': 0}
        self.disk_order = []
        self.persist_error = ''
        self.collect_error = ''
        self.sample_initialized = False
        self.last_poll_failure = ''
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.token = secrets.token_urlsafe(32)
        self.fixture = fixture
        self.started = now()
        self.last_attempt = {}
        self.blocked_files = set()
        self.logs = QueryLog(self.dir/'queries.sqlite3')
        self.load()
        self.gc = GCEngine(self,NativeGC(discover,geometry_for),atomic_json,now)
        safety=self.gc.ops.safety()
        self.logs.add('gc','info','','内核修复状态：'+safety.get('label','未确认'),safety)

    def load(self):
        for name in ('settings', 'history', 'disk-order'):
            path = self.dir / (name+'.json')
            try:
                if not path.exists():
                    continue
                if path.stat().st_size > 8*1024*1024:
                    raise ValueError('文件超过大小限制')
                value = json.loads(path.read_text())
                if name == 'settings':
                    if type(value.get('interval')) is not int or value['interval'] not in INTERVALS:
                        raise ValueError('无效刷新间隔')
                    self.settings = {'interval': value['interval']}
                elif name == 'disk-order':
                    self.disk_order = validate_disk_order(value)
                else:
                    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
                        raise ValueError('记录格式不符')
                    self.history = value[-2000:]
            except (OSError, ValueError, TypeError, AttributeError) as e:
                try:
                    path.replace(path.with_name(name+'.corrupt.'+str(time.time_ns())+'.json'))
                    suffix = '损坏文件已另存保留'
                except OSError:
                    self.blocked_files.add(name)
                    suffix = '原文件保留，已停止覆盖此文件'
                self.persist_error = '读取 '+name+' 失败：'+str(e)+'；'+suffix
                logging.exception('加载失败')

    def set_disk_order(self, value):
        order = validate_disk_order(value)
        with self.save_lock:
            if 'disk-order' in self.blocked_files:
                raise ValueError('排序文件不可写，已保留原设置')
            atomic_json(self.dir/'disk-order.json', order)
            with self.lock:
                self.disk_order = order
        self.logs.add('settings', 'success', '', '磁盘显示顺序已自动保存', {'disk_order': order})
        return list(order)

    def save_history(self):
        if 'history' in self.blocked_files:
            return
        with self.save_lock:
            with self.lock:
                data = list(self.history)
            try:
                atomic_json(self.dir / 'history.json', data)
            except OSError as e:
                with self.lock:
                    self.persist_error = '整理记录保存失败：'+str(e)
                logging.exception('保存记录失败')

    def set_interval(self, value):
        if type(value) is not int or value not in INTERVALS:
            raise ValueError('请选择支持的刷新间隔')
        with self.save_lock:
            if 'settings' in self.blocked_files:
                raise ValueError('原设置文件损坏且无法保留，请检查应用数据目录权限')
            atomic_json(self.dir / 'settings.json', {'interval': value})
            with self.lock:
                self.settings = {'interval': value}
        self.logs.add('settings', 'success', '', '地图自动刷新已关闭' if not value else '地图自动刷新间隔已设为 %d 分钟' % (value//60), {'interval_seconds':value})

    def event(self, disk, typ, **fields):
        self.history.append(dict(id=secrets.token_hex(8), disk_id=disk['id'], device=disk['device'],
                                 label=disk['label'], at=now(), kind=typ, **fields))
        self.history = self.history[-2000:]

    def poll(self):
        found = discover()
        status_path = '/sys/kernel/debug/f2fs/status'
        status_error = ''
        try:
            raw_status = Path(status_path).read_text()
            stats = parse_status(raw_status)
            if not stats:
                status_error = 'F2FS 统计格式无法识别'
        except OSError as e:
            raw_status = ''
            stats = {}
            status_error = 'F2FS 回收统计不可读取：'+str(e)
        sampled = now()
        save = False
        alive = set()
        with self.lock:
            old_disks = self.disks
            updated = {}
            for disk in found:
                key = disk['id']
                if key in alive:
                    # Never merge different drives just because firmware repeats IDs.
                    key += ':'+disk['name']
                    disk['id'] = key
                alive.add(key)
                s = stats.get(disk['name'])
                disk.update(stats=s, sampled_at=sampled, stats_error=status_error or ('' if s else '没有此盘的 F2FS 统计'),
                            activity='unknown', recent_event=None)
                previous = self.previous.get(key)
                session = (disk['device'], disk['session_inode'])
                if s and previous and previous['session'] == session:
                    delta = gc_delta(previous['stats'], s)
                    if delta is not None:
                        disk['activity'] = 'idle'
                        if delta['gc_calls'] or delta['reclaimed_segments']:
                            typ = 'gc_reclaimed' if delta['reclaimed_segments'] else 'gc_attempt'
                            self.event(disk, typ, from_at=previous['at'], to_at=sampled, delta=delta,
                                       valid_before=previous['stats'].get('valid_blocks'), valid_after=s.get('valid_blocks'))
                            disk['activity'] = 'recent'
                            self.logs.add('stats', 'info', key,
                                          '回收计数变化：GC %d 次，处理计数 +%d 段（不等于释放空间）' % (delta['gc_calls'] or 0, delta['reclaimed_segments'] or 0),
                                          dict(disk_label=disk['label'], device=disk['device'], delta=delta,
                                               from_at=previous['at'], to_at=sampled, raw_statistics=raw_status))
                            save = True
                    else:
                        self.event(disk, 'baseline', note='挂载时间或计数变化，重新建立基线')
                        self.logs.add('stats', 'info', key, '统计计数重置，重新建立采样基线',
                                      dict(disk_label=disk['label'], device=disk['device']))
                        save = True
                elif s:
                    self.event(disk, 'baseline', note='开始采样；之前的整理过程不可追溯')
                    save = True
                if s:
                    self.previous[key] = dict(stats=s, at=sampled, session=session)
                else:
                    self.previous.pop(key, None)
                disk['recent_event'] = next((e for e in reversed(self.history) if e.get('disk_id') == key and e.get('kind') in ('gc_reclaimed', 'gc_attempt')), None)
                old = self.disks.get(key)
                if old and old.get('session_inode') != disk['session_inode']:
                    self.maps.pop(key, None)
                updated[key] = disk
            for key in set(self.previous)-alive:
                self.previous.pop(key, None)
            for key in set(self.maps)-alive:
                self.maps.pop(key, None)
            self.disks = updated
            self.collect_error = ''
            if not self.sample_initialized:
                self.logs.add('stats', 'info', '', '服务启动检测：发现 %d 块 HM-SMR 硬盘%s' % (
                    len(updated), ' · '+ '、'.join(d['label'] for d in updated.values()) if updated else ''),
                    dict(devices=found, queried_at=sampled))
                self.sample_initialized = True
            else:
                for key in old_disks.keys()-updated.keys():
                    d=old_disks[key]
                    self.logs.add('stats','warning',key,'硬盘已离线或不再可识别',dict(disk_label=d['label'],device=d['device']))
                for key, d in updated.items():
                    old=old_disks.get(key)
                    fields=('device','label','mounts','filesystem','session_inode','background_gc')
                    changes={field:dict(before=old.get(field),after=d.get(field)) for field in fields
                             if old and old.get(field)!=d.get(field)}
                    if old is None or changes:
                        self.logs.add('stats','info',key,'硬盘已接入' if old is None else '硬盘挂载或设备状态变化',
                                      dict(disk_label=d['label'],device=d['device'],changes=changes,mounts=d.get('mounts',[])))
            for key,d in updated.items():
                old=old_disks.get(key,{})
                error=d['stats_error'] if d.get('has_f2fs',True) else ''
                old_error=old.get('stats_error','') if old.get('has_f2fs',True) else ''
                if error and error!=old_error:
                    self.logs.add('stats','warning',key,'回收统计读取失败：'+error,
                                  dict(disk_label=d['label'],device=d['device'],error=error,source=status_path,raw_statistics=raw_status))
                elif old_error and not error:
                    self.logs.add('stats','success',key,'回收统计读取已恢复',dict(disk_label=d['label'],device=d['device']))
                current_stats=d.get('stats') or {}
                old_stats=old.get('stats') or {}
                health=(current_stats.get('checkpoint_health'),current_stats.get('unsafe_flags',[]))
                old_health=(old_stats.get('checkpoint_health'),old_stats.get('unsafe_flags',[]))
                unhealthy=bool(current_stats) and (health[0]!='Good' or bool(health[1]))
                old_unhealthy=bool(old_stats) and (old_health[0]!='Good' or bool(old_health[1]))
                if unhealthy and health!=old_health:
                    message='检查点状态 %s%s' % (health[0], '；标记 '+', '.join(health[1]) if health[1] else '')
                    self.logs.add('stats','error',key,'文件系统状态异常：'+message,
                                  dict(disk_label=d['label'],device=d['device'],statistics=current_stats,raw_statistics=raw_status))
                elif current_stats and old_unhealthy and not unhealthy:
                    self.logs.add('stats','success',key,'文件系统检查点状态已恢复正常',dict(disk_label=d['label'],device=d['device']))
            if self.last_poll_failure:
                self.logs.add('stats','success','','硬盘采样已恢复',dict(previous_error=self.last_poll_failure))
                self.last_poll_failure = ''
        if save:
            self.save_history()

    def log_poll_failure(self, error):
        message=str(error)
        if message != self.last_poll_failure:
            self.logs.add('stats','error','','硬盘采样失败：'+message,dict(error=message))
            self.last_poll_failure=message

    def request_map(self, key, reason='manual'):
        with self.lock:
            disk = self.disks.get(key)
            if not disk:
                raise ValueError('硬盘已离线或尚未检测到')
            if not disk['supported']:
                raise ValueError('第一版区域地图仅支持整盘挂载的主机管理型 F2FS 硬盘')
            if self.gc.is_busy(key):
                raise ValueError('此盘正在整理；完成后会自动刷新地图')
            job = self.jobs.get(key, {})
            if job.get('state') in ('queued', 'running'):
                return job
            if time.monotonic() - self.last_attempt.get(key, -1e9) < 30:
                raise ValueError('刷新间隔至少 30 秒，请稍后重试')
            job = dict(state='queued', progress=0, stage='等待采集', done=0, total=0,
                       reason=reason, started_at=now(), error='')
            self.jobs[key] = job
            self.last_attempt[key] = time.monotonic()
            self.queue.put((key, dict(disk)))
            self.logs.add('refresh', 'info', key, ('手动' if reason=='manual' else '自动')+'刷新地图已排队', {'disk_label':disk['label'],'device':disk['device'],'reason':reason})
            return dict(job)

    def progress(self, key, **value):
        with self.lock:
            self.jobs[key].update(value)

    def collect_map(self, key, disk):
        t0 = time.monotonic()
        if not disk.get('has_f2fs', True):
            self.progress(key, state='running', progress=10, stage='查询硬盘 Zone 状态')
            zones = report_zones(disk['device'])
            rows = []
            for z in zones:
                empty = z['cond'] == 1 and z['type'] in (2, 3)
                rows.append(dict(z, valid_bytes=0 if empty else None, invalid_bytes=0 if empty else None,
                                 unwritten_bytes=z['capacity']*512 if empty else None,
                                 current=False, state='conventional' if z['type']==1 else ('empty' if empty else 'unknown')))
            with self.lock:
                current = self.disks.get(key)
                if not current or current['device'] != disk['device'] or current['session_inode'] != disk['session_inode']:
                    raise ValueError('采集中设备状态变化，结果已丢弃')
                self.maps[key] = dict(sampled_at=now(), started_at=self.jobs[key]['started_at'],
                                     duration=round(time.monotonic()-t0, 1), summary=summary(rows),
                                     cells=buckets(rows), rows=rows, geometry={}, scope='physical')
                self.jobs[key].update(state='done', progress=100, stage='刷新完成（仅物理区域状态）', finished_at=now())
            self.logs.add('map', 'success', key, '物理区域查询完成：%d 个 Zone，耗时 %.1f 秒' % (len(rows),time.monotonic()-t0),
                          {'disk_label':disk['label'],'device':disk['device'],'duration_seconds':round(time.monotonic()-t0,1),
                           'scope':'physical','summary':summary(rows),'zones':rows})
            return
        self.progress(key, state='running', progress=1, stage='读取文件系统布局')
        geometry = geometry_for(disk['device'])
        layout = read_text('/proc/fs/f2fs/'+disk['name']+'/disk_map')
        if 'Disk Map for multi devices' in layout:
            raise ValueError('暂不支持多设备 F2FS 布局')
        m = re.search(r'Main\s*:\s*(0x[0-9a-fA-F]+)', layout)
        if m and int(m.group(1), 16)*8 != geometry['main_sector']:
            raise ValueError('内核布局与超级块不一致')
        self.progress(key, progress=3, stage='查询硬盘 Zone 写指针', total=geometry['total_segs'])
        before = report_zones(disk['device'])
        def advance(done, total):
            self.progress(key, progress=5+int(85*done/total), done=done, total=total, stage='读取 F2FS 有效块分布')
        self.progress(key, progress=5, stage='读取 F2FS 有效块分布')
        with open('/proc/fs/f2fs/'+disk['name']+'/segment_info') as f:
            valid = read_segments(f, geometry, before, advance)
        self.progress(key, progress=92, done=geometry['total_segs'], stage='核对 Zone 状态变化')
        after = report_zones(disk['device'])
        # A changing descriptor list cannot be matched to the streamed SIT counts.
        if [(z['start'], z['len']) for z in before] != [(z['start'], z['len']) for z in after]:
            raise ValueError('Zone 布局在采集中发生变化')
        with self.lock:
            current = self.disks.get(key)
            if not current or current['session_inode'] != disk['session_inode'] or current['device'] != disk['device']:
                raise ValueError('采集中挂载状态变化，已丢弃结果')
            active = (current.get('stats') or {}).get('current_segments', [])
        rows = build_map(geometry, before, after, valid, active)
        if not rows:
            raise ValueError('未找到完全处于 F2FS 主数据区内的 Zone')
        self.progress(key, progress=97, stage='生成区域地图')
        snap = dict(sampled_at=now(), started_at=self.jobs[key]['started_at'], duration=round(time.monotonic()-t0, 1),
                    summary=summary(rows), cells=buckets(rows), rows=rows, geometry=geometry,
                    session_inode=disk['session_inode'], scope='f2fs')
        with self.lock:
            self.maps[key] = snap
            self.jobs[key].update(state='done', progress=100, stage='刷新完成', finished_at=now())
        self.logs.add('map', 'success', key, 'F2FS 地图刷新完成：%d 个 Zone，%d 个空区，耗时 %.1f 秒' % (len(rows),snap['summary']['empty_zones'],snap['duration']),
                      {'disk_label':disk['label'],'device':disk['device'],'geometry':geometry,'summary':snap['summary'],
                       'duration_seconds':snap['duration'],'sampled_at':snap['sampled_at'],
                       'note':'非原子快照；无效空间属于估算','zones':rows})

    def map_worker(self):
        while not self.stop.is_set():
            try:
                key, disk = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            try:
                with self.operation_lock:
                    self.collect_map(key, disk)
            except Exception as e:
                logging.exception('区域地图采集失败')
                self.progress(key, state='error', stage='刷新失败', error=str(e), finished_at=now())
                self.logs.add('map', 'error', key, '区域地图刷新失败：'+str(e), {'disk_label':disk['label'],'device':disk['device'],'error':str(e)})
            finally:
                self.queue.task_done()

    def run(self):
        threading.Thread(target=self.map_worker, daemon=True).start()
        self.gc_thread = threading.Thread(target=self.gc.run, daemon=False)
        self.gc_thread.start()
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                self.poll()
                with self.lock:
                    interval = self.settings['interval']
                    due = [k for k, d in self.disks.items() if d['supported'] and interval and
                           started-self.last_attempt.get(k, -1e9) >= interval]
                for key in due:
                    with contextlib.suppress(ValueError):
                        self.request_map(key, 'auto')
            except Exception as e:
                if str(e)!=self.last_poll_failure:
                    logging.exception('采样失败')
                with self.lock:
                    self.collect_error = str(e)
                    for d in self.disks.values():
                        d['activity'] = 'unknown'
                        d['stats_error'] = '本轮采样失败，以下为上次数据'
                    self.previous.clear()
                self.log_poll_failure(e)
            self.stop.wait(max(0.1, 10-(time.monotonic()-started)))

    def view(self):
        with self.lock:
            disks = []
            for key, d in self.disks.items():
                result = dict(d)
                snap = self.maps.get(key)
                result['map'] = {k: v for k, v in snap.items() if k not in ('rows', 'session_inode')} if snap else None
                result['job'] = dict(self.jobs.get(key, {}))
                result['gc_job'] = self.gc.public(key)
                result['kernel_safety'] = self.gc.ops.safety()
                result['gc_available'] = bool(result['kernel_safety']['allowed'] and not (d.get('stats') or {}).get('unsafe_flags') and d.get('supported') and d.get('has_f2fs') and d.get('stable_identity') and not self.fixture and not self.gc.blocked)
                interval = self.settings['interval']
                result['next_refresh_seconds'] = max(0, round(interval-(time.monotonic()-self.last_attempt.get(key, time.monotonic())))) if interval else None
                disks.append(result)
            return dict(version=VERSION, token=self.token, started_at=self.started, settings=dict(self.settings),
                        disks=disks, disk_order=list(self.disk_order), errors=[e for e in (self.persist_error, self.collect_error, self.logs.error,self.gc.error) if e],
                        history=list(reversed(self.history[-200:])), preview=bool(self.fixture))

    def regions(self, key, first, last, offset, state_filter):
        with self.lock:
            snap = self.maps.get(key)
            if not snap:
                raise ValueError('请先刷新区域地图')
            rows = [r for r in snap['rows'] if first <= r['index'] <= last and
                    (state_filter == 'all' or r['state'] == state_filter or (state_filter == 'current' and r['current']))]
            result = dict(total=len(rows), rows=rows[offset:offset+80], sampled_at=snap['sampled_at'])
        self.logs.add('regions', 'success', key, '查看 Zone %d–%d：匹配 %d 个区域' % (first,last,result['total']),
                      {'disk_label':self.disks.get(key,{}).get('label',''),'device':self.disks.get(key,{}).get('device',''),
                       'first':first,'last':last,'offset':offset,'filter':state_filter,**result})
        return result


class QueryLog:
    """Bounded, compressed query results. No filesystem file contents are read."""
    def __init__(self, path):
        self.lock = threading.Lock()
        self.error = ''
        self.db = None
        try:
            self.db = sqlite3.connect(str(path), check_same_thread=False)
            self.db.execute('PRAGMA journal_mode=DELETE')
            self.db.execute('PRAGMA secure_delete=OFF')
            self.db.execute('CREATE TABLE IF NOT EXISTS logs (id INTEGER PRIMARY KEY, at TEXT, kind TEXT, level TEXT, disk TEXT, title TEXT, payload BLOB)')
            self.db.commit()
            os.chmod(path,0o600)
        except (sqlite3.Error, OSError) as e:
            self.error = '查询日志不可用：'+str(e)
            if self.db is not None:
                self.db.close()
                self.db = None

    def add(self, kind, level, disk, title, detail):
        if self.db is None:
            return
        try:
            if kind=='gc' and detail.get('started_at') and detail.get('finished_at'):
                try:
                    duration=max(0,(datetime.datetime.fromisoformat(detail['finished_at'])-datetime.datetime.fromisoformat(detail['started_at'])).total_seconds())
                    detail=dict(detail,duration_seconds=round(duration,1))
                    title+='（耗时 %.1f 秒）' % duration
                except (ValueError,TypeError):pass
            device=detail.get('device','')
            label=detail.get('disk_label') or (detail.get('label','') if disk else '')
            identity=('%s（%s）' % (label,device)) if label and device and label!=device else label or device
            if disk and identity:
                title=identity+' · '+title
            payload = zlib.compress(json.dumps(detail,ensure_ascii=False,separators=(',',':')).encode(),6)
            with self.lock:
                self.db.execute('INSERT INTO logs(at,kind,level,disk,title,payload) VALUES(?,?,?,?,?,?)',
                                (now(),kind,level,disk,title,payload))
                # Keep 5000 small query records and at most 10 full map snapshots.
                self.db.execute('DELETE FROM logs WHERE id < COALESCE((SELECT id FROM logs ORDER BY id DESC LIMIT 1 OFFSET 4999),-1)')
                self.db.execute("DELETE FROM logs WHERE kind='map' AND level='success' AND id NOT IN (SELECT id FROM logs WHERE kind='map' AND level='success' ORDER BY id DESC LIMIT 10)")
                self.db.commit()
        except (sqlite3.Error, OSError, ValueError) as e:
            self.error = '查询日志保存失败：'+str(e)
            logging.exception('保存查询日志失败')

    def list(self, kind='all', offset=0, disk=None):
        if self.db is None:
            raise ValueError(self.error or '查询日志不可用')
        # Keep legacy samples in the database, but omit repetitive successful
        # count-only records from the user-facing event list.
        where=" WHERE NOT (kind='stats' AND level='success' AND disk='' AND title GLOB '回收统计查询：[0-9]* 块 HM-SMR 硬盘')"
        params=[]
        if kind != 'all':
            where+=' AND kind=?'
            params.append(kind)
        if disk is not None:
            where+=' AND disk=?'
            params.append(disk)
        with self.lock:
            count = self.db.execute('SELECT COUNT(*) FROM logs'+where,params).fetchone()[0]
            rows = self.db.execute('SELECT id,at,kind,level,disk,title FROM logs'+where+' ORDER BY id DESC LIMIT 50 OFFSET ?',params+[offset]).fetchall()
            historical=self.db.execute("SELECT disk,title FROM logs WHERE id IN (SELECT MAX(id) FROM logs WHERE disk<>'' GROUP BY disk) ORDER BY disk").fetchall()
        return {'total':count,'rows':[dict(zip(('id','at','kind','level','disk','title'),r)) for r in rows],
                'disk_options':[dict(id=d,label=t.split(' · ',1)[0] if ' · ' in t else d) for d,t in historical]}

    def detail(self, ident, full=False, disk=None):
        if self.db is None:
            raise ValueError(self.error or '查询日志不可用')
        with self.lock:
            sql='SELECT id,at,kind,level,disk,title,payload FROM logs WHERE id=?'
            params=[ident]
            if disk is not None:
                sql+=' AND disk=?'
                params.append(disk)
            row=self.db.execute(sql,params).fetchone()
        if not row:
            raise ValueError('所选范围内没有此日志，或日志已超过保留数量')
        value=dict(zip(('id','at','kind','level','disk','title'),row[:6]))
        detail=json.loads(zlib.decompress(row[6]))
        if not full and 'zones' in detail:
            zones=detail.pop('zones')
            detail['zone_count']=len(zones)
            detail['zone_sample']=zones[:8]
            detail['note_full_result']='下载完整结果可查看全部 Zone'
        value['detail']=detail
        return value

    def close(self):
        with self.lock:
            if self.db is not None:
                self.db.close()
                self.db = None


def trusted_peer(conn):
    try:
        pid, uid, gid = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid == 0:
            return True
        exe = os.readlink('/proc/%d/exe' % pid)
        st = os.stat(exe)
        if os.path.basename(exe) not in ('nginx', 'openresty') or st.st_uid != 0 or st.st_mode & 0o022:
            return False
        status = read_text('/proc/%d/status' % pid)
        m = re.search(r'^PPid:\s*(\d+)', status, re.M)
        if not m:
            return False
        parent = int(m.group(1))
        if os.readlink('/proc/%d/exe' % parent) != exe:
            return False
        u = re.search(r'^Uid:\s*(\d+)\s+(\d+)', read_text('/proc/%d/status' % parent), re.M)
        return bool(u and u.group(1) == '0' and u.group(2) == '0')
    except (OSError, ValueError, AttributeError):
        return False


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'ZoneMonitor'

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, fmt, *args):
        if len(args) > 1 and str(args[1]) not in ('200', '202', '304'):
            logging.info(fmt, *args)

    def respond(self, status, value, typ='application/json; charset=utf-8', attachment=None):
        raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', typ)
        self.send_header('Content-Length', str(len(raw)))
        if attachment:
            self.send_header('Content-Disposition', 'attachment; filename="'+attachment+'"')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'self'")
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(raw)

    def authorize(self):
        if self.server.preview:
            return True
        if not trusted_peer(self.connection):
            self.respond(403, {'error': '请从飞牛应用中心打开'})
            return False
        if self.headers.get('X-Trim-Isadmin') != 'true' or not self.headers.get('X-Trim-Userid', '').isdigit():
            self.respond(403, {'error': '仅飞牛管理员可查看'})
            return False
        return True

    def route(self):
        if not self.authorize():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path == PREFIX:
            self.send_response(307)
            self.send_header('Location', PREFIX+'/')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if path.startswith(PREFIX+'/'):
            path = path[len(PREFIX):]
        elif not self.server.preview:
            return self.respond(404, {'error': '路径不存在'})
        monitor = self.server.monitor
        try:
            if self.command == 'POST':
                if self.headers.get('X-Zone-Token') != monitor.token or self.headers.get('Sec-Fetch-Site') == 'cross-site':
                    return self.respond(403, {'error': '请求校验失败，请刷新页面'})
                if not self.headers.get('Content-Type', '').startswith('application/json'):
                    return self.respond(415, {'error': '需要 JSON 请求'})
                n = int(self.headers.get('Content-Length', '0'))
                if not 0 < n <= 4096:
                    self.close_connection = True
                    return self.respond(400, {'error': '请求长度不合法'})
                data = json.loads(self.rfile.read(n))
                if not isinstance(data, dict):
                    raise ValueError('请求格式不正确')
                if path == '/api/disk-order':
                    return self.respond(200, {'disk_order': monitor.set_disk_order(data.get('disk_order'))})
                if path == '/api/settings':
                    monitor.set_interval(data.get('interval'))
                    return self.respond(200, {'ok': True})
                if path == '/api/refresh':
                    return self.respond(202, monitor.request_map(str(data.get('disk_id', ''))))
                if path == '/api/gc/start':
                    return self.respond(202,monitor.gc.request(str(data.get('disk_id','')),data.get('scope'),data.get('zones') if data.get('scope')=='zones' else data.get('zone'),data.get('seconds',60),self.headers.get('X-Trim-Userid','preview')))
                if path == '/api/gc/stop':
                    return self.respond(200,monitor.gc.cancel(str(data.get('disk_id','')),str(data.get('task_id',''))))
                return self.respond(404, {'error': '接口不存在'})
            if path == '/api/status':
                return self.respond(200, monitor.view())
            if path == '/api/regions':
                q = urllib.parse.parse_qs(parsed.query)
                def arg(k, default):
                    return q.get(k, [default])[0]
                first, last, offset = int(arg('first', '0')), int(arg('last', '99999999')), int(arg('offset', '0'))
                if first < 0 or last < first or not 0 <= offset <= 1000000:
                    raise ValueError('区域范围不正确')
                return self.respond(200, monitor.regions(arg('disk_id', ''), first, last, offset, arg('filter', 'all')))
            if path == '/api/history':
                with monitor.lock:
                    return self.respond(200, list(reversed(monitor.history)))
            if path in ('/api/logs', '/api/logs/detail', '/api/logs/export'):
                q=urllib.parse.parse_qs(parsed.query,keep_blank_values=True)
                scope=q.get('disk_id',[None])[0]
                if scope and not re.fullmatch(r'[A-Za-z0-9:_.-]{1,128}',scope):
                    raise ValueError('硬盘日志范围无效')
                if path == '/api/logs':
                    offset=int(q.get('offset',['0'])[0])
                    if not 0 <= offset <= 10000:
                        raise ValueError('页码不正确')
                    return self.respond(200,monitor.logs.list(q.get('kind',['all'])[0],offset,scope))
                ident=int(q.get('id',['0'])[0])
                export=path.endswith('/export')
                return self.respond(200,monitor.logs.detail(ident,export,scope),attachment=('zonemonitor-query-%d.json'%ident) if export else None)
            if path == '/':
                path = '/index.html'
            types = {'/index.html':'text/html; charset=utf-8', '/app.js':'text/javascript; charset=utf-8',
                     '/host.js':'text/javascript; charset=utf-8', '/select.js':'text/javascript; charset=utf-8', '/styles.css':'text/css; charset=utf-8',
                     '/icon.png':'image/png', '/icon.svg':'image/svg+xml', '/disk.svg':'image/svg+xml'}
            if path not in types:
                return self.respond(404, {'error':'文件不存在'})
            return self.respond(200, (self.server.www / path.lstrip('/')).read_bytes(), types[path])
        except (ValueError, TypeError, KeyError, UnicodeError) as e:
            if not path.startswith('/api/logs'):
                monitor.logs.add('api','error','','请求失败：'+str(e),{'path':path,'error':str(e)})
            return self.respond(400, {'error': str(e)})
        except (OSError, sqlite3.Error, zlib.error):
            logging.exception('接口失败')
            return self.respond(500, {'error': '读取或保存失败，请查看应用服务日志'})

    def do_GET(self):
        self.route()

    def do_HEAD(self):
        self.route()

    def do_POST(self):
        self.route()


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32


class PreviewServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--preview', action='store_true')
    p.add_argument('--port', type=int, default=18979)
    p.add_argument('--data')
    args = p.parse_args()
    base = Path(os.environ.get('TRIM_APPDEST', Path(__file__).resolve().parents[1]))
    data = args.data or os.environ.get('TRIM_PKGVAR', str(base / 'dev-data'))
    if args.preview and sys.platform == 'linux':
        p.error('预览模式仅用于非 Linux 开发机')
    if not args.preview and (sys.platform != 'linux' or os.geteuid() != 0):
        p.error('需要 Linux root；开发预览使用 --preview')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
    monitor = Monitor(data, fixture=args.preview)
    if args.preview:
        from preview import populate
        populate(monitor)
        server = PreviewServer(('127.0.0.1', args.port), Handler)
    else:
        socket_path = Path(os.environ.get('HM_DISK_SOCKET', str(base / 'disk.sock')))
        if socket_path.exists():
            if not stat.S_ISSOCK(socket_path.lstat().st_mode):
                raise RuntimeError('socket 路径被普通文件占用')
            socket_path.unlink()
        server = UnixServer(str(socket_path), Handler)
        os.chmod(socket_path, 0o600)
        threading.Thread(target=monitor.run, daemon=True).start()
    server.monitor, server.www, server.preview = monitor, base/'diskwww', args.preview
    def shutdown(*_):
        monitor.stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    logging.info('HM-SMR 助手 %s 已启动', VERSION)
    try:
        server.serve_forever(poll_interval=0.3)
    finally:
        monitor.stop.set()
        server.server_close()
        worker=getattr(monitor,'gc_thread',None)
        if worker is not None:worker.join()
        if not args.preview:
            with contextlib.suppress(OSError):
                socket_path.unlink()


if __name__ == '__main__':
    main()
