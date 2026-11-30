# 科研通文献下载 · Codex Skill

`ablesci-download` 让你在 Codex 里查询自己在科研通上发出的文献求助，下载应助附件，并用 DOI 或题名核对 PDF 前两页。它也支持按清单发布求助和采纳已核对的应助。

## 安装与登录

1. 在仓库页面选择 **Code → Download ZIP**，解压后把含 `SKILL.md` 的目录改名为 `ablesci-download`，放到 `%USERPROFILE%\.agents\skills\`。
2. 安装 Python 3.10 或更新版本后，在 Windows PowerShell 中运行以下命令。

   ```powershell
   $skill = Join-Path $env:USERPROFILE '.agents\skills\ablesci-download'
   $venv = Join-Path $env:LOCALAPPDATA 'AbleSciHelper\ablesci-download\venv'
   python -m venv $venv
   $python = Join-Path $venv 'Scripts\python.exe'
   & $python -m pip install -r (Join-Path $skill 'scripts\service\requirements.txt')
   & $python -X utf8 (Join-Path $skill 'scripts\login.py')
   ```

3. 在终端输入自己的科研通邮箱和密码，每次输入后按回车。输入内容会隐藏。看到“登录成功”后，在 Codex 开一个新对话，输入「用 `$ablesci-download` 列出我在科研通上待确认的求助」。

登录会话保存在当前 Windows 用户的 `%LOCALAPPDATA%\AbleSciHelper\ablesci-download`。需要重新登录时，使用同一个虚拟环境运行 `scripts\login.py`。

## 使用示例

| 场景 | 对 Codex 说 |
| --- | --- |
| 下载已有附件 | “按这个求助编号下载正文 PDF，核对题名后告诉我保存位置。” |
| 等待应助 | “跟进这条求助，最多等 20 分钟，有附件就下载。” |
| 批量发布 | “检查这 3 个 DOI 是否已经求助，每篇 10 积分，总预算 30 积分，先给我预览。” |
| 采纳应助 | “核对这两个求助编号的附件，正文匹配后采纳，逐篇告诉我结果。” |

PDF 默认保存到当前任务的 `outputs/literature-downloads/`。发布求助会使用科研通积分。完整的参数、结果含义和授权流程见 [SKILL.md](SKILL.md)。

## 许可证

[MIT](LICENSE)

## 共同作者

kunleizhu
