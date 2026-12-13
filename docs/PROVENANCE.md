# 来源核对记录

核对日期：2026-12-13。

## 挂载模块

早期本地 0.7.1 备份中的 `app/server/main.go` 与 `ixuan789/fnos-automount` 公开源码对照存在连续相同代码。核对时可匹配的一段网关/鉴权代码有 57 行，另一段基础工具代码有 49 行；这些数字用于证明直接复用，不作为全量版权边界判断。现已迭代改写，不能把整份当前主程序都称为未修改的上游文件。

上游仓库：https://github.com/ixuan789/fnos-automount

- 上游主程序文件 blob：`cb93788a738f894646c78526888cfdc9e1ba297b`。
- 上游 MIT 文件 blob：`e25701bd4621c938a472aaede4d8dc4f0d3dceb3`。
- 两者是核对时的文件 blob SHA，不是初始复用时的 commit；原始导入 commit 未留存，不推测或编造。
- 根 LICENSE 与上游许可原文一致，保留 `Copyright (c) 2026 Moeta Chen`。

## HM-SMR 模块

来自同一开发工作区独立应用 HM-SMR 助手 1.1.7。整合时 `model.py`、`kernel_safety.py`、`verified-kernels.json` 保持字节一致，其余服务与前端在完整移植后调整了路由、布局、共享操作锁、排序和旧应用检测。

原有功能：物理 Zone 报告、F2FS 主数据区映射与非原子空间估算、GC 状态、刷新任务、单区/批量/整盘整理、checkpoint、任务持久化、停止追加、结果核验、历史记录与查询日志。

`integration.py`、`disk_proxy.go` 与跨模块导航为整合版新增。详细文件 SHA-256 见 [provenance.json](provenance.json)，其中历史来源文件哈希用于后续追溯，不是导入整个旧发布包的授权替代品。

## 未包含内容

源码包不包含早期 FPK、旧备份 ZIP、个人路径与真实硬盘序列号示例、运行配置、SQLite 库、日志、编译产物、上游宣传截图、独立应用旧窗口 SDK、Node/Python/Go 工具链或 fnpack。

## 发布许可

保留 MIT 原许可及上游版权。在根 THIRD_PARTY_NOTICES 中明确二次开发关系；随 FPK 的关于页提供 MIT 正文和声明下载。Go 及其 vendored 包许可位于 licenses/ 并同时放入 FPK，不将所有系统依赖笼统标为 MIT。
