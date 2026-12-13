# 代码来源与第三方声明

项目：https://github.com/LitchiCherry/HC620-Helper

本清单区分直接复用、项目内移植、编译进二进制的运行库、宿主机依赖和技术资料。MIT 不要求每次启动时弹窗或点击同意；分发时必须保留相关版权与许可文本。

## 1. 直接复用：fnos-automount

- 上游：https://github.com/ixuan789/fnos-automount
- 上游作者标识：ixuan789；许可中的版权持有人：Moeta Chen。
- 许可：MIT；`Copyright (c) 2026 Moeta Chen`。
- 原始许可副本：[licenses/fnos-automount-MIT.txt](licenses/fnos-automount-MIT.txt)；本仓库根目录 [LICENSE](LICENSE) 保持原文。
- 本项目早期挂载代码复用了该项目的服务启动与路径约定、Unix socket / fnOS 网关接入、管理员请求处理、静态资源处理、目录选择等代码和结构。对照本项目早期 0.7.1 源码与上游，存在成段相同代码，故按衍生代码保留许可，不能表述为仅有功能相似或完全独立原创。
- 本项目后续扩展：按序列号改名与映射、配置暂存/应用、共享挂载兼容与回退、占用诊断、结果记录、统一 UI、HM-SMR 整理集成。
- 2026-12-13 核对的上游 `app/server/main.go` Git blob：`cb93788a738f894646c78526888cfdc9e1ba297b`；上游 `LICENSE` blob：`e25701bd4621c938a472aaede4d8dc4f0d3dceb3`。blob 是文件标识，不是提交号，也不代表初始导入版本已被锁定。

## 2. 项目内移植：HM-SMR 助手 1.1.7

- 来源：与本项目同一开发工作区维护的独立应用 HM-SMR 助手 1.1.7（原目录名 `zone-monitor`），不是本次发现的外部 GitHub 依赖；没有可核实的独立公开仓库地址，因此不编造链接或外部作者归属。
- 移植内容：`model.py`、`gc_engine.py`、`kernel_safety.py`、运行服务、内核构建证据目录，以及地图、区域详情、批量选择、整理进度、历史和日志前端。
- 整合后的模块：`app/diskserver/` 和 `app/diskwww/`，以本仓库源码一同发布。保留原任务检查点、设备身份核验与安全门禁；后续加入模块互斥、旧服务检测、显示排序及关于页。
- 这里记录的是项目内部版本来源，不将其冒充外部作者背书或另一个已公开开源项目。逐文件来源和哈希见 [docs/PROVENANCE.md](docs/PROVENANCE.md)。

## 3. 编译进 FPK 的 Go 运行库

- Go：https://go.dev/ ，源码：https://github.com/golang/go 。
- Go runtime、标准库：BSD-3-Clause 风格许可，副本见 [licenses/Go-LICENSE.txt](licenses/Go-LICENSE.txt)。
- 构建基线 Go 1.24.13；本项目 `go.mod` 没有第三方 `require` 条目，不使用额外 Go module。
- 但“无额外 module”不等于二进制不含第三方代码：Go 标准库自身携带并使用 `golang.org/x/crypto`、`golang.org/x/net`、`golang.org/x/sys` 和 `golang.org/x/text` 的 vendored 包。本项目 Linux amd64 构建依赖图中包含它们，故同时提供这四份许可：
  - [golang-x-crypto-LICENSE.txt](licenses/golang-x-crypto-LICENSE.txt)
  - [golang-x-net-LICENSE.txt](licenses/golang-x-net-LICENSE.txt)
  - [golang-x-sys-LICENSE.txt](licenses/golang-x-sys-LICENSE.txt)
  - [golang-x-text-LICENSE.txt](licenses/golang-x-text-LICENSE.txt)
- 升级 Go 工具链时，应重新检查 `go list -deps` 并更新随包许可，不把本清单当成对未来工具链版本的保证。

## 4. 宿主机依赖（本仓库不分发这些程序）

| 组件 | 用途 | 分发关系 |
| --- | --- | --- |
| fnOS 与应用管理员网关 | 应用生命周期、窗口、用户身份和 socket 转发 | 使用宿主接口，不分发 fnOS |
| Linux / F2FS / zoned block UAPI | 读取 Zone、F2FS 状态与发起 GC / checkpoint ioctl | 使用内核接口，不打包内核或内核模块 |
| Python 3.8+ 及标准库 | 整理服务、SQLite 日志、JSON 与 Unix socket | 调用系统解释器；无 pip 依赖 |
| 系统 libc | 由 Python ctypes 调用 `fstatfs` | 使用宿主库，不打包 libc |
| util-linux：lsblk、findmnt、mount、umount | 设备发现、来源核对、映射、卸载 | 调用系统命令，不打包其源码或二进制 |
| Bash 与常规系统工具 | 安装、启动、停止、进程核验 | 使用宿主工具 |

这些组件有各自许可，不因本项目采用 MIT 而变成 MIT；也不把它们列为已复制进本项目的源码。

## 5. 构建与开发工具

- Go、Python、Node.js（Node 内置测试运行器），以及飞牛官方 fnpack。
- fnpack 是外部打包工具，不随 FPK 或源码 ZIP 分发；没有因使用 fnpack 而把其代码并入本项目。
- 当前使用原生 HTML / CSS / JavaScript。没有 npm 运行时依赖，没有使用 React、Vue、Electron，也没有随本项目打包原独立应用的 `trim-app.js` SDK。
- PNG 图标为本项目选定的 AI 生成设计；不是 Apple、飞牛或上游项目的官方标志，不代表其授权或背书。旧上游应用截图不包含在公开源码包。

## 6. 技术参考资料

- fnOS 管理员统一网关：https://developer.fnnas.com/docs/core-concepts/gateway-registration/
- fnpack 打包说明：https://developer.fnnas.com/docs/cli/fnpack/
- Linux F2FS：https://www.kernel.org/doc/html/latest/filesystems/f2fs.html
- Linux mount namespaces：https://man7.org/linux/man-pages/man7/mount_namespaces.7.html
- Linux UAPI 常量与结构用于接口兼容；并未复制一份完整内核实现到本项目。

上述资料是接口和设计参考，不能替代真实 fnOS 与运行内核上的兼容性验证。
