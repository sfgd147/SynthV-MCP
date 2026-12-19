# SynthV MCP

用本机的 MCP 客户端读写 Synthesizer V Studio 2 Pro 工程。可以从空工程开始写词、排音符、画参数曲线，也能把一次改动存成独立版本，回到编辑器合成并检查 WAV。

**4.0.0** · 43 个工具 · 本地 stdio · Windows 实时控制 · 离线 SVP 和 WAV 工具

[English](README.en.md) · [工具与单位](docs/TOOLS.md) · [设计取舍与实测](docs/EVALUATION.md) · [排障](docs/TROUBLESHOOTING.md) · [迁移记录](CHANGELOG.md)

这是独立的社区项目。实时功能需要自行安装 Synthesizer V Studio 2 Pro，演唱还需要可用的歌声数据库。包内不含编辑器、声库、歌曲或第三方音频。

## 快速开始

推荐使用 Windows x64 和 CPython 3.13。把仓库解压到可写目录，在该目录打开 PowerShell。编辑器可以安装在其他盘。安装器使用项目内的 `.venv` 和当前用户的脚本目录。

```powershell
py -3.13 -I -B -X utf8 bootstrap.py setup --locked
py -3.13 -I -B -X utf8 bootstrap.py doctor
```

安装完成后，保存手头工作并重启 SynthV。打开一个已经保存的 `.svp`，确认脚本栏里出现 **SynthV MCP 4**。旧版 `SynthV MCP` 可以同时存在。只把原始 Lua 模板复制到脚本目录会缺少本机通信路径，请使用安装器。

```powershell
$sv = ".\.venv\Scripts\python.exe"
& $sv -I -B -X utf8 client.py list
& $sv -I -B -X utf8 client.py studio_status
```

只有一个窗口时可直接连接。多个窗口时请跳到下一段，用从 `studio_status` 读到的目标 PID 连接。

```powershell
& $sv -I -B -X utf8 client.py connect_editor
```

多窗口用法如下。PowerShell 用 `ConvertTo-Json` 生成请求体。Windows PowerShell 5.1 对带引号的命令行参数处理不同，推荐在 PowerShell 7 中运行，或使用下方的标准输入方式。

```powershell
$targetPid = [int](Read-Host "SynthV PID")
$body = @{pid=$targetPid} | ConvertTo-Json -Compress
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$body | & $sv -I -B -X utf8 client.py connect_editor -
$body | & $sv -I -B -X utf8 client.py status -
```

核对返回的 `filename`、`project` 和 `active_group`。很多工程第 1 组为空，实际音符在第 2 组。`nonempty_vocal_groups` 会列出非空的歌唱组和引用数。

## 接入 MCP 客户端

配置生成器只打印结果，不修改任何客户端文件。TOML 适用于使用 `[mcp_servers.synthv]` 的客户端，JSON 适用于使用 `mcpServers` 的客户端。

```powershell
py -3.13 -I -B -X utf8 bootstrap.py config --format toml
py -3.13 -I -B -X utf8 bootstrap.py config --format json
```

把所需段落合并到客户端配置，重新加载客户端。使用输出里的绝对路径，不要把本机配置提交到仓库。如果 `synthv` 已被旧版占用，可以将新版服务器名称改为 `synthv4`。

可先给客户端这条指令。

> 列出所有 SynthV 窗口，核对我要操作的文件名。只读取目标主唱组的前 8 个音符、发音和计算音高。告诉我组 UUID 是否共享，暂时不修改工程。

## 没有编辑器也能测试

Python 3.11 及以上可以试用离线工具。离线模式跳过面板安装，首次安装依赖仍需包源。示例要求一个不存在的目标目录，每次都会创建新文件。

```powershell
py -3.13 -I -B -X utf8 bootstrap.py setup --offline
py -3.13 -I -B -X utf8 bootstrap.py doctor --offline
$sv = ".\.venv\Scripts\python.exe"
& $sv -I -B -X utf8 examples/demo.py ".\build\first-demo"
```

示例写入六个日语音符，为最后一字留出半拍，生成 A、B 两版和一个只含三个音符的短工程。它会调用真实 stdio 服务，检查两版的音符和曲线差异。要测试合成，可另外指定已安装的歌手名称与数值版本。该选项会启动独立编辑器、导出 WAV 并保留测试窗口。

```powershell
& $sv -I -B -X utf8 client.py list_voices
& $sv -I -B -X utf8 examples/demo.py ".\build\live-demo" --live --singer "Kasane Teto AI 2" --version 205
```

歌手和版本只作命令示例。若本机无法识别歌手，见[本地声库映射](docs/TROUBLESHOOTING.md#声库名称为空)。不指定 `--live` 或歌手时，离线示例无需任何声库。

## 一次可靠的编辑

1. 用 `studio_status` 选择进程，用 `connect_editor` 连接或用 `open_project` 打开已保存工程。核对完整路径和最新令牌。
2. 用 `notes`、`curve` 和 `computed_pitch` 读回。写入时携带工程令牌和组 UUID，能提供旧值时也带上 `expected_*`。
3. 需要多轨一起改时，先保存。用 `inspect_project` 取得 SHA-256，用 `inspect_group` 核对原始索引，再用 `edit_project_copy` 预检并提交新副本。保留原件即可回退。
4. 导出前核对工程和目标目录。`save_project` 会先备份旧文件，`render_audio` 遇到已使用的 WAV 前缀会拒绝覆盖。超时先用 `render_status` 检查文件。
5. 试听用 `create_preview` 制作单组短工程，或从完整导出里用 `extract_audio` 精确裁切。`compare_projects` 比较音乐内容，`make_ab_audio` 拼接等长试听片段。

## 安装和使用边界

- 常规安装可去掉 `--locked`。锁文件针对 Windows x64 CPython 3.13 的 31 个具体 wheel。可先在相同平台准备本地包目录，再用 `setup --locked --wheelhouse <目录>` 断网安装。详见[安装与排障](docs/TROUBLESHOOTING.md)。
- 实时控制依赖可交互 Windows 桌面和编辑器提供的控件。实测版本为中文界面 2.3.1。部分英文控件名已适配，其他版本和语言仍需实测。
- 多窗口下禁止猜测目标。重连、切换工程或主组身份发生变化后，用 `status` 重新取得令牌。`stop` 断开面板，`transport` 的 `stop` 动作仅停止播放。
- 有些 MCP 宿主退出时会终止子进程。服务器会拒绝在无法确认安全的受管进程中直接启动编辑器。可先自行打开工程，或用随附的桌面 CLI 发起 `open_project`。请勿对超时的写请求自动重试。
- `newUndoRecord` 用于组织编辑器的撤销记录。跨步骤的全量校验和一次写出在保存副本流程中提供。短工程试听只包含一个歌唱组，边界发音与整曲合成可能有差异。
- 只连接可信的本地客户端。它能在当前账户权限内读取工程内容、编辑打开的项目、创建新文件和触发保存。参见[安全说明](SECURITY.md)。

## 卸载与开发

先断开新版面板，保存工作并关闭相关测试窗口。执行 `py -3.13 bootstrap.py remove-panel`，再从自己的客户端配置中移除对应条目。脚本只会移除与当前安装完全一致的 v4 面板，保留本地备份和其他版本。

[开发及测试](CONTRIBUTING.md) · [发布清单](docs/RELEASE.md) · [技术评估](docs/EVALUATION.md)

## 许可证

本项目采用 [MIT 许可证](LICENSE)。该许可适用于本仓库的代码和文档。Synthesizer V 编辑器、歌声数据库和第三方音频各自遵循其原有许可。
