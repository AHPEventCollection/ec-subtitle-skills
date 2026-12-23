# MV取源与范围细节

## 完整任务图

```text
官方链接（YouTube/Bilibili）或已有片源
  → 运行`mv_pipeline.py start`一次完成取源/复用、音轨核验、官方字幕检查、12帧画面初筛与编辑器波形
  → 查看12帧接触表判断片源画面是否有成体系可用歌词
  ├─ 有 → 直接整理画面正文、断句、重复顺序与显示时间
  │       → 复用同版本一致软字幕轨或从画面整理，只补缺译文及局部疑点
  │       → 现有编辑器候选校对，不重跑完整歌词查询、分离或SOFA
  └─ 无／局部缺失 → 对缺失部分检查可提取的人工官方字幕
          ├─ 有 → 沿用官方原文与初始时间，只补缺译文及修正边界
          └─ 无 → 查询歌词，分析结构与演唱归属
                  → 无外部时间轴输入审计，人声分离与SOFA
                  → 必要的重复段交叉检查、编辑器校对
  → 候选人工确认并明确决定是否直接出片
  → master.ass人工审定
  → 标准ASS与典型场景预览
  → 递增版本压制与机器检查
  → 成品人工抽查
  → 已定稿文案与官方封面自动落到同版本output
  → 交付检查

任意阶段收到操作人员归档指令 → 保存当前文件并核验 → 按已获授权范围清理
```

目标发布平台不是前置输入。公开前已经能完成的标题、介绍、话题和官方封面必须实际保存为待交付素材，不得只写研究笔记。四平台文案固定写入`work/publish-copy.md`，使用微博、小红书、B站、视频号四个平台章节；YouTube来源复用本支视频缩略图，缺失时补取同视频高清缩略图，不搜索歌曲封面；其他来源按固定优先级查找现成发行封面

到点公开后的优先顺序是正式下载、字幕候选与人工确认、`finish`、完整交付。已经准备好的介绍、话题、歌词来源和官方封面直接复用，不重新研究，不先补过程文档，不在视频、字幕、封面和文字全部落盘前把机器检查报告当成交付结果

## 路由边界

先按[片源画面歌词优先](source-picture-lyrics.md)确定路线。需要机器对齐或结构精修的部分才采用[整曲结构与乐句复用](structure-timing.md)；已可靠的画面字幕直接沿用，不强制生成SOFA、音频锚点或平均建议。机器路线精修前分析整曲，初稿后核对完整出现位置及变体，在现有编辑器并列校对，由操作者选择采用

整曲素材和上下文保持完整，不强制选择完整一番或二番。推广留下逐行参考和差异记录；4拍/8拍是定位线索，字幕不机械吸附拍点。独唱、交替和齐唱候选按出现位置分别记录，不随重复结构复制歌者身份。默认用现有字幕编辑器配套ASS、完整视频与波形进行校对，保存后回灌时间。已可用的画面歌词或官方字幕直接继承；需要校正其时间轴时可使用同一结构方法。所有结果留在候选目录，`master.ass`须经用户审定后由既有入口处理

目标段的局部重叠须保留整曲推广候选并标明冲突行，修订后再审定，不能因一处差异丢掉所有已参考结果；代表段自身重叠则先修正参考，不能继续传播

使用本Skill处理：

- 单首歌曲MV、官方Music Video、动画或真人单曲影像
- 从官方来源取得片源和歌词后制作日中双语字幕并完成交付
- YouTube片源、官方字幕、封面图和发布文案的一体化交付

以下任务改用`concert-subtitle`：

- 多首歌连续演出
- 多首歌、长MC、返场、歌单分段或多人讲话的Live
- 需要逐段审批、全场覆盖审计或歌曲进度图形层的演唱会

单曲MV不建立歌单、MC工作包、演唱会Manifest、全片ASR覆盖审计或歌曲进度条。短片头或片尾对白仍留在本Skill并路由到Whisper或人工处理

## 建立工作区并取得片源

每支MV使用外部项目根的`workspace/mvs/<mv-id>/`，其中包含`source/`、`lyrics/`、`subtitle/`、`work/`、`review/`和`output/`。设置`MV_SUBTITLE_PROJECT_ROOT`指向该项目根，不把媒体或生成物放进Skill仓库。

默认直接运行统一前置命令`start`（支持YouTube、Bilibili链接或本地片源），自动推导工作区、取源或复用片源、校验有效音轨、检查官方字幕轨、生成12帧画面初筛接触表和全片编辑器波形，并输出`review/preflight.md`：

```powershell
$env:MV_SUBTITLE_PROJECT_ROOT = "<mv-project-root>"
$pipeline = "<installed-skill-dir>\scripts\mv_pipeline.py"

python -B $pipeline start --url "<youtube-or-bilibili-url>"
# 已有可靠片源时：python -B $pipeline start --source "<source-video>"
# 需自定义工作区目录名时可加 --mv-dir "<mv-dir>"
```

需要单步调试时，仍可分别调用`init`、`download`、`import-source`、`source-visual-audit`和`waveform`：

```powershell
$mvDir = Join-Path $env:MV_SUBTITLE_PROJECT_ROOT "workspace\mvs\<mv-id>"

python -B $pipeline init --mv-dir $mvDir
python -B $pipeline download --mv-dir $mvDir --url "<official-url>"
```

`mv_pipeline.py start`/`download`固定委托系统共享`ytdlp-global --auth auto`：公开资源先匿名下载，只有全局入口明确判定`authentication-required`时才使用其专用隔离登录态。项目不接受浏览器配置、PO Token提供器或`player_client`参数，不读取默认Chrome`User Data`，不导出Cookie。Bilibili链接自动排除弹幕XML轨并清洗占位频道名。

下载页面来自艺人、厂牌、发行方或作品官方频道。命令保存片源、页面字幕、视频缩略图、标题、艺人和`source/source.md`，禁止播放列表和同名覆盖。这里保存的视频缩略图同时是该YouTube视频的默认交付封面，保持原尺寸、构图与比例转为work/cover-source.jpg。优先SDR；检测到HDR时必须更换SDR片源或另行明确转色方案。片源缺少有效音轨时`start`直接中止，禁止用无声画面估轴。

用户已有可靠片源时，不重复下载（可用`start --source`或单步`import-source`）：

```powershell
python -B $pipeline import-source --mv-dir $mvDir --source "<source-video>"
```

导入只复制到本支工作区，不改写用户原文件
