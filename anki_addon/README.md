# Easydict · Again / Good（可选）

这个小型插件只对 `Easydict English-Chinese` 笔记类型，以及被同步服务套用了同一样式的词表笔记类型（如 Oxford 3000，见主 README）生效，在 Anki 桌面版的复习界面保留 Again / Good，使用 Anki 原生的评分值 1 / 3。Hard / Easy 的键盘评分也会被阻止；其他笔记类型不受影响。默认快捷键仍为 `1` 和 `3`，空格仍按 Anki 的设置显示答案或评为 Good。

它不更改 FSRS 算法、不修改已有复习记录，也不强制设置每日新词数量。已在 macOS Anki 26.9.3 上验证。AnkiWeb 不运行桌面插件，因此网页评分按钮仍由 AnkiWeb 控制。

## 安装

退出 Anki，在仓库目录执行：

```bash
mkdir -p "$HOME/Library/Application Support/Anki2/addons21"
cp -R anki_addon/easydict_two_buttons "$HOME/Library/Application Support/Anki2/addons21/"
```

重新打开 Anki。在“工具 → 插件”中可以看到 `Easydict · Again / Good`。停用或删除这个插件并重启 Anki，即可恢复四按钮。主项目的 `install.py` 和 `uninstall.py` 不负责安装或卸载此可选插件。

## 推荐的起步设置

在生词牌组的“选项”中克隆专用预设，并让父牌组与两个子牌组共用这同一套预设（避免 FSRS 参数分叉）：每日新卡 12～15 张、复习上限 9999、新卡在复习之后、复习排序设为 **Descending Retrievability（提取率降序）**、学习步骤 `10m`、重新学习步骤 `10m`（FSRS-6 已内置短期记忆建模，无需额外 `1h` 跨会话步长）、难缠卡阈值 5 次且动作为“仅标记”、音频勾选“重播答案时跳过问题音频”、单卡最长计时 30 秒。开启 FSRS，先点一次 **Compute Minimum Recommended Retention（CMRR）**，期望保留率设为 **85%～87%**（不低于 CMRR），可给每周最忙的一天设 **Easy Day（60%）**，每月在 FSRS 区域点一次“优化”（首次开启时保持“更改时重新安排卡片”关闭）。推荐搭配 **FSRS Helper（`759844606`）** 开启自动打散兄弟卡，并关闭偏好设置里的“在答案按钮上方显示下次复习时间”。“自动推进”的答案动作建议设为 Answer Again 而非 Bury Card。完整学习流程见根目录 [LEARNING_GUIDE.md](../LEARNING_GUIDE.md)。

## 更新卡片样式

新安装的笔记类型会自动使用仓库内的样式。已有笔记类型缺少新版字段（如 `Roots`、`Mnemonic`、`Family`），或样式版本标记（CSS 首行的 `easydict-card-vN`）与仓库不同时，后台会在下一轮扫描中自动补字段并更新一次模板；之后不会在普通轮询时覆盖。若希望主动换成仓库最新版模板，保持 Anki 打开，在仓库目录执行：

```bash
python3 -c 'import sync; sync.setup_model()'
```

这会替换 `Easydict English-Chinese` 的样式及正反面模板，保留字段内容和复习进度；有个人模板改动时请先在 Anki 中备份。新版在背面优先展示精简释义、词根与助记和例句，将词形、同根词、近义词放在默认收起、点开可看的区域，并提供浅色、深色和窄屏样式。
