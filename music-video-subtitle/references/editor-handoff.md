# 现有字幕编辑器交接

默认复用项目指定的字幕编辑器，不新增网页、播放器或模型。以下本地交接适配现有mv-review的`EC-SUBTITLE-REVIEW-V1`内嵌ASS协议；个人网址、服务器与登录资料留在项目规则，公开Skill不写死

## 本地文件入口

在新乐句工程的`structure-prepare`之后运行

```powershell
python -B $pipeline structure-editor-export --mv-dir $mvDir --target reference
```

导出`review/editor/reference/<视频名>.ass`及同名视频、`<视频名>.waveform.json`，使用现有编辑器的本地ASS入口打开该目录。视频和波形是`review/preview/`原素材的硬链接，保持全片时间基准，不复制物理片源、不启动播放；新波形仍由既有waveform入口生成。导出程序拒绝覆盖外部改过的ASS或另有内容的媒体

校对ASS内含完整双语、相似区间、对应句、稳定ID和歌者候选，并按[重复段资料接口](repeat-evidence.md)带入可验证的原始SOFA、变体与音频锚点。一个乐句组包括整曲全部出现位置，缺句使用空位；默认reference=no，平均建议在编辑器中预览后采用。普通字幕正文和时间顺序保留，角色字段只展示计划中已有的歌者信息，不运行声纹识别，不自动分色或确认身份

这份ASS是可编辑候选，不是`subtitle/master.ass`，也不替代成片样式。现有编辑器的双语样式、波形拖动、F2保存、撤销及原文件保护沿用。只需按原流程审核完整歌曲，不为参考段另加一次用户批准

保存后由执行者查找并读取实际`<视频名>.reviewed.ass`，不要让用户搬运JSON或填写编号

```powershell
python -B $pipeline structure-editor-import --mv-dir $mvDir --target reference --reviewed "<已保存的reviewed.ass>"
python -B $pipeline structure-propose --mv-dir $mvDir
python -B $pipeline structure-editor-export --mv-dir $mvDir --target candidate
```

最终候选的保存稿用`--target candidate`导回，自动刷新原片旁的候选SRT。参考和最终候选分目录，防止多个字幕争用视频的自动匹配。重新打开时直接选当前reviewed.ass及同名原视频、波形，其他历史稿保留在工程中

导入核对初始SRT、乐句关系、全部稳定ID、正文顺序、可见ASS与内嵌记录一致性及媒体范围。未修改的句子保留SRT原毫秒精度；实际改动使用ASS的10ms精度。先保存原样的`editor-return.vNN.ass`及角色、标记、备注记录，再更新制作候选，不修改或批准master

允许回灌参与平均勾选及最多20条采用记录，原始machine和mapping保持不可变；回灌后再次导出沿用稳定ID、备注、角色、勾选和采用记录。原始资料、分组或制作候选另有变化时停止覆盖，先合并人工修改

目前自动回灌仅改时间。编辑器里改字、增删句、拆并句或重分组时，执行者先回读保存稿，保留人工内容并重新建立受影响的对应关系；程序明确拒绝旧映射，不静默丢弃修改、不重新识别整首歌。用户标记done不是自动制作批准

## 在线项目沿用原接口

已经在现有MV在线编辑器中的项目继续使用原项目及其revision保存通道，不另建本地副本覆盖它。读取`/api/subtitles/<id>/review`取得真实句ID、来源摘要及revision，再建立对应关系；SRT序号不是在线句ID

处理所需本地材料沿用同一个项目ID，保存本次在线基线和必要音频分析资料，用户仍在原在线项目校对。核对当前稿与留存旧稿及工程记录；拆并句、改字、已调整边界或已有标记的部分保留人工值，不能因为review.json尚未建立或flags为空就当成未改机器初稿。重复段中的增删词、额外尾音也要保留局部核对，禁止整句套用造成截断

现有API接受每组的`id、label、song_id、provenance、confirmed、regions`，每个region含`label、start、end、cue_ids`，同一索引表示对应句，空位为null。读取到的人工cues、flags、note、role与未修改分组完整保留，通过原revision接口合并并重新GET回读；409停止覆盖并比较新旧版本。不能删除review.json或直接覆盖candidate.srt绕开冲突

`structure-editor-evidence --state <原接口回读.json> --cue-map <line与cue_id对应.tsv> --output <资料包.json>`可按原工程摘要和真实稳定ID生成资料包，保留已有参与及采用记录；已有分组槽位、原始SOFA或音频锚点不一致时拒绝覆盖，当前人工正文和时间不作为机器证据。此命令不上传、不保存在线工程，实际保存沿用项目已有授权入口和revision冲突检查

## 界面与验证边界

支持资料接口1的编辑器可以在主编辑区下方展开重复段，显示整组出现次数、波形、原始边界、当前时间及平均建议。制作端不修改编辑器界面；采用与撤销、保存及冲突检查由编辑器执行。协议解析与保存模块通过测试不等于实际浏览器播放、文件选择器或听校已验收，分别报告真实验证范围
