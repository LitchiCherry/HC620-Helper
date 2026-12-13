package main

import (
	"context"
	"fmt"
	"os"
	"os/user"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// Bounded, read-only proc inspection. Never logs command-line arguments,
// terminates a process, or claims that every observed reference blocks umount.
func diagnoseMountBusy(procRoot, target string, records []mountRecord, budget time.Duration) string {
	ctx, cancel := context.WithTimeout(context.Background(), budget)
	defer cancel()
	target = filepath.Clean(target)
	lines := []string{fmt.Sprintf("挂载诊断：%s", target)}
	mount, found, _ := exactMount(records, target)
	for _, r := range records {
		if strings.HasPrefix(filepath.Clean(r.Target), target+"/") {
			lines = append(lines, fmt.Sprintf("子挂载：%s（来源 %s）", r.Target, r.Source))
		}
	}
	entries, err := os.ReadDir(procRoot)
	if err != nil {
		return strings.Join(append(lines, "无法读取进程信息："+err.Error()), "；")
	}
	selfNS, _ := os.Readlink(filepath.Join(procRoot, "self/ns/mnt"))
	matches, denied, limited := 0, 0, false
	for _, entry := range entries {
		if ctx.Err() != nil || matches >= 20 {
			limited = true
			break
		}
		if _, err := strconv.Atoi(entry.Name()); err != nil {
			continue
		}
		base := filepath.Join(procRoot, entry.Name())
		ns, _ := os.Readlink(filepath.Join(base, "ns/mnt"))
		sameNS := selfNS != "" && ns == selfNS
		refs := []string{}
		for _, kind := range []string{"cwd", "root", "exe"} {
			path, err := os.Readlink(filepath.Join(base, kind))
			if os.IsPermission(err) {
				denied++
			}
			if err == nil && sameNS && pathWithinMount(path, target) {
				refs = append(refs, kind+"="+path)
			}
		}
		fds, err := os.ReadDir(filepath.Join(base, "fd"))
		if os.IsPermission(err) {
			denied++
		}
		for i, fd := range fds {
			if ctx.Err() != nil || i >= 2048 {
				limited = true
				break
			}
			path, err := os.Readlink(filepath.Join(base, "fd", fd.Name()))
			if err != nil {
				continue
			}
			info, _ := os.ReadFile(filepath.Join(base, "fdinfo", fd.Name()))
			id := fdMountID(string(info))
			// A matching mount ID distinguishes the old mount from its bind aliases.
			if (found && id == mount.ID) || (id == 0 && sameNS && pathWithinMount(path, target)) {
				refs = append(refs, "打开文件="+path)
				if len(refs) >= 4 {
					break
				}
			}
		}
		if len(refs) == 0 {
			continue
		}
		comm, _ := os.ReadFile(filepath.Join(base, "comm"))
		name := strings.TrimSpace(string(comm))
		status, _ := os.ReadFile(filepath.Join(base, "status"))
		uid := "未知"
		for _, line := range strings.Split(string(status), "\n") {
			if strings.HasPrefix(line, "Uid:") {
				f := strings.Fields(line)
				if len(f) > 2 {
					uid = f[2]
				}
				break
			}
		}
		owner := uid
		if u, err := user.LookupId(uid); err == nil {
			owner = u.Username + "/" + uid
		}
		lines = append(lines, fmt.Sprintf("进程 %q PID=%s 用户=%s：%s", name, entry.Name(), owner, strings.Join(refs, "，")))
		matches++
	}
	if matches == 0 {
		lines = append(lines, "未定位到直接进程引用；仍可能存在其他挂载命名空间、内核引用或占用已消失")
	}
	if denied > 0 {
		lines = append(lines, "部分进程信息无权读取")
	}
	if limited {
		lines = append(lines, "诊断已达到时间或数量上限，结果可能不完整")
	}
	lines = append(lines, "以上为诊断时发现的引用，不代表每项都直接阻止卸载；未结束任何进程")
	return strings.Join(lines, "；")
}
func pathWithinMount(path, target string) bool {
	path = strings.TrimSuffix(path, " (deleted)")
	return path == target || strings.HasPrefix(path, target+"/")
}
func fdMountID(info string) int {
	for _, line := range strings.Split(info, "\n") {
		f := strings.Fields(line)
		if len(f) == 2 && f[0] == "mnt_id:" {
			n, _ := strconv.Atoi(f[1])
			return n
		}
	}
	return 0
}
