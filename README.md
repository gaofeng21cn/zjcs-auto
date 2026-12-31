<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/zjcs-auto-logo-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/zjcs-auto-logo.webp" />
    <img src="assets/branding/zjcs-auto-logo.webp" alt="ZJCS Auto 标志" width="132" decoding="async" />
  </picture>
</p>

<p align="center"><a href="./README.en.md">English</a> | <strong>中文</strong></p>

<h1 align="center">ZJCS Auto (<code>zjcs-auto</code>)</h1>

<p align="center"><strong>macOS (Apple Silicon) 原生运行的《杖剑传说》零 LLM Token 世界探索、星海巡游清图与日常养成自动化引擎。</strong></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/zjcs-auto-overview-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/zjcs-auto-overview.webp" />
    <img src="assets/branding/zjcs-auto-overview.webp" alt="ZJCS Auto 零 Token 世界探索与自动化架构总览" width="100%" decoding="async" loading="lazy" />
  </picture>
</p>

## 核心亮点（相对纯日常助手的增量能力）

- **零 Token 实景世界探索引擎（[world_explorer.py](world_explorer.py)）**
  - 纯本地 OpenCV + MaaFramework OCR 状态机，无需任何大模型识图 Token 消耗。
  - **小地图可达走廊 BFS + 多地貌自适应**：支持草地/水域、位阶压制灰暗地面、灰蓝/暖棕星域等生物群落，自动衰减重复路径、避开假 POI 绿树吸引并按区域隔离角度惩罚。
  - **剧情 / 绘本 / 对话 / 解谜全自动推进**：自动点击对话气泡、对话分支抉择、多页绘本翻页（《折纸与圣剑》等）、聚光灯引导，并支持狐狸雕塑等常见安全谜题。
  - **邻区等级锁边界退避 & 任务准星雷达**：遇到相邻未解锁区域边框（如「区域暂未开放 / 等级不足」）自动黑名单并反向退避，优先清完当前连通无锁区域；支持动态读取左下角任务准星重定位末尾 3%～8% 遗漏目标。
  - **防误扣体力与地下管道防乒乓**：体力 OCR 多帧与跨步暴跌校验（防止角色/气泡遮挡顶栏数字前位导致误停）、地下/地表管道冷却区分与自动上浮。
- **星海巡游一键清图（`--star-cruise`）**：自动识别可「快速完成」的位阶压制星域，清理航行记录事件、领取馈赠与 100/100 任务奖励，并在遇到当前最新星域时经紫色空间裂隙无缝转入实景走图。
- **零钻非破坏养成（[auto_upgrade.py](auto_upgrade.py)）**：纯金币商店与护橙装养成，内置星钻与 RMB 礼包严密拦截。
- **一键终端自驱长跑（`--campaign`）**：单条命令自动衔接日常经验（床铺+免费加速）与多波世界探索，遇战力墙/解锁墙/真实低体力或连续停滞自动收口。
- **macOS Apple Silicon 原生兼容**：配套 `720×1280` AVD 启动脚本（[start_avd.sh](start_avd.sh)）及对上游 [MaaZjcs](https://github.com/long098sdo/MaaZjcs) 的跨平台 `fcntl` 文件锁与 `600/1200` 新版体力上限补丁。
- **可选本地/局域网 VLM 按需脱困（[local_vlm_rescue.py](local_vlm_rescue.py)）**：确立「零 Token 规则快路径为主 + 手机 GUI 专用 8B VLM 按需脱困」混合双层架构；仅在 4 类卡点按需调用局域网 OpenAI 兼容服务（如 `GUI-Owl-1.5-8B-Instruct`），支持服务端闲置自动卸载与客户端可选 `wake_cmd` 按需自动唤醒，内置确定性消费/防误点安全门禁，服务不可达时自动 fail-open 退回纯脚本。

## 准备依赖与上游图像/模型资源

> 本仓库仅包含精简代码与文本 Pipeline；图像模板与 OCR 模型权重来自上游 `MaaZjcs` Release，未打包进 Git。

1. 从 [long098sdo/MaaZjcs Releases](https://github.com/long098sdo/MaaZjcs/releases) 下载对应便携版（如 `v1.05`）压缩包，将其中的 `resource/base/image/` 与 `resource/base/model/` 目录复制到本仓库 `maazjcs/resource/base/` 下：
   - `maazjcs/resource/base/image/`
   - `maazjcs/resource/base/model/`
2. 创建 `720×1280` Android 模拟器（默认 `zjcs-720p-api35` / `emulator-5554`），安装《杖剑传说》官服（`com.leiting.zjcs`）并完成登录。
3. （可选）角色头顶铭牌支持从左上角 HUD 自动识别；也可在 `config/profile.json` 的 `device.avatar_name` 或环境变量 `ZJCS_AVATAR_NAME` 显式填写角色名以进一步提高自定位精度。
4. 安装 Python 依赖（推荐 `uv`）：
   ```zsh
   uv sync
   ```

## 快速开始

```zsh
cd /path/to/zjcs-auto

# 1. 如模拟器未启动，拉起 720p AVD
./start_avd.sh

# 2. 检查模拟器、MaaFramework 与角色最新面板属性
uv run python zjcs_cli.py --status
uv run python zjcs_cli.py --read-stats --go-home

# 3. 星海巡游一键推进满足位阶压制的前置星域 + 航行记录 + 馈赠 + 100/100 任务领奖
uv run python zjcs_cli.py --star-cruise

# 4. 零 Token 实景世界探索（可与 --star-cruise 组合）
uv run python zjcs_cli.py --world --world-steps 90 --world-minutes 8

# 4b. 【推荐】零 Token 一键终端自驱长跑（自动先跑零消耗日常拿床铺经验，再连续多轮推图直到真正卡点）
uv run python zjcs_cli.py --campaign
uv run python zjcs_cli.py --campaign --campaign-skip-daily --campaign-waves 4
# 可选：启用局域网 8B 手机 GUI VLM 按需脱困（服务离线时自动退回纯脚本）
uv run python zjcs_cli.py --campaign --campaign-skip-daily --campaign-waves 4 --local-vlm-rescue

# 5. 零消耗安全日常（不花钻、不抽卡、不分解）
uv run python zjcs_cli.py --preset safe-daily --continue-on-error --timeout 180

# 6. AI/人工核可后执行零真钱养成（金币前格商店 / 护橙装低阶分解 / 纯库存素材，不额外买钻）
uv run python zjcs_cli.py --allow-spend --task Store --opt "杂货购买格数=9" --opt "杂货刷新次数=0" --opt "宝库购买格数=1" --continue-on-error --timeout 180
uv run python zjcs_cli.py --allow-spend --task Material --continue-on-error --timeout 240
uv run python zjcs_cli.py --allow-spend --task Equipment --continue-on-error --timeout 180

# 7. 后期溢出体力最优扫荡（优先砂矿/铁矿，降到 600 上限以下恢复自然回体）
uv run python zjcs_cli.py --task Energy --opt "体力选择=砂矿" --opt "体力消耗模式=固定次数" --opt "体力使用次数=30" --timeout 360
```

## 安全红线
1. **永久禁真钱**：所有自动化逻辑与弹窗拦截均严禁触发充值、月卡、RMB 礼包等真钱购买。
2. **默认拦截消耗任务**：`Store`、`Tree`、`Wish`、`CountryGacha`、`Material`、`Equipment`、`Fruit` 必须显式传入 `--allow-spend` 才允许执行。
3. **保护高阶武器装备**：`Equipment` 默认注入 `pipeline_override` 跳过 `ChooseOrangeEquipment`（传说/橙装及以上绝不分解）。
4. **抽卡与结缘默认保护**：经源码核查（`draw_tree.py` / `draw_wish.py` / `draw_gacha.py`），上游 `MaaZjcs` `v1.05` 不含「仅抽每日免费次」分支；默认全置 `0` 以跳过抽卡，保护星钻与存货券。

## 致谢与上游协作声明
- 日常任务与图像资产底座基于 [long098sdo/MaaZjcs](https://github.com/long098sdo/MaaZjcs)（MIT License）与 [MaaFramework](https://github.com/MaaXYZ/MaaFramework)。
- 针对上游 `v1.05` 的 `600/1200` 体力上限兼容修复及 `fcntl` 跨平台文件锁已准备向上游提交轻量 PR；若上游维护者对本仓库实现的 **世界探索 (`world_explorer.py`)**、**星海巡游 (`--star-cruise`)** 或 **macOS / CLI 运行方案** 感兴趣并希望合并进上游，非常欢迎联系与共建！

现役自动化策略、反卡死架构与上游补丁台账见 [docs/PLAYBOOK.md](docs/PLAYBOOK.md)，版本演进与实机验收记录见 [docs/ITERATION_HISTORY.md](docs/ITERATION_HISTORY.md)（完整索引：[docs/README.md](docs/README.md)）。
