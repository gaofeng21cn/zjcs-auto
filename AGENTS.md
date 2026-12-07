# zjcs-auto

macOS 原生《杖剑传说》零 Token 自动化项目（底座：`long098sdo/MaaZjcs` v1.05 MIT）。

## 运行环境与入口
- 设备与包名：`720×1280` ARM64 AVD `zjcs-720p-api35`（`emulator-5554`），`com.leiting.zjcs`
- 统一入口：`uv run python zjcs_cli.py`

## 常用成熟命令
- 技术路线：零 Token 规则快路径为主 + 局域网 8B 手机 GUI VLM（`--local-vlm-rescue`）仅 4 类卡点按需脱困，服务不可达自动 fail-open。
- 零 Token 一键推图（日常 + 养成 + 探索）：`uv run python zjcs_cli.py --campaign`（推荐长跑续推 `--campaign-skip-daily --campaign-waves 2`，可选 `--local-vlm-rescue` 兜底脱困）
- 零钻免费战力养成：`uv run python zjcs_cli.py --auto-upgrade`（装备均衡/技能/幻兽/免费馈赠）
- 零消耗日常（`Bed` 领经验/免费加速、`Cart`、日常）：`uv run python zjcs_cli.py --preset safe-daily --continue-on-error --timeout 180`
- 星海巡游 / 单波世界 / 状态：`--star-cruise`、`--world`、`--read-stats --go-home`、`--status`

## 安全红线与上下文纪律
- 永久禁止真钱/RMB 充值；消耗类任务默认拦截，需 `--allow-spend` 且仅限白名单零钻动作。
- 禁止传 `--allow-decompose-orange`（默认保护橙装及以上）。
- 未经用户确认，严禁消耗免费星钻或「时间结晶」。
- 长会话禁止直接 `read_file` PNG；看图交短命 `research(flash)` 子代理（1–3 张返回纯文本），修完卡点及时切新会话。

## 相对上游 MaaZjcs v1.05 本地补丁
- `maazjcs/agent/draw_quota_journal.py`：`msvcrt` / `fcntl` 跨平台文件锁（支持 macOS/Linux）。
- `maazjcs/agent/energy_verified.py` & `commission_safe.py`：解除 `300` 体力硬编码上限以兼容 `600/1200`。

详尽攻略、防卡经验与上游台账见 [docs/PLAYBOOK.md](docs/PLAYBOOK.md)。
