# 歌曲结构、乐句复用与交叉检查

精修时间轴之前，先结合整曲歌词与实际音频判断段落顺序、重复、增删与变奏，记录在review/structure/整曲结构.txt。结构由执行者分析，不要求用户填写，不预设一定重复三次。现有全曲SOFA初稿继续提供独立时间依据；本轮先减少重复精修，不声称省去了整曲对齐计算

## 开始与初稿

```powershell
python -B $pipeline structure-start --mv-dir $mvDir
# 执行者完成整曲粗结构，随后沿用官方字幕或SOFA初稿流程
python -B $pipeline structure-prepare --mv-dir $mvDir --candidate "<初稿.srt>"
```

默认准备完整歌曲的reference.srt和review/phrases.tsv，冻结source-events.tsv作为独立初稿。按整曲歌词顺序、连续相似句、相邻起音和变词位置草拟乐句。连续喊唱优先整块比较，夹在相同歌词之间的增句在其他遍留空。遇到不同词但节奏相似的段落，结合音频核实，补足漏组。各遍边界是搜索窗口，默认reference=no、group_complete=no，自动填写的evidence标明待音频核对。核对出现次数、区间和变词后更新依据，只有整组完整才填group_complete=yes。自动草稿不能直接指定为参考

已有人工文件不覆盖；原始歌词、译文、顺序和事件数保留。初稿正文或断句变化后，保留现有校对稿并重新匹配受影响的句子，不能旧编号直接套新字幕。没有重复时也保留完整歌曲，按普通精修继续，不增加结构审批

## 乐句对应表

每行是一组对应乐句中的一次出现，字段如下

|字段|含义|
|---|---|
|group、occurrence、label|对应组、该次出现的唯一标识、可读名称|
|cue_ids|初稿中稳定事件ID，多个位置用竖线分隔，缺句用短横线占位；不等同于在线编辑器句ID|
|start、end|音乐窗口首尾，使用完整视频时间；根据音频核实，不把字幕自身首尾假装独立音乐证据|
|anchors|可选内部音乐锚点，用竖线分隔，严格递增；首尾无需重复填写|
|reference|每组最多一个yes，其余no；不同乐句可以选不同出现位置|
|evidence|实际歌词、音频特征及上下文支持对应关系的依据，未核实留空|
|voice_mode、performer|solo、group或unknown；歌者用已确认身份或本曲稳定匿名ID|
|voice_status、voice_evidence|candidate或confirmed及其独立音频、连续音画或用户纠正依据|
|variant、variant_note|可选same、variant、unknown及变体依据，未填按unknown处理|
|group_complete|可选yes/no，核对整曲所有出现位置后才填yes，未填不默认参与平均|

优先按完整乐句或几个有明确对应位置的句子建组，不强制完整一番/二番作为唯一模板。一个副歌多了一句，可在其他轮次相应位置留空，其余句照常复用；同一首歌内每句只能属于一个区间。不同词数或断句数量应显式对齐位置，不能按行数自动平分或错位补齐

默认reference=no，完整分组和每遍原始SOFA送入现有编辑器并列校对，在共同音乐坐标上计算平均建议，预览后由操作者选择采用。仅明确需要旧版参考推广时才选最清楚的一次，不默认第一遍正确。保留整曲上下文，编辑器始终使用完整视频，用户已有人工修改优先保留

## 独立音频对应

```powershell
python -B $pipeline structure-audio --mv-dir $mvDir
```

使用现有SOFA环境。已核对来源的全曲SOFA工程先以10毫秒步长比较原声与分离人声的分窗频谱。两轨位移不一致、节奏变化较大或无分离人声时，再以色度DTW与独立MFCC路径交叉核对，默认步长50毫秒，长窗口可能增大步长。查看audio-pairs.tsv与audio-correspondence.txt，具体判据见[重复段资料](repeat-evidence.md)

只对原始SOFA工程的异常边界做局部复算。相同歌词须有另外两遍可靠音频对应且预测接近，节奏异常须有前后起音及本遍人声支持，长尾音须有能量和频谱变化。将待复算片段合并成一次SOFA任务，核对正文音素，再判断起止是否受截取边缘影响。输入、工具或音频未变时复用对应结果。原始时间、预测、局部结果和采用依据写入edge-review.tsv。structure-propose只更新未人工修改且不会产生重叠的候选，保留reference.srt和原始SOFA。交接时核对transfer.txt，仍需全曲校对

映射点严格递增，分窗位移仅覆盖双方可比区间，遇到静音或太短片段保留局部复核。输出平均特征距离和锚点数量供执行者判断，不把距离数值冒充已校准的概率。录音室重复、现场速度变化、升调、改旋律均要核对结果；不合适的关系留空或拆成更小乐句，不强套模板

首尾范围只负责限定搜索，句首句尾必须位于真实演唱位置。不要把每句自身的字幕首尾当作它唯一的两个音乐锚点，否则交叉检查会退化为自我验证

音频映射绑定当前素材位置、大小、修改时间及乐句表；材料变化时拒绝旧映射。没有DTW映射时可用明确的内部音乐锚点，最后才用首尾比例生成粗候选，并明确标为boundary_ratio_only，不当作精确音频对齐

## 复用、交叉检查与演唱归属

```powershell
python -B $pipeline structure-propose --mv-dir $mvDir
```

默认reference=no时，此命令把编辑器回灌后的reference.srt保存为整曲structure-candidate.srt，不自动复制或采用平均。显式设置reference=yes的旧版推广才按参考句映射其余段落。目标自己的中文、原文、独有句及已有人工时间改动始终保留，不把变奏或缺句扩散成全曲重做

交叉检查另外使用不可变source-events.tsv，对每次出现排除自身，再由其他各遍独立原始时间和音频关系预测其位置。crosscheck.tsv记录预测、起止偏差、其他遍之间的分歧及证据类型；参考句同样接受检查。只有两遍时只能显示不一致，不能判定哪一遍正确；多遍一致也需要结合实际发声

transfer.txt列出映射、人工保留、独有或待核对数量及主要差异。没有自动错误阈值、自动裁重叠或自动批准。候选允许保留局部冲突用于编辑，最终审定仍检查正时长、零重叠和媒体范围

演唱归属与时间结构分开记录。先区分单人、接唱、齐唱，再以多处清晰独唱建立稳定歌者参照；同一结构换人时保留各遍不同身份。结构推断、单张近景或音频相似分数本身不能把candidate变为confirmed。识别信息随编辑器角色与备注交付；本轮没有自动声纹分类或正式ASS分色功能

## 使用现有字幕编辑器

按[编辑器交接](editor-handoff.md)将整曲参考或候选导出为原生校对ASS，配好同名视频和波形，读取实际保存的reviewed.ass再导回。使用原有一次整曲确认，不增加另一张审核表或独立网页

```powershell
python -B $pipeline structure-editor-export --mv-dir $mvDir --target reference
# 用户已有修改或执行者参考校准后，读取实际保存稿
python -B $pipeline structure-editor-import --mv-dir $mvDir --target reference --reviewed "<已保存参考.ass>"
python -B $pipeline structure-propose --mv-dir $mvDir
python -B $pipeline structure-editor-export --mv-dir $mvDir --target candidate
python -B $pipeline structure-editor-import --mv-dir $mvDir --target candidate --reviewed "<已保存整曲候选.ass>"
# 只有用户明确确认当前整曲候选后才执行
python -B $pipeline build-subtitle --mv-dir $mvDir --candidate "$mvDir/review/structure/structure-candidate.srt"
```

只改候选SRT需要刷新原片旁字幕时使用structure-preview，不重新生成映射覆盖人工调整。官方字幕路线沿用冻结原文与顺序的核对，官方中文不因结构分析重新查网易云

## 旧整轮工程兼容

旧structure.tsv、selection.tsv、reference.srt及usage.tsv保持可读，显式structure-prepare --cycle沿用原有完整一番/二番工具，不就地转换已编辑工程。旧模式的structure-rhythm仍提供拍数候选。新任务默认乐句模式，不再要求完整主歌到副歌才能开始复用；这项调整仅在MV Skill实施，演唱会流程未同步更改

已有分离人声时，新建分组可结合起音间距和人声音高轮廓寻找异词段落。增删位置两侧分开寻找双轨锚点，无法定位的区间保留原始值继续复核。两遍边界相差超过420毫秒时，结合两处人声停顿标记可疑值，证据不足时暂停平均。候选仍须核对换词、缺句和各遍实际起止
