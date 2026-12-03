---
name: concert-subtitle
description: 制作演唱会、配信Live和现场录像的日中双语字幕，处理歌曲与MC、多人演唱归属、审核和终版压制；交付微博、B站、小红书文案、制作署名与章节文字，并支持已有B站稿件的歌词弹幕补充
---

# 演唱会字幕0.26.0

从整场视频制作日中双语字幕：歌曲与MC分别处理、逐段审核、全场合并。本页只放路由、每阶段的命令和退出条件，规则的唯一出处是下方文档，同一条规则不在本页重复

## 接到任务后

1. 读取当前项目`AGENTS.md`、其指向的本地编辑记忆、系列总控和已有工作记录；本次用户的明确要求优先。将实际读取的规则路径和本场适用决定记入`input/concert-context.md`，跨宿主续跑仍从这些文件回读，不假定其他聊天产品的私有记忆可见
2. 已有工程先运行`concert_pipeline.py status`，按每段给出的下一步续做；不重复已完成且输入未变的阶段
   取得片源后先执行[片源画面歌词优先](references/source-picture-lyrics.md)，按每首歌的实际覆盖情况选择画面字幕或机器对齐路线；有成体系可用歌词就直接采用，不机械重跑歌词查询、分离和SOFA
3. 用户只需提供源视频。歌单查找、区间识别、歌词获取都由本Skill完成，不要求用户准备JSON；只有资料和音画证据都无法确定歌曲身份、片源或关键区间时，才就具体疑点提问

|本次任务|入口|交付|
|---|---|---|
|演唱会字幕|下文制作顺序与[工作流](references/workflow.md)|分段字幕、全场ASS与视频、真实检查状态|
|B站歌词弹幕|[歌词弹幕](references/bilibili-danmaku.md)|分P与歌曲时间对应、发送表、发送与公开回读结果|
|三平台文案|[多平台文案](references/publicity-workflow.md)，必须执行“来源与制作署名”及交付前核对|各平台标题、正文、单段制作署名及独立歌词与视频来源行、话题、章节评论；同步全部指定交付副本|
|手机逐句调轴|[私有调轴工作台](references/mobile-retime.md)|只读审核包与显式回导的时间补丁|

只做文案或补弹幕时复用已核验材料，不重做字幕或压制。文案不构成上传或发布授权。个人编辑习惯、栏目格式和品牌只在本地项目维护，公开Skill只维护通用功能与默认配置

## 制作顺序

命令在Skill目录执行，`<c>`为单场目录，`<s>`为分段目录`<c>/run/sections/<id>`。每阶段满足退出条件才进入下一阶段；`status`随时给出各段事实上的位置

|阶段|命令|退出条件|
|---|---|---|
|A 开工|`runtime_manager.py doctor --project-root <项目> --task prepare`；`concert_preflight.py --source <源片> --concert-dir <c>`|`input/concert-context.md`写明演出身份、阵容、素材与画面布局并附来源；随机访问检查通过或代理复检通过；独立FLAC已提取；终版输出目录已配置且与片源异盘|
|B 区间|区间未知时用`transcribe.py concert --concert-dir <c>`及`suggest_sections.py --concert-dir <c> --setlist <歌单> --artist <艺人>`；已知歌单、区间直接建表|按[区间归属](templates/section-indexing.md)核对候选，单句报曲、谢场、喊话随对应歌曲处理；独立谈话另分MC；逐段保留证据、置信度及区间外内容|
|C 工作包|`index_concert.py ...`；`build_work_packages.py --concert-dir <c>`|Manifest无`undeclared`空洞与`index_warnings`，或已逐条说明保留理由；有原词的歌曲继续，缺词歌曲按[歌词缺口处理](references/workflow.md#歌词复用与检索缺口)单独保留待核状态|
|D1 歌曲与串烧|`draft_song.py table/apply --section-dir <s>`；有成体系画面歌词用`source_caption.py adopt/verify`；缺少可用字幕时间才用`song_sofa.py batch --concert-dir <c> --readings <读音表> --adopt`|每行已知歌词都有事件；画面时间证据或SOFA实际输出核验通过；异常长短句已处理；歌词外讲话已检查|
|D2 MC|`transcribe.py slice --concert-dir <c>`；`draft_mc.py table/apply --concert-dir <c> --section <id>`；`assess_mc_complexity.py ...`|日文与中文都已补全；复杂度已评估（无回听证据时为临时分级）|
|E 检查|`validate_section.py --section-dir <s>`；`build_review_clips.py --concert-dir <c>`；整场看用`--mode preview`|门禁通过的段导出到`待检查`；整场预览交付同名MP4、ASS及波形；未过门禁需要先给人看时用`--draft`，缺项如实标明；完成实际审核后用`review_section.py`记录|
|F 合并|`audit_concert_coverage.py`；`merge_concert_subtitles.py`；`validate_concert.py`；`song_progress.py review`|全部分段`approved`；覆盖审计无未裁决项；合并验收通过；预览确认|
|G 终版|`song_progress.py render --concert-dir <c>`|成片回执完整、全片解码通过|
|H 文案与归档|见[多平台文案](references/publicity-workflow.md)与[工作流阶段H](references/workflow.md#阶段h外部归档与清理)|各平台TXT集中交付；归档按项目规则执行并外部核验|

各命令的参数、输出位置和恢复规则见[工作流](references/workflow.md)

## 不可越过的线

- 歌曲正文与顺序来自已知歌词或经人工核定的听写稿；缺原词时走歌词缺口路径，ASR候选不直接进入正式歌曲正文，不影响其他已具备材料的分段继续制作
- 歌曲时间优先采用已核实的片源画面歌词，缺少可用字幕时间才采用经核验的SOFA实际输出；不用ASR词时间、外部LRC时间或均分代替，时间可疑的行保留事件并标出，不能删掉
- 本地GPU任务（转写、分离、SOFA、硬件压制）全部经共享单槽队列
- 自动门禁通过不等于审核通过；批准只在实际审核后由`review_section.py`记录，MC临时分级不能批准
- 交给人看的唱词，无论普通歌曲、串烧还是草稿，都必须有核验通过的画面歌词时间证据或SOFA实际输出；草稿不能进入批准、合并或成片。正式检查稿只由`build_review_clips.py`在每段完整门禁通过后生成
- 最终视频、正式字幕、定稿文案及全部封面集中在同一个成品文件夹根目录，直接沿用已确定的成片目录；整套成品与片源异物理盘，显式`--output`也不例外
- 源视频、独立音频、已知歌词和人工修订字幕保持只读；工具不覆盖人工修改过的检查文件，`status`会报告尚未回到工作包的修订
- 字幕正文不含制作备注或占位提示，疑点只进工作记录

各项硬检查与复核点见[质量gate](references/quality-gates.md)

## 文档

|文档|内容|
|---|---|
|[工作流](references/workflow.md)|阶段A至H的步骤、命令、待检查目录、状态机与恢复|
|[质量gate](references/quality-gates.md)|硬失败、强制复核、批准条件、字幕样式与歌词分段标准|
|[分段契约](references/section-contracts.md)|区间文件、工作包、事件与报告字段|
|[歌曲SOFA](references/song-sofa.md)|音素计划、读音表、执行档位、采用与人工改轴|
|[演唱归属](references/singing-attribution.md)与[声纹候选工具](references/singer-identity-candidate.md)|多人演唱的单人、接唱、合唱与分色|
|[单曲结构复用](references/structure-timing.md)与[歌曲精校](references/song-refinement.md)|可选的完成后复用、边界建议与误差评估|
|[剪辑时间映射](references/edit-timeline.md)|只在实际删段或拼接时使用|
|[运行时](references/runtime.md)|外部运行时发现、预检与安装确认|
|[制作统计](references/production-stats.md)|Token与制作耗时的核算口径|
|[故障处理](references/troubleshooting.md)与[字幕内核](references/subtitle-core.md)|常见故障与读音匹配内核|
