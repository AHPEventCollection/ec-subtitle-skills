# MV归档音频索引

仅在本地项目使用归档音频索引且本次归档核验完成后调用，不改变归档授权、单曲目录布局或Google Drive上传范围。索引为归档根的`_audio_index`，不纳入单曲副本

```powershell
python scripts/mv_audio_index.py update-mv-index --archive-root "<单曲归档根>" --mv-dir "<新增归档目录>" --ffmpeg "<ffmpeg>" --timing-source sofa --timing-evidence "<归档内已核对的SOFA轴证据>"
```

省略`--mv-dir`增量检查全部目录，媒体SHA256未变且指纹完好时跳过计算。新增、变更或损坏记录在索引暂存区完成后替换，catalog原子写入；只使用本Skill自带业务代码与既有NumPy/FFmpeg

默认选根目录正式媒体及最新版本ASS/SRT，其次工程master。多份不同媒体须`--media`指定；`--subtitle --artist --title`用于已核定的文件与身份。索引保留`final_ass/final_srt/eng_master/eng_candidate_only/none_or_danmaku_only`状态；候选及仅弹幕不可复用

新MV归档默认一步完成指纹维护与轴来源登记，不留第二次人工补跑。回读工程确认最终字幕已审定且来自SOFA或官方字幕实测轴后，同一条命令传入`--timing-source sofa`或`--timing-source official_measured`，并用`--timing-evidence "<归档目录内实际来源核对文件>"`绑定依据。未核定时只维护指纹，不填造轴来源；LRC时间不登记为可投影轴。媒体或字幕变化使旧来源绑定失效，按实际新稿重新核对登记

两个旧schema保持兼容，只添加可选字段。EC端按录音匹配、毫秒级细相关、窗口内双语完整性、零重叠及边界门禁消费。行宽超36保留切片并列人工拆句复核，不回退SOFA。单语ASS、硬字幕保留场景或不可区分重复段落不能仅凭`reusable_subtitle=true`直接出片

用户已明确确认具体版本的字幕校对完成时，直接登记该结论，不以候选文件命名或旧表空白要求重做。无法核实最初机器来源的人工审定轴使用`--timing-source human_reviewed`，证据保存用户原话、归档版本和文件哈希，允许放`_audio_index/evidence/`并在同一次增量更新传入。现场和MV分别登记；已校对单语字幕配原生硬字幕仍走对应hardsub分支
