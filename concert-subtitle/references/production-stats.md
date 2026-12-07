# 制作耗时与Token统计

用于本次交付版本的制作统计，不监控文件夹、不把文件创建时间直接当劳动时间，不为缺失统计阻塞制作。用户已有可靠统计可直接沿用，只有需要重算时整理本任务证据并调用`production_stats.py`

## 耗时口径

1. Agent工作时间按实际执行回合与工具区间求并集，包含搜索、字幕、封面、检查和必要返修。后台任务延续到回合外的部分凭执行记录纳入，不计回合间等待、睡眠和其他任务
2. 正片、整场预览、分段预览分别记录编码开始与结束。排队、硬件探测及编码后检查不冒充压制时间。只有调用或文件写入证据时标估算，不伪装直接计时
3. 人工按有效内容保存排序；相邻保存相隔不超过15分钟取实际间隔，超过15分钟取15分钟。首次无可靠开始记录取15分钟，有可靠开始则取实际区间，且不早于本轮材料可编辑时间
4. 内容未变化的自动保存、重复导出、复制归档和机器批量写入不算人工修改。用稳定文档ID关联同一稿件的不同路径与版本，内容哈希判重；跨文件仍共用一个人的时间线，不按文件数各加15分钟
5. Agent、压制、人工各自去重后再次求并集得到总耗时，不直接相加。分别保留Agent时间、压制时间及重叠。人工数字标为估算，总数含估算则标`约`

仅观看而未保存的时间不能从修改时间恢复，有用户提供的可靠回看起止记录才补入并去重。缺失或部分记录保持缺口，不填0、不宣称完整总时长。这里的“完整”指已核对本次统计范围的可用证据，人工部分仍按上述方法估算，不声称恢复了所有实际观看时间。统计截止包含本次交付前的检查与返修，后续独立修订、发布和归档另计

## 证据与调用

新运行的GPU任务将实际执行区间保存到`run/runtime/gpu-runs/history`，同名任务重跑不会覆盖历史；排队时间不计入。正片压制回执和预览回执的`started_at`、`finished_at`、`encoding_seconds`记录实际编码，预览位于回执的`encoding`字段，复用视频时保留原记录。统计前按任务归属和阶段选取，不把所有GPU任务都当压制

输入是助手整理的内部业务数据，放`run/evidence`，不要求用户填写JSON。字段如下，所有时间均为包含时区的ISO时间

|字段|内容|
|---|---|
|`scope`|交付版本与统计范围，必填|
|`agent_intervals`、`render_intervals`|`start`、`end`、`source`；估算压制另标`estimated:true`|
|`human_saves`|`at`、稳定`document_id`、内容`sha256`、`origin:"human_edit"`、`source`；可附`previous_sha256`、`available_at`、可靠`started_at`|
|`human_intervals`|有可靠起止证据的人工回看等区间，格式同执行区间|
|`coverage`|分别填写`agent`、`render`、`human`、`tokens`的`complete`、`partial`或`unavailable`；未填默认partial，确认未发生某类工作才可complete且空列表|
|`usage`|每次最终调用的`response_id`或`request_id`、`provider`、`source`及`usage.input_tokens/output_tokens`|
|`gaps`|具体缺口文字数组|
|`zero_work_evidence`|确认某类工作未发生时，以`agent`、`render`、`human`或`tokens`为键记录依据；空记录却标complete且无此依据时自动降为partial，不能用“已包含在Agent里”替代压制记录|

```powershell
python scripts/production_stats.py --input "<concert-dir>/run/evidence/production-input.json" --report "<concert-dir>/run/evidence/制作统计.txt"
```

可选`--evidence`保存计算区间底稿。已有明确任务日志时，可用重复的`--rollout "<selected.jsonl>"`并同时指定`--start`和`--end`读取限定时间窗的执行回合及Token；不得扫描整个账号或把整段历史混进本期。日志缺少起止点保留缺口，跨任务复用的回合先剔除无关范围

反重力使用指定会话的`.system_generated/logs/transcript.jsonl`，通过`--antigravity <会话ID> <日志路径>`读取，可重复指定本期实际参与的会话；不依赖ChatGPT记忆或扫描其他会话。输入口径必须按导出格式选择`--antigravity-input-mode uncached`或`total`，前者把原始`input_tokens`与`cache_read_tokens`相加，后者输入已含缓存、不再加。缺少输出或所需缓存字段保留缺口，按会话与调用ID或稳定步骤编号去重

原始日志只有`created_at`时无法确定执行结束，不用用户输入到最后回复的自然经过时间或相邻步骤间隔猜工作时长。日志若有明确`started_at/finished_at`则按时间窗读取；缺少时保留部分状态，使用本期实际执行回执补充已知区间，仍不冒充已恢复全部Agent工作

```powershell
python scripts/production_stats.py --input "<工程>/production-input.json" --antigravity "<会话ID>" "<日志>/transcript.jsonl" --antigravity-input-mode uncached --start "<含时区起点>" --end "<含时区截止>" --execution-record agent "<选定GPU运行回执.json>" --execution-record render "<选定压制回执.json>" --report "<工程>/制作统计.txt" --evidence "<工程>/production-stats.json"
```

`--execution-record`逐份选择，`agent`读取实际执行起止，`render`只接受带`encoding_seconds`的实际编码回执或预览回执内的`encoding`对象，排除排队和编码后检查。同一编码同时包含于Agent和压制记录时由并集去重，不能因此省掉压制区间。人工记录仍需真实修改来源与哈希，不自动把文件mtime标为人工编辑

Token取每个真实调用的输入加输出，按provider和调用ID去重；只提供最终usage，同一调用不同最终值报冲突。缓存输入与推理输出已包含在总项时不再加，真实重试另计；缺失值不补0，不用费用倒推Token

输出TXT是工程核算记录，保留精确Token、已记录部分与完整范围的区别，不直接粘贴进公开正文。模型、Token、耗时和技能按[多平台文案](publicity-workflow.md)合为一个自然段，适用的中文渠道来源或官方中字、视频来源依次在下方各占一行；纯自行翻译省略歌词来源行。模型使用经记录核实的公开名称与版本，完整内部标识、推理档位及工具分工留工程；Token用万／亿简写，耗时按整分钟四舍五入。详细区间、重叠、覆盖状态和缺口只留工程记录，内部部分统计仍保持部分状态，不自动改写历史稿件
