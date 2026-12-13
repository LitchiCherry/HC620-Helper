package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// mountinfo supplies exact mount IDs and decoded paths, avoiding findmnt's
// exit 1 (a normal absent-target result) being mistaken for a mount failure.
type mountRecord struct {
	ID      int
	Parent  int
	Device  string
	Root    string
	Target  string
	Source  string
	FSType  string
	Options string
}

type mountOps struct {
	diagnose func(string, []mountRecord) string
	read     func() ([]mountRecord, error)
	run      func(context.Context, string, ...string) error
}

func systemMountOps() mountOps {
	return mountOps{
		diagnose: func(target string, records []mountRecord) string {
			report := diagnoseMountBusy("/proc", target, records, 2*time.Second)
			cmdLogger.Printf("[挂载占用诊断] %s", report)
			return report
		},
		read: func() ([]mountRecord, error) {
			data, err := os.ReadFile("/proc/self/mountinfo")
			if err != nil {
				return nil, err
			}
			return parseMountInfo(string(data))
		},
		run: func(ctx context.Context, name string, args ...string) error {
			return runCommand(ctx, 30*time.Second, name, args...)
		},
	}
}

func parseMountInfo(data string) ([]mountRecord, error) {
	var records []mountRecord
	unescape := strings.NewReplacer(`\040`, " ", `\011`, "\t", `\012`, "\n", `\134`, `\`)
	for _, line := range strings.Split(strings.TrimSpace(data), "\n") {
		if strings.TrimSpace(line) == "" {
			continue
		}
		fields := strings.Fields(line)
		sep := -1
		for i, field := range fields {
			if field == "-" {
				sep = i
				break
			}
		}
		if sep < 6 || len(fields) < sep+4 {
			return nil, errors.New("mountinfo 格式异常")
		}
		id, err := strconv.Atoi(fields[0])
		if err != nil {
			return nil, err
		}
		parent, err := strconv.Atoi(fields[1])
		if err != nil {
			return nil, err
		}
		records = append(records, mountRecord{ID: id, Parent: parent, Device: fields[2], Root: unescape.Replace(fields[3]), Target: unescape.Replace(fields[4]), Options: fields[5], FSType: fields[sep+1], Source: unescape.Replace(fields[sep+2])})
	}
	if len(records) == 0 {
		return nil, errors.New("无法读取挂载信息，已停止改名")
	}
	return records, nil
}

func exactMount(records []mountRecord, target string) (mountRecord, bool, error) {
	var result mountRecord
	found := false
	for _, r := range records {
		if filepath.Clean(r.Target) != filepath.Clean(target) {
			continue
		}
		if found {
			return mountRecord{}, false, fmt.Errorf("%s 存在叠加挂载，拒绝操作", target)
		}
		result = r
		found = true
	}
	return result, found, nil
}

func sameMountTree(a, b mountRecord) bool {
	return a.Device != "" && a.Device == b.Device && a.Root == b.Root && a.FSType == b.FSType
}

func hasSubmount(records []mountRecord, path string) bool {
	prefix := filepath.Clean(path) + "/"
	for _, r := range records {
		if strings.HasPrefix(filepath.Clean(r.Target), prefix) {
			return true
		}
	}
	return false
}

// relocateExternalMount never remounts the block device, never changes /
// propagation, and never forces or lazily detaches busy mounts. The filesystem
// remains accessible via at least one verified path throughout the operation.
func relocateExternalMount(ctx context.Context, current, desired, device string, ops mountOps) error {
	records, err := ops.read()
	if err != nil {
		return err
	}
	original, found, err := exactMount(records, current)
	if err != nil {
		return err
	}
	if !found || !sameDeviceSource(original.Source, device) {
		return errors.New("原挂载来源已变化，保留现场")
	}
	if original.Root != "/" {
		return errors.New("来源不是完整文件系统根，拒绝外接盘改名")
	}
	if hasSubmount(records, current) {
		return fmt.Errorf("原路径 %s 包含子挂载，拒绝改名；%s", current, mountDiagnostic(ops, current, records))
	}
	existing, exists, err := exactMount(records, desired)
	if err != nil {
		return err
	}
	created := !exists
	if exists && (!sameMountTree(original, existing) || existing.ID == original.ID) {
		return errors.New("新名称已有不同来源的挂载，拒绝覆盖")
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	var bindErr error
	if created {
		bindErr = ops.run(ctx, "mount", "--bind", current, desired)
	}
	// A command can finish just as its context expires. Inspect actual state
	// rather than assuming an error means that nothing was mounted.
	records, err = ops.read()
	if err != nil {
		return fmt.Errorf("无法核对新挂载；未卸载原路径: %w", err)
	}
	clone, exists, err := exactMount(records, desired)
	if err != nil {
		return err
	}
	if !exists {
		if bindErr != nil {
			return fmt.Errorf("创建新名称失败，原挂载保留: %w", bindErr)
		}
		return errors.New("新挂载未出现，原挂载保留")
	}
	if clone.ID == original.ID || !sameMountTree(original, clone) {
		return errors.New("新路径来源不匹配，原挂载保留；未卸载来源不明的目标")
	}
	rollback := func(cause error) error {
		// An already-existing destination was not created by this attempt.
		// Leave it intact so the operation can be retried after old users close.
		if !created {
			return fmt.Errorf("%v；保留原路径与已存在的同源新路径，可稍后重试", cause)
		}
		// Use an independent cleanup deadline even if the request was cancelled.
		cleanup, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		records, err := ops.read()
		if err != nil {
			return fmt.Errorf("%v；无法核对回退状态，保留两处路径", cause)
		}
		old, oldExists, oldErr := exactMount(records, current)
		target, targetExists, targetErr := exactMount(records, desired)
		if oldErr != nil || targetErr != nil || !oldExists || old.ID != original.ID || !sameMountTree(old, original) {
			return fmt.Errorf("%v；原路径状态变化，保留新挂载以防数据失去访问路径", cause)
		}
		if !targetExists {
			return fmt.Errorf("%v；原挂载保留", cause)
		}
		if target.ID != clone.ID || !sameMountTree(target, clone) || hasSubmount(records, desired) {
			return fmt.Errorf("%v；新路径状态变化，未卸载该目标", cause)
		}
		if err := ops.run(cleanup, "umount", "--", desired); err != nil {
			return fmt.Errorf("%v；撤回新路径失败（%v），原路径仍保留", cause, err)
		}
		return fmt.Errorf("%v；新挂载已撤回，原挂载保留", cause)
	}
	if bindErr != nil {
		return rollback(fmt.Errorf("创建新挂载返回异常: %w", bindErr))
	}
	old, exists, err := exactMount(records, current)
	if err != nil || !exists || old.ID != original.ID || !sameMountTree(old, original) {
		return rollback(errors.New("原挂载在改名期间变化"))
	}
	if hasSubmount(records, current) || hasSubmount(records, desired) {
		return rollback(fmt.Errorf("改名期间出现子挂载；%s；%s", mountDiagnostic(ops, current, records), mountDiagnostic(ops, desired, records)))
	}
	if err := ctx.Err(); err != nil {
		return rollback(err)
	}
	detachErr := ops.run(ctx, "umount", "--", current)
	records, err = ops.read()
	if err != nil {
		return fmt.Errorf("无法核对改名结果，新路径 %s 保留: %w", desired, err)
	}
	_, oldExists, oldErr := exactMount(records, current)
	target, targetExists, targetErr := exactMount(records, desired)
	if oldErr == nil && !oldExists && targetErr == nil && targetExists && target.ID == clone.ID && sameMountTree(target, original) {
		return nil
	}
	if detachErr == nil {
		detachErr = errors.New("旧路径未消失或新路径状态变化")
	}
	return rollback(fmt.Errorf("卸载旧路径 %s 失败: %w；%s", current, detachErr, mountDiagnostic(ops, current, records)))
}

func mountDiagnostic(ops mountOps, target string, records []mountRecord) string {
	if ops.diagnose != nil {
		return ops.diagnose(target, records)
	}
	var paths []string
	for _, r := range records {
		if strings.HasPrefix(filepath.Clean(r.Target), filepath.Clean(target)+"/") {
			paths = append(paths, r.Target)
		}
	}
	if len(paths) > 0 {
		return "子挂载：" + strings.Join(paths, "，")
	}
	return "未提供进程诊断结果"
}
