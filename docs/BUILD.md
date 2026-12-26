# 构建和发布

## 环境

在 macOS（包括 Apple Silicon）或 Linux 上构建，产物为 Linux x86_64。需要 Go 1.24.13、Python 3.8+、Node.js 18+（推荐 22）和飞牛官方 fnpack。无第三方 npm / pip 包。

从飞牛官方文档获取 fnpack，不从本仓库下载未核实的工具副本：
https://developer.fnnas.com/docs/cli/fnpack/

## 验证

```bash
./scripts/check.sh
```

检查包括 Python 单元测试、前端 Node 回归和语法、生命周期 shell 语法、Go vet 与 race 测试。macOS 测试不代表已在 fnOS 内核上完成真实挂载和整理。

## 打包

```bash
GO_BIN=/absolute/path/to/go FNPACK_BIN=/absolute/path/to/fnpack ./scripts/build.sh
```

工具已经在 PATH 时可直接执行 `./scripts/build.sh`。脚本会同步第三方声明和许可到关于页下载目录，交叉编译 `linux/amd64`，再调用 fnpack。产物：`hc620bind.fpk`。

优先使用构建脚本：它通过临时目录打包，保留源码根目录 LICENSE，但不将该文件放到 FPK 根目录，避免触发 fnOS 的安装许可确认页。完整许可和第三方声明随应用放在 `www/licenses/`，打包后自动逐一校验。直接运行 `fnpack build -d .` 会重新带入根目录 LICENSE。

现有 FPK 是未签名包。fnpack 1.3.3 在未配置开发者证书的环境会拒绝构建，不能将这种情况当作已经成功打包；也不能绕过 macOS 的安全拦截。升级 Go 时重新检查依赖图与许可证。

### fnpack 不可用时的显式备选

仅适用于已有、校验完整的未签名 HC620 Helper FPK。它使用相同的传统 FPK 容器结构，从当前源码重新生成，不是官方 fnpack 签名流程。不能用于签名包或其他应用；原包先备份。

```bash
# 在项目根目录执行，GO_BIN 指向可用的 Go 1.24.13。
python3 scripts/sync_notices.py
GO_BIN=/absolute/path/to/go ./scripts/check.sh
(cd app/server && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 /absolute/path/to/go build -buildvcs=false -trimpath -ldflags '-s -w' -o bin/automount-server .)
python3 scripts/repack_fpk.py --base hc620bind.fpk
python3 scripts/package_source.py
```

备选脚本校验基线包、Linux amd64 二进制、应用内许可证及容器校验值，并原子替换本地 `hc620bind.fpk`。发布前仍应在真实 fnOS 上检查安装/升级；本地测试不代表已经完成实机验证。

## 准备 GitHub 材料

```bash
python3 scripts/package_source.py
```

生成 `dist/HC620-Helper-<版本>-source.zip`、版本化 FPK 副本、SHA256SUMS.txt 与 Release 说明。必须先成功构建 FPK；脚本只整理本地文件，不创建仓库、推送或发布 Release。

源码 ZIP 使用明确白名单，不包含编译产物、旧 FPK、真实配置/日志、个人路径资料或上游宣传截图。ZIP 解压后的顶层目录是可直接放入仓库的项目根目录，不是需要安装到 NAS 的文件。

## 安装与回退

保持 `appname=hc620bind`，从旧版升级时保留配置。需要回退时先保留应用数据和备份，再使用对应旧包；不要假定未来版本数据结构可被更早版本识别。独立 HM-SMR 旧数据不自动迁移。
