package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

const releasesURL = "https://github.com/LitchiCherry/HC620-Helper/releases"

type updateInfo struct {
	CurrentVersion string    `json:"currentVersion"`
	LatestVersion  string    `json:"latestVersion"`
	ReleaseURL     string    `json:"releaseURL"`
	CheckedAt      time.Time `json:"checkedAt"`
}

func (a *app) handleVersion(w http.ResponseWriter, r *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"version": appVersion})
}

// Read release metadata only; no downloads or installation are performed.
func (a *app) handleUpdate(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	a.updateMu.Lock()
	defer a.updateMu.Unlock()
	if a.updateCache != nil && time.Since(a.updateCache.CheckedAt) < 10*time.Minute {
		writeJSON(w, http.StatusOK, a.updateCache)
		return
	}
	client := &http.Client{Timeout: 8 * time.Second, Transport: a.updateTransport,
		CheckRedirect: func(*http.Request, []*http.Request) error { return fmt.Errorf("unexpected redirect") }}
	req, err := http.NewRequestWithContext(r.Context(), http.MethodGet, "https://api.github.com/repos/LitchiCherry/HC620-Helper/releases/latest", nil)
	if err != nil {
		writeError(w, http.StatusBadGateway, "无法读取 GitHub 最新版本")
		return
	}
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("User-Agent", "HC620-Helper/"+appVersion)
	resp, err := client.Do(req)
	if err != nil {
		writeError(w, http.StatusBadGateway, "获取失败，请检查 NAS 到 GitHub 的网络连接")
		return
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusNotFound {
		writeError(w, http.StatusNotFound, "尚无正式发布版本")
		return
	}
	if resp.StatusCode == http.StatusForbidden || resp.StatusCode == http.StatusTooManyRequests {
		writeError(w, http.StatusBadGateway, "GitHub 请求受限，请稍后再试")
		return
	}
	if resp.StatusCode != http.StatusOK {
		writeError(w, http.StatusBadGateway, "GitHub 暂时不可用，请稍后再试")
		return
	}
	var release struct {
		Tag        string `json:"tag_name"`
		Draft      bool   `json:"draft"`
		Prerelease bool   `json:"prerelease"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&release); err != nil || strings.TrimSpace(release.Tag) == "" || len(release.Tag) > 100 || release.Draft || release.Prerelease {
		writeError(w, http.StatusBadGateway, "GitHub 版本信息无效")
		return
	}
	a.updateCache = &updateInfo{CurrentVersion: appVersion, LatestVersion: strings.TrimPrefix(strings.TrimSpace(release.Tag), "v"), ReleaseURL: releasesURL, CheckedAt: time.Now()}
	writeJSON(w, http.StatusOK, a.updateCache)
}
