# 片源画面歌词优先

取得片源后先检查画面，再决定歌词与时间轴路线。这一步在外部歌词查询、人声分离、SOFA和重复段时间轴重建之前；没有独立字幕文件不等于没有可用字幕

先运行`mv_pipeline.py source-visual-audit --mv-dir <mv-dir>`，查看`review/source-visual-audit/initial/contact-sheet.jpg`及带时间的抽帧清单。初筛覆盖全片，发现歌词后加密检查覆盖范围、逐句出现和消失/切换边界；不能用12张代表帧声称全曲核验。使用已有FFmpeg抽帧能力，不启动桌面播放器

## 选择路线

- 固定位置的硬字幕以原片正文、断句、重复顺序和显示时间为依据，逐条检查连续原生帧，起点取首次出现帧，终点取首次消失或替换帧。稀疏抽样只能定位检查窗口，不能标记为逐帧对齐；输出格式精度有限时，核验量化后的时间仍在同一个原生帧启停
- 其他特效字幕，特别是移动、延迟入画和分散动画文字，以实际演唱声音制作时间轴，不严格追随动画出现、消失或逐字运动时间。文字可用于正文核对；需要机器对齐时进入分离人声与SOFA路线。同一MV可以混合两种依据，逐条记录来源，声音对齐结果不得覆盖已经核定的固定硬字幕边界
- 有同版本、与画面逐句一致的可提取字幕轨时直接复用该轨，省去重新抄录。没有软字幕时从画面整理，已有OCR只能辅助识字，逐条纠错并保留画面时间点；不把画面转录稿伪装成平台下载的官方字幕文件
- 画面已有可用中文时沿用；原片固定位置已有原唱语言的硬字幕并保留时只补中文，候选、预览和正式叠加字幕均不再附加原文，原文可留在工程对照表。已完整取得并逐帧核定的固定硬字幕不再重建时间轴；动态特效段仍按声音对齐。只为相应缺口补查资料或生成机器候选，可靠部分保持原样
- 没有成体系可用的画面歌词、目标部分确实缺失，或特效文字需要按声音定位时，进入可提取官方字幕、外部歌词和机器对齐等对应分支。曲名、零散美术字、观众弹幕不视为完整歌词字幕；按实际覆盖范围判断，不因一处缺失推翻全曲可用信息

将画面整理的候选SRT保存在既有`review/alignment/candidates/`，来源及边界证据留在本曲工程；修正英文标点，核对原文、译文、事件顺序及合法时间，随后进入现有编辑器校对与人工采用流程。采用后使用既有`build-subtitle --candidate`或已获授权的`finish --candidate`，不为该路线伪造SOFA产物。已嵌入画面的字幕位置纳入样式检查，避免新增字幕遮挡原歌词

## 固定区域逐帧定位

固定位置字幕可运行`picture-lyrics-detect --mv-dir <mv-dir> --roi <x,y,宽,高> --start <起始秒> --end <结束秒>`。像素坐标按原片填写，尽量贴合文字区域，深色字加`--dark`。区间前后留出上下文，连续解码并读取原生帧PTS。输出`review/picture-lyrics/fixed-*.tsv`，记录首次出现、最后可见、首次消失或替换、出现前一帧。稳定图形、转场和明暗变化仍可能误判，须检查实际文字和边界帧

核实后把起止PTS按毫秒填写到timeline.tsv，将source_note写为`fixed-frame:<对应TSV文件名>:<index>`。生成时核对片源、记录及时间，选取严格晚于上一帧且不晚于当前帧的ASS厘秒，无法表示时提示复查。动态段保留演唱时间并注明依据。未填依据或仍标记为pending-frame-timing、coarse-candidate-unverified的行不能生成核定候选

批量加密抽帧会合并重复的取样点并回填原顺序，清单同时记录实际PTS。步长下限为1毫秒，多次请求可能对应同一帧。抽样只用于查看，固定显隐仍以原生帧为准

## 画面歌词CLI落地步骤

1. **本地待译表（缺中文时）**：已有`lyrics/original.lrc`且缺少中文时，运行`mv_pipeline.py lyrics-prepare --mv-dir <mv-dir>`剥离所有LRC时间标签与元信息，生成纯文本本地文件`lyrics/translation.tsv`（`line/original/chinese`）。直接编辑该本地文件补齐`chinese`列（需要按画面改断句时可一并核对`original`列），再运行`mv_pipeline.py lyrics-apply --mv-dir <mv-dir> --translation-model "<实际模型名>"`（修改过原文断句时加`--allow-original-edit`）。禁止把网易云录音室LRC时间戳另存为“中文LRC”。
2. **建立画面时间表**：运行`mv_pipeline.py picture-lyrics-prepare --mv-dir <mv-dir> --display-mode chinese-only`（全片固定位置已烧录原唱语言且保留时默认`chinese-only`；需要同时输出双语时传`--display-mode bilingual`）。生成`review/picture-lyrics/timeline.tsv`，不带入网易云LRC时间戳；确需借助机器粗轴缩小抽帧窗口时，可显式传入`--from-candidate <coarse.srt>`（仅作未核验粗定位，仍须抽帧复核画面切换点）。
3. **局部加密抽帧核对**：运行`mv_pipeline.py picture-lyrics-frames --mv-dir <mv-dir> --start MM:SS.mmm --end MM:SS.mmm --step 0.5`按区间查看画面切换点，或在填写粗时间后不带`--start/--end`运行`picture-lyrics-frames --mv-dir <mv-dir> --lines 1-10 --window 0.5`集中抽查各句入出点边界并查看总览图，据实修订`timeline.tsv`中的`start`/`end`。
4. **校验并生成候选**：运行`mv_pipeline.py picture-lyrics-build --mv-dir <mv-dir>`（需避开底部原硬字幕时可传`--margin-v <像素>`），自动校验时间合法、零重叠、英文半角标点与缩写空格、8秒长句提示，生成`review/alignment/candidates/picture-lyrics.srt`、`review/alignment/candidate-check-picture-lyrics.md`、完整双语对照`review/picture-lyrics/transcript.tsv`及`review/preview/`外挂复对文件。
5. **转正式主字幕与出片**：人工确认后运行`build-subtitle --candidate <mv-dir>/review/alignment/candidates/picture-lyrics.srt`或已授权的`finish --candidate ...`；`chinese-only`模式自动输出仅中文80号暖黄ASS，保留`transcript.tsv`作原文对照证据，不强跑SOFA或重复段结构推广。

画面切换证据只证明显示时间；实际听校和同步结论仍按真实检查状态记录。原片及已有人工字幕保持只读

## 混合排版

固定条与飘动文字交替时，保留完整原文对照。按原生帧核对固定条，在review/picture-lyrics/fixed-layout.tsv填写制表符分隔的line、source_note、center_x、top、glyph_height。逐条绑定timeline.tsv中的行号和fixed-frame证据，横轴中心、条框上沿和原文字高按1920×1080脚本坐标折算。运行picture-lyrics-build，检查同目录的layout-preview.ass。SRT只承载校对文本，采用picture-lyrics.srt建主字幕时会重新应用位置表。固定条上方仅显示中文，其他句使用固定双语，已有人工ASS保持原样
