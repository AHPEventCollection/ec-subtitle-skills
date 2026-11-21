# 演唱会区间识别任务

根据`{{setlist_path}}`和预检后的`{{audio_path}}`识别全部歌曲、MC与串烧区间，输出`{{sections_path}}`。先运行`transcribe.py concert`与`suggest_sections.py`取得候选，再逐段核对

要求：

1. 保持歌单顺序
2. 与某首歌有关的一句讲话随歌建包：报下一首归下一首，唱完致谢归刚结束的一首，曲内喊话留在本曲。把歌曲区间延伸到包含该句，事件用speech并以Whisper处理；不纳入SOFA歌词。连续独立谈话或独立广播另建MC，不能只按秒数、转写行数或离哪首近决定归属
3. 每段写入开始、结束、证据来源和按实际证据分别给出的0至1置信度；不给全部分段填同一个值，不用整秒占位
4. 音频识别和定位只使用独立音频
5. 允许查看源视频确认画面转场，但不得把视频直接交给ASR
6. 低置信、相似副歌和疑似错段必须标记，不得自行假定
7. 不生成正式字幕
8. 串烧用`type: "medley"`并列出`medley_sources`，不把有唱词的串烧当作过场
9. 区间外的每段时间写入同级`gaps`并写明`disposition`；尚未弄清的保持`undeclared`
10. 非字幕工作包的展示区间写入同级presentation.timeline_extras，每项为type（recap/transition/mv）、start、end，不得与sections重叠；展示配置不替代字幕覆盖审计或批准
11. 进度条与展示分类的配置见[工作流阶段A](../references/workflow.md#阶段a开工准备)与阶段F，不在本模板另列参数

输出格式必须能被`index_concert.py --sections`直接读取
