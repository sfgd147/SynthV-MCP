# 发布检查表

## 发布前由项目所有者决定

- 选定仓库名和许可条款。原始材料未提供许可文本。当前源码包不擅自授予许可证。如果加入 `LICENSE`，同时更新 README、发布文件清单和打包器允许的无扩展名文件。
- 确认仓库公开范围。示例需要读者自行安装歌声数据库，仓库不应携带商业声库、录音或私人工程。

## 发布前验证

1. 在空白目录运行 [开发检查](../CONTRIBUTING.md)，确保 Lua 测试没有跳过。
2. 比对 `settings.VERSION`、面板的 `VERSION`、更新记录和工具清单。检查 `git status --short` 与 `git diff --cached --stat`。特别留意没有被项目引用的新文件。
3. 检查 `tools/release-files.txt`。发布器只读取该清单，按文件名排序，校验是否为文本、拒绝越界路径和常见敏感信息，再对 ZIP 逐项读回。它不依赖 Git 历史。
4. 用 `python -I -B -X utf8 tools/package.py` 在 `dist/` 创建源代码 ZIP 和同名 `.sha256` 文件。内容不同的同名产物不会被覆盖，可用 `--out` 指定新目录。相同 Python/zlib 与相同输入会产生相同 ZIP。
5. 在另一个带空格和非 ASCII 字符的目录解压。运行 `bootstrap.py setup --locked`、`doctor --probe` 和示例。核对新客户端会话能读回先前窗口，旧面板与用户工程均未被接管。

## 核验下载文件

```powershell
$zip = ".\dist\SynthV-MCP-v4.0.0.zip"
$expected = ((Get-Content -LiteralPath "$zip.sha256" -Raw) -split "\s+")[0]
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) {
    throw "Checksum mismatch"
}
```

## 建议的发布说明

**SynthV MCP 4.0.0** 提供 43 个本地工具。支持多窗口定向、独立安装和自检、计算音高读取、带预检的工程副本批量编辑、单声部局部试听、工程差异与 WAV A/B 对比。迁移时请重新安装 v4 面板并取得新令牌。实时控制需要 Windows 交互桌面，目前实测为 Synthesizer V Studio 2 Pro 2.3.1 中文界面。

源代码放入仓库根目录，包括 `.github` 和点文件。建议将 ZIP 与校验文件作为同一版本的 Release 附件。工作流只进行离线检查和试打包，不推送代码、创建标签或发布版本。
