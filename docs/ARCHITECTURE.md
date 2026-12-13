# 架构

- `app/server/`：Go 管理员网关、持久化挂载规则、磁盘识别、事务式改名/映射、活动记录、占用诊断、磁盘模块反向代理。
- `app/www/`：原生 JS/CSS 主窗口、挂载页面、底部关于、统一模块标签；完整 MIT 和第三方下载文本位于 licenses 子目录。
- `app/diskserver/`：Python HM-SMR 服务，Zone/F2FS 读取、地图聚合、任务队列、GC/checkpoint/核验、SQLite 查询日志、排序设置与内核构建证据。
- `app/diskwww/`：同源内嵌整理界面，保留单区/批量/整盘流程；父页面管理导航，子页面管理磁盘、地图、历史和日志。
- `cmd/`：fnOS 生命周期。先启动私有整理服务，再启动统一网关；停止时先等待整理完成本轮检查点和核验，不强杀 GC。
- `tests/`：前端与 Python；Go 测试随 Go 包放置。

入口：`/app/hc620bind/` → fnOS 网关 → `app.sock` → Go；`/disk/` 经同样鉴权后代理到 `disk.sock`。后者为 root-only socket，不对外监听 TCP。

挂载规则位于 `$TRIM_PKGETC/config.json`；整理配置/历史/SQLite/任务状态和排序位于 `$TRIM_PKGVAR/disk/`。`disk-operation.lock` 串行化挂载更改和地图/GC；显示顺序写入原子 JSON，不需要点击应用。

后台定期恢复的是已应用规则。UI 上“保存配置”只暂存，自动启动不会激活未应用的修改。活动记录和导出的长期日志用途不同；不要据此认为内存活动列表是永久审计库。
