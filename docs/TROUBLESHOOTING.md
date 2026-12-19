# 安装、迁移与排障

## 三层检查

```powershell
py -3.13 -I -B -X utf8 bootstrap.py doctor --offline
py -3.13 -I -B -X utf8 bootstrap.py doctor
py -3.13 -I -B -X utf8 bootstrap.py doctor --probe
```

第一条实际启动 stdio 服务并检查协议、服务版本和工具数量。第二条还验证 Windows 依赖、EXE、通信目录及面板文件。第三条只读探测交互桌面，不会自动连接或打开工程。`running=false` 表示当前没有窗口。`panel_connected=null` 通常意味着未看到面板、窗口已最小化或尚未选定实例。它们都不能用来判断一次写操作是否成功。

用自己创建的环境时，在该环境里执行 `python bootstrap.py doctor --current-python` 和 `python bootstrap.py config --current-python`。用 `python bootstrap.py install-panel` 安装当前版本的面板。驱动、设置文件、编辑器和客户端应属于相同 Windows 用户。

## 常用目录与配置

| 项目 | 默认值 | 可选设置 |
|---|---|---|
| 编辑器 | 按产品名查询 Windows 卸载注册表和标准安装目录 | `SYNTHV_EXE` 指向完整 `synthv-studio.exe` 路径 |
| 脚本 | `%APPDATA%\Dreamtonics\Synthesizer V Studio 2\scripts\SynthV-MCP-4.lua` | 使用当前用户的 `APPDATA` |
| 数据 | `%LOCALAPPDATA%\Dreamtonics\SynthV-MCP` | `SYNTHV_MCP_HOME`，必须是当前账户的可信本机目录 |
| 通信和备份 | 数据目录下的 `runtime-v4` 和 `backups-v4` | 备份以原始 SVP 的 SHA-256 命名。只备份工程文件，不复制外部伴奏 |
| 模型目录 | `%APPDATA%\Dreamtonics\Synthesizer V Studio 2\databases` | `SYNTHV_DB_ROOT` |

可在安装和生成客户端配置前设置覆盖值。举例使用一台把应用安装在其他盘的电脑，路径需要按实际环境修改。

```powershell
$env:SYNTHV_EXE = "E:\Apps\Synthesizer V Studio 2 Pro\synthv-studio.exe"
$env:SYNTHV_MCP_HOME = Join-Path $env:LOCALAPPDATA "VoiceBridge"
py -3.13 bootstrap.py setup --locked
py -3.13 bootstrap.py config --format json
```

`config` 会带上已设置的 `SYNTHV_` 变量。变更数据目录前，先用原设置执行 `remove-panel`。然后设定新值，重新安装面板并更新配置。保留旧目录中的备份。安装器支持 UTF-8 与系统代码页的路径候选，连接时会校验标记文件。若两种编码都不可用，可把 `SYNTHV_MCP_HOME` 指向本人可独占访问的 ASCII 路径。

## 无网络环境

在联网的同平台 Windows x64 机器上准备 CPython 3.13 的 wheel。请使用全新目录并单独传递依赖，公开源码包不含它们。

```powershell
py -3.13 -m pip download --only-binary=:all: --require-hashes -r requirements.lock.txt -d .\wheelhouse
```

在目标机从本机目录安装。只需要离线工具时再加 `--offline`。

```powershell
py -3.13 bootstrap.py setup --locked --wheelhouse .\wheelhouse
```

如果移动整个仓库，建议重新创建 `.venv` 并重新生成 MCP 配置。虚拟环境不是跨目录的分发格式。其他平台可用 `python3 bootstrap.py setup --offline` 和 `.venv/bin/python -I -B -X utf8 examples/demo.py ./build/demo` 试用文件功能。

## 从 3.0 迁移

1. 保留现有工程、脚本、旧客户端配置和备份。把新版解压到独立目录，在新目录运行 `setup`。
2. 重启已保存工作的编辑器，检查 `SynthV MCP 4`。连接时只用新标题下的按钮。旧版的 `owner.txt` 和全局 `request.txt` 不参与新协议。
3. 将新生成的配置合并进客户端。核对服务版本与工具列表。不要沿用旧版会话令牌。`stop` 现在也要求 `project`。
4. 旧版的本地声库目录映射不随包分发。按需要设置 `voices.json`。
5. 回到旧版时，断开新版面板，再移除新版客户端条目。`remove-panel` 只移除完全匹配的 v4 文件。若文件内容不同，先检查、备份并手工移开旧文件，避免覆盖本地改动。

## 声库名称为空

`list_voices` 返回包含实际模型文件的目录 ID 及数值版本。目录名没有足够信息证明歌手身份，在线目录元数据也无法证明已激活。用 `list_voices(project_path=...)` 可另外查看工程引用。确认本机 ID、名称和原生语言后，可以在数据目录新建 UTF-8 文件 `voices.json`。

```json
{
  "replace-with-confirmed-folder-id": {
    "name": "Exact installed voice name",
    "language": "japanese"
  }
}
```

语言码可用 `japanese`、`mandarin`、`english`、`cantonese`、`spanish`、`korean`。同一个名称只映射一次。配置损坏时 `mapping_warning` 会说明问题。保留这个文件在本机。如果只有目录元数据，可以显式提供歌手和数值版本生成工程，随后必须在编辑器核实实际可用性。

## 错误与恢复

| 代码或现象 | 处理方式 |
|---|---|
| `INSTALLATION` | 检查是否有多套安装或错误覆盖值。错误的显式路径不会触发其他安装 |
| `DESKTOP_UNAVAILABLE`、`WINDOW_ACCESS` | 从和编辑器同一个交互桌面、相同权限级别运行。文件工具可继续使用 |
| `EDITOR_OFFLINE`、`PID_GONE` | 重新执行 `studio_status`。旧令牌不会跨进程生效 |
| `AMBIGUOUS_EDITOR`、`WRONG_INSTANCE` | 按标题核对 PID。不要把 A 的 `project` 与 B 的 `pid` 一起发送 |
| `PANEL_MISSING`、`PANEL_OFFLINE`、`CONNECT_PENDING` | 运行 `doctor`，在脚本栏展开 v4，检查可见状态与运行目录，必要时让目标窗口处于前台，然后对该 PID 使用 `connect_editor` |
| `LAUNCH_FROM_CLIENT` | 受管宿主可能关闭子进程。先在桌面打开工程，或从本机终端执行随附 CLI 的 `open_project` |
| `EDITOR_DIALOG`、`OPEN_PENDING`、`PATH_MISMATCH` | 检查自动恢复、文件提示和同名异路径。框架不会确认恢复、覆盖或放弃修改。检查已有 PID，避免再次启动 |
| `STALE_TOKEN` | 重新读取 `status`、核对完整路径与组身份，再重读相邻音符 |
| `BUSY` | 另一个请求正在操作同一通道、窗口或 UI。尚未发出本次请求时可稍后重试 |
| `NO_REPLY`、`BAD_REPLY`、`DEADLINE`、`TIMEOUT` | 结果可能未知。先查实时状态、保存哈希或 `render_status`。明确没有生效后，使用新的保护字段决定是否重试 |
| `render_status` 返回 `pending` 或 `ambiguous` | 先等当前导出完成，检查数量、格式及同名前缀。无法确认来源时用新的输出目录和前缀 |
| `computed_pitch.ready=false` | 等待引擎计算，核对歌手、歌词和组。读取请求可稍后重试。不要用全零数组替代计算结果 |

`may_have_applied=true` 表示已有可能发生外部操作。MCP 输入结构错误有时由 SDK 直接返回，只提供文本错误。若客户端连接本身已断开，也按结果未知处理。

## 恢复工程

`save_project` 的返回值包含 `backup` 和保存后的 `sha256`。备份只对应保存前的磁盘内容，未保存内容需要在编辑器中处理。需要恢复时先将备份复制为原工程目录下的**新文件名**，再用 `inspect_project` 核对哈希与伴奏引用。直接从备份目录打开可能导致相对音频路径失效。没有确认之前，保留原文件和所有副本。
