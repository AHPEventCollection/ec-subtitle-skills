# EC Subtitle Skills

面向日中双语字幕制作的Agent Skill合集，每个Skill都可以从仓库子目录单独安装

当前公开`music-video-subtitle`和`concert-subtitle`，`ec-music-subtitle-align`的公开发布状态单独维护

## 项目归档约定

执行归档前先读取当前项目AGENTS.md及其指定的归档规则，确认实际内容分类、归档位置、文件夹命名、保留范围与清理授权。具体路径及个人约定由使用者在本地项目维护，公开Skill使用路径占位符

保存并核验成品、必要材料和人工修改后，仅按项目规则或本次用户指令已授权的范围清理。归档工具完成复制不自动增加删除权限，其他任务及工作区外原始素材保持原位

## 当前可用

MV和演唱会均先检查片源画面是否已有成体系歌词。可用时直接沿用正文、断句、顺序与显示时间，只补缺失部分；没有可用依据的部分才进入歌词查询和机器对齐，两个Skill各自保留独立流程

|Skill|适用范围|单独安装|
|---|---|---|
|[`music-video-subtitle`](./music-video-subtitle/)|单曲MV、官方Music Video和短篇音乐影像的官方字幕优先、机器对齐、人工复对、预览、压制与交付|`https://github.com/AHPEventCollection/ec-subtitle-skills/tree/main/music-video-subtitle`|
|[`concert-subtitle`](./concert-subtitle/)|整场演唱会的本场资料查询、素材分析、歌曲与MC双语字幕、轻量预览及正片交付|`https://github.com/AHPEventCollection/ec-subtitle-skills/tree/main/concert-subtitle`|

## 安装

MV字幕Skill当前版本为`2.25.1`，演唱会Skill当前版本为`0.26.0`，两个Skill独立安装、独立使用

MV 2.25.1修复Bilibili视频因缺少`live_status`字段被`--require-vod`误判首映的问题

MV 2.25.0新增统一前置入口`mv_pipeline.py start`，自动识别YouTube与Bilibili链接并推导工作区，一次完成片源获取或复用、有效音轨硬校验、官方字幕核对、12帧画面初筛与编辑器全片波形，拦截作者主页/频道链接和无声画面估轴

MV 2.24.0增加连续乐句分组、换词与缺句对照、双轨频谱核验和局部SOFA复算，复用同一片源的分离结果和画面抽样，支持固定硬字幕原生帧边界核对

MV 2.23.3按全局下载器的末次结果区分登录提示与媒体中断

MV 2.23.2要求在实际交付的校对目录中验证字幕、视频和波形的配对

MV 2.23.1明确新做字幕或重新对轴都要交付[同名波形](music-video-subtitle/SKILL.md#编辑器波形)，包括为B站已有投稿准备歌词弹幕

MV 2.23.0新增无时间戳本地待译表（`lyrics-prepare`/`lyrics-apply`）、画面硬字幕落地命令（`picture-lyrics-prepare`/`picture-lyrics-frames`/`picture-lyrics-build`）与仅中文叠加模式，并同步更新中文字幕渠道来源署名规则及归档音频增量索引

演唱会0.26.0完善Whisper重叠窗口转写和MC改字保轴。演唱会0.26.0与MV 2.22.0均保存SOFA音素级时间证据，供人工复核

演唱会0.25.0补充局部水平避让、反重力日志与执行回执统计、MC时间偏差诊断、歌词复用与缺口处理，并修复波形硬链接依赖和转写末尾时长边界；保留0.24.1已有的GPU预览编码

本次版本更新包括片源字幕优先、画面时间证据复用及成品集中交付；MV同时明确异盘与统计规则的适用范围，并支持按使用者项目配置预检视频号短标题

- 歌曲、MC、回顾、过场及MV共用时长比例进度条，MC权重3且限宽，MC标签常驻，未播白色40%透明，已播金色全高填充
- 多人歌曲按音画证据识别单人、句内接唱、合唱及未知，审核与正式ASS统一消费分色字段，不限定人数；不是自动多人MC识别器
- 两个公开Skill各自提供字幕制作、B站歌词弹幕与三平台文案路由，单独安装即可读取完整流程；MV原有视频号交付范围保留
- 字幕后交付各目标平台标题、正文、来源、使用模型、具体Skill名称与主次版本署名、话题和独立章节评论；B站简介不放章节表
- 发布时提醒微博、B站、小红书可编辑章节，至少核对开场和结束，保存后回读；个人栏目格式、账号和实际编辑入口由本地项目维护
- 终版优先实测并使用NVENC、QSV或AMF硬件编码，不可用时明确回退CPU
- 最终视频、字幕、文案和全部封面集中在同一个成品文件夹；通过项目本地`.subtitle-render.json`配置整套输出根目录，MV默认沿用本曲output，不要求异盘；演唱会整套成品与片源异物理盘。演唱会可用`--output`指定成片及配套交付目录
- 制作耗时与Token统计仅适用于演唱会；MV不采集、不输出这两项
- 外置成片通过压制回执纳入归档校验，本地路径配置和媒体不随Skill发布

在Codex或其他支持Agent Skills的工具中提供Skill目录链接

```text
帮我安装这个Skill：https://github.com/AHPEventCollection/ec-subtitle-skills/tree/main/music-video-subtitle
```

使用Codex内置安装器时，也可以只指定这个目录

```powershell
python install-skill-from-github.py --repo AHPEventCollection/ec-subtitle-skills --path music-video-subtitle
python install-skill-from-github.py --repo AHPEventCollection/ec-subtitle-skills --path concert-subtitle
```

安装只需复制所选Skill目录，不依赖仓库根目录业务代码；演唱会可使用`https://github.com/AHPEventCollection/ec-subtitle-skills/tree/main/concert-subtitle`

## 目录结构

```text
music-video-subtitle/
├── SKILL.md
├── agents/openai.yaml
├── scripts/
├── references/
├── tests/
├── runtime-requirements.json
└── LICENSE
```

具体字幕项目、媒体、模型、CUDA、FFmpeg、虚拟环境、缓存、Cookie和本地运行时配置不进入公开仓库

## 运行时

业务代码随Skill发布，Python环境、模型和工具保存在Skill目录之外

Skill自带`runtime_manager.py`和完整依赖合同，运行时可先执行检查

```powershell
python music-video-subtitle\scripts\runtime_manager.py doctor --project-root "<mv-project-root>" --task official-subtitle
python music-video-subtitle\scripts\runtime_manager.py doctor --project-root "<mv-project-root>" --task youtube-download
python music-video-subtitle\scripts\runtime_manager.py doctor --project-root "<mv-project-root>" --task song
```

已有可用运行时会自动复用，缺少依赖或模型时先生成安装计划并报告内容、预计空间、来源和候选位置，不静默安装

## 验证

```powershell
python -B -m ruff check --no-cache music-video-subtitle\scripts music-video-subtitle\tests
python -B -m unittest discover -s music-video-subtitle\tests -v
python -B quick_validate.py music-video-subtitle
python -B -m ruff check --no-cache concert-subtitle\scripts concert-subtitle\tests
python -B -m unittest discover -s concert-subtitle\tests -v
python -B quick_validate.py concert-subtitle
```

## 许可证

本仓库及可独立安装的Skill采用[MIT许可证](./LICENSE)
