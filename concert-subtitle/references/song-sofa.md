# 歌曲SOFA执行与交付核验

先执行[片源画面歌词优先](source-picture-lyrics.md)。本页的SOFA强制要求只适用于缺少可用片源歌词时间的歌曲；已采用画面时间的段在导出、批准和合并时核验`source_caption_timing`证据，`batch`核验后跳过，不要求伪造或补跑SOFA基线

机器工序必须在交付检查稿前完成。Whisper提供内容和区间辅助；核实本场实际唱词后，人声分离与SOFA生成歌词逐句起止，不允许以旧ASR轴、LRC轴、均分或下一句开头估算替代。MC不走本流程；歌曲和串烧内`lyric`和`lyric_adlib`都必须覆盖，已核实的`speech`沿用MC／讲话证据。串烧的回执绑定每首来源曲的歌词副本（`lyrics_01`、`lyrics_02`…），只有演奏或讲话、没有唱词事件的串烧不需要SOFA

## 执行

入口是本包`scripts/song_sofa.py`，无需借用其他Skill或伪造音乐台期号。复用项目绑定的separator与sofa隔离环境、现有模型和GPU单槽，缺依赖停止，不自动下载安装

先完成本场唱词、现场删唱／改词及日中翻译的工作副本，保留原歌词。按当前事件ID为每句整理模型支持的无时间音素，专名、英语及其他语种必须核实实际唱法与模型音素表；未确定读音先解决，不把已有时间轴当作音素输入，不要求用户替执行者准备内部文件

内部`plan.json`只含当前工作包`input_hash`及`lines`，每行严格使用`id`、`source_text`、`phones`，例如`{"id":"line_01","source_text":"あい","phones":["a","i"]}`。不接受start/end；句内只填实际发声音素，SP由执行器在句间加入。正文与事件一致，包括重复、即兴句和实际采用的断行

### 音素计划

`plan`从当前歌词事件生成计划，不需要手写：先套用读音表，再由pykakasi转成平假名并映射为模型音素（常见读音与代词“君”按`きみ`处理）。助词は、へ按实际发音读作`wa`、`e`：单独成词或位于词尾时自动改读，`へと`、`への`等接在词后也自动处理；ははは、いろは等词本身的は保留。pykakasi把助词并入后续词时（如`花火はきれい`、`きみへの`）无法可靠区分，计划的`readings.json`会列出每句读音，核对后在读音表写明整句或短语的唱法。读音表每行为`原文<TAB>假名读音`（也接受`原文|读音`），英文按整词、不分大小写匹配，读音必须全部是假名。仍有英文或无法映射的字符时，`plan`一次列出全部未定句子到`evidence/sofa-plan/unresolved.json`并停止，不猜读音；在读音表补上实际唱法后重跑。读音表属于本场资料，放在单场`input`下

```powershell
python scripts/song_sofa.py plan --section-dir "<section-dir>" --readings "<读音表.tsv>"
python scripts/song_sofa.py run --section-dir "<section-dir>" --plan "<section-dir>/evidence/sofa-plan/plan.json"
python scripts/song_sofa.py adopt --section-dir "<section-dir>" --receipt "<run返回的receipt.json>"
python scripts/song_sofa.py verify --section-dir "<section-dir>"
python scripts/song_sofa.py batch --concert-dir "<concert-dir>" --readings "<读音表.tsv>" [--section <id>] [--adopt]
```

`batch`对选定歌曲依次执行计划、对齐和（可选）采用，单首失败不影响其他歌曲，结果汇总写入`run/evidence/sofa-batch`。不要另写批处理脚本拼装回执

### 执行

`run`从工作包独立音频裁出完整正式区间，正确扣除上下文原点，执行BS-RoFormer与SOFA。每轮使用新的`evidence/sofa/<时间-编号>`，保存输入哈希、执行参数／回执、原始HTK和逐句映射。它不覆盖events、人工字幕或用户待检查文件

- 人声分离复用：同一音频、同一区间与同一模型已有成功的分离结果且文件哈希未变时直接复用，回执记录复用来源；`--no-reuse-separation`强制重做
- 气声检测档位：默认`ladder`先用`LoudnessSpectralcentroidAPDetector`，实际输出未通过核验时只换为不检测气声再试一次；每次尝试及拒绝原因写入`attempts.json`与回执，被拒绝的输出留在原处，绝不当作成功结果。`--ap-detector default|none`固定单一档位。降级只改变气声检测，不改变唱词、音频或区间
- 异常长短句：回执的`timing_anomalies`列出长于12秒或短于0.3秒的句子。技术核验通过不代表这些声学边界正确，采用前必须逐条处理
- 长静音复核读取本次BS-RoFormer分离的`vocals.wav`，按20毫秒采样块计算RMS。低于或等于−45dBFS并连续至少1.5秒时计为长静音，歌词首尾伸入该区超过0.8秒或整句跨过该区时，在回执`silence_overlap_anomalies`列出事件、静音区间、交叠时长和类型。`silence_scan`区分实际扫描与读取失败，诊断只供人工复核

`adopt`只向未批准的内部草稿采用时间，严格匹配全部歌词ID、正文和顺序，先保存events/report原件；中文和演唱归属不变，状态转为stale，不自动批准。已有人工回灌记录或已批准结果拒绝自动采用，不能为让工具通过而删除这些记录

## 核验与导出

`verify`与所有歌曲交付入口重新读取实际文件，不只信任“SOFA完成”标记

- 工作包、当前音频与歌词、音素输入、执行回执、原始HTK和逐句结果的哈希必须一致
- 原始音素必须完整匹配本场唱词，顺序正确、正时长、不重叠、不越界；逐句时间由对应首尾音素重新计算
- 新回执把`line_phones.json`的哈希纳入核验。回读由HTK重新构造侧车，逐句核对ID、正文、音素数量、标签顺序、原始100纳秒刻度以及与`aligned.json`完全一致的毫秒首尾。旧版回执沿用原始HTK和逐句结果核验
- 需要用音素辅助拆句时，从本Skill的`sofa_phone_evidence.py`调用`split_phone_line(line, phone_cuts, char_cuts)`。切点为句内从0计数的边界偏移，字符偏移由编辑者提供与音素的对应关系。可只提供音素切点以取得时间和音素分组。返回正时长、零重叠的候选子句，供编辑时参考
- 当前交付事件的歌词ID、正文、数量、顺序和起止必须与上述结果一致，不能SOFA跑过以后又用Whisper轴
- 导出前还重新执行歌曲技术gate，导出后回读实际ASS与预期内容、起止一致，编码期间输入变化也会拒绝成功回执

逐段、整场候选、轻量预览共用检查；重复段样片、结构检查与演唱会改轴审核包也必须先验证当前SOFA基线，不能作为漏跑对齐的旁路。批准与正式合并同样重新核验，旧passed或approved记录不能绕过。老工程不会被自动改写，但无有效SOFA证据的歌曲不能继续导出新检查稿

旧结构推广或重复段传播若改变了歌词时间，不能只凭传播批准再次交付；先处理为本轮有效SOFA轴，或在用户确实交回同正文整段ASS时通过下述人工改轴入口绑定人工结果，不能把自动传播当作人工改轴

技术核验通过后，总控仍须核查现场唱词覆盖、异常长音／短音、重复段错配和英文段落；SOFA成功不保证每个声学边界正确，异常须先处理，不能直接留给用户补完。最终人工播放与听校沿用项目权限，不伪造已听校状态

## 人工改轴

用户明确交回的逐段同正文ASS可使用`accept-retime --section-dir "<section-dir>" --reviewed-ass "<人工ASS>"`。入口要求已有有效SOFA基线，逐条核对人工文件的正文、数量、顺序与合法时间，保存人工文件及内部旧稿，绑定原SOFA回执后回灌歌词时间，再执行gate与审核

这不是机器改轴豁免。不得把助手自己生成的ASS冒充人工文件；后续导出重新回读该人工副本。翻译、分色可继续修改，但不能静默覆盖人工时间；内容／句数改变需单独维护对应唱词与对齐，不用一张人工批准标记跳过缺失SOFA
