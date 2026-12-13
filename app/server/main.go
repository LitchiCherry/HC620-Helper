// Mount gateway portions derive from ixuan789/fnos-automount (MIT).
// Copyright (c) 2026 Moeta Chen. See LICENSE and THIRD_PARTY_NOTICES.md.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"sync"
	"syscall"
	"time"
)

const (
	appVersion    = "1.0.10"
	gatewayPrefix = "/app/hc620bind"
	configVersion = 3
)

var (
	uidPattern      = regexp.MustCompile(`^[0-9]{1,10}$`)
	volumePattern   = regexp.MustCompile(`^vol[1-9][0-9]*$`)
	serialPattern   = regexp.MustCompile(`^[A-Za-z0-9_-]{2,128}$`)
	mountNamePatten = regexp.MustCompile(`^[A-Za-z0-9_\-一-龥 ]{1,64}$`)
	cmdLogger       *log.Logger
)

// Config is the persisted application configuration.
type Config struct {
	Version     int                   `json:"version"`
	OwnerUID    string                `json:"ownerUid"`
	Rules       map[string]RenameRule `json:"rules"`
	ActiveRules map[string]RenameRule `json:"activeRules"`
}

// RenameRule maps one physical disk (by serial) to the desired /vol00
// mountpoint directory name (外接存储显示名).
type RenameRule struct {
	Serial          string `json:"serial"`
	Model           string `json:"model"`
	MountName       string `json:"mountName"`
	NameFromMapping bool   `json:"nameFromMapping"`
	Enabled         bool   `json:"enabled"`
	// MapEnabled turns on the bind mapping of this disk's /vol00 mountpoint
	// into the user's file area; MapTarget is the pre-created folder chosen in
	// 文件管理 where the disk contents become visible.
	MapEnabled bool      `json:"mapEnabled"`
	MapTarget  string    `json:"mapTarget"`
	UpdatedAt  time.Time `json:"updatedAt"`
}

// Device describes one mountable block device (whole disk or partition).
type Device struct {
	Path        string   `json:"path"`
	Name        string   `json:"name"`
	Serial      string   `json:"serial"`
	Model       string   `json:"model"`
	Vendor      string   `json:"vendor"`
	Size        uint64   `json:"size"`
	UsedSize    uint64   `json:"usedSize"`
	FSType      string   `json:"fsType"`
	Mountpoints []string `json:"mountpoints"`
	Vol00Point  string   `json:"vol00Point"`
}

// Event is a recent activity log entry.
type Event struct {
	Time    time.Time `json:"time"`
	Level   string    `json:"level"`
	Message string    `json:"message"`
}

type blockOutput struct {
	BlockDevices []blockNode `json:"blockdevices"`
}

type blockNode struct {
	Name        string      `json:"name"`
	KName       string      `json:"kname"`
	Path        string      `json:"path"`
	Type        string      `json:"type"`
	RM          bool        `json:"rm"`
	Hotplug     bool        `json:"hotplug"`
	Size        uint64      `json:"size"`
	FSType      string      `json:"fstype"`
	FSUsed      uint64      `json:"fsused"`
	Label       string      `json:"label"`
	UUID        string      `json:"uuid"`
	Mountpoints []any       `json:"mountpoints"`
	Model       string      `json:"model"`
	Vendor      string      `json:"vendor"`
	Serial      string      `json:"serial"`
	WWN         string      `json:"wwn"`
	RO          bool        `json:"ro"`
	Children    []blockNode `json:"children"`
}

type ruleRequest struct {
	Serial          string `json:"serial"`
	Model           string `json:"model"`
	MountName       string `json:"mountName"`
	Enabled         *bool  `json:"enabled"`
	MapEnabled      *bool  `json:"mapEnabled"`
	MapTarget       string `json:"mapTarget"`
	NameFromMapping bool   `json:"nameFromMapping"`
}

type applyRuleRequest struct {
	Serial            string    `json:"serial"`
	ExpectedUpdatedAt time.Time `json:"expectedUpdatedAt,omitempty"`
}

type deleteRuleRequest struct {
	Serial string `json:"serial"`
}

type app struct {
	configPath      string
	varDir          string
	configDir       string
	wwwDir          string
	diskTransport   http.RoundTripper
	updateTransport http.RoundTripper
	updateMu        sync.Mutex
	updateCache     *updateInfo
	logger          *log.Logger

	configMu         sync.RWMutex
	config           Config
	opMu             sync.Mutex
	eventMu          sync.RWMutex
	events           []Event
	notifiedMu       sync.Mutex
	notified         map[string]time.Time
	operationResults map[string]string
}

func main() {
	appDest := envOr("TRIM_APPDEST", filepath.Clean(filepath.Join(filepath.Dir(os.Args[0]), "..")))
	configDir := envOr("TRIM_PKGETC", filepath.Join(appDest, "dev-data", "etc"))
	varDir := envOr("TRIM_PKGVAR", filepath.Join(appDest, "dev-data", "var"))
	socketPath := envOr("AUTOMOUNT_SOCKET", filepath.Join(appDest, "app.sock"))

	if err := os.MkdirAll(configDir, 0750); err != nil {
		log.Fatal(err)
	}
	if err := os.MkdirAll(varDir, 0750); err != nil {
		log.Fatal(err)
	}
	logFile, err := os.OpenFile(filepath.Join(varDir, "hc620bind.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0640)
	if err != nil {
		log.Fatal(err)
	}

	a := &app{
		configPath: filepath.Join(configDir, "config.json"),
		varDir:     varDir,
		configDir:  configDir,
		wwwDir:     filepath.Join(appDest, "www"),
		logger:     nil,
		notified:   make(map[string]time.Time),
	}
	writer := &rotatingLog{file: logFile, path: filepath.Join(varDir, "hc620bind.log")}
	a.logger = log.New(writer, "", log.LstdFlags)
	cmdLogger = a.logger
	if err := a.loadConfig(); err != nil {
		log.Fatalf("无法加载配置，已停止服务以保护现有规则: %v", err)
	}

	if err := os.Remove(socketPath); err != nil && !os.IsNotExist(err) {
		log.Fatal(err)
	}
	listener, err := net.Listen("unix", socketPath)
	if err != nil {
		log.Fatal(err)
	}
	if err := os.Chmod(socketPath, 0666); err != nil {
		listener.Close()
		log.Fatal(err)
	}

	server := &http.Server{
		Handler:           a.routes(),
		ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout:       30 * time.Second,
		WriteTimeout:      180 * time.Second,
		IdleTimeout:       90 * time.Second,
		MaxHeaderBytes:    32 << 10,
	}

	go a.autoLoop()
	a.addEvent("info", "HC620 Helper服务已启动")
	a.logger.Printf("HC620 Helper %s listening on %s", appVersion, socketPath)
	if err := server.Serve(listener); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
}

func (a *app) routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/status", a.handleStatus)
	mux.HandleFunc("GET /api/version", a.handleVersion)
	mux.HandleFunc("GET /api/update", a.handleUpdate)
	mux.HandleFunc("GET /api/devices", a.handleDevices)
	mux.HandleFunc("GET /api/events", a.handleEvents)
	mux.HandleFunc("GET /api/logs", a.handleLogs)
	mux.HandleFunc("GET /api/log-content", a.handleLogContent)
	mux.HandleFunc("GET /api/directories", a.handleDirectories)
	mux.HandleFunc("POST /api/rules", a.handleSaveRule)
	mux.HandleFunc("POST /api/rules/delete", a.handleDeleteRule)
	mux.HandleFunc("POST /api/rules/reset", a.handleResetRule)
	mux.HandleFunc("POST /api/apply", a.handleApply)
	mux.Handle("/disk/", a.diskProxy())
	mux.HandleFunc("/", a.handleStatic)

	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-Trim-Isadmin") != "true" {
			writeError(w, http.StatusForbidden, "此应用仅允许管理员使用")
			return
		}
		uid := strings.TrimSpace(r.Header.Get("X-Trim-Userid"))
		if !uidPattern.MatchString(uid) {
			writeError(w, http.StatusUnauthorized, "无法确认当前飞牛用户")
			return
		}
		a.configMu.RLock()
		owner := a.config.OwnerUID
		a.configMu.RUnlock()
		if owner != "" && owner != uid {
			writeError(w, http.StatusForbidden, "请使用最初配置此应用的管理员账号")
			return
		}
		if r.Method != http.MethodGet && r.Method != http.MethodHead && !sameOrigin(r) {
			writeError(w, http.StatusForbidden, "拒绝跨站操作")
			return
		}
		r2 := r.Clone(context.WithValue(r.Context(), uidContextKey{}, uid))
		path := r2.URL.Path
		if strings.HasPrefix(path, gatewayPrefix) {
			path = strings.TrimPrefix(path, gatewayPrefix)
			if path == "" {
				path = "/"
			}
		}
		r2.URL.Path = path
		mux.ServeHTTP(w, r2)
	})
}

type uidContextKey struct{}

func requestUID(r *http.Request) string {
	uid, _ := r.Context().Value(uidContextKey{}).(string)
	return uid
}

func sameOrigin(r *http.Request) bool {
	return !strings.EqualFold(strings.TrimSpace(r.Header.Get("Sec-Fetch-Site")), "cross-site")
}

func (a *app) handleStatus(w http.ResponseWriter, r *http.Request) {
	a.configMu.RLock()
	cfg := cloneConfig(a.config)
	a.configMu.RUnlock()
	writeJSON(w, http.StatusOK, map[string]any{
		"version": appVersion, "uid": requestUID(r), "config": cfg,
		"serverTime":    time.Now(),
		"systemVersion": os.Getenv("TRIM_SYS_VERSION"), "kernelVersion": os.Getenv("TRIM_KERNEL_VERSION"),
	})
}

func (a *app) handleDevices(w http.ResponseWriter, r *http.Request) {
	devices, err := a.discoverDevices(r.Context())
	if err != nil {
		writeError(w, http.StatusServiceUnavailable, err.Error())
		return
	}
	a.configMu.RLock()
	cfg := cloneConfig(a.config)
	a.configMu.RUnlock()
	records, _ := systemMountOps().read()
	states := make(map[string]ruleRuntimeState)
	counts := make(map[string]int)
	for _, device := range devices {
		counts[device.Serial]++
	}
	for _, device := range devices {
		if rule, ok := cfg.ActiveRules[device.Serial]; ok && counts[device.Serial] == 1 {
			states[device.Serial] = observedRuleState(device, rule, records)
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"devices": devices, "rules": cfg.Rules, "activeRules": cfg.ActiveRules, "states": states})
}

func (a *app) handleEvents(w http.ResponseWriter, r *http.Request) {
	a.eventMu.RLock()
	events := append([]Event(nil), a.events...)
	a.eventMu.RUnlock()
	writeJSON(w, http.StatusOK, map[string]any{"events": events})
}

// handleLogs returns a combined debug log bundle: app runtime log, service
// control log, and the current config (minus full rules bodies for brevity).
// This is meant for the UI "导出日志" button so users can share diagnostics.
func (a *app) handleLogs(w http.ResponseWriter, r *http.Request) {
	parts := make([]string, 0)

	// 1. Config summary
	cfgData, cfgErr := os.ReadFile(filepath.Join(a.configDir, "config.json"))
	if cfgErr == nil {
		parts = append(parts, "===== config.json =====", "", string(cfgData), "")
	} else {
		parts = append(parts, "===== config.json =====\n(unreadable: "+cfgErr.Error()+")", "")
	}

	// 2. App runtime log (last 200 lines by tail)
	logData, logErr := tailFile(a.varDir, "hc620bind.log", 200)
	if logErr == nil {
		parts = append(parts, "===== hc620bind.log (last 200 lines) =====", "", logData, "")
	} else {
		parts = append(parts, "===== hc620bind.log =====\n(unreadable: "+logErr.Error()+")", "")
	}

	if diskLog, err := tailFile(a.varDir, "disk-service.log", 100); err == nil {
		parts = append(parts, "===== disk-service.log =====", diskLog, "")
	}
	// 3. Service log (last 100 lines)
	svcData, svcErr := tailFile(a.varDir, "hc620bind-service.log", 100)
	if svcErr == nil {
		parts = append(parts, "===== hc620bind-service.log (last 100 lines) =====", "", svcData, "")
	} else {
		parts = append(parts, "===== hc620bind-service.log =====\n(unreadable: "+svcErr.Error()+")", "")
	}

	// 4. Recent events
	a.eventMu.RLock()
	events := append([]Event(nil), a.events...)
	a.eventMu.RUnlock()
	evLines := make([]string, 0, len(events))
	evLines = append(evLines, "===== 活动日志 (events) =====", "")
	for _, event := range events {
		evLines = append(evLines, fmt.Sprintf("[%s][%s] %s", event.Time, event.Level, event.Message))
	}
	parts = append(parts, evLines...)

	// 5. App version
	parts = append(parts, "", fmt.Sprintf("===== app version: %s =====", appVersion), "")

	body := strings.Join(parts, "\n")
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	w.Header().Set("Content-Disposition", fmt.Sprintf(`attachment; filename="hc620bind-debug-%d.txt"`, time.Now().Unix()))
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write([]byte(body))
}

// tailFile reads up to maxLines trailing lines from a file in dir, using a
// simple ring-buffer approach (no external tail dependency).
func tailFile(dir, name string, maxLines int) (string, error) {
	path := filepath.Join(dir, name)
	file, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil {
		return "", err
	}
	const limit = int64(256 << 10)
	offset := info.Size() - limit
	if offset < 0 {
		offset = 0
	}
	if _, err := file.Seek(offset, io.SeekStart); err != nil {
		return "", err
	}
	data, err := io.ReadAll(io.LimitReader(file, limit))
	if err != nil {
		return "", err
	}
	if offset > 0 {
		if i := strings.IndexByte(string(data), '\n'); i >= 0 {
			data = data[i+1:]
		}
	}
	s := string(data)
	lines := strings.Split(s, "\n")
	if len(lines) <= maxLines {
		return s, nil
	}
	return strings.Join(lines[len(lines)-maxLines:], "\n"), nil
}

// handleLogContent returns the last 100 lines of the app runtime log and its
// total size, as JSON — for inline display in the activity-log view.
func (a *app) handleLogContent(w http.ResponseWriter, r *http.Request) {
	content, err := tailFile(a.varDir, "hc620bind.log", 100)
	if err != nil {
		writeJSON(w, http.StatusOK, map[string]any{"lines": []string{}, "logSize": 0})
		return
	}
	logPath := filepath.Join(a.varDir, "hc620bind.log")
	info, infoErr := os.Stat(logPath)
	logSize := uint64(0)
	if infoErr == nil {
		logSize = uint64(info.Size())
	}
	lines := strings.Split(content, "\n")
	writeJSON(w, http.StatusOK, map[string]any{"lines": lines, "logSize": logSize})
}

// handleDirectories lets the UI pick a target folder for the bind mapping. Only
// the admin's own user-storage directories (/volN/<uid>/) are exposed, so the
// target stays inside the user's file area (visible in 文件管理) and cannot be
// pointed at system paths.
func (a *app) handleDirectories(w http.ResponseWriter, r *http.Request) {
	uid := requestUID(r)
	roots, err := userRoots(uid)
	if err != nil {
		writeError(w, http.StatusInternalServerError, err.Error())
		return
	}
	requested := strings.TrimSpace(r.URL.Query().Get("path"))
	if requested == "" {
		writeJSON(w, http.StatusOK, map[string]any{"path": "", "roots": roots, "directories": []string{}})
		return
	}
	clean, _, err := validateUserPath(requested, uid, true)
	if err != nil {
		writeError(w, http.StatusBadRequest, err.Error())
		return
	}
	entries, err := os.ReadDir(clean)
	if err != nil {
		writeError(w, http.StatusBadRequest, "无法读取此目录")
		return
	}
	dirs := make([]string, 0)
	for _, entry := range entries {
		if !entry.IsDir() || entry.Type()&os.ModeSymlink != 0 || strings.HasPrefix(entry.Name(), ".") {
			continue
		}
		dirs = append(dirs, entry.Name())
	}
	sort.Strings(dirs)
	writeJSON(w, http.StatusOK, map[string]any{"path": clean, "roots": roots, "directories": dirs})
}

func (a *app) handleSaveRule(w http.ResponseWriter, r *http.Request) {
	a.opMu.Lock()
	defer a.opMu.Unlock()
	var req ruleRequest
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, err.Error())
		return
	}
	serial := strings.TrimSpace(req.Serial)
	if serial == "" || !serialPattern.MatchString(serial) {
		writeError(w, http.StatusBadRequest, "硬盘序列号无效")
		return
	}
	enabled := true
	if req.Enabled != nil {
		enabled = *req.Enabled
	}
	mapEnabled := false
	if req.MapEnabled != nil {
		mapEnabled = *req.MapEnabled
	}
	name, nameErr := requestedMountName(req.MountName, req.MapTarget, enabled, mapEnabled, req.NameFromMapping)
	if nameErr != nil {
		writeError(w, http.StatusBadRequest, nameErr.Error())
		return
	}
	mapTarget := ""
	if mapEnabled {
		mapTarget = strings.TrimSpace(req.MapTarget)
		uid := requestUID(r)
		cleanTarget, _, err := validateUserPath(mapTarget, uid, false)
		if err != nil {
			writeError(w, http.StatusBadRequest, "映射目标文件夹无效: "+err.Error())
			return
		}
		// The user pre-creates the destination folder in 文件管理; we bind onto
		// an existing directory rather than auto-creating one.
		targetInfo, err := os.Stat(cleanTarget)
		if err != nil || !targetInfo.IsDir() {
			writeError(w, http.StatusBadRequest, "映射目标文件夹不存在，请先在「我的文件」中创建该文件夹")
			return
		}
		mapTarget = cleanTarget
	}

	a.configMu.Lock()
	previous := cloneConfig(a.config)
	if a.config.OwnerUID != "" && a.config.OwnerUID != requestUID(r) {
		a.configMu.Unlock()
		writeError(w, http.StatusForbidden, "配置所有者不匹配")
		return
	}
	for otherSerial, other := range a.config.Rules {
		if otherSerial == serial {
			continue
		}
		if enabled && other.Enabled && other.MountName == name {
			a.configMu.Unlock()
			writeError(w, http.StatusConflict, "挂载名称已被其他规则使用")
			return
		}
		if mapEnabled && other.MapEnabled && pathsOverlap(mapTarget, other.MapTarget) {
			a.configMu.Unlock()
			writeError(w, http.StatusConflict, "映射目标不能与其他规则相同或互相嵌套")
			return
		}
	}
	if a.config.OwnerUID == "" {
		a.config.OwnerUID = requestUID(r)
	}
	if a.config.Rules == nil {
		a.config.Rules = make(map[string]RenameRule)
	}
	a.config.Rules[serial] = RenameRule{
		Serial: serial, Model: strings.TrimSpace(req.Model), MountName: name,
		Enabled: enabled, MapEnabled: mapEnabled, MapTarget: mapTarget, NameFromMapping: req.NameFromMapping, UpdatedAt: time.Now(),
	}
	err := a.saveConfigLocked()
	if err != nil {
		a.config = previous
	}
	cfg := cloneConfig(a.config)
	a.configMu.Unlock()
	if err != nil {
		writeError(w, http.StatusInternalServerError, "保存映射规则失败")
		return
	}
	a.addEvent("info", fmt.Sprintf("已保存配置 SN %s → 挂载名 %s（点击“应用”后生效）", serial, name))
	writeJSON(w, http.StatusOK, map[string]any{"config": cfg})
}

func (a *app) handleDeleteRule(w http.ResponseWriter, r *http.Request) {
	a.handleResetRule(w, r)
}

// Reset retains the rule when cleanup fails so it can be retried.
func (a *app) handleResetRule(w http.ResponseWriter, r *http.Request) {
	var req deleteRuleRequest
	if err := decodeJSON(r, &req); err != nil || !serialPattern.MatchString(req.Serial) {
		writeError(w, 400, "序列号无效")
		return
	}
	a.opMu.Lock()
	release, lockErr := a.lockDiskOperation()
	if lockErr != nil {
		a.opMu.Unlock()
		writeError(w, 409, lockErr.Error())
		return
	}
	defer release()

	defer a.opMu.Unlock()
	a.configMu.RLock()
	cfg := cloneConfig(a.config)
	a.configMu.RUnlock()
	rule, active := cfg.ActiveRules[req.Serial]
	if active {
		ctx, cancel := context.WithTimeout(r.Context(), 100*time.Second)
		defer cancel()
		device, found := a.findDeviceBySerial(ctx, req.Serial)
		if rule.MapEnabled && rule.MapTarget != "" && findBoundSource(ctx, rule.MapTarget) != "" {
			if !found || !sameDeviceSource(findBoundSource(ctx, rule.MapTarget), device.Path) {
				writeError(w, 409, "无法确认映射来源，保留规则以便重试")
				return
			}
			if err := a.undoBind(ctx, rule.MapTarget); err != nil {
				writeError(w, 409, "撤销映射失败: "+err.Error())
				return
			}
		}
		if found && rule.Enabled {
			if err := a.restoreDefaultMountName(ctx, device, rule.MountName); err != nil {
				writeError(w, 409, "恢复挂载名失败: "+err.Error())
				return
			}
		}
	}
	a.configMu.Lock()
	delete(a.config.Rules, req.Serial)
	delete(a.config.ActiveRules, req.Serial)
	err := a.saveConfigLocked()
	if err != nil {
		a.config = cfg
	}
	a.configMu.Unlock()
	if err != nil {
		writeError(w, 500, "无法保存重置结果，规则已保留")
		return
	}
	a.addEvent("success", fmt.Sprintf("已重置 SN %s", req.Serial))
	writeJSON(w, 200, map[string]any{"ok": true})
}

// restoreDefaultMountName renames the disk's /vol00 mountpoint directory back to
// its default (model) name so 飞牛 behaves as if the app never touched it.
func (a *app) restoreDefaultMountName(ctx context.Context, device Device, currentName string) error {
	if device.Vol00Point == "" {
		return errors.New("设备未挂载到 /vol00")
	}
	defaultName := strings.TrimSpace(device.Model)
	if defaultName == "" {
		return errors.New("无法确定默认挂载名（未读到型号）")
	}
	// fnOS uses suffixes for identical models; never take another disk's name.
	for i := 0; i < 100; i++ {
		name := defaultName
		if i > 0 {
			name = fmt.Sprintf("%s_%d", defaultName, i)
		}
		desired := filepath.Join("/vol00", name)
		if src := sourceOfMount(ctx, desired); src != "" && !sameDeviceSource(src, device.Path) {
			continue
		}
		_, err := a.applyRule(ctx, RenameRule{Serial: device.Serial, MountName: name}, device)
		return err
	}
	return errors.New("没有可用的默认挂载名称")
}

func (a *app) handleApply(w http.ResponseWriter, r *http.Request) {
	var req applyRuleRequest
	if err := decodeJSON(r, &req); err != nil || !serialPattern.MatchString(req.Serial) {
		writeError(w, 400, "请选择要应用的硬盘")
		return
	}
	a.opMu.Lock()
	release, lockErr := a.lockDiskOperation()
	if lockErr != nil {
		a.opMu.Unlock()
		writeError(w, 409, lockErr.Error())
		return
	}
	defer release()

	a.configMu.RLock()
	previous := cloneConfig(a.config)
	rule, ok := previous.Rules[req.Serial]
	a.configMu.RUnlock()
	if !ok {
		a.opMu.Unlock()
		writeError(w, 404, "请先保存规则")
		return
	}
	if !req.ExpectedUpdatedAt.IsZero() && !req.ExpectedUpdatedAt.Equal(rule.UpdatedAt) {
		a.opMu.Unlock()
		writeError(w, http.StatusConflict, "配置已在其他页面更新，请刷新后重试")
		return
	}
	// Remove the previous target before activating a changed/disabled mapping.
	old, had := previous.ActiveRules[req.Serial]
	if had && old.MapEnabled && old.MapTarget != "" && (!rule.MapEnabled || old.MapTarget != rule.MapTarget) {
		ctx := r.Context()
		if source := findBoundSource(ctx, old.MapTarget); source != "" {
			device, found := a.findDeviceBySerial(ctx, req.Serial)
			if !found || !sameDeviceSource(source, device.Path) {
				a.opMu.Unlock()
				writeError(w, 409, "无法确认旧映射来源，请连接原硬盘后重试")
				return
			}
			if err := a.undoBind(ctx, old.MapTarget); err != nil {
				a.opMu.Unlock()
				writeError(w, 409, "撤销旧映射失败: "+err.Error())
				return
			}
		}
	}
	a.configMu.Lock()
	if a.config.ActiveRules == nil {
		a.config.ActiveRules = make(map[string]RenameRule)
	}
	a.config.ActiveRules[req.Serial] = rule
	err := a.saveConfigLocked()
	if err != nil {
		a.config = previous
	}
	a.configMu.Unlock()
	a.opMu.Unlock()
	if err != nil {
		writeError(w, 500, "启用规则失败")
		return
	}
	a.notifiedMu.Lock()
	a.operationResults = nil
	a.notifiedMu.Unlock()
	go a.applyAll("手动应用")
	writeJSON(w, http.StatusAccepted, map[string]any{"ok": true})
}

func (a *app) handleStatic(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		writeError(w, http.StatusMethodNotAllowed, "不支持的请求方法")
		return
	}
	path := filepath.Clean("/" + r.URL.Path)
	if path == "/" {
		path = "/index.html"
	}
	full := filepath.Join(a.wwwDir, filepath.FromSlash(strings.TrimPrefix(path, "/")))
	rel, err := filepath.Rel(a.wwwDir, full)
	if err != nil || strings.HasPrefix(rel, "..") {
		writeError(w, http.StatusBadRequest, "非法路径")
		return
	}
	info, err := os.Stat(full)
	if err != nil || info.IsDir() {
		full = filepath.Join(a.wwwDir, "index.html")
	}
	w.Header().Set("Cache-Control", "no-store")
	http.ServeFile(w, r, full)
}

// autoLoop reconciles rules in the background. While the system is fully
// converged (every rule already applied) it idles at a relaxed 30s interval so
// the recurring scan is essentially free; the moment any round performs an
// actual umount/mount it tightens back to 5s until convergence again. This
// keeps the normal-case resource cost near zero while still self-healing fast
// after a reboot or hot-plug.
func (a *app) autoLoop() {
	const (
		fastInterval = 5 * time.Second
		slowInterval = 30 * time.Second
	)
	ticker := time.NewTicker(fastInterval)
	defer ticker.Stop()
	time.Sleep(2 * time.Second)
	busy := a.applyAll("服务启动")
	interval := slowInterval
	if busy {
		interval = fastInterval
	}
	ticker.Reset(interval)
	for range ticker.C {
		busy := a.applyAll("设备扫描")
		interval = slowInterval
		if busy {
			interval = fastInterval
		}
		ticker.Reset(interval)
	}
}

// applyAll reconciles every rule: for each disk that fnOS has mounted under
// /vol00, ensure its mountpoint directory carries the desired name, then bind
// it into the user's file area if mapping is enabled. It returns true if any
// actual umount/mount was performed in this round (the caller uses this to
// decide whether to keep polling fast). With no configured rules it returns
// immediately without even probing the block devices.
func (a *app) applyAll(reason string) bool {
	a.opMu.Lock()
	defer a.opMu.Unlock()
	release, lockErr := a.lockDiskOperation()
	if lockErr != nil {
		a.notifyMissing("disk-lock", lockErr.Error())
		return true
	}
	defer release()

	a.configMu.RLock()
	cfg := cloneConfig(a.config)
	a.configMu.RUnlock()
	cfg.Rules = cfg.ActiveRules
	if cfg.OwnerUID == "" || len(cfg.Rules) == 0 {
		return false
	}
	ctx, cancel := context.WithTimeout(context.Background(), 180*time.Second)
	defer cancel()
	devices, err := a.discoverDevices(ctx)
	if err != nil {
		a.notifyError("scan", fmt.Sprintf("硬盘扫描失败（%s）：%v", reason, err))
		return false
	}
	bySerial := make(map[string]Device, len(devices))
	counts := make(map[string]int)
	for _, device := range devices {
		if device.Serial == "" {
			continue
		}
		counts[device.Serial]++
		existing, ok := bySerial[device.Serial]
		if !ok || existing.Vol00Point == "" && device.Vol00Point != "" {
			bySerial[device.Serial] = device
		}
	}

	busy := false
	for serial, rule := range cfg.Rules {
		device, ok := bySerial[serial]
		if counts[serial] > 1 {
			a.notifyError(serial, "同一序列号对应多个分区，已跳过以避免误操作")
			continue
		}
		if !ok {
			a.forgetOperationResults(serial)
			a.notifyMissing(serial, fmt.Sprintf("未发现序列号 %s 对应的硬盘，改名与映射等待设备就绪", serial))
			continue
		}

		if rule.MapEnabled && rule.MapTarget != "" {
			if device.Vol00Point == "" {
				a.recordOperationResult(serial, "映射", rule.MapTarget, "warning", "尚未挂载到 /vol00，等待设备就绪")
			} else if err := a.applyBind(ctx, rule, device, cfg.OwnerUID); err != nil {
				a.recordOperationResult(serial, "映射", rule.MapTarget, "error", err.Error())
			} else {
				a.recordOperationResult(serial, "映射", rule.MapTarget, "success", "已生效")
			}
		}
		cmdLogger.Printf("[R] APPLY SN=%s rule.MountName=%s rule.MountName currentVol00=%s",
			serial, rule.MountName, device.Vol00Point)
		renamed := false
		var err error
		if rule.Enabled {
			// A previous interrupted transaction may leave both names. Prefer
			// the old path for reconciliation; relocate checks both identities
			// and never stacks a new mount on the already-correct destination.
			desired := filepath.Join("/vol00", rule.MountName)
			for _, point := range device.Mountpoints {
				if filepath.Dir(point) == "/vol00" && point != desired {
					device.Vol00Point = point
					break
				}
			}
			renamed, err = a.applyRule(ctx, rule, device)
		}
		if err != nil {
			a.recordOperationResult(serial, "改名", filepath.Join("/vol00", rule.MountName), "error", err.Error())
			continue
		}
		if rule.Enabled {
			a.recordOperationResult(serial, "改名", filepath.Join("/vol00", rule.MountName), "success", "已生效")
		}
		if renamed {
			busy = true
			// Record the new name for subsequent reconciliation.
			device.Vol00Point = filepath.Join("/vol00", rule.MountName)
			bySerial[serial] = device
		}

	}
	return busy
}

// applyRule ensures the disk's /vol00 mountpoint is named rule.MountName.
// fnOS mounts external disks under /vol00/<model> (or <model>_N for duplicates).
// Clone the existing mount at the new name, then detach the old path.
// This works beneath shared mounts without changing system propagation settings.
func (a *app) applyRule(ctx context.Context, rule RenameRule, device Device) (bool, error) {
	cmdLogger.Printf("[R] applyRule SN=%s current=%s desired=/vol00/%s", rule.Serial, device.Vol00Point, rule.MountName)
	if device.Vol00Point == "" {
		return false, errors.New("设备尚未挂载到 /vol00，暂不处理")
	}
	desired := filepath.Join("/vol00", rule.MountName)
	current := device.Vol00Point
	if filepath.Clean(current) == filepath.Clean(desired) {
		if !sameDeviceSource(sourceOfMount(ctx, current), device.Path) {
			return false, errors.New("目标名称已存在，但无法确认挂载来源，稍后重试")
		}
		return false, nil // already correct and verified
	}
	if filepath.Dir(current) != "/vol00" || filepath.Dir(desired) != "/vol00" {
		return false, errors.New("挂载目录必须是 /vol00 的直接子目录")
	}
	if !sameDeviceSource(sourceOfMount(ctx, current), device.Path) {
		return false, errors.New("来源挂载已变化，稍后重试")
	}
	if !isMountpoint(ctx, desired) {
		if err := ensureEmptyDirectory(desired); err != nil {
			return false, err
		}
	}
	if err := relocateExternalMount(ctx, current, desired, device.Path, systemMountOps()); err != nil {
		return false, err
	}
	_ = os.Remove(current)
	return true, nil
}

// applyBind binds the disk's /vol00 mountpoint to the user's pre-created target
// folder so its contents appear in 文件管理. Idempotent: if the target is
// already bound from this same device, it is a no-op.
func (a *app) applyBind(ctx context.Context, rule RenameRule, device Device, uid string) error {
	cmdLogger.Printf("[B] applyBind SN=%s target=%s vol00src=%s", rule.Serial, rule.MapTarget, device.Vol00Point)
	target, _, err := validateUserPath(rule.MapTarget, uid, false)
	if err != nil {
		return err
	}
	if !sameDeviceSource(sourceOfMount(ctx, device.Vol00Point), device.Path) {
		return errors.New("来源挂载已变化，稍后重试")
	}
	current := findBoundSource(ctx, target)
	if current != "" {
		if isBoundBy(ctx, target, device.Vol00Point) {
			return nil
		}
		return fmt.Errorf("目标目录已映射其他来源: %s", current)
	}
	if !isMountpoint(ctx, device.Vol00Point) {
		return fmt.Errorf("来源 %s 当前不是挂载点", device.Vol00Point)
	}
	if err := checkEmptyMappingDirectory(target); err != nil {
		return err
	}
	if err := runCommand(ctx, 30*time.Second, "mount", "--bind", device.Vol00Point, target); err != nil {
		return fmt.Errorf("mount --bind 失败: %w", err)
	}
	return nil
}

// undoBind unmounts the bind at target if it exists. It is best-effort and
// only acts when the target currently holds a mount.
func (a *app) undoBind(ctx context.Context, target string) error {
	if findBoundSource(ctx, target) == "" {
		return nil
	}
	if err := runCommand(ctx, 30*time.Second, "umount", "--", target); err != nil {
		return err
	}
	return nil
}

func (a *app) findDeviceBySerial(ctx context.Context, serial string) (Device, bool) {
	devices, err := a.discoverDevices(ctx)
	if err != nil {
		return Device{}, false
	}
	var found Device
	count := 0
	for _, device := range devices {
		if device.Serial == serial {
			found = device
			count++
		}
	}
	return found, count == 1
}

func (a *app) notifyMissing(serial, message string) {
	a.notifyOnce("warning", serial, message, 10*time.Minute)
}

func (a *app) notifyError(serial, message string) {
	a.notifyOnce("error", serial, message, 5*time.Minute)
}

func (a *app) notifyOnce(level, serial, message string, interval time.Duration) {
	a.notifiedMu.Lock()
	defer a.notifiedMu.Unlock()
	now := time.Now()
	key := level + "|" + serial + "|" + message
	if last, ok := a.notified[key]; ok && now.Sub(last) < interval {
		return
	}
	a.notified[key] = now
	a.addEvent(level, message)
}

func (a *app) discoverDevices(ctx context.Context) ([]Device, error) {
	tree, err := loadBlockTree(ctx)
	if err != nil {
		return nil, err
	}
	return devicesFromBlockTree(tree), nil
}

func devicesFromBlockTree(tree blockOutput) []Device {
	devices := make([]Device, 0)
	for _, node := range tree.BlockDevices {
		if treeHasProtectedMount(node) || treeHasStorageSignature(node) {
			continue
		}
		walkDevice(node, node, &devices)
	}
	sort.Slice(devices, func(i, j int) bool { return devices[i].Path < devices[j].Path })
	return devices
}

func walkDevice(node, disk blockNode, devices *[]Device) {
	mountpoints := stringMountpoints(node.Mountpoints)
	if node.FSType != "" && vol00Mountpoint(mountpoints) != "" && (node.Type == "disk" || node.Type == "part") {
		*devices = append(*devices, Device{
			Path:        node.Path,
			Name:        node.Name,
			Serial:      strings.TrimSpace(disk.Serial),
			Model:       strings.TrimSpace(disk.Model),
			Vendor:      strings.TrimSpace(disk.Vendor),
			Size:        node.Size,
			UsedSize:    node.FSUsed,
			FSType:      strings.ToLower(node.FSType),
			Mountpoints: mountpoints,
			Vol00Point:  vol00Mountpoint(mountpoints),
		})
	}
	for _, child := range node.Children {
		walkDevice(child, disk, devices)
	}
}

func loadBlockTree(ctx context.Context) (blockOutput, error) {
	out, err := commandOutput(ctx, 20*time.Second, "lsblk", "--json", "--bytes", "--paths", "--output", "NAME,KNAME,PATH,TYPE,RM,HOTPLUG,SIZE,FSTYPE,FSUSED,LABEL,UUID,PARTUUID,MOUNTPOINTS,MODEL,VENDOR,SERIAL,WWN,RO")
	if err != nil {
		return blockOutput{}, fmt.Errorf("无法读取块设备信息: %w", err)
	}
	var tree blockOutput
	if err := json.Unmarshal(out, &tree); err != nil {
		return blockOutput{}, fmt.Errorf("块设备信息格式异常: %w", err)
	}
	rawOut := strings.TrimSpace(string(out))
	if len(rawOut) > 500 {
		rawOut = rawOut[:500] + "…"
	}
	cmdLogger.Printf("[D] loadBlockTree → %d top-level node(s)\n%s", len(tree.BlockDevices), rawOut)
	return tree, nil
}

func treeHasProtectedMount(node blockNode) bool {
	for _, point := range stringMountpoints(node.Mountpoints) {
		if isProtectedMount(point) {
			return true
		}
	}
	for _, child := range node.Children {
		if treeHasProtectedMount(child) {
			return true
		}
	}
	return false
}

func treeHasStorageSignature(node blockNode) bool {
	fsType := strings.ToLower(node.FSType)
	nodeType := strings.ToLower(node.Type)
	path := strings.ToLower(node.Path)
	if fsType == "linux_raid_member" || fsType == "lvm2_member" || fsType == "zfs_member" ||
		strings.HasPrefix(nodeType, "raid") || nodeType == "md" || nodeType == "lvm" ||
		strings.HasPrefix(path, "/dev/mapper/trim_") || strings.HasPrefix(path, "/dev/trim_") {
		return true
	}
	for _, child := range node.Children {
		if treeHasStorageSignature(child) {
			return true
		}
	}
	return false
}

func stringMountpoints(values []any) []string {
	result := make([]string, 0, len(values))
	for _, value := range values {
		if s, ok := value.(string); ok && s != "" {
			result = append(result, s)
		}
	}
	return result
}

func vol00Mountpoint(mountpoints []string) string {
	for _, point := range mountpoints {
		clean := filepath.Clean(point)
		if filepath.Dir(clean) == "/vol00" {
			return clean
		}
	}
	return ""
}

func isProtectedMount(point string) bool {
	clean := filepath.Clean(point)
	return clean == "/" || clean == "/boot" || strings.HasPrefix(clean, "/boot/") ||
		clean == "/usr" || strings.HasPrefix(clean, "/usr/") ||
		clean == "/var" || strings.HasPrefix(clean, "/var/") || isStorageSpaceRoot(clean)
}

func isStorageSpaceRoot(point string) bool {
	clean := filepath.Clean(point)
	if !strings.HasPrefix(clean, "/") {
		return false
	}
	return volumePattern.MatchString(strings.TrimPrefix(clean, "/"))
}

// userRoots lists the admin's user-storage roots (/volN/<uid>/).
func userRoots(uid string) ([]string, error) {
	entries, err := os.ReadDir("/")
	if err != nil {
		return nil, err
	}
	roots := make([]string, 0)
	for _, entry := range entries {
		if !entry.IsDir() || !volumePattern.MatchString(entry.Name()) {
			continue
		}
		root := filepath.Join("/", entry.Name(), uid)
		if info, err := os.Stat(root); err == nil && info.IsDir() {
			roots = append(roots, root)
		}
	}
	sort.Strings(roots)
	return roots, nil
}

// validateUserPath ensures value is an absolute path under /volN/<uid>/ and does
// not traverse symlinks or non-directories.
func validateUserPath(value, uid string, allowRoot bool) (string, string, error) {
	if !uidPattern.MatchString(uid) {
		return "", "", errors.New("用户 UID 无效")
	}
	clean := filepath.Clean(strings.TrimSpace(value))
	if !filepath.IsAbs(clean) || clean == "/" {
		return "", "", errors.New("必须使用绝对路径")
	}
	parts := strings.Split(strings.TrimPrefix(clean, "/"), "/")
	if len(parts) < 2 || !volumePattern.MatchString(parts[0]) || parts[1] != uid {
		return "", "", fmt.Errorf("目录必须位于 /volN/%s/ 下", uid)
	}
	root := filepath.Join("/", parts[0], uid)
	if !allowRoot && clean == root {
		return "", "", errors.New("不能直接映射到用户根目录")
	}
	rootInfo, err := os.Lstat(root)
	if err != nil || !rootInfo.IsDir() || rootInfo.Mode()&os.ModeSymlink != 0 {
		return "", "", errors.New("用户存储目录不存在")
	}
	current := root
	for _, part := range parts[2:] {
		current = filepath.Join(current, part)
		info, err := os.Lstat(current)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			return "", "", errors.New("无法检查目录")
		}
		if info.Mode()&os.ModeSymlink != 0 {
			return "", "", errors.New("映射路径不能经过符号链接")
		}
		if !info.IsDir() {
			return "", "", errors.New("路径中包含非目录项目")
		}
	}
	return clean, root, nil
}

func sourceOfMount(ctx context.Context, path string) string {
	records, err := systemMountOps().read()
	if err != nil {
		return ""
	}
	record, found, err := exactMount(records, path)
	if err != nil || !found {
		return ""
	}
	return record.Source
}

func isMountpoint(ctx context.Context, path string) bool {
	records, err := systemMountOps().read()
	if err != nil {
		return false
	}
	_, found, err := exactMount(records, path)
	return err == nil && found
}

// findBoundSource returns the underlying device at an exact mountpoint.
// An absent mount is normal and must not emit a command failure log.
func findBoundSource(ctx context.Context, target string) string {
	return sourceOfMount(ctx, target)
}

// isBoundBy reports whether target is currently bound from the same device that
// currently backs the mount at src.
func isBoundBy(ctx context.Context, target, src string) bool {
	identity := func(path string) string {
		out, err := commandOutput(ctx, 10*time.Second, "findmnt", "--json", "--mountpoint", path, "--output", "MAJ:MIN,FSROOT")
		if err != nil {
			return ""
		}
		var data struct {
			Filesystems []struct {
				Device string `json:"maj:min"`
				Root   string `json:"fsroot"`
			} `json:"filesystems"`
		}
		if json.Unmarshal(out, &data) != nil || len(data.Filesystems) != 1 {
			return ""
		}
		fs := data.Filesystems[0]
		if fs.Device == "" || fs.Root == "" {
			return ""
		}
		return fs.Device + "|" + fs.Root
	}
	bound, source := identity(target), identity(src)
	return bound != "" && bound == source
}

func sameDeviceSource(source, device string) bool {
	if source == "" || device == "" {
		return false
	}
	if bracket := strings.IndexByte(source, '['); bracket >= 0 {
		source = source[:bracket]
	}
	source = filepath.Clean(source)
	device = filepath.Clean(device)
	if source == device {
		return true
	}
	resolvedSource, sourceErr := filepath.EvalSymlinks(source)
	resolvedDevice, deviceErr := filepath.EvalSymlinks(device)
	return sourceErr == nil && deviceErr == nil && resolvedSource == resolvedDevice
}

func runCommand(parent context.Context, timeout time.Duration, name string, args ...string) error {
	_, err := commandOutput(parent, timeout, name, args...)
	return err
}

func isBusyError(err error) bool {
	if err == nil {
		return false
	}
	msg := strings.ToLower(err.Error())
	return strings.Contains(msg, "target is busy") ||
		strings.Contains(msg, "device is busy") ||
		strings.Contains(msg, "busy")
}

func commandOutput(parent context.Context, timeout time.Duration, name string, args ...string) ([]byte, error) {
	cmdStr := fmt.Sprintf("%s %s", name, strings.Join(args, " "))
	cmdLogger.Printf("[CMD] → %s", cmdStr)
	ctx, cancel := context.WithTimeout(parent, timeout)
	defer cancel()
	path, err := exec.LookPath(name)
	if err != nil {
		cmdLogger.Printf("[CMD] → %s → LOOKPATH FAIL: %v", cmdStr, err)
		return nil, fmt.Errorf("系统缺少命令 %s", name)
	}
	cmd := exec.CommandContext(ctx, path, args...)
	cmd.Env = []string{"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LANG=C.UTF-8", "LC_ALL=C.UTF-8"}
	out, err := cmd.CombinedOutput()
	if ctx.Err() != nil {
		cmdLogger.Printf("[CMD] → %s → TIMEOUT", cmdStr)
		return nil, fmt.Errorf("命令 %s 执行超时", name)
	}
	if err != nil {
		message := strings.TrimSpace(string(out))
		if len(message) > 400 {
			message = message[:400]
		}
		if message == "" {
			message = err.Error()
		}
		cmdLogger.Printf("[CMD] → %s → FAIL: %v\n%s", cmdStr, err, message)
		return nil, errors.New(message)
	}
	logOut := string(out)
	if len(logOut) > 300 {
		logOut = logOut[:300] + "…"
	}
	cmdLogger.Printf("[CMD] → %s → OK (%d bytes)\n%s", cmdStr, len(out), strings.TrimSpace(logOut))
	return out, nil
}

func (a *app) loadConfig() error {
	a.config = Config{Rules: make(map[string]RenameRule), ActiveRules: nil}
	data, err := os.ReadFile(a.configPath)
	if os.IsNotExist(err) {
		a.config.Version = configVersion
		a.config.ActiveRules = make(map[string]RenameRule)
		return nil
	}
	if err != nil {
		return err
	}
	if err := json.Unmarshal(data, &a.config); err != nil {
		return err
	}
	if a.config.Rules == nil {
		a.config.Rules = make(map[string]RenameRule)
	}
	if a.config.ActiveRules == nil {
		a.config.ActiveRules = make(map[string]RenameRule)
		if a.config.Version < 3 {
			for key, rule := range a.config.Rules {
				a.config.ActiveRules[key] = rule
			}
		}
	}
	a.config.Version = configVersion
	return nil
}

func (a *app) saveConfigLocked() error {
	a.config.Version = configVersion
	data, err := json.MarshalIndent(a.config, "", "  ")
	if err != nil {
		return err
	}
	temp := a.configPath + ".tmp"
	if err := os.WriteFile(temp, append(data, '\n'), 0600); err != nil {
		return err
	}
	return os.Rename(temp, a.configPath)
}

func cloneConfig(cfg Config) Config {
	result := cfg
	result.Rules = make(map[string]RenameRule, len(cfg.Rules))
	for k, v := range cfg.Rules {
		result.Rules[k] = v
	}
	result.ActiveRules = make(map[string]RenameRule, len(cfg.ActiveRules))
	for k, v := range cfg.ActiveRules {
		result.ActiveRules[k] = v
	}
	return result
}

func (a *app) addEvent(level, message string) {
	event := Event{Time: time.Now(), Level: level, Message: message}
	a.eventMu.Lock()
	a.events = append([]Event{event}, a.events...)
	if len(a.events) > 80 {
		a.events = a.events[:80]
	}
	a.eventMu.Unlock()
	a.logger.Printf("[%s] %s", level, message)
}

func decodeJSON(r *http.Request, target any) error {
	if !strings.HasPrefix(strings.ToLower(r.Header.Get("Content-Type")), "application/json") {
		return errors.New("请求必须使用 JSON")
	}
	body := io.LimitReader(r.Body, 64<<10)
	decoder := json.NewDecoder(body)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		return errors.New("请求内容无效")
	}
	if err := decoder.Decode(&struct{}{}); err != io.EOF {
		return errors.New("请求只能包含一个 JSON 对象")
	}
	return nil
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

func writeError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]any{"error": message})
}

func envOr(name, fallback string) string {
	if value := strings.TrimSpace(os.Getenv(name)); value != "" {
		return value
	}
	return fallback
}

func init() {
	syscall.Umask(0022)
}

func pathsOverlap(a, b string) bool {
	if a == "" || b == "" {
		return false
	}
	a, b = filepath.Clean(a), filepath.Clean(b)
	return a == b || strings.HasPrefix(a, b+"/") || strings.HasPrefix(b, a+"/")
}

func ensureEmptyDirectory(path string) error {
	info, err := os.Lstat(path)
	if os.IsNotExist(err) {
		return os.Mkdir(path, 0755)
	}
	if err != nil {
		return err
	}
	if info.Mode()&os.ModeSymlink != 0 || !info.IsDir() {
		return errors.New("目标必须是实际文件夹，不能是符号链接")
	}
	entries, err := os.ReadDir(path)
	if err != nil {
		return err
	}
	if len(entries) != 0 {
		return errors.New("目标目录已有内容或挂载，拒绝覆盖")
	}
	return nil
}

// Keep current and previous logs; both loggers share this locked writer.
type rotatingLog struct {
	mu   sync.Mutex
	file *os.File
	path string
}

func (w *rotatingLog) Write(data []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.file == nil {
		file, err := os.OpenFile(w.path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0640)
		if err != nil {
			return 0, err
		}
		w.file = file
	}
	info, err := w.file.Stat()
	if err != nil {
		return 0, err
	}
	if info.Size()+int64(len(data)) > 5<<20 {
		if err := w.file.Close(); err != nil {
			return 0, err
		}
		w.file = nil
		if err := os.Rename(w.path, w.path+".1"); err != nil {
			return 0, err
		}
		file, err := os.OpenFile(w.path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0640)
		if err != nil {
			return 0, err
		}
		w.file = file
	}
	return w.file.Write(data)
}

func checkEmptyMappingDirectory(target string) error {
	info, err := os.Stat(target)
	if os.IsNotExist(err) {
		return errors.New("目标文件夹不存在，请先在我的文件中创建")
	}
	if err != nil {
		return fmt.Errorf("无法访问目标文件夹: %w", err)
	}
	if !info.IsDir() {
		return errors.New("映射目标不是文件夹")
	}
	entries, err := os.ReadDir(target)
	if err != nil {
		return fmt.Errorf("无法读取目标文件夹: %w", err)
	}
	if len(entries) > 0 {
		return errors.New("目标文件夹非空，未执行映射，避免遮蔽现有文件")
	}
	return nil
}

func requestedMountName(name, target string, enabled, mapEnabled, linked bool) (string, error) {
	name = strings.TrimSpace(name)
	if linked {
		if !enabled || !mapEnabled || strings.TrimSpace(target) == "" {
			return "", errors.New("同映射目录需要先启用映射、选择目标文件夹并启用改名")
		}
		name = filepath.Base(filepath.Clean(strings.TrimSpace(target)))
	}
	if enabled && !mountNamePatten.MatchString(name) {
		return "", errors.New("挂载名称无效（仅允许字母、数字、中文、空格、下划线、连字符，最长 64 字符）")
	}
	return name, nil
}

type ruleRuntimeState struct {
	UpdatedAt      time.Time `json:"updatedAt"`
	RenameComplete bool      `json:"renameComplete"`
	MapComplete    bool      `json:"mapComplete"`
}

func observedRuleState(device Device, rule RenameRule, records []mountRecord) ruleRuntimeState {
	result := ruleRuntimeState{UpdatedAt: rule.UpdatedAt}
	valid := func(path string) bool {
		if path == "" {
			return false
		}
		mount, found, err := exactMount(records, path)
		return err == nil && found && mount.Root == "/" && mount.FSType == device.FSType && sameDeviceSource(mount.Source, device.Path)
	}
	result.MapComplete = rule.MapEnabled && valid(rule.MapTarget)
	result.RenameComplete = rule.Enabled && valid(filepath.Join("/vol00", rule.MountName))
	return result
}

// Report first observation and state transitions, including already-correct
// mounts on startup. Repeated background scans do not flood the activity list.
func (a *app) recordOperationResult(serial, operation, target, level, detail string) {
	a.notifiedMu.Lock()
	defer a.notifiedMu.Unlock()
	if a.operationResults == nil {
		a.operationResults = make(map[string]string)
	}
	key := serial + "|" + operation
	value := level + "|" + target + "|" + detail
	if a.operationResults[key] == value {
		return
	}
	a.operationResults[key] = value
	outcome := "成功"
	if level == "error" {
		outcome = "失败"
	} else if level == "warning" {
		outcome = "等待"
	}
	a.addEvent(level, fmt.Sprintf("%s%s：SN %s → %s；%s", operation, outcome, serial, target, detail))
}
func (a *app) forgetOperationResults(serial string) {
	a.notifiedMu.Lock()
	defer a.notifiedMu.Unlock()
	delete(a.operationResults, serial+"|映射")
	delete(a.operationResults, serial+"|改名")
}
