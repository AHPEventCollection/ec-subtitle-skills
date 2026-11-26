# 手机逐句调轴

首版由独立私有网页保存调整，原 Codex 任务通过时间补丁显式回写。网页已保存不代表任务已应用，也不代表人工审核通过。仅支持逐句起止时间；不改正文、译文、句数或顺序，没有卡拉OK逐字高亮。

## 任务到手机

两个 Skill 都内置 `scripts/retime_adapter.py`，只用 Python 3.11+ 标准库；独立复制该 Skill 即可运行，不依赖仓库根业务代码。以下路径都是占位路径，可用于 Windows、Linux 和未来配置好的 Codex 云端环境。

MV 官方候选：

```sh
python <mv-skill>/scripts/retime_adapter.py export --root <mv-dir> --kind official --duration-ms <媒体准确时长毫秒> --title "MV标题" --out <exchange-dir>/review.json
```

该分支读取 `review/alignment/candidates/official-subtitle.srt`、`review/official-subtitle/translation.tsv` 和冻结的 `source-cues.tsv`；必须先通过现有官方候选流程使三者一致。导回同时修改候选与工作表 `start_ms/end_ms`，不改冻结行号与原文。

已有人工 ASS：

```sh
python <mv-skill>/scripts/retime_adapter.py export --root <mv-dir> --kind ass --duration-ms <媒体准确时长毫秒> --out <exchange-dir>/review.json
```

默认读取 `subtitle/master.ass`。同起止时间的多个 Dialogue 合为一个时间组；原文件编码BOM、行尾、样式、override、图层、边距、Effect、注释和正文保持原样，仅替换 Events 中各对应 Dialogue 的 Start/End。ASS 精度为10毫秒。格式不明确、真实交叠且无法按时间组表达的复杂ASS会拒绝导出，不进行有损转换。

普通候选 SRT 可用 `--kind srt --target <工程内相对路径>`；官方候选必须用 `official`。MV必须提供准确媒体时长，不能用最后一句的结束时间代替。可加 `--media <工程内相对路径>` 将对应媒体SHA256也纳入版本保护；媒体不会放进审核包。没有该参数时保护字幕及工作表输入，实际所选媒体须人工核对。

演唱会分段：

```sh
python <concert-skill>/scripts/retime_adapter.py export --root <concert-dir>/run/sections/<section-id> --kind concert --title "分段标题" --out <exchange-dir>/review.json
```

读取段内 `events.json` 和 `input.json`；完整保留事件ID、role、evidence、正文及其他字段。审核包展示原文译文，不包含证据文件或媒体。时长和时间基准由input读取：

- 全片时间 = `section_start` + 段内事件时间。
- 0起点分段预览：播放位置 = 段内时间。
- 完整源片：播放位置 = 段内时间 + `section_start`。
- 上下文音频：播放位置 = 段内时间 + (`section_start` − `audio_context_origin`)。

`review.json`是手机导入包；同目录`review.source.json`是原任务保留的输入映射，**不上传网页**。多个工程或分段分别导出并导入；手机项目列表可切换已保存的包。任务应保存源映射文件，补丁必须与它配对。

## 手机上操作

1. 登录私有工作台，导入 `review.json`；原文译文将保存到私有D1，每句独立记录，媒体不上传。
2. 选择手机本地视频或音频，核对“分段预览／完整源片／带上下文音频”。优先复用现有540p H.264/AAC、zero-PTS完整分段预览。浏览器解码不支持的媒体需先用原流程生成兼容预览。
3. 点句子跳转，开启“循环本句”；用10/50/100/500毫秒按钮、毫秒输入或“播放位置设为开始/结束”调轴。撤销/重做保留最近100步；保存后仍可撤销并再次保存。
4. 可另选同时间基准的短音频生成本地波形；最多40MB/30分钟。波形解码不支持时仍能播放和调轴。不要把不同起点的音频波形当作精确媒体对应。
5. “保存网页修改”持久保存到服务器；刷新重新读取服务器版本。未保存修改留在当前页面，关闭前提示；媒体刷新后需要重新选择。
6. “导出补丁”生成JSON时间补丁；未保存修改也可“导出草稿”救回，但仍需显式导回任务。发生版本冲突时先导出草稿，再重新载入，绝不静默覆盖。

## 手机回到任务

把导出的补丁交回原 Codex 任务。先预检：

```sh
python <skill>/scripts/retime_adapter.py import --root <原导出root> --source <exchange-dir>/review.source.json --patch <phone-patch.json> --dry-run
```

预检通过后去掉`--dry-run`显式应用。已有ASS必须另外加`--allow-existing-ass`，即明确授权对该人工文件**仅更新时间**；这不授权重新生成样式。补丁不能创建master或从候选覆盖master。

导入核对源文件SHA256、审核状态、源修订、全部有序ID、整数精度、非负起点、正时长、零重叠和段内边界。任何源文件或审核变化都会拒绝旧包；网页版本不能充当任务修订。成功导入后源修订递增，重放旧补丁失败。需要继续手机调轴时重新导出新包。

每次导入在工程`.retime/transactions/<id>/`保存旧文件备份与事务日志，各文件通过同目录临时文件+fsync+原子替换保存；多文件操作失败会回滚。导入锁防止两个适配器并发写入；编辑期间不要同时用其他编辑器写同一字幕。操作系统跨文件不存在真正单次原子替换，进程/机器中断可能留下`prepared`事务与锁，此时新导入和导出均会停止，必须先检查日志、对照备份恢复受影响文件，再移除锁；不得直接忽略锁继续导入。成功/回滚日志和备份不自动删除。

演唱会应用后`status.json`设为`needs_review`，旧`review_decision.json`标为`stale`，旧gate的result_hash与事件不符。继续按原流程重新验证、生成完整分段预览并人工审核，不自动批准。旧预览、section.srt/ass和终片都是过期派生物，不应继续交付。

MV官方候选回导后，必要时用现有`official-subtitle-build`流程刷新同名预览SRT与检查报告（以当前CLI帮助为准），再人工复核；不要将旧预览副本当作已刷新。已有ASS回导后，沿用正式预览与交付检查，不自动`finish`、压制或发布。

## 部署与范围

私有网页由Sites平台限制为owner-only，网页API再按服务器提供的登录用户ID隔离记录；所有修改接口检查同源。D1每句保存时间、只读正文、基础时间与修订，项目保存源哈希和网页修订。无需、也未开通公开账号权限；没有媒体上传或公开对象存储。将来增加分享必须另行明确授权。

网站源码独立于Python流水线，仓库`web/retime`为实现副本；实际Sites owner checkout和绑定身份按交付记录管理。不得为副本重复创建Site。当前未配置目标Codex云端编码环境；本机测试和Sites部署不代表原生成流水线已在目标云环境验收。真实媒体未提供，所有测试只使用自造文本和合成音频。
