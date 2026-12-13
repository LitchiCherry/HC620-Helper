# HC620 Helper 1.0.4

新增底部“关于”，提供 MIT 说明、完整许可、GitHub 链接和代码来源声明。随包保留原作者 MIT 及 Go 运行库和 vendored 组件许可，补齐开源依赖与构建资料。

包含此前的硬盘改名/映射、HM-SMR 地图与整理、记录/日志、单行紧凑布局和拖动排序持久化。

## 安装

下载 `HC620-Helper-1.0.4-x86_64.fpk`，使用 fnOS 手动安装；升级旧挂载助手时保留配置。应用 ID 保持 hc620bind。使用整合版前停止独立 HM-SMR 助手，旧独立应用历史不自动迁入。

## 支持范围

Linux x86_64、fnOS、Python 3.8+ 及系统 util-linux；完整整理需要受支持的 HM-SMR / F2FS / 内核接口。无 pip/npm 依赖，不需要 Docker。

## 验证与限制

本地自动化测试、Linux amd64 交叉编译和包内容校验通过；实际 FNOS 安装、系统重启及 GC ioctl 仍需实机验证。未知内核修复状态不代表安全通过；本地 socket 信任边界见 SECURITY.md。

来源和许可见根目录 LICENSE、THIRD_PARTY_NOTICES.md 与 licenses/。本版本不创建、推送或发布远程仓库。
