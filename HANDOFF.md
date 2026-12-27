# HC620 Helper 接力开发说明

更新日期：2026-12-27。目标版本：1.0.13。仓库：https://github.com/LitchiCherry/HC620-Helper 。

## 接手入口

先读本文件、README.md、docs/ARCHITECTURE.md、docs/BUILD.md 和 SECURITY.md，再修改代码。用户本地目录名为 `hc620-bind-mount`，应用显示名为 HC620 Helper，安装标识始终是 `hc620bind`。本地项目目录目前没有 `.git`；不要把整个 FNOS 工作区当成一个仓库，也不要用其他子项目的 Git 元数据。

需要 Git 工作流时，在新目录克隆仓库，然后与此源码核对；不要覆盖用户现有目录。先确认远端 main 和 Releases 最新状态，避免覆盖其他 agent 的提交。当前修改通过 GitHub 连接器提交，分支更新需使用预期 head SHA 防止并发覆盖。

## 已完成的修复

1. 服务日志按硬盘筛选，首次打开默认当前选中的硬盘。可切换公共服务、全部硬盘与服务、在线盘以及有历史记录的离线盘。
2. 后端 QueryLog 使用稳定硬盘 ID 查询，不靠标题或设备名过滤。日志类型和分页与硬盘范围组合使用；详情与导出也检查同一范围。
3. 前端请求使用序号及筛选快照，旧请求不能覆盖刚切换的硬盘列表。改变硬盘后分页归零，详情弹窗关闭。
4. 自定义下拉框支持动态选项重建；不能只更新原生 select 后忽略可见菜单。
5. 早前修复仍保留：刷新时间跨模块保存；拖动卡片跟随鼠标；首次加载显示时间；关于页并列显示本机版本和 GitHub 最新正式版版本号；正常无变化采样不刷日志，异常和恢复分别记录。

## 代码与运行数据

| 路径 | 用途 |
| --- | --- |
| app/server/ | Go 网关、管理员验证、挂载规则、映射、占用诊断、整理服务代理 |
| app/www/ | 主窗口与挂载页面，关于页、主题、刷新图标 |
| app/diskserver/server.py | HM-SMR 采样、QueryLog、SQLite 服务日志接口 |
| app/diskserver/gc_engine.py | 整理队列、F2FS 请求、检查点与结果核验 |
| app/diskwww/app.js | 整理页面、logScope、日志范围、分页、详情、导出 |
| app/diskwww/select.js | 自定义下拉控件及动态选项更新 |
| cmd/ | fnOS 生命周期与后台服务启动/停止 |
| tests/disk/ | Python 测试、前端交互回归 |
| screenshots/ | 用户提供并已遮挡硬件标识的实际截图，README 使用 |
| dist/ | 本地版本化安装包、源码 ZIP、校验文件、发布说明（不提交 Git） |

入口：`/app/hc620bind/` → fnOS 管理员网关 → Go 的 app.sock；`/disk/` 再经 Go 转发至 Python 的 disk.sock。不要新增公网或局域网 TCP 服务端口。

挂载规则在 `$TRIM_PKGETC/config.json`。整理数据在 `$TRIM_PKGVAR/disk/`，包括 settings.json、disk-order.json、history.json、queries.sqlite3 和 gc-task.json。保留 SQLite 中既有日志，不迁移或删除用户数据。

## 日志 API 约定

- `GET /disk/api/logs?kind=all&offset=0&disk_id=<稳定ID>`：只查此盘。
- `disk_id=` 显式为空：只查公共服务（数据库 disk 为空字符串）。必须保留空查询值。
- 不传 disk_id：兼容旧客户端，查全部硬盘与公共服务。
- 返回 total、rows 和 disk_options；disk_options 包括有历史记录的离线盘。硬盘名称取最新事件标题中的身份前缀，旧记录缺少名称时使用 ID。
- `GET /disk/api/logs/detail?id=<id>&disk_id=<同一范围>` 和 export 端点均使用同一范围，错盘记录返回错误。导出是所选单条事件的完整 JSON，不是批量导出。
- 所有路径前缀是 `/app/hc620bind`。上面的 `/disk/api/...` 均在此前缀下。
- 所有硬盘日志供同一管理员查看，筛选不是额外的用户权限边界；现有网关鉴权保持有效。

日志有 5000 条总量上限，完整地图最多 10 次；这些是全库保留策略，不是每盘独立额度。旧版成功且仅报硬盘数量的记录从列表隐藏，但数据库内保留。GC 处理段计数不等于释放的空间，不能改成“已释放多少 GB”。

## 构建和验证

依赖：Go 1.24.13、Python 3.8+、Node 18+（推荐 22），标准打包使用 fnpack。无额外 npm/pip 运行依赖。发布 CI 使用 ubuntu-24.04、Python 3.14.2；该 Python 版本目前没有 Ubuntu 26.04 的 setup-python 构建，不要在发布任务中直接使用 ubuntu-latest。

```bash
GO_BIN=/absolute/path/to/go ./scripts/check.sh
GO_BIN=/absolute/path/to/go FNPACK_BIN=/absolute/path/to/fnpack ./scripts/build.sh
python3 scripts/package_source.py
```

`check.sh` 包含 Python 单元测试、JS 语法和交互回归、生命周期 shell 检查、Go vet 及 race 测试。最新改动增加了硬盘范围/公共范围/跨页/错盘详情和导出/离线历史/请求乱序/动态下拉选项的回归检查。

fnpack 不可用时，按 docs/BUILD.md 使用 `scripts/repack_fpk.py --base <已有未签名包>`。它已纳入源码，不依赖临时目录中的旧脚本。始终先交叉编译当前 Linux amd64 服务端，再打包。Git 不保存空 wizard 目录，备选打包脚本会在目录缺失时生成对应的空目录条目。不能将本地自动检查或重打包成功表述为实机安装、挂载、真实整理均已验证。

## 发布与交付约定

- 每次功能变更同步更新 manifest、Go appVersion、CHANGELOG 和 docs/RELEASE-vX.Y.Z.md；变更前端资源时更新对应 cache-busting 参数。
- 同步本地源码、版本化安装包和 GitHub 源码、Releases。安装包/源码 ZIP 只作为 Releases 附件，不提交源码目录。提供本地安装包链接。
- README 和本文件必须随源码 ZIP 分发；真实截图也要包含，避免解压后 README 图片失效。
- 同一份 FPK 用于本地与 Releases，发布后比对 SHA256。发布工具受限时先做好本地文件，再说明具体阻塞，不声称远端已经完成。
- 当前连接器没有直接创建 Release/上传附件的接口。使用一次性 Actions 从当前提交源码交叉编译，从既有 Releases 读取未签名 FPK 基线，在 runner 临时目录重打包，然后仅将产物上传到 Releases。Git 源码树及 Git blob 均不得存放 FPK、源码 ZIP 或其 Base64。成功后删除一次性 workflow。不要保留会在普通提交时自动发布的临时脚本。
- 永远不输出或提交凭证、真实 config.json、服务日志或未遮挡的私人硬件信息。

## 不能随意更改的行为

保持现有主题色；保存只暂存、应用才激活；自动恢复只使用已应用规则。挂载失败不强制/延迟卸载，不自动重启用户容器。整理不执行原始 Zone reset、格式化或文件删除；单次内核请求不能强杀，停止追加仍需等待检查点与核验。

内核补丁状态未知不能改成“已修复”。现有核验目录没有已认证 fnOS 构建；仅凭 uname 或版本号不能证明包含修复。

## 当前验证边界与后续检查

本次本地自动测试、交叉编译、包文件比对与发布检查应以执行结果为准；本文件不代替 CI 记录。尚需真实 fnOS 安装后逐项确认：选择盘 A/B 后只出现对应事件；公共服务不混入各盘；离线盘仍可查历史；快速切换无旧结果回跳；详情导出保持范围；切页再返回筛选正常。不要为验证日志功能启动真实磁盘整理，使用已有日志即可。

本地保留的 DEVELOPMENT.md / REVIEW.md 是早期审核记录，未放入公开源码包；有些版本和环境信息已经过时，当前实现、README、HANDOFF 与 CI 结果优先。

## 本次本地验证记录

2026-12-27 已运行完整 check.sh 并通过 Python、前端交互、JS/shell 语法、Go vet/race 检查。已交叉编译 Linux amd64 服务端，使用经过校验的未签名 HC620 FPK 基线重新生成容器。版本 1.0.13 安装包 SHA256：

```text
edf91cc32e13fd6666104f7de8ef315a7c9d412f8247357d84f44e5239d17417
```

此校验值对应本地安装包。CI 从源码重建后需核对 Releases 校验值；若跨环境产物不同，应明确说明，不能宣称字节一致。源码 ZIP 的校验值见 dist/SHA256SUMS.txt。交付时以 v1.0.13 Release 与远端 CI 的实际状态确认发布完成。真实 NAS 上的磁盘整理未在本次测试中执行。

服务日志的范围统一由顶部卡片控制：在线硬盘、全部日志、公共服务及离线硬盘历史。下方仅保留日志类型筛选，切换范围会重置分页并丢弃旧请求响应。主题色保持不变。
