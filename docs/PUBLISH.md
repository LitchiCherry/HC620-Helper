# 发布到 GitHub

仓库：https://github.com/LitchiCherry/HC620-Helper

源码与版本化 FPK 发布到本仓库；安装包在 releases/ 目录，可从 README 下载。上传前检查 README、THIRD_PARTY_NOTICES、LICENSE 和 SECURITY。

## 导入源码

解压源码 ZIP，进入解压后的 `HC620-Helper-<版本>` 目录。使用 git 可保留脚本的可执行权限；不要把整个 ZIP 当作仓库唯一内容。

```bash
git init
git branch -M main
git remote add origin https://github.com/LitchiCherry/HC620-Helper.git
git add .
git commit -m "Release HC620 Helper 1.0.6"
git push -u origin main
```

以上命令是发布操作示例，需要由维护者在准备发布时执行。若仓库已有提交，先拉取并整合现有内容，不要强推覆盖。

## Release

- 建议标签：`v1.0.6`。
- 标题：`HC620 Helper 1.0.6`。
- 正文：`dist/RELEASE_NOTES.md`。
- 附件：版本化 FPK、`HC620-Helper-1.0.6-source.zip` 和 `SHA256SUMS.txt`。
- 当前仓库 releases/ 中保留 FPK；GitHub 自动生成的源码归档也会包含已提交的安装包。维护者还可以单独建立 Release 并上传附件。
- 当前 CI 只做无真实磁盘写入的自动化检查；它不下载 fnpack、不自动发布，也不证明实际 fnOS 挂载/整理已验证。首次推送后的远程 CI 尚需观察结果。

发布后检查关于页链接可访问，确认 README 的来源和许可链接有效，再通知使用者。
