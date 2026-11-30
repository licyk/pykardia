# kardia 跟进任务

Python 起点为 ce7385c（0.6.0）。全项目冻结的 Rust 参考是 scripts/parity.py 的 0ce472c，分析终点为 e27e963（0.12.1），之间有 168 个提交。测试样本 67f1604 覆盖旧协议，8bfda32 移植了 e113a80 的 v3 多路复用，ded1702 只移植了 119e85c 的 SDK 导出，3fabf62 跟进了 Wasmtime 51。保留现有 SDK 基础安装与 host/export extras 的分工。

每项用真实实现验收，完成后单独提交并推送 main。允许直接修改既有接口。跨仓库 CI 继续检出 kardia 默认分支。本文中的 SHA 用于复查历史差异。

| 进度 | 任务 | 差异与验收 |
|---|---|---|
| 完成 | Effect 生命周期 | 重复 dispose 共享完成和错误，保留同步清理语义，leak 移交所有权，覆盖清理未完成与清理失败。 |
| 完成 | 事件 | emit/bail 继续派发，按监听器所属 fiber 报错，serial/parallel 返回带归属的错误，提供 fiber_of 查询与可覆盖的报告钩子。 |
| 完成 | Core 恢复 | 在清理完成后按启动或运行故障选择 manual、retry、delays 或宿主回调；限制次数、退避、窗口、调度事件、查询和提前重试，释放时取消。 |
| 完成 | Loader 恢复 | 解析并应用 recovery，支持注册命名宿主回调和在线切换策略；验证失败条目隔离及切换 manual 后取消。 |
| 完成 | Guest 配置更新 | Python 宿主调用已有 reconfigure，支持异步拒绝后的重启；process、dylib、WASM 均验收保留状态与回退。 |
| 完成 | Guest 宿主动作 | 生命周期内注册同步及异步 HostAction，三种传输可调用；进程读取不阻塞，按调用隔离并释放取消的等待者，修正过期取消及 detached 语义。 |
| 完成 | WASM 与 guest 失败类型 | 公开字节/WAT 构造的 WasmGuest、fuel、epoch 超时、内存限制和 macOS trap 设置；区分 trap、燃料、内存、超时、进程退出/终止、线程失败和业务错误。同一份真实模块验证 host 返回 -1、host-native 立即抛出 OutOfMemory。两种后端并存优先原生；原生包损坏明确报错。 |
| 完成 | WASM 独立包与验证 | 基础主包保持 py3-none-any，源码构建无需 Cargo；host 与 host-native 分别安装完整宿主，后者无需 Python wasmtime；export 自行声明依赖。构建各平台独立 wheel，测试三种安装和现有 guest 文档。发布时先验证 PyPI 上可安装精确版本的原生包，再发布主包。 |
| 完成 | Timer、watcher、YAML | 修复 throttle 回调重入丢失尾调用句柄、拒绝不可监听的特殊文件、区分 YAML 前向别名与缺失锚点。 |
| 完成 | Fs 与 provider | URL 与目录基准、按作用域和前缀挂载、能力与错误、流和切片、条件/原子写、移动、删除、目录及符号链接；实现本地及内存 provider，共用上游 11 项一致性用例。 |
| 完成 | 服务键与配置路径 | 使用 std:fs、std:timer、std:hmr，保留插件名称及 loader 键；Resolver 接收条目所在组的 Context；移除旧 base_dir 链及 HMR base；include 持有 provider 至最终写回，CLI 从本地 provider 启动；验证嵌套配置、guest 和 HMR。 |
| 完成 | HTTP 客户端 | std:http 请求、响应和流、超时、代理与 noProxy、WebSocket、data:、增量事件流及随 owner 释放。 |
| 完成 | Server | std:server 路由及生命周期、HTTP 请求和响应、表单、内容协商、流、WebSocket、错误隔离；真实套接字验收。 |
| 完成 | Server 扩展 | ACL、Echo、Static 与 Proxy，覆盖主机策略、静态 MIME/目录/范围、前缀和请求头映射、WebSocket 转发与卸载。 |
| 完成 | Bridge | v1 双向会话协议、生命周期服务、身份和 owner、定向事件、调用上限、端点及会话超时、断开和重连；与上游客户端对照。 |
| 完成 | 集成与互操作 | facade、catalog、CLI、配置与用户示例；真实 Rust guest → Python 宿主及 Python process/dylib/WASM → 浮动 Rust 宿主；保留协议旧样本。 |
| 待办 | MIME 对照 | 使用上游固定扩展名表和容器内容探测，逐一对照 file-type 真实无扩展名样本，验证分块及响应内容。 |
| 待办 | 验收、文档和发布 | 跑仓库全量静态和行为检查以及跨平台、打包、互操作 CI；全部通过后将用法、迁移与行为更新到现有文档，删除此文件；按现有版本文件及发布工作流发布新版并核对 PyPI。 |
