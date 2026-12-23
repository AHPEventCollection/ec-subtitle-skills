# 重复段资料接口1

制作端供给资料，现有字幕编辑器负责并列查看、平均预览、选目标、应用、撤销和原渠道保存。正常新任务先完成粗结构、全曲SOFA、完整分组、独立音频对应，再导出；默认不复制某一遍作为标准答案

## 原始SOFA与当前时间隔离

build-candidate及alignment-sofa转换在核对完整歌词音素后保存review/alignment/raw-sofa/下不可变运行记录，raw-sofa-current.txt指向当前记录。run_id由HTK、无时间歌词输入和完整媒体摘要决定，复用相同已验证音素输出仍属同一次来源，不伪称重新推理

记录保留最初逐句start/end和正文，编辑后的reference.srt、结构推广结果及当前在线字幕都不作为machine输入。导出核对完整媒体、HTK及无时间歌词输入，并核对当前句序与原始歌词；缺少来源只交付普通分组，来源失效或拆并句后拒绝套用。老工程需要从原HTK重新转换确认来源，不能给现有人工字幕补贴raw-sofa标签

## 完整分组

phrases.tsv原字段兼容，新增可选variant、variant_note、group_complete。variant为same、variant或unknown；group_complete为yes或no，只有执行者核对整曲所有出现位置后才填yes，未填按未完成处理。自动重复文字草稿不能证明完整性

组内所有出现位置进入regions，包括变体、缺句和失败段；同一cue_ids索引为同一槽位，缺句用null。变体和unknown默认不参加平均，未核对完整组默认participate=false。完整性不减少界面计数，也不改变人工确认状态

## 音频映射与可靠性

structure-audio使用现有SOFA环境。dual-spectrum-v1按10毫秒步长，在不同位置独立计算原声和人声的频谱位移，至少两个分窗且覆盖半数窗口，检查位移聚集程度、相关强度和时间跨度。编曲变化时，至少三个双轨窗口一致才可追加一个相符的人声窗口。通过后用各窗锚点分段换算，只对有支持的区间给出建议。正文相同且另外两次独立预测相差不超过420毫秒时，才把明显离群的边界送入局部SOFA核对

双轨证据不足时，FFmpeg按完整媒体时间轴补齐音轨起始偏移，以色度DTW建立严格递增对应，另用MFCC独立特征路径复核，不读取字幕边界作为字头锚点；字幕给出的窗口仅限定搜索范围

chroma-mfcc-v1保守检查要求至少8个非端点锚点，至少90%的两条路径偏差不超过2个实际分析步长，中位差不超过1步长，所有局部速度在本遍中位速度的1/3至3倍内。通过才标reliable，否则candidate；这是可用于平均的机器对应检查，不是发音或听校正确率。报告保留实际步长、路径一致比例、中位差及速度检查结果，不为得到平均建议放宽未通过项

每组第一遍音频仅用作共同坐标原点，其字幕不作为答案；其他遍用分段锚点换算，超出范围不外推。原始边界超出本遍窗口或三遍以上的时长超出同槽位中位时长的三倍或不足三分之一时标suspect。只有两遍且时长比超过二倍时两遍均标suspect，保留真实原值和原因，不把长尾静默裁短。编辑器还会按其接口执行边界MAD及整曲重叠检查

确有额外音频复核时，执行者可填写review/structure/audio-anchor-review.tsv，字段为group、source、target、quality、evidence、audio_sha256。quality允许reliable、candidate、unreliable；evidence记录实际复核方法和结论，audio_sha256必须等于当前audio-pairs.tsv摘要。合成测试与人工听校必须明确区分，不能仅因需要平均而升级可靠性；新音频分析后旧记录会失效

## 输出与编辑器合同

structure-editor-export在原生校对ASS的groups里写入comparison，并附同源groups.json。后者只供软件导入，不作为用户结论

- 顶层source_sha256使用当前工程来源摘要，句子使用该工程稳定ID
- group.comparison提供schema=1、source_kind=raw-sofa、alignment_complete、真实run_id和common_duration；全曲SOFA完成与整曲分组完整性分别记录
- region.comparison提供variant、variant_note、可选participate、machine及mapping；machine按稳定句ID保存最初独立SOFA的起止、状态和原因
- mapping提供kind=audio-anchors、quality、实际source、resolution_seconds，以及严格递增的common/absolute点；不以比例缩放代替音频证据
- waveform.json保持独立，同名并使用完整媒体时间基准，峰值不塞入ASS
- packet上限1MB；编辑器维护最近20条applications，制作端往返保留，不覆盖machine或mapping

## 已有工程

使用原接口回读的工程状态和执行者核对的line、cue_id两列映射，运行structure-editor-evidence生成可导入资料。原始歌词ID与在线稳定ID分开，不能默认等于当前行号；对应正文、已有分组槽位或原始资料冲突时先合并人工工程。命令只写新资料包，实际在线保存仍需既有授权工具通过revision保存并GET回读，不新增上传或部署行为

## 验证范围

测试覆盖原始边界与当前人工时间隔离、缺句与变体、平均计算、重复导入、参与及采用记录保存、原始资料变更拒绝、过期锚点拒绝、异常长尾保留和原生ASS往返。真实两首案例另报告可产生平均的槽位及被阻止的应用；不把生成建议等同于采用，也不把协议验证等同于听校
