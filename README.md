# Easydict → Anki Auto Sync

Automatically turn English words looked up in [Easydict](https://github.com/tisfeng/Easydict) into cards in [Anki](https://apps.ankiweb.net/). Runs locally on macOS. New words are collected every five minutes; if Anki is closed, they wait in a local queue until Anki opens.

This is an independent bridge, not an official Easydict or Anki add-on. [AnkiConnect](https://ankiweb.net/shared/info/2055492159) is the Anki add-on used to create notes and store audio.

[中文说明](#中文说明) · [English](#english) · [长期学英语流程与三阶段路线](LEARNING_GUIDE.md)

## 中文说明

### 效果

- 收录 Easydict 历史中的英文单词，以及经模型筛选后有学习价值的 **2～3 词高频短语/动词短语**（如 `figure out`、`back at it`，自动过滤误划片段和整句）；同一词条去重。
- 按词频分级，避免偏词占用复习时间。依据 [wordfreq](https://github.com/rspeer/wordfreq) 英文词频前 1 万的词表，按原形计算排名（studies 按 study）：
  - 前 5 千（标签 `freq-core`）：正常复习，并额外生成一张**听音卡**：正面居中大按钮播放发音，听音回想词义，用来练习听力中的音形对应。
  - 5 千～1 万（`freq-common`，以及通过筛选的短语 `phrase`）：正常复习。
  - 1 万以外（`freq-rare`，含拼写错误和专业术语）：照常生成卡片，但**暂停**，不进入每日复习。超过一小时后再次查询同一个词（含其屈折形式）会自动恢复，并加标签 `relookup`。已复习到间隔 21 天及以上的卡不会被暂停。若想背某个暂停的词，在 Anki 浏览器搜索 `tag:freq-rare is:suspended`，选中后取消暂停即可。
  - 已有卡片在升级后的第一轮扫描中按同样规则处理一次。
- 正面一行紧凑呈现单词、播放按钮与主攻美音音标；翻面（Show Answer）时仅自动重播**单词发音**（不朗读例句），背面分层清晰：遇 `leech` 时在顶部高亮**辨析**，主焦点区展示**按词性分行的高频全义项 + 极简英英释义**、**2～3 个高频搭配**和**一条带点击或按 `G` 播放的 i+1 场景例句**；下方柔和降噪区展示有效英语构词拆解与场景助记（过滤古语源与尬谐音），**同根词和常见近/反义词默认展开（宽屏两栏并排，鼠标移上高亮）**，词典详释与词形变化默认收起。词典未返回的内容会留空。
- 若 Easydict 中配置了 DeepSeek（或其他 OpenAI 兼容）服务，脚本复用其 API 地址、密钥和模型，为每个词一次性生成按词性分行的高频义项、极简英英、高频搭配、i+1 例句、常见近/反义词（替换有道生僻近义词）、有效英语构词拆解与场景助记，同时审核 2～3 词短语是否值得建卡，无需另行配置。可用环境变量 `EASYDICT_ANKI_LLM_URL`、`EASYDICT_ANKI_LLM_KEY`、`EASYDICT_ANKI_LLM_MODEL` 覆盖。未配置时跳过模型增强与短语收录。词源由模型生成，可能不准确。
- **难缠词提示**：Anki 把反复答错的卡标为 `leech` 后，脚本用同一个模型服务为它补一条“辨析”（最容易混淆的词及区别）和一个工作场景例句，显示在背面的词根与助记区，并加标签 `leech-hint`，每个词只生成一次。门槛在牌组选项的“难缠卡阈值”中设置，建议 5 次、动作为“仅标记”。
- 只是屈折变化、没有独立常用词义的词（如 reserving、rituals）会归并到原形：原形尚无卡片时改名并保留复习进度，已有卡片时删除重复卡。glasses、better 等有独立词义的词保持独立。
- 发音支持**微软 Azure 高拟真神经语音（DragonHD / MultilingualNeural，多声线轮换）**：当本机环境变量 `AZURE_SPEECH_KEY` / `AZURE_SPEECH_REGION` 或私密文件 `~/Library/Application Support/EasydictAnkiSync/tts.json`（权限 `600`，不进 Git）配置好后，单词、短语与例句全部优先采用微软高拟真美音（默认在 Andrew / Ava / Brian / Emma 四个男女声线间按词轮换，提升真实听力泛化）；翻面时仅自动重播单词，例句旁配独立“点击或按 `G` 才播”的小喇叭按钮，绝不自动抢读。未配置 Azure 时，单词优先用有道词典美音，无收录时回退 Mac 系统语音。
- 详细词条读取 Easydict 使用的有道词典接口。词条请求失败时先保留简短释义，每小时重试。音频生成失败也每小时重试。Anki 关闭或重启导致的连接中断会在下一轮扫描重试，不会额外等待一小时。
- **每日提醒**：每天到了设定时间（默认 21:00），若今天还有没背完的卡（或 Anki 没打开），弹出一次提醒，可一键打开 Anki；背完了就不打扰。
- 读取查词历史、保存队列都在本机完成。请求详细词条和发音时，该英文单词会发给有道；生成词根与助记时，单词和简短释义会发给你在 Easydict 中配置的模型服务。脚本不读取 AnkiWeb 账号或密码，也不直接连接 AnkiWeb；云端由 Anki 自身同步。

### 从零安装（macOS）

本项目需要 Mac 上的 Easydict 和桌面版 Anki；只有 AnkiWeb 网页版不能运行自动导入。无需 GitHub 账号，无需购买 API，也无需手动创建牌组、笔记类型或卡片模板。脚本仅使用 Python 标准库，不需要 `pip install`。

#### 1. 安装并打开两个应用

- 从 [Easydict 官方发布页](https://github.com/tisfeng/Easydict/releases)下载适合自己 Mac 的版本，把 **Easydict.app 放进 `/Applications`（应用程序）**，打开并完成首次设置。安装器会检查这个路径。
- 从 [Anki 官网](https://apps.ankiweb.net/)安装 Mac 桌面版，打开并进入你准备背单词的配置档。首次使用可以保留默认配置档。
- 在 Easydict 中查询一个英文单词（例如 `residual`），确认有中文翻译，且出现在查询历史中。脚本依赖保存的历史；短语、整句，以及没有中文释义的记录不会导入。

#### 2. 安装 AnkiConnect

在桌面 Anki 中选择 **工具 → 插件 → 获取插件**，输入 **2055492159**，安装后退出并重新打开 Anki，保持它打开。菜单名称可能随界面语言略有不同；参见 [Anki 插件安装说明](https://docs.ankiweb.net/addons.html)。

AnkiConnect 是装在 **Anki** 里的插件，不是 Easydict 插件。默认连接地址为本机 `127.0.0.1:8765`。本脚本按默认的无 API 密钥配置连接；若你自行修改了端口或开启 API 密钥，当前脚本需要相应适配。

#### 3. 准备终端和依赖

按 `⌘ + 空格`，搜索并打开“终端”（Terminal）。后续代码块逐个复制到终端，按回车执行；如有错误，先处理当前步骤，再继续。

如果尚未安装 Homebrew，按 [Homebrew 官网](https://brew.sh/)的说明安装，并执行安装结束时显示的 **Next steps**，使 `brew` 命令可用。然后安装依赖：

```bash
brew install python git ffmpeg
python3 --version
git --version
ffmpeg -version
```

Python 需要 3.9 或更高版本。以上三个版本命令都应正常输出。再确认系统英语语音可用（这条命令会发声）：

```bash
say -v Samantha "hello"
```

若提示找不到 Samantha，可在 macOS 的语音设置中下载该英语声音，或用 `say -v '?'` 查看可用声音，安装时通过 `--voice "声音名称"` 指定。

#### 4. 下载并安装本项目

以下命令把源码放在你自己的 `~/other_code` 下。已有此仓库时请按后面的“更新”步骤操作。

```bash
mkdir -p ~/other_code
cd ~/other_code
git clone https://github.com/kelvin-lc/easydict-anki-auto-sync.git
cd easydict-anki-auto-sync
python3 install.py
```

安装时保持 Anki 打开，安装器会读取当前配置档名称。出现 `Installed for Anki profile ...; scans every 300s.` 表示后台服务已加载，**不代表第一张卡片已完成导入**。

安装完成后可关闭终端。后台服务在登录 Mac 时自动启动，退出后由系统重新拉起。它不是由 Anki 启动的：Anki 关闭时仍收集历史，打开 Anki 后下一轮才写入卡片。Mac 休眠或未登录时不会定时运行。

#### 5. 确认安装成功

保持 Anki 打开，在 Easydict 查询一个还没导入过的英文单词，确认有中文释义。保持 Mac 唤醒，等待 **5～10 分钟**：

1. Anki 里应自动出现 **Easydict 生词** 牌组（首次成功导入时创建）。
2. 在 Anki“浏览”窗口搜索 `deck:"Easydict 生词"`，确认测试单词存在。
3. 预览卡片：正面有单词及音频播放按钮，背面有释义。详细词典内容需网络可用；词典未提供的音标、例句等字段可能留空。
4. 点击播放按钮确认有声音。若点击可播放但不会自动播放，请检查该牌组的音频选项是否禁用了自动播放。

每 5 分钟扫描一次，其余时间休眠。积压按每批 3 个连续补全音频和详细释义，批次间休息 0.3 秒，不会每批再等待 5 分钟。首次运行也会处理 Easydict 当前历史中符合条件的旧词。历史若在脚本读取之前就被清空或淘汰，脚本无法补回。

### 文件位置与更新

`~` 表示你自己的用户主目录，不需要替换成作者的用户名。

| 内容 | 默认路径 |
| --- | --- |
| 下载的源码仓库 | `~/other_code/easydict-anki-auto-sync/` |
| 后台实际运行的脚本 | `~/Library/Application Support/EasydictAnkiSync/sync.py` |
| 登录启动配置 | `~/Library/LaunchAgents/local.easydict.anki-sync.plist` |
| 单词队列及补全状态 | `~/Library/Application Support/EasydictAnkiSync/queue.sqlite3` |
| MP3 缓存 | `~/Library/Application Support/EasydictAnkiSync/audio/` |
| 运行日志 | `~/Library/Application Support/EasydictAnkiSync/sync.log` |

源码与运行副本是分开的。更新时，保持 Anki 打开并进入原来的配置档，执行：

```bash
cd ~/other_code/easydict-anki-auto-sync
git pull --ff-only
python3 install.py
```

**仅 `git pull` 不会更新后台运行副本。** 安装器会备份旧脚本和启动配置，保留队列及音频，并重新启动服务。后台优先使用 macOS 自带的 `/usr/bin/python3`，避免 Homebrew 或 uv 升级后 Python 路径失效；安装器还记录了 ffmpeg 的实际路径。如果升级或移除依赖后后台无法启动，也请重新执行安装命令。

可选参数：`--profile "你的 Anki 配置档名"`、`--deck "Easydict 生词"`、`--interval 300`（秒，最少 60）、`--voice Samantha`（有道没有发音时使用）、`--remind-at 21:00`（每日提醒时间，`off` 关闭）。指定配置档时名称必须与 Anki 完全一致。**更新时重新提供你使用过的自定义参数**，安装器不会自动沿用旧参数。此队列用于一个配置档；不要把更换配置档当成迁移卡片的方法。

### 可选：两按钮复习与新版样式

若希望在 Mac 上只保留 Again / Good，参见 [两按钮插件安装和学习设置](anki_addon/README.md)。其中也说明了已有卡片的样式如何更新；主安装器不会自动安装该插件。

### 可选：和现成词表（如 Oxford 3000）合成一个学习入口

查词卡每天只有几张，可以用一个现成的高频词表补足每天的新卡：

1. 在 Anki 里建一个父牌组（如 `英语`），把查词牌组和词表牌组都移进去，成为它的子牌组。子牌组按名称排序，查词牌组排在前面，新卡就会先从它里面取。
2. 父牌组选项：每日新卡数设为你想要的总量；新卡收集顺序保持“牌组”（默认）；复习上限设高一些（默认情况下新卡也受复习上限约束）。两个子牌组的每日新卡数不要低于父牌组，否则会两边各取一点，而不是先取完查词牌组。
3. 安装时把完整的牌组名告诉脚本：

```bash
python3 install.py --deck "英语::Easydict 生词" --wordlist-deck "英语::Oxford 3000"
```

`--wordlist-deck` 指向的牌组需要有 `Word` 字段。查到的词若在词表里，词表中的那张卡会被暂停（打上 `in-easydict` 标签），只保留信息更全的查词卡；即使词频低于 1 万，也不会因为“偏词”而被暂停。

词表的笔记类型若有 `Word`、`Meaning`、`Audio` 字段且只有一个卡片模板，同步服务会把它升级为与查词卡一致的 `v7` 样式，并按 `AudioOnly` 字段智能分流：
- **真正不认识的新词**（`AudioOnly` 为空）：正面显示**单词 + 音标 + 自动发音**（双模态编码，避免陌生词纯听音过载）。
- **看着认识但听不出的词**（由 `screen_known.py --listen` 标为 `aural` 并写入 `AudioOnly=1`）：正面只显示居中大播放按钮、**纯听音不显拼写**，精准训练耳朵。

为此该笔记类型会新增查词卡的字段（`Phonetic`、`Definition`、`Examples`、`Roots`、`Mnemonic`、`CoreGloss`、`Collocations`、`BetterExample`、`AudioOnly` 等）。配置了模型服务时，后台按“在学的卡 → 未来最多 100 张待学新卡”滚动预热有道词典条目、按词性分行的高频义项、高频搭配、i+1 例句、常用近/反义词以及有效英语词根与助记（打上 `easydict-rich`、`card-v8` 标签），**跳过已暂停的 `known` 词，也不提前白刷尚未筛过的远期新卡**以节省额度。复习时后台照常生成内容，但先暂存、不写入 Anki，等你离开复习界面几秒内再写入，以免打断发音；预热没做完时会连续处理，不等下一轮扫描。有 `Hint` 的笔记只考一个义项，保留词表自己的 `Meaning` 并按 `Hint` 定向生成搭配与例句。新增字段属于结构改动，Anki 下次同步时可能要求完整同步，选上传即可。改动前请在 Anki 中备份自定义模板。

**划掉已经认识的词。** 词表里有很多你早就认识的词，可以先筛一遍（支持按字母或**按词频高频优先**排序）：

```bash
python3 screen_known.py --deck "英语::Oxford 3000"
```

浏览器会打开一个本地网页（只监听 127.0.0.1），按级别列出词表里的词，点一下划掉一个。A1 默认反过来：整级都算认识，只圈出不认识的；每一级都可以在这两种方式之间切换。默认不显示中文，需要时按 M 查看，按 P 听发音。保存后，划掉的词在 Anki 中被暂停并打上 `known` 标签；在网页里取消划线再保存即可恢复。未保存的选择会留在浏览器里，下次打开还在。

**再用耳朵筛一遍。** 看着认识不等于听得出。划完之后运行：

```bash
python3 screen_known.py --deck "英语::Oxford 3000" --listen
```

页面支持按级别（A1/A2/B1/B2）筛选，默认每 50 词一小节，逐个播放已标 `known` 的词且不显示拼写：想好意思后按空格看答案，听出来了按 J，没听出按 F（Z 撤销上一个，R 重播）。每次判断立即写入 Anki：听出来的词打上 `heard`，以后不再问；没听出的词去掉 `known`、加上 `aural`、写入 `AudioOnly=1` 并取消暂停，作为纯听音卡重新学。随时可以关掉，下次从没听过的词继续。

完整的日常学英语飞轮与 12 个月三阶段演进路线，见 [LEARNING_GUIDE.md](LEARNING_GUIDE.md)。

### AnkiWeb 同步

在 Anki 桌面版点击“同步”，让卡片与 MP3 上传到 AnkiWeb。初次同步若出现“上传本机 / 下载云端”的冲突提示，请先确认哪一侧有需要保留的卡片；选择下载会替换本机未同步的修改。Anki 的[同步说明](https://docs.ankiweb.net/syncing.html)介绍了合并不同设备内容的方法。

### 升级 Easydict 或 Anki 之后

脚本依赖以下几处 Easydict 和 Anki 的细节。其中有些是内部格式，没有对外承诺保持兼容；一旦变化，脚本不会弹出提示，但会在 `sync.log` 中写一条 `WARNING`，说明是哪个服务、哪个字段或接口出了问题。持续存在的问题只记一次，恢复后记一条 `recovered`。本地队列会保留已收集的单词，修复后自动补上。

| 依赖 | 来源 | 若升级后发生变化 |
| --- | --- | --- |
| 查询历史：`com.izual.Easydict` 偏好中的 `EZConfiguration_kQueryHistory`，以及条目字段 `queryText`、`queryFromLanguage`、`translatedResult` | Easydict 内部存储格式 | 不再收集新词；日志出现 `Easydict history unavailable` 或 `Easydict history format changed` |
| DeepSeek 服务配置：`EZDeepSeekEndPointKey`、`EZDeepSeekAPIKey`、`EZDeepSeekModelKey` | Easydict 内部存储格式 | 新卡没有“词根 / 助记”；日志出现 `Memory hints disabled`，或 `Memory hints deferred` 附带 `LLM HTTP 401` 等原因；可改用 `EASYDICT_ANKI_LLM_*` 环境变量 |
| 有道 `jsonapi_s` 接口及签名算法 | 有道（由 Easydict 源码移植） | 只有简短释义；日志出现 `Dictionary enrichment deferred`，附带 `Youdao HTTP …` 或 `no "ec" entry (keys: …)`，每小时重试 |
| 有道发音接口 `dict.youdao.com/dictvoice` | 有道（Easydict 同样使用） | 新词改用 Mac 系统语音；网络不通时日志出现 `Youdao audio unreachable`，每小时重试 |
| AnkiConnect API version 6，地址 `127.0.0.1:8765`，含 `getDeckStats` | AnkiConnect 插件 | 新词留在队列中；日志出现连接或 AnkiConnect 错误；每日提醒改为只提示“打开 Anki 看看” |
| 复习界面钩子 `reviewer_will_init_answer_buttons`、`reviewer_will_answer_card` | Anki（仅两按钮插件） | Anki 启动时提示插件错误，复习界面恢复为四个按钮 |
| `/usr/bin/say`、`/usr/bin/defaults`、`/usr/bin/python3`、`/usr/bin/osascript`、`ffmpeg` | macOS 与 Homebrew | 没有音频，或后台无法启动；重新运行 `python3 install.py` |
| 查询历史条目的 `timestamp`（自 2001-01-01 起的秒数）；Easydict 对重复查询只保留一条并刷新时间 | Easydict 内部存储格式 | 再次查询不再恢复暂停的偏词，其余功能不受影响 |
| 运行目录中的 `word_frequency.txt` | 本仓库，由安装器复制 | 不再按词频分级；日志出现 `Frequency tiers disabled`，重新运行安装器 |

升级 Easydict、Anki 或 macOS 后，花一分钟确认：

1. 在 Easydict 查一个从未查过的英文单词，保持 Anki 打开，等待 5～10 分钟。
2. Anki 中出现该单词的新卡，背面有释义、词根和助记，播放按钮能发声。
3. 复习时仍只有 Again / Good 两个按钮。
4. 若有缺失，按上表查看 `sync.log` 中的警告：

```bash
grep WARNING "$HOME/Library/Application Support/EasydictAnkiSync/sync.log" | tail -n 20
```

### 暂停、卸载和排错

```bash
cd ~/other_code/easydict-anki-auto-sync
python3 uninstall.py
```

这会停止登录服务，保留 Anki 卡片、本地队列和 MP3 缓存。只有明确希望删除本地队列与缓存时才执行 `python3 uninstall.py --remove-local-data`；它也不会删除 Anki 中的卡片。

日志位于 `~/Library/Application Support/EasydictAnkiSync/sync.log`。如果卡片没有加入，请检查 Anki 是否打开、AnkiConnect 是否启用、Anki 配置档是否与安装时一致。默认目标牌组为 `Easydict 生词`。恢复后台服务时，在仓库中重新执行 `python3 install.py`（有自定义参数时一并提供）。

查看后台状态及最近日志：

```bash
launchctl print "gui/$(id -u)/local.easydict.anki-sync"
tail -n 50 "$HOME/Library/Application Support/EasydictAnkiSync/sync.log"
tail -n 50 "$HOME/Library/Application Support/EasydictAnkiSync/service-error.log"
```

状态中 `state = running` 表示进程正在运行。日志文件尚未创建时，`tail` 会提示不存在；结合安装输出和服务错误日志判断。

| 现象 | 检查或处理 |
| --- | --- |
| `brew: command not found` | 完成 Homebrew 安装，并执行其 Next steps，然后重新打开终端。 |
| `Easydict.app was not found` | 将应用移到 `/Applications/Easydict.app`。 |
| `open Anki with AnkiConnect enabled` | 打开 Anki，确认插件已安装启用，安装插件后重启 Anki。 |
| `Waiting for Anki profile ...` | 切换到安装时指定的 Anki 配置档。 |
| `Connection refused` | Anki 关闭时正常；保持 Anki 和 AnkiConnect 运行，等待下一轮。 |
| 一直没有卡片 | 检查 Easydict 历史里是否有英文单词及中文翻译；确认 Mac 醒着、服务运行、Anki 配置档正确。 |
| 有简短释义但没有详细内容 | 查看日志中词典请求的错误；网络恢复后失败项目每小时重试。 |
| 没有音频按钮 | 检查日志中的音频生成错误，以及 `say` 和 `ffmpeg` 是否正常。 |
| 更新后后台反复退出 | 查看 `service-error.log`；确认依赖路径仍存在，重新运行安装器。 |

## English

### Install

For the full step-by-step walkthrough, verification, file locations, and troubleshooting, see the [Chinese guide](#中文说明) above.

Requires macOS, Easydict, desktop Anki, [AnkiConnect](https://ankiweb.net/shared/info/2055492159) (add-on code `2055492159`), Python 3.9+, and `ffmpeg` (`brew install ffmpeg`). Place Easydict.app in `/Applications`, look up an English word with a Chinese translation, and confirm it is saved in history. Install AnkiConnect in Anki via Tools → Add-ons → Get Add-ons, then restart Anki. Keep Anki open during installation so the active profile can be detected. No GitHub account, manual deck/template setup, or pip packages are required.

If dependencies are missing, install [Homebrew](https://brew.sh/), follow its Next steps, and run `brew install python git ffmpeg`. Check speech with `say -v Samantha "hello"`.

```bash
git clone https://github.com/kelvin-lc/easydict-anki-auto-sync.git
cd easydict-anki-auto-sync
python3 install.py
```

Use `python3 install.py --profile "Your Anki profile"` if Anki is closed. Optional flags: `--deck`, `--interval` (seconds, default 300), `--voice` (fallback speech), and `--remind-at` (daily alert time, default 21:00, `off` disables). Run the installer again after updating the repository. Re-supply any custom options on every reinstall; old options are not automatically retained. Pulling the repository alone does not update the installed copy. Stop it with `python3 uninstall.py`; cards and local data are preserved by default.

After installation, close Terminal if desired. The service starts at macOS login and keeps running independently of Anki. With Anki open and the Mac awake, look up a new English word with a Chinese translation, wait 5–10 minutes, and check the automatically created `Easydict 生词` deck. Preview the card and click its audio button. Desktop-only use does not require an AnkiWeb account.

The background process polls Easydict's saved query history, queues English words, creates Anki notes through AnkiConnect when Anki is available, and attaches Youdao's dictionary pronunciation (the one Easydict plays), falling back to an MP3 generated once with macOS `say` and `ffmpeg`; earlier synthesized audio is replaced once after upgrading. At the `--remind-at` time it shows one alert a day if cards are left or Anki is closed. Cards Anki tags `leech`, lookup or list, get a one-time LLM contrast hint (look-alike words) and a fresh example (tag `leech-hint`). Detailed definitions come from the same Youdao dictionary endpoint used by Easydict. If Easydict has a DeepSeek (OpenAI-compatible) service configured, the script reuses its endpoint, key, and model to add a one-line word-root breakdown and a short mnemonic (override with `EASYDICT_ANKI_LLM_URL`, `_KEY`, `_MODEL`); the word and a short gloss are sent to that service. Pure inflections such as `reserving` are folded into their lemma. Cards are tiered by the lemma's rank in the bundled [wordfreq](https://github.com/rspeer/wordfreq) top-10,000 list: the top 5,000 (`freq-core`) also get an audio-only listening card; ranks 5,001–10,000 (`freq-common`) are reviewed normally; anything rarer (`freq-rare`) is created suspended unless a card already has an interval of 21+ days, and is unsuspended (tagged `relookup`) when the word is looked up again more than an hour later. Existing cards are tiered once after upgrading. To top up daily new cards from a premade list such as Oxford 3000, put both decks under one parent deck (deck gather order, equal new-card limits), install with `--deck "Parent::Easydict 生词" --wordlist-deck "Parent::Oxford 3000"` so a looked-up word suspends the list's copy (tagged `in-easydict`), which also restyles a list note type that has `Word`, `Meaning` and `Audio` fields and one template into an audio-only listening card in the lookup cards' style (the two-button add-on recognizes that style), adds the lookup card's fields to it, and, with a model service configured, backfills each list note with the Youdao entry and LLM root/mnemonic hints (cards in study first, then upcoming new cards, then suspended ones; at most two minutes per scan; tagged `easydict-rich`), and run `python3 screen_known.py --deck "Parent::Oxford 3000"` for a local page that suspends words you already know (tagged `known`); add `--listen` to replay those words by sound only and return the ones you cannot place to study (tagged `aural`). The service prefers macOS's `/usr/bin/python3` so Python upgrades do not break it. Ready work is drained sequentially in batches of three, with a 0.3-second pause between batches, without waiting another polling interval. Anki connection interruptions leave tasks eligible for the next scan; dictionary and audio-generation failures retry after an hour. Sync using Anki desktop to make the cards and MP3s available on AnkiWeb.

### After upgrading Easydict or Anki

The script relies on details that are not public APIs: Easydict's query-history preference key (`EZConfiguration_kQueryHistory` with `queryText`, `queryFromLanguage`, `translatedResult`), its DeepSeek preference keys (`EZDeepSeekEndPointKey`, `EZDeepSeekAPIKey`, `EZDeepSeekModelKey`), Youdao's `jsonapi_s` endpoint and signature, AnkiConnect API version 6, and, for the two-button add-on, Anki's `reviewer_will_init_answer_buttons` and `reviewer_will_answer_card` hooks. If one changes, the affected step stops without a notification, but `sync.log` records a `WARNING` naming the service and the field or endpoint involved (persistent problems are logged once, with a `recovered` line when fixed); queued words are kept. After an upgrade, look up a new word, wait 5–10 minutes with Anki open, and confirm that the card arrives with definitions, roots, a mnemonic, audio, and only two answer buttons. Otherwise check `sync.log`.

## License and attribution

GPL-3.0. The Youdao request and dictionary parsing are adapted from Easydict. `word_frequency.txt` is derived from wordfreq data (CC BY-SA 4.0). See [THIRD_PARTY.md](THIRD_PARTY.md) and [LICENSE](LICENSE). Dictionary content belongs to its provider. This repository does not bundle dictionary entries or user data.
