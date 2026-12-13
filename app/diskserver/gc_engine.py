"""User-requested F2FS GC only; never issues raw disk reset or discard ioctls."""
import ctypes
import errno
import fcntl
import json
import logging
import os
from pathlib import Path
import platform
import queue
import secrets
import stat
import struct
import sys
import time

from model import gc_delta, parse_status
from kernel_safety import inspect as inspect_kernel

GC = 0x4004f506
GC_RANGE = 0x4018f50b  # x86_64: u32 sync + 4 padding bytes + u64 start + u64 len.
CHECKPOINT = 0xf507
ACTIVE = ('queued', 'precheck', 'collecting', 'checkpoint', 'verifying')
SOFT_ERRORS = (errno.EAGAIN, errno.EBUSY, errno.ENODATA)


def process_stamp(pid):
    try:
        raw = Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()
        return raw[19]  # Keep zombies blocked until the old thread group is reaped.
    except (OSError, IndexError):
        return ''


def zone_range(row, geometry, stats):
    """Kernel range.end is inclusive: len=section_blocks-1 avoids the next section."""
    if not stats.get('current_segments_complete'):
        raise ValueError('当前写入区信息不完整，不能执行指定 Zone 整理')
    active = [geometry['main_sector']+n*4096 for n in stats['current_segments']]
    if row.get('current') or any(row['start'] <= p < row['start']+row['len'] for p in active):
        raise ValueError('目标是当前写入区，不能指定整理')
    if row['type'] != 2 or row['cond'] != 14 or row['state'] != 'invalid' or not (row.get('invalid_bytes') or 0) > 0:
        raise ValueError('仅支持已写满、含无效数据且状态已核验的 Zone')
    section_blocks = geometry['segs_sec']*geometry['blocks_seg']
    start, main = row['start']//8, geometry['main_sector']//8
    end_main = main+geometry['total_segs']*geometry['blocks_seg']
    if row['start'] % 8 or row['capacity'] != row['len'] or row['len'] != section_blocks*8:
        raise ValueError('指定 Zone 整理要求 Zone 与单个 F2FS section 完全对齐')
    if start < main or (start-main) % section_blocks or start+section_blocks > end_main:
        raise ValueError('目标越出 F2FS 主数据区或边界不对齐')
    return start, section_blocks-1


def verify_result(before, after, delta, target=None):
    old = {r['index']:r for r in before['rows']}
    new = {r['index']:r for r in after['rows']}
    resets = sum(1 for i,r in new.items() if i in old and r['type']==2 and old[i]['type']==2 and old[i]['wp'] > old[i]['start'] and
                 r['wp'] < old[i]['wp'] and r['cond'] in (1,2,3,4,14))
    result = dict(reset_zones_observed=resets, counter_delta=delta,
                  invalid_before=before['summary']['invalid_bytes'], invalid_after=after['summary']['invalid_bytes'],
                  note='核验仅比较空间状态，不校验文件内容完整性；区域状态和计数可能受后台 GC 与正常文件写入影响；无效容量仅统计顺序写入区')
    if target is not None:
        a, b = old.get(target), new.get(target)
        if not a or not b or b.get('valid_bytes') is None:
            result.update(code='unknown',label='核验数据不完整，不能判断目标是否回收')
        elif b['cond'] == 1 and b['wp'] == b['start'] and b['valid_bytes'] == 0:
            result.update(code='reset',label='已核验：目标 Zone 已重置为空区')
        elif b['wp'] < a['wp']:
            result.update(code='reused',label='已观测到目标 Zone 重置后重新写入')
        elif b['valid_bytes'] == 0:
            result.update(code='pending_reset',label='有效数据已搬空，尚未观测到 Zone 重置')
        elif b['valid_bytes'] < a['valid_bytes']:
            result.update(code='partial',label='部分有效数据已迁移，目标尚未清空')
        else:
            result.update(code='unchanged',label='请求已结束，未观测到目标 Zone 清空')
        result.update(zone_before=a,zone_after=b)
    elif resets:
        result.update(code='reset',label='已核验：观测到 %d 个 Zone 写指针回退或重置' % resets)
    elif delta and delta.get('reclaimed_segments',0) > 0:
        result.update(code='reclaimed',label='GC 处理计数增长，尚未观测到 Zone 重置')
    else:
        result.update(code='unchanged',label='请求已结束，本次未观测到回收进展')
    return result


class NativeGC:
    def __init__(self, discover, geometry):
        self.discover, self.geometry = discover, geometry
        self.kernel_safety = inspect_kernel()

    def safety(self):
        self.kernel_safety=inspect_kernel()
        result = dict(self.kernel_safety)
        if os.environ.get('HM_INTEGRATED') == '1':
            from integration import legacy_worker_pid
            pid = legacy_worker_pid()
            if pid is not None:
                result.update(allowed=False, label='独立 HM-SMR 助手正在运行', reason='请先在应用中心停止独立 HM-SMR 助手（PID %d），避免两个应用同时整理同一硬盘' % pid, legacy_conflict=True)
        return result

    def require_safe(self):
        safety=self.safety()
        if not safety["allowed"]:raise ValueError(safety["label"]+"："+safety["reason"])

    def stats(self, name):
        value = parse_status(Path('/sys/kernel/debug/f2fs/status').read_text()).get(name)
        if not value or value.get('gc_calls') is None or value.get('checkpoint_health') != 'Good' or value.get('unsafe_flags'):
            raise ValueError('F2FS 统计不可用、检查点异常或存在需修复标记，停止整理')
        return value

    def same_disk(self, expected, fd=None):
        found = next((d for d in self.discover() if d['id']==expected['id']),None)
        if not found or any(found[k]!=expected[k] for k in ('device','session_inode')) or not found.get('has_f2fs'):
            raise ValueError('设备身份或挂载状态变化，停止发起整理请求')
        if fd is not None:
            if os.fstat(fd).st_dev != os.stat(expected['device']).st_rdev:
                raise ValueError('挂载目录与目标硬盘不一致')
            if os.fstatvfs(fd).f_flag & os.ST_RDONLY:
                raise ValueError('文件系统为只读，不能整理')
        return found

    def open(self, disk):
        if sys.platform != 'linux' or platform.machine() != 'x86_64' or struct.calcsize('P') != 8:
            raise ValueError('整理接口仅支持 Linux x86_64')
        self.require_safe()
        self.same_disk(disk)
        layout=Path('/proc/fs/f2fs/'+disk['name']+'/disk_map').read_text()
        if 'Main' not in layout or 'Disk Map for multi devices' in layout:
            raise ValueError('无法确认单设备 F2FS 布局，不能执行整理')
        for path in sorted(disk['mounts'],key=lambda p:(not p.startswith('/vol00/'),len(p))):
            fd = None
            try:
                fd = os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
                self.same_disk(disk,fd)
                libc=ctypes.CDLL(None,use_errno=True)
                buf=ctypes.create_string_buffer(256)
                if libc.fstatfs(fd,buf) != 0:
                    raise OSError(ctypes.get_errno(),'fstatfs 失败')
                if struct.unpack_from('@l',buf.raw)[0] != 0xf2f52010:
                    raise ValueError('目标目录不是 F2FS')
                return fd
            except (OSError,ValueError):
                if fd is not None:os.close(fd)
        raise ValueError('无法打开并核对目标 F2FS 挂载目录')

    def collect(self, fd, target_range=None):
        if target_range is None:
            return fcntl.ioctl(fd,GC,struct.pack('<I',1))
        start,length=target_range
        return fcntl.ioctl(fd,GC_RANGE,struct.pack('<I4xQQ',1,start,length))

    def checkpoint(self, fd):
        return fcntl.ioctl(fd,CHECKPOINT,0)

    def close(self, fd):
        os.close(fd)


class GCEngine:
    def __init__(self, monitor, ops, atomic_json, clock):
        self.m, self.ops, self.atomic, self.clock = monitor, ops, atomic_json, clock
        self.queue = queue.Queue()
        self.tasks = {}
        self.path = self.m.dir/'gc-task.json'
        self.boot = self._boot()
        self.blocked = False
        self.error = ''
        self.recover()

    @staticmethod
    def _boot():
        try:return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        except OSError:return ''

    def recover(self):
        if not self.path.exists():return
        try:
            if self.path.stat().st_size > 262144:raise ValueError('任务记录过大')
            task=json.loads(self.path.read_text())
            if not isinstance(task,dict) or 'disk_id' not in task or 'state' not in task:
                raise ValueError('任务记录格式不符')
            if task['state'] in ACTIVE:
                task.update(state='interrupted',stage='上次任务中断，结果未核验',progress=None)
                self.m.logs.add('gc','warning',task['disk_id'],'恢复到中断的整理任务',task)
                with self.m.lock:
                    self.m.event({'id':task['disk_id'],'device':task.get('device',''),'label':task.get('label','')},
                                 'manual_gc',task=dict(task),from_at=task.get('started_at'),to_at=self.clock())
                self.m.save_history()
                self.atomic(self.path,task)
            self.tasks[task['disk_id']]=task
        except (OSError,ValueError,TypeError) as e:
            self.blocked=True
            self.error='整理任务记录无法读取，已禁止新整理任务：'+str(e)

    def old_request_alive(self):
        for task in self.tasks.values():
            if task.get('state')=='interrupted' and task.get('boot_id')==self.boot and self.boot:
                if task.get('process_stamp') and process_stamp(task.get('pid',0))==task['process_stamp']:
                    return True
        return False

    def is_busy(self, key=None):
        return any(t['state'] in ACTIVE and (key is None or t['disk_id']==key) for t in self.tasks.values())

    def request(self, key, scope, zone, seconds, actor):
        if scope not in ('disk','zone','zones') or type(seconds) is not int or seconds not in (10,30,60,180,300,600):
            raise ValueError('整理方式或时间预算无效')
        if scope=='zone' and (type(zone) is not int or not 0 <= zone <= 1000000):
            raise ValueError('Zone 编号无效')
        if scope=='zones':
            if not isinstance(zone,list) or not 1 <= len(zone) <= 256 or any(type(n) is not int or not 0 <= n <= 1000000 for n in zone):
                raise ValueError('每批可选择 1–256 个 Zone')
            zone=sorted(set(zone))
        with self.m.lock:
            self.ops.require_safe()
            if self.m.stop.is_set():raise ValueError('服务正在停止，不能开始整理')
            if self.m.fixture:raise ValueError('演示模式不执行真实整理')
            if self.blocked:raise ValueError(self.error)
            if self.old_request_alive():raise ValueError('上次内核整理请求尚未退出，请稍后再试')
            if self.is_busy():raise ValueError('已有整理任务，请等待完成')
            d=self.m.disks.get(key)
            if not d or not d.get('supported') or not d.get('has_f2fs') or not d.get('stable_identity'):
                raise ValueError('需要可核验硬件身份、已挂载单设备 F2FS 的 HM-SMR 硬盘')
            if self.m.jobs.get(key,{}).get('state') in ('running','queued'):
                raise ValueError('此盘正在刷新地图，请等待完成')
            task=dict(id=secrets.token_hex(12),disk_id=key,device=d['device'],label=d['label'],scope=scope,
                      zone=zone if scope=='zone' else None,zones=zone if scope=='zones' else [],batch_done=0,batch_results=[],budget_seconds=seconds,actor=actor,
                      state='queued',stage='等待整理',started_at=self.clock(),progress=None,
                      kernel_safety=self.ops.safety(),rounds=0,stop_requested=False,error='',pid=os.getpid(),process_stamp=process_stamp(os.getpid()),boot_id=self.boot)
            # Persist intent before accepting a task or invoking any mutating ioctl.
            self.atomic(self.path,task)
            self.tasks[key]=task
            self.queue.put((task,dict(d)))
            self.m.logs.add('gc','info',key,'手动整理任务已排队',dict(task))
            return dict(task)

    def cancel(self, key, task_id):
        with self.m.lock:
            task=self.tasks.get(key)
            if not task or task['id']!=task_id or task['state'] not in ACTIVE:
                raise ValueError('没有匹配的进行中任务')
            task['stop_requested']=True
            self.atomic(self.path,task)
            return {'ok':True,'note':'当前请求结束后停止继续整理，随后核验结果'}

    def update(self, task, persist=False, **fields):
        with self.m.lock:
            task.update(fields)
            if persist:self.atomic(self.path,task)

    def public(self, key):
        task=self.tasks.get(key)
        if not task:return None
        value=dict(task)
        for field in ('pid','process_stamp','boot_id'):value.pop(field,None)
        if task['state'] in ('precheck','verifying'):
            job=self.m.jobs.get(key,{})
            value['progress']=job.get('progress') if job.get('reason')=='gc' else None
            value['detail']=job.get('stage','')
            value['segments_done']=job.get('done',0)
            value['segments_total']=job.get('total',0)
        if task.get('before_stats'):
            value['live_delta']=gc_delta(task['before_stats'],(self.m.disks.get(key) or {}).get('stats') or {})
        return value

    def snapshot(self, task, disk):
        key=disk['id']
        with self.m.lock:
            self.m.jobs[key]=dict(state='running',reason='gc',progress=0,done=0,total=0,stage='准备采集',started_at=self.clock(),error='')
            self.m.last_attempt[key]=time.monotonic()
        try:self.m.collect_map(key,disk)
        except Exception:
            self.m.progress(key,state='error',stage='整理核验采集失败')
            raise
        with self.m.lock:return self.m.maps[key]

    def execute(self, task, disk):
        fd=None
        try:
            if task['stop_requested'] or self.m.stop.is_set():
                self.finish(task,disk,'cancelled','任务已取消，未发起整理')
                return
            self.update(task,state='precheck',stage='检查设备并刷新整理前地图')
            self.ops.require_safe()
            self.ops.same_disk(disk)
            fd=self.ops.open(disk)
            before=self.snapshot(task,disk)
            geometry=before['geometry']
            before_stats=self.ops.stats(disk['name'])
            self.update(task,before_stats=before_stats,before_summary=before['summary'])
            batch=task['scope']=='zones'
            batch_index=0
            by_zone={r['index']:r for r in before['rows']}
            target_range=None
            if task['scope']=='zone':
                row=next((r for r in before['rows'] if r['index']==task['zone']),None)
                if not row:raise ValueError('目标 Zone 不在受支持的 F2FS 主数据区')
                target_range=zone_range(row,geometry,before_stats)
            t0=time.monotonic()
            hard_error=''
            hard_errno=None
            # Every loop is a complete synchronous filesystem GC request. A time
            # budget/stop only prevents the NEXT request; it never kills this one.
            while not self.m.stop.is_set() and not task['stop_requested']:
                if batch and batch_index>=len(task['zones']):break
                self.ops.require_safe()
                self.ops.same_disk(disk,fd)
                fresh=self.ops.stats(disk['name'])
                if fresh.get('mounted_sec')!=before_stats.get('mounted_sec'):
                    raise ValueError('文件系统重新挂载，停止整理')
                if batch:
                    number=task['zones'][batch_index]
                    row=by_zone.get(number)
                    try:
                        if row is None:raise ValueError('Zone 不在受支持的主数据区')
                        target_range=zone_range(row,geometry,fresh)
                    except ValueError as e:
                        task['batch_results'].append(dict(zone=number,code='skipped',label='已跳过：'+str(e)))
                        batch_index+=1
                        self.update(task,persist=True,batch_done=batch_index)
                        self.m.logs.add('gc','warning',disk['id'],'批量整理跳过 Zone %d：%s' % (number,str(e)),dict(task['batch_results'][-1],disk_label=disk['label'],device=disk['device']))
                        continue
                elif target_range is not None:zone_range(row,geometry,fresh)
                self.update(task,persist=True,state='collecting',stage=('F2FS 正在整理 Zone %d（%d/%d）'%(number,batch_index+1,len(task['zones'])) if batch else 'F2FS 正在整理'),progress=None,
                            kernel_request_started_at=self.clock(),kernel_request='range' if target_range else 'gc',kernel_range_blocks=target_range)
                outcome={'round':task['rounds']+1,'range_blocks':target_range,'started_at':self.clock()}
                try:
                    self.ops.collect(fd,target_range)
                    outcome['return_code']=0
                except OSError as e:
                    outcome.update(errno=e.errno,error=str(e))
                    if e.errno not in SOFT_ERRORS:
                        hard_errno=e.errno
                        hard_error=('当前内核不支持此整理接口' if e.errno in (errno.ENOTTY,errno.EOPNOTSUPP) else str(e))
                if batch:
                    task['batch_results'].append(dict(zone=number,code='requested',label='请求已返回，等待核验',request=outcome))
                    batch_index+=1
                    self.update(task,batch_done=batch_index)
                self.update(task,rounds=task['rounds']+1,last_request=outcome)
                if outcome.get('errno'):
                    self.m.logs.add('gc','error' if hard_error else 'warning',disk['id'],'F2FS 整理请求异常：'+outcome.get('error','未知错误'),dict(outcome,disk_label=disk['label'],device=disk['device']))
                if batch:
                    if hard_error:break
                    # Complete a checkpoint after each request before starting the next Zone.
                    self.ops.same_disk(disk,fd)
                    self.update(task,persist=True,state='checkpoint',stage='提交 Zone %d 回收结果'%number,progress=None)
                    self.ops.checkpoint(fd)
                    continue
                if outcome.get('errno') or target_range is not None or time.monotonic()-t0>=task['budget_seconds']:
                    break
                # Avoid a tight ioctl loop when no useful progress is possible.
                current=self.ops.stats(disk['name'])
                if current.get('reclaimed_segments')==fresh.get('reclaimed_segments'):
                    break
            if task['rounds'] and not hard_error and not batch:
                self.ops.same_disk(disk,fd)
                self.update(task,persist=True,state='checkpoint',stage='提交文件系统回收结果',progress=None)
                try:self.ops.checkpoint(fd)
                except OSError as e:
                    hard_error='检查点提交失败：'+str(e);hard_errno=e.errno
            self.update(task,state='verifying',stage='重新查询并核验实际回收结果',progress=0)
            self.ops.same_disk(disk,fd)
            after=self.snapshot(task,disk)
            if before['geometry']['uuid']!=after['geometry']['uuid']:
                raise ValueError('文件系统 UUID 变化，不能核验整理结果')
            after_stats=self.ops.stats(disk['name'])
            if after_stats.get('mounted_sec')!=before_stats.get('mounted_sec'):
                raise ValueError('核验时挂载会话已变化，不能确认本次整理结果')
            delta=gc_delta(before_stats,after_stats)
            result=verify_result(before,after,delta,task['zone'])
            if batch:
                attempted={item['zone'] for item in task['batch_results']}
                for item in task['batch_results']:
                    if item['code']=='requested':
                        checked=verify_result(before,after,None,item['zone'])
                        item.update(code=checked['code'],label=checked['label'])
                task['batch_results'] += [dict(zone=n,code='not_started',label='未执行') for n in task['zones'] if n not in attempted]
                count=sum(x['code']=='reset' for x in task['batch_results'])
                result['label']='批量结束：%d/%d 个 Zone 已核验为空区'%(count,len(task['zones']))
                result['batch_results']=task['batch_results']
            self.update(task,result=result,counter_delta=delta,error=hard_error,error_number=hard_errno)
            self.finish(task,disk,'error' if hard_error else 'done',hard_error or result['label'])
        except Exception as e:
            logging.exception('手动整理任务失败')
            self.update(task,error=str(e))
            self.finish(task,disk,'error','整理未完成：'+str(e))
        finally:
            if fd is not None:self.ops.close(fd)

    def finish(self, task, disk, state, label):
        if task.get('scope')=='zones':
            items=task.setdefault('batch_results',[])
            present={item['zone'] for item in items}
            items += [dict(zone=n,code='not_started',label='未执行') for n in task['zones'] if n not in present]
            for item in items:
                if item['code']=='requested':item.update(code='unverified',label='请求已返回，结果未核验')
        with self.m.lock:
            task.update(state=state,stage=label,progress=100 if state=='done' else None,finished_at=self.clock())
            try:self.atomic(self.path,dict(task))
            except OSError as e:
                self.blocked=True
                self.error='整理结果保存失败，已禁止新任务：'+str(e)
            self.m.event(disk,'manual_gc',task=dict(task),from_at=task['started_at'],to_at=task['finished_at'])
        self.m.save_history()
        self.m.logs.add('gc','error' if state=='error' else 'success',disk['id'],'手动整理结束：'+label,dict(task))

    def run(self):
        while not self.m.stop.is_set():
            try:task,disk=self.queue.get(timeout=1)
            except queue.Empty:continue
            try:
                with self.m.operation_lock:self.execute(task,disk)
            finally:self.queue.task_done()
