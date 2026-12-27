# HC620 Helper

面向飞牛 fnOS 的外接硬盘挂载与 HM-SMR 空间整理工具。

## 功能

- **硬盘挂载**：按序列号识别外接盘、自定义 `/vol00` 名称、映射到“我的文件”中的空文件夹、目录名联动、保存与直接应用、开机后台按已应用规则恢复。
- **占用诊断**：改名无法卸载旧路径时，记录可识别的进程、PID、用户、引用路径和子挂载；不结束进程，不强制或延迟卸载。
- **磁盘整理**：HM-SMR Zone 地图、F2FS 有效数据与空间估算、单区/跨页批量/整盘 GC、1/3/5/10 分钟追加预算、停止追加、检查点与结果核验。
- **记录与日志**：挂载结果、整理历史、按硬盘筛选服务日志、详情与导出；服务在关闭 UI 后继续工作。
- **界面**：深浅主题、紧凑单行统计、磁盘自然名称排序，拖动后立即保存，服务及系统重启后保持手动顺序。
- **关于**：左侧底部查看 MIT 说明、完整许可及 GitHub 地址，无启动许可弹窗。

## 实际运行截图

### 硬盘挂载

查看硬盘挂载状态，配置文件夹映射与外接存储名称。

![硬盘挂载实际运行界面](screenshots/1.webp)

### 磁盘整理

查看 HM-SMR 区域分布、空间统计与整理记录。

![磁盘整理实际运行界面](screenshots/2.webp)

## 安装与升级

从 [Releases](https://github.com/LitchiCherry/HC620-Helper/releases) 下载 `HC620-Helper-<版本>-x86_64.fpk`，在 fnOS 应用中心手动安装。

从旧挂载助手升级时选择保留配置。显示名称是 HC620 Helper，应用 ID 仍为 `hc620bind`，不是另外安装一份服务。若此前安装了独立 HM-SMR 助手，请先停止独立版；新版检测到其仍运行时会禁止提交整理任务。独立版的旧设置、历史和日志不会自动迁入，也不会被删除。

## 基本使用

1. 等待飞牛把外接盘挂载到 `/vol00/<名称>`，用管理员账号打开应用。
2. 按需选择已创建的空文件夹并启用映射，再配置改名。勾选“同映射目录”可自动取目录名称。
3. 点击“应用”直接保存并启用，或仅“保存配置”暂存；只有已应用的规则会在后台恢复。
4. 切换“磁盘整理”，选择硬盘并刷新地图，点击色块查看区域详情；按需发起单区、批量或整盘整理。
5. 服务日志默认显示当前硬盘；可选择其他硬盘（含离线盘历史）、“公共服务”或“全部硬盘与服务”。硬盘筛选与日志类型、分页、详情和单条导出使用同一范围。
6. 整理预算限制的是追加请求时间，不会强行中断已进入内核的请求。停止应用也需要等待当前整理、检查点及核验结束。

## 支持范围与限制

| 项目 | 范围 |
| --- | --- |
| 平台 | fnOS / Linux x86_64；需要 root 服务、Python 3.8+ 与系统 util-linux 命令 |
| 挂载 | 已有 `/vol00` 外接分区；缺少唯一 SN、同 SN 多分区等情况会拒绝修改 |
| 整理 | host-managed HM-SMR；非 HM-SMR 不列入整理，不能当作 CMR/DM-SMR 通用整理器 |
| 完整估算与 GC | 需要可核验的单设备 F2FS、受支持的块/Segment 布局和内核接口 |
| 空间数值 | 非原子采样估算，不等于文件系统可用空间，也不把无效空间称为坏道 |
| 权限与共享 | 映射保留原 UID/GID/ACL；不自动开放文件权限或配置 SMB 共享 |
| 容器 | 容器早于映射启动时可能看到旧目录；本版不自动重启容器 |
| 运行内核 | 构建状态未知会提示；明确受影响的匹配构建会禁用整理。未知不等于已验证安全 |

磁盘改名会改变路径，使用它的应用应核对路径。整理有真实写入操作，重要数据应先备份。更多能力边界与本地 socket 信任限制见 [SECURITY.md](SECURITY.md)。

## 构建与测试

依赖明细：[DEPENDENCIES.md](DEPENDENCIES.md)；构建步骤：[docs/BUILD.md](docs/BUILD.md)。

```bash
./scripts/check.sh
./scripts/build.sh
```

Go 不在 PATH 时：

```bash
GO_BIN=/absolute/path/to/go ./scripts/build.sh
```

`FNPACK_BIN` 可指定官方 fnpack 路径。产物默认 `hc620bind.fpk`。不需要 pip 或 npm 安装；Go module 也没有额外 require，但二进制包含 Go runtime / 标准库及其 vendored 依赖。

## 接手开发

当前应用版本为 **1.0.13**。接手 agent 请先阅读 [HANDOFF.md](HANDOFF.md)，其中包含项目结构、日志筛选接口、已验证行为、构建与发布步骤，以及待实机检查的项目。

- 主要入口：`app/server/`（Go 网关及挂载）、`app/www/`（主窗口）、`app/diskserver/`（Python 整理服务）、`app/diskwww/`（整理界面）。
- 验证：`./scripts/check.sh`；标准打包：`./scripts/build.sh`；整理发布文件：`python3 scripts/package_source.py`。
- 完整构建说明与 fnpack 不可用时的显式备选方法见 [docs/BUILD.md](docs/BUILD.md)。
- 每次功能更新同步本地源码、安装包、GitHub 源码和 Releases；安装包只放 Releases，源码仓库不提交 FPK 或 ZIP。

## 来源与许可

**挂载模块直接复用了 [ixuan789/fnos-automount](https://github.com/ixuan789/fnos-automount) 的部分代码与结构。** 原版权为 Moeta Chen，原 MIT LICENSE 保留。本项目在此基础上扩展按 SN 改名、映射回退、诊断与模块整合。

Go、Linux/F2FS、Python、fnOS、util-linux 和 fnpack 的关系分别列在 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，不将系统依赖误称为随包源码，也不声称本项目全部从零原创。

[LICENSE](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md) · [来源核对](docs/PROVENANCE.md) · [更新记录](CHANGELOG.md)

## 反馈

请在 Issues 提供应用版本、fnOS / 内核版本、操作步骤和脱敏日志。不要上传真实文件、密码、token、完整 config.json 或未经脱敏的日志。缺陷处理和提交约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。

服务日志的范围统一由顶部卡片控制：在线硬盘、全部日志、公共服务及离线硬盘历史。下方仅保留日志类型筛选，切换范围会重置分页并丢弃旧请求响应。主题色保持不变。
