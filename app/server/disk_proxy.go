package main

import (
	"context"
	"fmt"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"path/filepath"
	"syscall"
	"time"
)

// Only the authenticated host gateway can reach the private disk service.
func (a *app) diskProxy() http.Handler {
	socket := filepath.Join(filepath.Dir(a.wwwDir), "disk.sock")
	transport := &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "unix", socket)
	}, ResponseHeaderTimeout: 150 * time.Second}
	proxy := httputil.NewSingleHostReverseProxy(&url.URL{Scheme: "http", Host: "disk.internal"})
	proxy.Transport = transport
	if a.diskTransport != nil {
		proxy.Transport = a.diskTransport
	}
	original := proxy.Director
	proxy.Director = func(r *http.Request) {
		original(r)
		r.URL.Path = gatewayPrefix + r.URL.Path
		r.URL.RawPath = ""
		r.Host = "disk.internal"
	}
	proxy.ErrorHandler = func(w http.ResponseWriter, r *http.Request, err error) {
		a.logger.Printf("[error] 磁盘整理服务连接失败: %v", err)
		writeError(w, http.StatusServiceUnavailable, "磁盘整理服务暂不可用，请检查服务日志")
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "GET" && r.Method != "HEAD" && r.Method != "POST" {
			writeError(w, 405, "不支持的请求方法")
			return
		}
		proxy.ServeHTTP(w, r)
	})
}

// Mounting must not detach a path while the GC worker holds it open.
// A busy lock produces a visible retryable result rather than waiting for a
// potentially long running kernel request under a short HTTP deadline.
func (a *app) lockDiskOperation() (func(), error) {
	if a.varDir == "" {
		return func() {}, nil
	} // isolated unit-test apps have no service data dir
	path := filepath.Join(a.varDir, "disk-operation.lock")
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	if err = syscall.Flock(int(file.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		file.Close()
		if err == syscall.EWOULDBLOCK || err == syscall.EAGAIN {
			return nil, fmt.Errorf("磁盘地图采集或整理正在运行，挂载操作稍后重试")
		}
		return nil, err
	}
	return func() { _ = syscall.Flock(int(file.Fd()), syscall.LOCK_UN); _ = file.Close() }, nil
}
