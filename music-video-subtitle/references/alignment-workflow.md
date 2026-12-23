# MV机器对齐固定流程

## 官方字幕优先分支

进入本页前先完成[片源画面歌词检查](source-picture-lyrics.md)。固定位置硬字幕沿用逐帧核定的正文、断句和显示边界；其他特效字幕，特别是动态文字，仍以声音制作时间轴，可以进入分离人声与SOFA流程。混合路线逐条记录依据，不用机器时间覆盖已核定固定硬字幕，也不把动画入画或退场时间当作演唱边界

1. 取得片源后先检查平台人工制作的官方原文字幕
2. 有官方字幕时运行`official-subtitle-prepare`，冻结官方原文正文和顺序，以逐事件时间作为可复核的初始轴
3. 同一命令仍查询网易云前5个候选，按原文相似度、条数、重复顺序和整段相对时段生成`netease-match.tsv`，高置信中文只预填空白行
4. 网易云绝对时间不得覆盖现场版时间；相对时段偏移只用于发现现场速度、删句和重复段落差异，不等于实际早起或晚起，后者必须由实际演唱或独立音频对齐确认，再在`translation.tsv`修订起止毫秒
5. 运行`official-subtitle-apply`合并中文，再运行`official-subtitle-build`校验原文和顺序未变、时间为正且零重叠，最后人工复核并提升为`master.ass`
6. 有官方字幕时不运行SOFA、Whisper或Combined主流程，网易云仅用于中文和相对时段参考
7. 只有确认没有人工官方字幕时，才执行下面的机器对齐流程

自动生成字幕不属于官方字幕，只能作为参考

## 模式路由

- `whisper`只用于MC、对白、自然口语或演唱识别对照
- `sofa`是已知歌词演唱的默认模式，输入必须是完整BS-RoFormer分离人声；省略`--mode`时固定选择纯SOFA
- `combined`只在用户明确要求实验或对比时生成独立诊断候选；现有“SOFA起点＋Whisper终点”策略不进入默认流程，也不能直接成为人工主字幕
- `compare`同时保留Whisper、SOFA、Combined三份独立候选和逐行对比表
- 单曲MV的短片头或片尾对白仍留在本Skill，长MC、多首歌和返场改用`concert-subtitle`

## 固定顺序

### 歌词返回核对

- 先确认歌曲身份，再分别判断日文原文、中文译文和时间标签是否存在；缺少中文或时间标签不等于没有原文
- 查询报告同时列出接口原文字符数、解析正文行数及带时间行数。带时间行数为0但正文非空时，按纯文本保留并进入既有正文核对与对齐流程，不要求用户重新找回同一份歌词，不伪造时间
- 接口返回失败或字段格式异常时报告获取错误；原文有内容但正文解析为0行时，先检查原始歌词字段是否只含署名、段落标记或尚未支持的格式，记录具体原因，不直接称平台无歌词或盲目重查
- 只有正确歌曲的接口成功返回、原文字段确实为空时，才报告“本次接口未返回原文”，随后按既有替代来源流程继续；保留请求失败、空正文和解析异常的区别
- 正文核对保留重复句，清除明确的署名和段落标记；混合有时标与无时标的歌词不得丢掉无时标行，行数相同也不证明中文已逐句对应

### 执行步骤

1. 建立单支`workspace/mvs/<mv-id>/`工作区并取得片源
2. 确认目标部分缺少可复用的官方字幕时间，或前置画面检查已将其划为按声音对齐的特效段；固定硬字幕沿用逐帧结果
3. 取得日中歌词并核对正文顺序、重复、改词和语气词；接受网易云无时间标签正文，不将其误判为空歌词，不伪造时间，也不因正确歌曲缺中文而采用其他歌曲。网易云缺中文或中文不全时，`lyrics`自动运行`lyrics-prepare`生成去时间戳的纯文本`lyrics/translation.tsv`（已有`original.lrc`也可手动运行`lyrics-prepare`）；直接编辑该本地待译表补齐`chinese`列后运行`lyrics-apply --mv-dir <mv-dir> --translation-model "<实际模型名>"`输出无时间戳`lyrics/chinese.lrc`并登记来源，禁止另存带录音室时间戳的中文LRC
4. 交接记录只写客观文件事实与缺项（如“已生成`lyrics/translation.tsv`，待填写`chinese`列后运行`lyrics-apply`”），不得把“需用户重新粘贴或上传歌词”写入交接文件；本地原文或待译表已落盘时直接基于该文件继续
5. 精修前由执行者分析整曲段落、重复乐句和演唱关系，写入`review/structure/整曲结构.txt`；常用词由`references/common-readings.tsv`处理，逐曲例外只写稀疏`lyrics/pronunciation-overrides.tsv`
6. 确认分离路线后可在译词和读音核对期间运行`prepare-vocals --mv-dir <mv-dir>`，同一工程等分离结束再运行`build-candidate`。直接运行后者也会补全缺项。初次分离先验证15秒样本，复用同一次模型加载分离整曲。相同片源复用12帧前置抽样。核对`review/alignment/version-check.txt`中的长停顿、末段声音和音素密度提示，检查对白、版本增删或重复喊唱。提示本身不改变歌词或时间轴
7. `pronunciation-review.tsv`仍有真实疑点、人声分离失败或SOFA正文音素不一致时停止，修正后原命令续跑
8. 候选固定写入`review/alignment/candidates/`，不生成硬字幕，不修改人工`master.ass`
9. Whisper不带歌词提示、LRC时间、人工字幕时间或时间窗口运行，只用于MC、自然口语或明确实验
10. `song.lab`已是无时间的最终日语音素序列，SOFA必须使用`NoneG2P`原样读取，不得再用词典G2P重新解析
11. 首次ASR/SOFA对齐只允许使用音频事件限制搜索范围，不允许使用LRC、VTT或人工字幕时间替代本片定位；保留不可变初稿，后续用来独立交叉检查，不能用复制后的候选验证自身
12. 按[歌曲结构与乐句复用](structure-timing.md)建立整曲完整分组及变体，默认reference=no；把每遍独立SOFA与可靠音频锚点交给现有编辑器并列查看和预览平均建议，保留自己的歌词、翻译及人工修改
13. 默认按[编辑器交接](editor-handoff.md)向现有工具提供完整视频、同名校对ASS和波形，保存回读后检查整曲候选；用户明确确认后，才用`build-subtitle --candidate`建立`subtitle/master.ass`，不另加参考段审批
14. 用户只确认候选时，建立并审定`master.ass`后进入正式样式预览并停下检查
15. 用户确认候选并同时明确要求直接出片时，运行`finish`连续完成`build-subtitle`、`style`、`preview`、`render`和`validate`，不再增加第二次确认；真实异常仍立即停止

## 固定文件

```text
review/alignment/
├── text-only.tsv
├── song.lab
├── input-audit.md
├── pronunciation-review.tsv
├── pronunciation-applied.tsv
├── master-guard.sha256
├── candidate-build.md
├── preflight-<mode>.md
├── candidate-check-<mode>.md
├── sofa-line-phones.json
└── candidates/
    ├── whisper-only.srt
    ├── sofa-only.srt
    ├── combined.srt
    └── three-way-comparison.tsv
review/preview/
├── source.<源视频扩展名>
├── source.srt
└── candidate-preview.md
review/phrases.tsv
review/structure/
├── 整曲结构.txt
├── source-events.tsv
├── reference.srt
├── structure-candidate.srt
├── usage.tsv
├── crosscheck.tsv
├── review.txt
└── transfer.txt
review/editor/candidate/
├── source.ass
├── source.<源视频扩展名>
└── source.waveform.json
```

`review/preview/`由候选复对和正式预览共用；候选阶段的SRT仍是待审字幕，不等于审定`master.ass`。进入正式预览后，同一个视频加载同名ASS，候选SRT改名保留，不再复制视频

`master-guard.sha256`只保护人工`master.ass`不被机器候选阶段改写，不是通用状态机或全项目哈希清单

`sofa-line-phones.json`按歌词顺序保留正文音素标签、原始HTK的100纳秒刻度及其毫秒显示时间，每句首尾与`sofa-only.srt`一致。AP和SP继续单列审计。`alignment-validate`回读原始运行、侧车和候选；重跑原有`build-candidate`可为旧候选补生成侧车

句内拆行可调用本Skill的`sofa_phone_evidence.split_phone_line(line, phone_cuts, char_cuts)`。使用从0计数的句内音素偏移，提供对应字符偏移时同时返回各段原文。返回的子句使用各组首尾音素时间，保证正时长和零重叠，供编辑器人工拆句时参考

`candidate-check-sofa.md`保留长于12秒、短于0.3秒的句长复核，并对超过8秒的句子提前提示，并列出`silence_overlap_anomalies`。以分离后的`work/vocals.wav`按20毫秒计算RMS，连续至少1.5秒低于或等于−45dBFS时计为长静音。歌词首尾伸入超过0.8秒或整句跨过长静音区时记录待复核区间。诊断报告区分检查成功和读取失败，保持候选与人工轴由既有流程管理

## 必须停止

- 人声分离失败、时长不一致或输出不是`work/vocals.wav`
- 歌词正文顺序不确定
- 日语读音或音素存在未确认错误
- SOFA音素数量或顺序不一致
- 一句歌词被拉成十几秒或几十秒
- 候选存在重叠、倒序、负时长或空事件
- 抽查已经达到明显不可用程度

停止时只保留诊断候选和证据，不能称为字幕成品，也不能继续压最终硬字幕

## 经验基线

- 同一首MV从原始混音换成BS-RoFormer分离人声后，SOFA入点MAE曾从约4.57秒降到约0.67秒
- 爱美混合片段的演唱部分使用分离人声时，SOFA边界MAE约0.493秒
- 无提示Whisper会漏唱、误识别片头制作文字或产生片尾幻觉，覆盖率不能代替歌词完整性
- 以某支含40条上传方官方原文字幕的MV为基准，纯SOFA综合边界MAE为0.254秒，优于Combined的0.471秒和Whisper的0.748秒
- 同一基准中，双边误差不超过0.5秒的事件数为SOFA 35/40、Combined 13/40、Whisper 2/40
- Whisper终点平均提前0.899秒，现有Combined因继承Whisper终点平均提前0.726秒；纯SOFA起点和终点分别平均提前0.092秒与0.222秒
- 该基准正文原样一致39/40条，仅有引号样式差异；规范化后40/40条一致，因此差距来自时间边界而不是歌词正文
- 结论固定为上传方官方原文正文和顺序优先，时间轴必须对照实际演唱复核；网易云中文仍需匹配，缺少官方字幕且已有歌词时纯SOFA优先，Whisper用于MC和自然口语，Combined只保留为实验诊断


## 机器对齐、候选隔离与人工审定

本节只在确认不存在人工制作的官方字幕时执行

```powershell
python -B $pipeline build-candidate --mv-dir $mvDir

# 只调试单步时使用
python -B $pipeline alignment-prepare --mv-dir $mvDir
python -B $pipeline alignment-preflight --mv-dir $mvDir
```

`alignment-prepare`只把LRC正文顺序、日中正文、角色、读音和音素写入`review/alignment/text-only.tsv`，并证明输出字段不含`start`、`end`、`timestamp`或LRC时间。正式常用词表位于`references/common-readings.tsv`；逐曲特殊读音只在`lyrics/pronunciation-overrides.tsv`写少量确认行，必须绑定行号和原文，不做全歌词覆盖。英文、数字、疑似注音及无法转换的读音会一次列入`pronunciation-review.tsv`，相同原文和问题另按行号汇总到`pronunciation-groups.tsv`。仅在同曲演唱行的原文完全相同且已核读音唯一时复用，多个读音冲突时逐行指定。未解决时停止SOFA，旧音素文件不能绕过检查。只改译文不重写不变的音素序列，人声、音素和工具未变化时复用全长结果，仍核对正文和旧校对稿的对应关系

已知歌词的演唱默认使用纯SOFA。`build-candidate`先自动进入绑定的base Profile并运行真实组件doctor，再用15秒样本验证绑定的BS-RoFormer，生成与源片等长的`work/vocals.wav`，运行SOFA，严格核对正文音素并把AP和SP仅作为静音审计，最后生成可编辑的`sofa-only.srt`候选和审计材料。候选通过结构检查后，复用`review/preview/`中的唯一完整片源，并在同一目录放置与视频同名的候选SRT，播放器打开视频即可自动加载；`candidate-preview.md`同时列出开头、中段、结尾、最长事件和最短事件检查点。本阶段不重新编码视频、不生成ASS、不修改`master.ass`。相同输入已有有效文件时自动复用。MC和自然口语仍显式使用Whisper

Whisper不接收歌词提示、LRC时间、人工字幕时间或时间窗口。SOFA只接收分离人声与无时间音素序列。长间奏、重复副歌、重复短句和喊声只允许用音频事件限制搜索范围，不允许用LRC、VTT或人工字幕时间切段

用户明确要求实验或三路对比时，才分别生成`whisper-only.srt`、`sofa-only.srt`、`combined.srt`和`three-way-comparison.tsv`。三者必须保持独立身份。现有“SOFA起点＋Whisper终点”的Combined策略只作实验诊断，不进入默认流程，不得宣称优于纯SOFA，也不能把相互回填后的结果冒充单独模式

```powershell
python -B $pipeline alignment-validate --mv-dir $mvDir
# 主线程核对完整重复分组及变体，默认不选择单一参考，导出原始SOFA与音频锚点
python -B $pipeline structure-prepare --mv-dir $mvDir --candidate "$mvDir\review\alignment\candidates\sofa-only.srt"
python -B $pipeline structure-audio --mv-dir $mvDir
python -B $pipeline structure-propose --mv-dir $mvDir
python -B $pipeline structure-editor-export --mv-dir $mvDir --target candidate
# 用户明确确认整曲结构候选后才执行
python -B $pipeline build-subtitle --mv-dir $mvDir --candidate "$mvDir\review\structure\structure-candidate.srt"
```

`alignment-validate`检查候选隔离、结构、三路字段和人工`master.ass`保护基线。官方字幕候选由`official-subtitle-build`检查原文正文和顺序不变、修订时间合法及中文齐全。初稿保留`review/preview/`中的完整源视频与同名候选SRT；乐句校对默认交付`review/editor/candidate/`中的原生校对ASS、同名完整视频和波形，视频通过硬链接复用。具体导入和回灌见[编辑器对接](editor-handoff.md)，只有用户明确选择当前整曲候选后才运行`build-subtitle`

`build-subtitle`接受固定初稿候选目录和`review/structure/structure-candidate.srt`。机器歌曲已进入结构校准流程时，只允许采用当前有效的整曲结构候选，并回读参考段、结构及逐行覆盖记录；`subtitle/master.ass`不存在时才建立人工审定入口，存在时拒绝覆盖，后续修改必须直接人工审阅
