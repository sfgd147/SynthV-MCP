# 工具速查

`client.py list` 列出名称。每个工具的参数、必填项和范围通过 MCP 的 `tools/list` 提供，未声明字段会被拒绝。下文按工作顺序列出全部 43 个工具。

## 定位与单位

- 轨、组和音符都从 **1** 开始。工程起点是 **0**。`705600000` blick 等于一个四分音符，八分音符是 `352800000` blick。
- 音符起点、大部分曲线位置和 `computed_pitch.start` 均为组内坐标。工程坐标为组内坐标加引用的 `timeOffset`。音符 MIDI 音高要加 `pitchOffset` 才是移调后的谱面音高。计算音高已由引擎给出，不要再加一次。
- 用 `studio_status` 确定进程。`pid` 对所有实时调用有效。传了完整 `project` 后，服务会自动选择其绑定的进程。若同时提供 `pid`，两者必须一致。
- `project` 是短期会话令牌。`uuid` 指组的身份。同一 UUID 可能被多处引用，同一工程的不同副本也可能保留组 UUID。写入前核对路径、轨号、组号和 UUID。
- 实时编辑后先读回再保存。离线工具只读取磁盘版本。凡是要求 `path` 作为新输出的工具均拒绝覆盖。目录需要预先存在。

## 编辑器、文件与播放

| 工具 | 用法 |
|---|---|
| `studio_status` | 列出进程、标题、最小化、未保存和窗口可用状态。选中单个进程后还会探测可见控件 |
| `connect_editor` | 激活目标实例的 v4 面板并读取已保存工程。不会替你保存未命名工程 |
| `open_project` | 在选定实例中打开本地 SVP，再核对 Lua 返回的绝对路径。`new_instance=true` 请求独立进程，不能同时指定 PID |
| `status` | 返回工程令牌、窗口 PID、曲速、拍号、轨组、当前组、非空歌唱组及播放状态 |
| `capabilities` | 查询宿主公开的方法。方法存在并不保证当前歌手或编辑器状态可用 |
| `transport` | `status`、`play`、`pause`、`stop`、`seek`、`loop`，按秒、四分音符拍数或音符定位 |
| `save_project` | 备份旧 SVP 后保存，建议提供上次检查得到的 `sha256`。已干净的工程允许无操作返回 |
| `render_audio` | 需要已保存、导出路径与面板一致、全新 WAV 前缀。默认等待 90 秒，允许 5 至 600 秒 |
| `stop` | 要求当前 `project`，只断开该面板，不保存或关闭工程 |

## 人声与时间轴

| 工具 | 用法 |
|---|---|
| `notes` | 分页读取最多 100 个音符、歌词、音素、音高及组偏移。结构改变后重读 |
| `computed_pitch` | `project`、`track`、`group` 必填。可传 `uuid`、`start`、`interval` 和 `frames`，最多 1024 帧。默认间隔 1/96 拍。`ready=false` 时稍后重读 |
| `edit_note` | 修改单音的歌词、起点、时长、音高或颤音。支持 `expected_pitch` 等旧值保护 |
| `add_notes` | 一次插入 1 至 128 个按起点排列且不重叠的音符 |
| `delete_notes` | 提交不重复的原始索引和 `expected_total`，操作后索引可能改变 |
| `set_lyrics` | 从 `start` 连续填入最多 128 个歌词，每个音符一项 |
| `pronunciation` | 覆盖单音的语言或音素，读回时检查实际计算音素 |
| `get_point` | 检查音符起点加 `offset` 处的参数值和控制点是否存在 |
| `set_point` | 设单个音符相对控制点。`value` 和 `remove=true` 二选一 |
| `set_points` | 批量编辑最多 128 个音符相对控制点，拒绝重复位置 |
| `curve` | 按组内绝对位置读取或写入一条参数曲线。`action=read` 支持分页，`action=write` 要求令牌 |
| `voice_settings` | 读取或编辑组级默认参数、合唱或声线模式设置 |
| `active_voice` | 读取或在当前声部的版本下拉框切换歌声版本。写操作需要活动组和预期旧版本 |
| `create_track` | 创建人声轨。继承声部时同时传 `source_track` 与 `source_group` |
| `mix_track` | 调整名称、音量、声像、静音、独奏或分轨导出选择 |
| `remove_track` | 根据轨号和预期名称移除音轨，不能移除最后一轨 |
| `set_tempo` | 以四分音符拍数插入、调整或移除速度标记，范围 20 至 400 BPM |
| `set_meter` | 以 1 起算的小节编号设置拍号。首个速度及拍号标记不能删除 |

`pitchDelta` 使用音分，范围 ±1200。`loudness` 使用 dB，范围 −48 至 +12。`tension`、`breathiness` 和 `gender` 范围为 −1 至 +1。参数点与音符位置独立，移动一个音符不会自动重排其周围的整条参数曲线。

## 保存副本与版本

| 工具 | 用法 |
|---|---|
| `list_voices` | 列举模型目录和数值版本，可传 `project_path` 检查保存工程中的歌手引用 |
| `create_project` | 新建空白 SVP，默认 4/4、120 BPM、16 小节，第一轨第 2 组供填词 |
| `inspect_project` | 读取保存版本的哈希、歌手、组、伴奏、混音及导出配置 |
| `inspect_group` | 读取指定保存组的音符页及可选参数点页。返回 SHA-256 和引用数 |
| `clone_project` | 生成新工程，重算相对音频路径。可以同时调整声库、伴奏和导出配置 |
| `switch_voice` | 在新副本中修改一轨或一组的歌手、版本和语言 |
| `configure_voice` | 在副本中批量设置组级默认值及声线模式，最多 128 个目标 |
| `attach_backing` | 加入伴奏轨或替换指定伴奏，链接原始 WAV。分发工程时要另带伴奏文件 |
| `configure_render` | 在副本中设置输出目录、文件名、声道、位深、混音及分轨。之后需另行打开并导出 |
| `edit_project_copy` | 同时处理至多 32 个不同的组。每组最多 2048 项插入、2048 项补丁、2048 个删除索引和 8192 个控制点。一个组不能分拆为多个条目 |
| `compare_projects` | 返回两个保存版本的哈希、差异类别和有限示例。忽略导出路径等非音乐字段。轨或组被重排时需要人工核对 |
| `create_preview` | 生成单组人声短工程。用组内半开区间 `[start,end)`，默认预留半拍、尾部一拍。拒绝截断音符、拍号变化、复杂音高控制和声线模式自动化 |

### 混合编辑示例

用 `inspect_group` 的结果填入 `sha256` 和 `uuid`，文件路径替换为本机绝对路径。索引指向修改前的原始音符。`dry_run` 通过后，用相同参数把它设为 `false`。提交成功才有新文件。

```json
{
  "source": "C:/Music/A.svp",
  "path": "C:/Music/B.svp",
  "sha256": "<inspect_group.sha256>",
  "dry_run": true,
  "edits": [
    {
      "track": 1,
      "group": 2,
      "uuid": "<inspect_group.uuid>",
      "patches": [{"note": 2, "lyrics": "か", "vibrato": 0.45}],
      "points": [{"param": "tension", "position": 705600000, "value": 0.18}]
    }
  ]
}
```

拼接 `client.py batch` 会依次执行多条命令，首个错误会中止后续调用。此前成功的命令会保留结果。需要多组共同成功时使用 `edit_project_copy`。对含多个引用的同一组，请先在编辑器中取消共享。

## 音频与导出检查

| 工具 | 用法 |
|---|---|
| `check_audio` | 校验 PCM 16/24/32 或 float32 WAV。返回文件长度、峰值、RMS、静音及是否抽样。长音频电平为抽样估计 |
| `render_status` | 根据保存的工程核对数量、文件名、写入状态、时间和格式，不触发导出。仅 `complete=true` 代表此轮检查通过 |
| `extract_audio` | 从 `source` 按 `start_seconds` 和 `duration_seconds` 拷贝完整采样帧到新 `path` |
| `make_ab_audio` | 从 `a`、`b` 各取相同时长，默认插入 400 ms 静音。可用 `b_start_seconds` 独立对齐 B 的起点，结果含采样帧偏移和两段 RMS |

裁切和拼接只处理单声道或立体声，每段最长 600 秒，输出上限 512 MiB。A/B 两段编码、声道、采样率和位深必须相同。输出重新建立 WAV 头，只保留音频采样，不复制原始标记和元数据。
