# 依赖清单

## 安装运行

| 依赖 | 要求 | 原因 |
| --- | --- | --- |
| fnOS | manifest 最低版本 1.1.3100；重点目标为 1.2 系列 | 提供应用中心、TRIM_* 环境变量和管理员网关；最低版本字段不代表全部内核构建已实测 |
| CPU / 系统 | Linux x86_64 | FPK 平台 x86，Go 构建 linux/amd64，GC ABI 仅允许 x86_64 |
| Python | 3.8+；fcntl、sqlite3、ctypes 等标准库齐全 | 无第三方 Python 包，不能用精简到缺少这些标准库的解释器 |
| 系统命令 | lsblk、findmnt、mount、umount | util-linux；启动/安装阶段检查 |
| shell / 常规工具 | bash、head、tr、readlink、grep、mkdir、chmod、rm、sleep、date、id、nohup | 生命周期脚本使用 |
| 权限 | 应用服务以 root 运行，UI 要求管理员 | 挂载、进程诊断、读取 debugfs 与 GC ioctl |
| 内核接口 | /proc、/sys；F2FS debugfs 与 zoned block 接口 | 地图、GC 能力取决于实际内核与磁盘，接口不足时显示限制或拒绝操作 |

硬盘挂载只操作已有 `/vol00/<名称>` 外接挂载。磁盘整理仅列出 host-managed HM-SMR，不等同于 DM-SMR 通用碎片整理；完整空间有效性估算和 GC 需要可核对的单设备 F2FS 布局。

不需要 Docker、npm install、pip install、数据库服务器或额外 TCP 端口；SQLite 数据库由 Python 系统标准库提供。

## 构建开发

| 工具 | 基线 | 说明 |
| --- | --- | --- |
| Go | 1.24.13 | 以 go.mod 为准；运行库静态编入二进制，须携带相应许可 |
| Python | 3.8+；CI 使用 3.11 | 测试、发布脚本、运行服务均使用标准库 |
| Node.js | 18+，推荐 22 LTS | 仅用于 JS 语法和 node:test 回归测试，不编入 FPK |
| fnpack | 官方工具，本项目产物使用 1.2.3 | 其他版本需实际验证；不声称已签名 |
| Bash | 3.2+ | macOS / Linux 本地构建脚本 |

详细来源与许可证见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
