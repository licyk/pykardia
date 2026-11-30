# 文件系统、网络、Bridge、计时器与日志

[文档首页](README.md)

## 计时器

先安装 `TimerPlugin`，再通过 `TimerExt(ctx.get(Timer))` 或 `ctx.timer()` 使用计时器。
时间参数使用 `datetime.timedelta`：

```python
import asyncio
from datetime import timedelta

from pykardia import Context
from pykardia.timer import TimerPlugin


async def main() -> None:
    """Run a timeout and a tick reader, then release all timer resources."""
    root = Context()
    try:
        await root.plugin(TimerPlugin, None).settled()
        timer = root.timer()
        timer.timeout(timedelta(milliseconds=10), lambda: print("timeout"))
        await timer.sleep(timedelta(milliseconds=30))
        with timer.ticks(timedelta(milliseconds=10)) as ticks:
            await ticks.tick()
            print("tick")
    finally:
        await root.fiber().dispose()


asyncio.run(main())
```

| 方法 | 行为 |
|---|---|
| `timeout(delay, callback)` | 延迟执行一次，返回可释放的 effect handle |
| `sleep(delay)` | 等待一段时间；所属实例释放时抛出 `Disposed` |
| `interval(delay, callback)` | 周期调用；第一次在完整周期后执行 |
| `ticks(delay)` | 返回可逐次等待的 Ticks；用 `close()` 或 with 结束 |
| `debounce(delay, callback)` | 返回 Scheduled；多次 `.call(value)` 只保留最后一次等待 |
| `throttle(delay, trailing, callback)` | 限制调用频率；trailing 决定是否执行窗口末尾调用 |

回调是同步函数，避免在其中阻塞事件循环。interval 和 ticks 的周期必须大于零。
在插件中使用 timer 时应声明对 Timer 的依赖；生成的资源属于访问服务的调用者实例，
调用者卸载时会自动取消，不会一直存活到 TimerPlugin 自身退出。

## 文件监听

`FsExt` 可以监听文件或递归目录。下面的程序等待真实文件变化后退出：

```python
import asyncio
import tempfile
from pathlib import Path

from pykardia import Context
from pykardia.fs import Fs, FsConfig, FsExt, FsPlugin, WatchOptions


async def main() -> None:
    """Watch a temporary file and release the native watcher before deleting it."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "message.txt"
        path.write_text("before", encoding="utf-8")
        root = Context()
        try:
            await root.plugin(FsPlugin, FsConfig()).settled()
            watcher = FsExt(root.get(Fs)).watch(directory, WatchOptions(filter=["*.txt"]))
            ready, changed = asyncio.Event(), asyncio.Event()
            watcher.on_ready(ready.set)
            watcher.on_change(lambda _: changed.set())
            await asyncio.wait_for(ready.wait(), 5)
            path.write_text("after", encoding="utf-8")
            await asyncio.wait_for(changed.wait(), 5)
            print("file changed")
        finally:
            await root.fiber().dispose()


asyncio.run(main())
```

过滤器按顺序应用，最后匹配的规则决定是否包含；`!` 表示排除，例如
`["**/*.py", "!**/__pycache__/**"]`。文件变更回调接收绝对 Path。
`on_ready` 在注册后异步通知，`on_error` 接收原生监听异常。

监听覆盖创建和修改，不承诺将每种删除事件都报告为 change，也不保证操作系统通知的
数量。需要安静窗口合并变更时可使用 [HMR](hot-reload.md) 的 debounce。
可以 `await watcher.dispose()` 提前停止；否则随所属实例清理。

## 自定义事件

事件按类型分发，监听器也会随其所属 Context 清理：

```python
import asyncio
from dataclasses import dataclass

from pykardia import Context, Event


@dataclass
class Changed(Event[None]):
    """Carry one application update."""

    text: str


async def main() -> None:
    """Publish an event through a listener owned by the root context."""
    root = Context()
    try:
        root.on(Changed, lambda event: print(event.text))
        root.emit(Changed("updated"))
    finally:
        await root.fiber().dispose()


asyncio.run(main())
```

`on` 注册同步监听器，`once` 只接收一次，`on_async` 注册异步监听器。
`emit` 派发并启动异步监听工作；需要等待所有监听器结束时用 `await ctx.parallel(event)`。
需要首个有效返回值时使用 `bail`（同步）或 `serial`（顺序等待）。
可订阅 `StatusChanged`、`ServiceChanged`、`ConfigCommitted` 等框架事件。

## 日志

插件内使用 `ctx.logger().info(text)`，也可调用 `error`、`warn`、`debug`。
库模式下可通过 `root.add_exporter(ConsoleExporter(ConsoleConfig()))` 显示控制台日志，
这两个类型从 `pykardia.logger_console` 导入。CLI 默认已有 console exporter。

`logger-console` 插件用于为应用配置额外的 exporter。常用配置：

| 字段 | 含义 |
|---|---|
| `colors` | false 关闭颜色，true 开启；也接受颜色能力数值 |
| `levels` | 日志名称到级别的映射：0 error、1 warn、2 info、3 debug |
| `showTime` | 时间模板，默认 `yyyy-MM-dd hh:mm:ss ` |
| `showDiff` | 是否显示日志时间差，默认 false |
| `maxLength` | 消息长度上限，默认 10240 |
| `label` | 标签的 width、margin、align（left/right） |

`ctx.log_buffer()` 返回保留的日志记录，适合诊断加载失败；
`ctx.set_log_buffer_size(size)` 设置缓冲大小。

## 文件系统与挂载点

`FsPlugin` 提供 `std:fs`，`LocalFsPlugin` 挂载本地文件，`MemoryFsPlugin` 可在 `mem:` 下提供内存文件。使用服务的插件声明对 `Fs.NAME` 的依赖。通过 `FsExt(ctx.get(Fs)).file(path)` 获取文件引用，可按需读取文本、字节或流。相对路径使用作用域的 `baseUrl` 解析。读取带版本的文件后，写回可传入 `WriteOptions(if_match=version, atomic=True)` 检测冲突并原子替换。provider 的能力通过 `capabilities()` 查询。

## HTTP 与 WebSocket

`HttpPlugin` 提供 `std:http`。用 `await HttpExt(ctx.get(Http)).request(url, config)` 发起请求，用 `ws(url)` 打开 WebSocket。支持流式响应、代理和 `noProxy`、重定向、压缩编码与服务器推送事件。通过当前插件的 Context 获取服务，插件卸载时会清理仍在进行的请求和连接。

`ServerPlugin` 提供 `std:server`。通过 `ServerExt(ctx.get(Server))` 注册 HTTP 路由、中间件或 WebSocket 处理器。每个注册随调用者释放。内置 ACL 按策略限制请求，Static 通过文件系统 provider 提供目录与范围读取，Proxy 转发 HTTP 和 WebSocket。Echo 示例可直接运行。

```sh
pykardia examples/echo.yml
# 在另一个终端运行
curl --data 'hello' http://127.0.0.1:8765/echo
```

静态响应按文件内容探测 MIME，识别不到时使用与 kardia 相同的固定扩展名表。探测使用独立的 provider 流，原始响应可继续按块发送。对照测试使用上游 `server:prepare` 准备的样本。在 pykardia 仓库设置 `PYKARDIA_MIME_REFERENCE` 为该 kardia checkout 的路径，然后执行 `python -m unittest tests.server.test_mime_reference`，即可逐文件比较两个真实服务器的状态码、类型和响应体。

## Bridge 会话

应用创建 `hub = Bridge(BridgeOptions(timeout=5, max_in_flight=8))`，安装 `hub.plugin()`。传输层把解码后的 v1 请求交给 `await hub.handle(request, outbox)`。打开会话时传入同步的 `outbox(message) -> bool`，用返回值表示连接是否仍有效。`handle_with(request, client, owner, outbox)` 可用宿主确定的身份和 owner 打开会话。同一 client 重连会替换旧会话。

插件用 `BridgeExt(ctx.get(Bridge)).expose(name, endpoint)` 暴露值或方法。客户端提供的服务可经 `ctx.live_as(name, RemoteService)` 查询，再通过 `await service.arc().call(method, args)` 调用。断连会撤回服务并结束待处理调用。向部分会话发送事件可用 `hub.emit_scoped(name, payload, lambda session: session.owner == owner)`。
