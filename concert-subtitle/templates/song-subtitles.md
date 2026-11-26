# 歌曲分段任务

先读[片源画面歌词优先](../references/source-picture-lyrics.md)。有成体系可用画面歌词时，直接整理工作歌词、翻译和事件，通过`source_caption.py adopt/verify`采用画面时间；跳过下列SOFA专用步骤，继续正文覆盖、讲话检查、分色及逐段审核。只有缺少可用字幕时间的部分进入下列机器路线

SOFA前对照现场补齐反复、应答与尾段；单句异常拉长先检查是否把多次演唱挤成一行，按已核实唱词修正后重跑该曲。曲前报曲、曲中喊话、曲后致谢保留在本曲的speech事件，不交给歌词对齐器

只处理`{{section_dir}}`

1. 读取`input.json`、`audio.flac`和已知歌词，用`draft_song.py table/apply`生成每行一条的未定时事件
2. 先在工作副本按[歌词分段标准](../references/quality-gates.md#歌词分段标准)完成分段，保留原始来源；随后保持工作歌词正文、数量和顺序，歌词事件的`role`为`lyric`或省略
3. 按[SOFA执行与交付核验](../references/song-sofa.md)用`song_sofa.py plan`生成无时间音素、`run`执行人声分离与SOFA、`adopt`写回逐句起止，并逐条处理回执中的异常长短句。ASR只辅助内容与区间识别，不能替代或回退为歌曲时间轴
4. 时间相对正式分段起点
5. 歌词事件完成后运行`detect_embedded_speech.py`，检查开场前、间奏和收尾的歌词外讲话候选
6. 只有复核过的讲话才可加入`events.json`，必须标记`role: speech`、保留ASR证据并补齐中文翻译
7. 多人演唱按[演唱归属](../references/singing-attribution.md)处理单人、接唱、合唱和未知，结果写入事件的`singing_parts`；不得仅凭镜头或句式确认身份，不改变原文、中文或时间轴
8. 写入`events.json`和`report.json`，运行SOFA实际输出核验及分段gate后才能导出检查稿；不能以词级ASR、零重叠、可解码或待人工听校代替
9. 完成实际审核后才能批准结果，含演唱归属字段时同时完成`singing_attribution`审查点
10. 需要GPU时只通过Skill的GPU队列

直接完成整首歌，不先做代表段或等待结构推广。完整分段做好后，只有该曲存在合适结构时才单独考虑复用，不把复用作为本段或其他歌曲的前置任务

禁止使用ASR文本替换已知歌词，禁止在纯伴奏区提前显示歌词
