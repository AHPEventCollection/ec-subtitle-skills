# MC分段任务

只处理`{{section_dir}}`

1. 读取`input.json`和`audio.flac`，用`draft_mc.py table`从分段转写生成切句表
2. 在表中校对日文并翻译为中文，不要的行标`drop`写原因，再`draft_mc.py apply`
3. 每条事件同时写入`source_text`和`translation`
4. 中文显示在日文上方
5. 专有名词和低置信内容写入`report.json.review_flags`
6. 疑似3人以上、交叠、快速抢话、说话人不可靠、画外音或人群插话也写入`review_flags`
7. 时间相对正式分段起点
8. 不用事件数、长句数量或零重叠声明断句质量已经改善
9. 完成实际审核后才能批准结果

完成MC复杂度评估前，所有事件都只是听写草稿。高风险MC不得自行执行
正式词级重排，也不得把静态画面与ASR词时间描述成音画或音节级确认
