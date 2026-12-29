# Ethan AI 工作台

Windows 本地运行的团队调度工具。用任务板分配工作，区分领取、确认执行、提交成果和人工验收。当前为 0.23 Beta11 源码预览，未签名，未经过外部独立安全审查。

## 在独立工作区试用

在 Windows x64 上准备 Python 3.12 或 3.14 和 Edge 或 Chrome。应用只使用 Python 标准库与本地 HTML、CSS、JavaScript，无需安装模型 SDK。请从仓库根目录在 PowerShell 运行以下命令。

~~~powershell
$demo = Join-Path $env:TEMP ("workbench-" + [guid]::NewGuid())
python server.py --data "$demo" --port 0
~~~

每次执行第一行都会生成新的工作区路径。需要保留数据时请另选专用目录，重启时沿用同一目录。省略 --data 将使用默认工作区，可能打开已有数据。服务仅监听 127.0.0.1。通过「接入与数据」退出，关闭窗口未必会停止服务。

1. 新建任务，选择「人工执行与记录」。调度后点击人工开始，提交可检查的成果，再确认验收。
2. 批量体验可复制 [合成示例](examples/tasks.csv) 全文到「接入与数据 → 导入任务板 CSV」。预览后确认，导入项进入草稿。没有匹配成员时需先分配。
3. 自动接单需单独运行兼容的本机客户端。为每位成员签发独立令牌。下载 MCP 模板，使用本机 Python 和 mcp_bridge.py 的绝对路径，在客户端私密配置中提供 EAW_ORIGIN 和 EAW_AGENT_TOKEN。服务使用随机端口时每次启动要核对地址。不要把配置提交到 Git。

## 调度与信任边界

- 自动任务先领取，再 ACK 确认，执行中按 60 秒间隔续租，最后提交成果或报告阻塞。120 秒租约过期或服务重启后，未确认结果需人工核实。停止本地租约无法终止外部进程。
- 普通心跳只证明接单端在线。工作台内审批不能代替第三方平台授权。可选 model_adapter.py 逐次授权后会向指定提供方发送普通任务标题和正文，可能产生费用。默认启动不会调用它。
- 限单用户可信本机环境。不要公开转发端口。启动链接含临时管理员凭据，日志、导出和备份可能含敏感内容。请勿上传数据库、配置、令牌或真实任务。
- 源码仓库不附带运行时或安装包。Python、浏览器和测试工具单独获取，适用各自许可。

## Beta11 备份与恢复

备份通过完整性检查后才会生成正式的 .sqlite3 文件。恢复先在内存中撤销旧成员令牌、冻结待审批和排队或执行中的任务，再校验并写入新的工作区。恢复期间请预留至少能容纳整份数据库的可用内存，并仅使用自己可信的本地备份。

从「接入与数据 → 本地数据库备份」取得文件路径。退出工作台后，在 PowerShell 中把下方示例路径替换为备份路径和一个尚不存在的目录。等恢复成功后再启动，核实外部执行状态后按需重新派单和签发令牌。

~~~powershell
python restore_backup.py ".\sample.sqlite3" ".\Recovered"
if ($LASTEXITCODE -eq 0) { python server.py --data ".\Recovered" --port 0 }
~~~

## 已验证范围

| 项目 | 状态 |
|---|---|
| Windows 本地任务与权限 | 隔离测试覆盖审批、成员隔离、并发、崩溃恢复与备份 |
| Edge | 无头浏览器验证导航、人工任务闭环和导出 |
| MCP stdio 与文本适配器 | 本机协议和合成服务测试，包含失败处理 |
| 外部 AI 客户端、付费模型 | 本版未验证真实接入，不承诺特定供应商兼容性 |
| macOS、Linux、多人远程部署 | 未验收 |

## 复测

~~~powershell
$env:PYTHONUTF8 = "1"
python -m unittest discover
python acceptance.py
node test_ui.cjs
python browser_check.py
~~~

前两项只需 Python。第三项需 Node.js 和 PATH 中的 python，使用简化 DOM 联测本地 HTTP。最后一项另需 Python Playwright 和 Edge，使用临时浏览器上下文。测试仅使用合成数据。
