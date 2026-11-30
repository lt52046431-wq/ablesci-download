---
name: ablesci-download
description: "通过本机科研通纯 HTTP API 查询求助、下载和核对 PDF，支持单篇发布、按 DOI 清单批量发布、等待应助，以及按求助编号清单或全部待确认记录批量采纳。用于科研通文献下载、追踪、发布和采纳。"
---

# 科研通文献下载

通过技能自带的本地 HTTP 服务操作用户自己的科研通账号。下载助手自动启动或复用 `http://127.0.0.1:18764` 上的服务。Windows 下会话和本地 API 密钥存放在 `%LOCALAPPDATA%\AbleSciHelper\ablesci-download`。

## 首次使用

将整个 `ablesci-download` 目录解压到 Codex 的技能目录。用 Python 3.10 或更新版本，进入含 `SKILL.md` 的目录后，在 PowerShell 执行下列命令准备依赖，并由用户亲自在本机终端输入科研通邮箱和密码。

```powershell
$ablesciRuntime = Join-Path $env:LOCALAPPDATA 'AbleSciHelper\ablesci-download\venv'
python -m venv $ablesciRuntime
$ablesciPython = Join-Path $ablesciRuntime 'Scripts\python.exe'
& $ablesciPython -m pip install -r .\scripts\service\requirements.txt
& $ablesciPython -X utf8 .\scripts\login.py
```

登录脚本隐藏输入，只保存本机登录会话。会话失效时，由用户重新运行 `scripts/login.py`。请用户在本机处理平台要求的身份验证。聊天、日志和交付文件只使用文献与求助信息。

## 查找和下载

默认从当前账号的求助记录查找。优先使用用户提供的附件编号或求助编号，再使用 DOI 或完整题名。科研通链接 `/assist/detail?id=…` 里的 `id` 是求助编号。链接 `/assist/download?id=…` 里的 `id` 是附件编号。两种编号的大小写保留原样。

用准备好的 Python 运行 [`scripts/download.py`](scripts/download.py)。`$ablesciRoot` 使用当前 `SKILL.md` 所在目录的绝对路径。

```powershell
$ablesciPython = Join-Path $env:LOCALAPPDATA 'AbleSciHelper\ablesci-download\venv\Scripts\python.exe'
$ablesciScripts = Join-Path $ablesciRoot 'scripts'
& $ablesciPython -X utf8 (Join-Path $ablesciScripts 'download.py') --doi '10.1000/example'
```

运行下载脚本时保持当前任务目录为工作目录，使用脚本的绝对路径，使默认输出落在当前任务的 `outputs/` 中。

- 按题名传 `--title`，按编号传 `--request-id` 或 `--download-id`。有 DOI 和完整题名时一起提供，助手优先查同题名记录。按附件编号时也可加 DOI 或题名以核对正文。
- 有指定保存位置就传 `--out`。默认保存在当前任务的 `outputs/literature-downloads/`。重复下载使用同一文件名时，内容相同则复用，内容不同时另选路径。
- `downloaded` 返回文件路径和 `verification`。`matched` 表示在 PDF 前两页核对了已提供的 DOI 或题名。`file_only` 表示已保存按附件编号取得的 PDF。`needs_review` 时打开 PDF 核对，或换同一求助下的正文附件，再汇报核对结果。
- `ambiguous` 时根据返回的 DOI、题名及附件名缩小范围。确实有多个互相冲突的匹配时，请用户选定。`no_attachment` 时反馈求助编号和状态。对进行中的求助，如用户要求等候，在当前任务中每隔约一分钟按该求助编号复查，直至得到附件、求助结束或到达约定时限。已完结但详情缺少文件时，可使用用户留存的附件编号重下。
- `not_found` 表示查询范围内没有匹配的个人求助记录。涉及新发布时按下节处理。平台要求登录验证时，请用户完成网站提示的验证后重试。

## 按授权发布和采纳

发布扣除科研通积分。凭本次任务的发布授权和积分上限操作。先查重，再用 DOI 和完整题名发布。发布、采纳、查询均复用 `scripts/local_api.py`，通过项目 Python 从该脚本目录导入 `LocalApi`。`LocalApi().json(path, body)` 发送 JSON POST，省略 `body` 时发送 GET。

- 发布调用 `POST /requests`，提交 `{"mode":"single","doi":文献DOI,"title":完整题名,"confirm":true,"max_point":本次上限}`。记录返回的 `request_id` 和实际积分。用户要求等待时，用这个 `request_id` 复查并下载。
- 采纳需要用户授权及正文核对通过。用 `LocalApi().rows("uploaded")` 查找同一 `request_id` 和已核对的 `download_id`，取得待确认列表中的 `page`。调用 `POST /requests/{request_id}/accept?page=N`，提交 `{"confirm":true,"download_id":已核对的附件编号}`。再查询该条记录确认状态。
- 发布或采纳结果不明时，先重新查询对应文献或 `request_id`，确认状态后再决定是否重试。

交付时给出下载 PDF 的可点击路径及匹配结果。发布或采纳后，同时报告求助编号和实际状态。

## 批量采纳

用 [`scripts/batch_accept.py`](scripts/batch_accept.py) 处理待确认求助。将用户点名的 DOI 或文章映射到对应求助编号，按本次授权范围采纳。用户明确要求“所有待确认文献”时可选 `--all-uploaded`。用户说“这几篇”时用 `--request-id` 指定清单。直接要求采纳且范围明确时可用 `--confirm` 完成，无需再询问。

```powershell
$acceptScript = Join-Path $ablesciScripts 'batch_accept.py'
& $ablesciPython -X utf8 $acceptScript --all-uploaded
& $ablesciPython -X utf8 $acceptScript --request-id FIRST_ID SECOND_ID --verify
& $ablesciPython -X utf8 $acceptScript --request-id FIRST_ID SECOND_ID --confirm
```

默认预览待确认记录。`--verify` 下载并核对 PDF，`--confirm` 同样先核对，再将通过的条目一次提交给 `POST /requests/accept-batch`。助手分别查找全部记录和待确认列表的页码，用求助编号和附件编号配对。接口复核整份清单，并向科研通提交重复的 `id[]` 字段。服务返回后，助手按求助编号回查已完结列表。

逐篇报告 `finished`（已回查完结）、`already_finished`（提交前已完结）、`needs_review`（需人工核对）或其他具体状态。`accept_sent` 和 `unconfirmed` 需要继续回查。结果不明时先查记录。待确认附件标为补充材料、正文标识不匹配或当前状态已变化时，向用户说明是哪一篇。

## 批量发布

用 [`scripts/batch_publish.py`](scripts/batch_publish.py) 处理 DOI 清单。每次读取平台批量发布页检查账号资格，按 DOI 查重，并核算每篇悬赏和整批预算。`--confirm` 使用网站原生批量发布流程，按清单顺序逐篇提交。

```powershell
$publishScript = Join-Path $ablesciScripts 'batch_publish.py'
& $ablesciPython -X utf8 $publishScript --doi '10.1000/first' '10.1000/second' --point 10 --max-total-point 20
```

示例默认预览。用户已授权发布并给出预算时加 `--confirm`。已有求助返回 `exists` 和编号。`account_unavailable` 时转述平台返回的资格提示。`sent_to_platform` 表示平台已接收该条，凭回执编号或 DOI 查询发布记录。遇到 `check_required` 或 `unconfirmed` 时按该 DOI 回查。其后的 `not_sent` 条目尚待提交。发布授权按本次清单使用。
