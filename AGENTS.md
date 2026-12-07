# zjcs-auto

macOS 原生《杖剑传说》零 Token 自动化项目（底座：`long098sdo/MaaZjcs` v1.05 MIT）。

## 运行环境与入口
- 设备与包名：`720×1280` ARM64 AVD `zjcs-720p-api35`（`emulator-5554`），`com.leiting.zjcs`
- 统一入口：`uv run python zjcs_cli.py`

## 常用成熟命令
- 技术路线：零 Token 规则快路径 + 局域网 8B VLM（`--local-vlm-rescue`）仅 4 类卡点按需脱困，不可达自动 fail-open。
- 一键推图（日常+抽卡+备战+养成+探索，自动启停 AVD）：`uv run python zjcs_cli.py --campaign`（续推 `--campaign-skip-daily --campaign-waves 2 --local-vlm-rescue`，保活 `--keep-avd`）
- 零钻抽卡与养成：`--auto-draw`（扭蛋/祈愿/结缘+馈赠）、`--auto-upgrade`（装/宝石/技/宠/遗物/幻装/馈赠）
- 零消耗日常：`uv run python zjcs_cli.py --preset safe-daily --continue-on-error --timeout 180`
- AVD 与单步工具：`--start-avd`、`--stop-avd`、`--keep-avd`、`--star-cruise`、`--world`、`--read-stats --go-home`、`--status`

## 安全红线与上下文纪律
- 永久禁止真钱/RMB 充值；消耗类任务默认拦截，需 `--allow-spend` 且仅限白名单零钻动作。
- 禁止传 `--allow-decompose-orange`（默认保护橙装及以上）。
- 未经用户确认，严禁消耗免费星钻或「时间结晶」。
- 长会话禁止直接 `read_file` PNG；看图交短命 `research(flash)` 子代理（1–3 张返回纯文本），修完卡点及时切新会话。

## 相对上游 MaaZjcs v1.05 本地补丁
- `maazjcs/agent/draw_quota_journal.py`：`msvcrt` / `fcntl` 跨平台文件锁（支持 macOS/Linux）。
- `maazjcs/agent/energy_verified.py` & `commission_safe.py`：解除 `300` 体力硬编码上限以兼容 `600/1200`。

详尽攻略、防卡经验与上游台账见 [docs/PLAYBOOK.md](docs/PLAYBOOK.md)。
