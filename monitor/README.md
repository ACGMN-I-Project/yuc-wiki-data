# yuc-wiki RSS 变更监控（`monitor/`）

轻量级 Atom 轮询器，仅使用 Python 3 标准库（无第三方依赖），适合部署在树莓派、NAS 或任意 24h 在线主机上。

它定期以条件请求（`ETag` / `If-Modified-Since`）检查 `https://yuc.wiki/atom.xml`，一旦发现 feed 或任意文章更新时间变化，即调用 GitHub REST API 触发主仓的 `backup.yml` 工作流；实际抓取、规整与提交均在 GitHub Actions 内完成，本地主机不保存仓库数据，也不需要公网入站端口。

---

## 工作流程

```mermaid
flowchart LR
    T["定时轮询<br/>默认每天 1 次"] --> F["条件请求 atom.xml<br/>ETag / If-Modified-Since"]
    F -- "HTTP 304" --> S["无变化，休眠"]
    F -- "HTTP 200" --> C{"feed 或条目有变化？"}
    C -- "首次运行" --> B["仅记录基线 state.json<br/>不触发构建"]
    C -- "否" --> S
    C -- "是" --> D["POST workflow_dispatch<br/>触发 backup.yml"]
    D -- "HTTP 204" --> U["更新 state.json"]
```

---

## 快速开始与使用例

### 1. 准备最小权限 GitHub Token

在 GitHub 创建 **Fine-grained personal access token**：

- **Repository access**：仅勾选 `ACGMN-I-Project/yuc-wiki-data`
- **Repository permissions**：仅开启 **Actions: Read and write**（`Metadata: Read` 自动附带）
- 无需 `Contents` 或 `Workflows` 写权限（数据提交由 Actions 内置 `GITHUB_TOKEN` 完成）

### 2. 本地试跑（只读验证，不触发构建）

部署前建议先用 `--dry-run --once` 检查网络与 feed 解析是否正常：

```bash
python3 monitor/yuc_monitor.py --dry-run --once --verbose --state /tmp/yuc-state.json
```

预期日志输出（UTC+8）：

```text
2026-12-21 10:00:00+0800 INFO monitor started: feed=https://yuc.wiki/atom.xml repo=ACGMN-I-Project/yuc-wiki-data workflow=backup.yml ref=main interval=86400s
2026-12-21 10:00:01+0800 INFO baseline recorded: 20 feed entries (no trigger)
```

### 3. 手动执行单次检测（适合测试触发或 cron）

```bash
# 正常单次检测（带条件缓存）
GITHUB_TOKEN="github_pat_xxxx" \
  python3 monitor/yuc_monitor.py --once --state /var/lib/yuc-wiki-monitor/state.json

# 忽略 ETag/Last-Modified 强制拉取最新 feed 比对
GITHUB_TOKEN="github_pat_xxxx" \
  python3 monitor/yuc_monitor.py --once --force --state /var/lib/yuc-wiki-monitor/state.json
```

当检测到源站更新时，日志会记录类似：

```text
2026-12-22 10:00:01+0800 INFO change detected: entry updated https://yuc.wiki/new
2026-12-22 10:00:02+0800 INFO triggered workflow ACGMN-I-Project/yuc-wiki-data/backup.yml@main (HTTP 204)
```

### 4. 常驻服务部署（Linux systemd）

```bash
# 1) 克隆仓库到主机目录
sudo git clone https://github.com/ACGMN-I-Project/yuc-wiki-data.git /opt/yuc-wiki-monitor

# 2) 创建无登录权限的专用运行用户与状态目录
sudo useradd --system --home /var/lib/yuc-wiki-monitor --shell /usr/sbin/nologin yucmonitor
sudo mkdir -p /var/lib/yuc-wiki-monitor
sudo chown yucmonitor:yucmonitor /var/lib/yuc-wiki-monitor

# 3) 写入环境变量配置文件（仅 root 可读写）
sudo cp /opt/yuc-wiki-monitor/monitor/config.example.env /etc/yuc-wiki-monitor.env
sudo chmod 600 /etc/yuc-wiki-monitor.env
sudo nano /etc/yuc-wiki-monitor.env   # 填入 GITHUB_TOKEN，按需调整 YUC_INTERVAL

# 4) 注册并启动 systemd 服务
sudo cp /opt/yuc-wiki-monitor/monitor/systemd/yuc-wiki-monitor.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now yuc-wiki-monitor

# 查看实时运行状态与日志
sudo systemctl status yuc-wiki-monitor
sudo journalctl -u yuc-wiki-monitor -f
```

### 5. 定时任务模式（Cron 替代 systemd）

若不想常驻进程，可用 `--once` 配合 cron 每天 10:00（UTC+8）运行一次（`GITHUB_TOKEN` 可写在 crontab 顶部或封装脚本中）：

```cron
CRON_TZ=Asia/Shanghai
GITHUB_TOKEN=github_pat_xxxx
0 10 * * * /usr/bin/python3 /opt/yuc-wiki-monitor/monitor/yuc_monitor.py --once --state /var/lib/yuc-wiki-monitor/state.json >> /var/log/yuc-monitor.log 2>&1
```

---

## 参数与环境变量

所有配置项均支持通过环境变量（参考 [config.example.env](config.example.env)）或 CLI 参数传入，命令行参数优先：

| 环境变量 | CLI 参数 | 默认值 | 说明 |
|---|---|---|---|
| `GITHUB_TOKEN` | `--token` | 空 | GitHub PAT（需 `Actions: Read and write`） |
| `YUC_FEED` | `--feed` | `https://yuc.wiki/atom.xml` | 监控的 Atom feed 地址 |
| `YUC_REPO` | `--repo` | `ACGMN-I-Project/yuc-wiki-data` | 目标仓库 `owner/name` |
| `YUC_WORKFLOW` | `--workflow` | `backup.yml` | 要触发的工作流文件名 |
| `YUC_REF` | `--ref` | `main` | 触发分支或 tag |
| `YUC_INTERVAL` | `--interval` | `86400` | 轮询间隔（秒，默认 24 小时；需要更及时可改如 `3600`） |
| `YUC_STATE` | `--state` | `~/.local/state/yuc-wiki-monitor/state.json` | 持久化基线与缓存头路径 |

附加开关：

- `--once`：执行一轮检测后退出（供 cron / systemd timer / 手动测试使用）。
- `--dry-run`：只拉取并判断变化，不调用 GitHub API，不修改 `state.json`。
- `--force`：忽略已保存的 `ETag` 与 `Last-Modified`，强制拉取完整 feed。
- `--verbose`：输出更详细的调试日志。

---

## 可靠性设计

- **首次不误触发**：`state.json` 不存在时仅落盘当前 feed 快照作为基线。
- **精准变更判定**：同时跟踪 feed 级 `<updated>` 与每条 entry 的 `(canonical_url, updated)` 映射（链接统一规范为 `https://` 且去尾斜杠）；新增、修改、删除或 feed 时间更新都会触发。
- **重试与状态一致**：请求源站或调用 GitHub API 遇到网络错误 / `429` / `5xx` 时自动指数退避并尊重 `Retry-After`；最终失败时不推进 `state.json`，确保下轮继续补发。
- **并发安全**：若源站短时间内连续多次更新，工作流侧已配置 `concurrency` 串行排队，不会产生推送冲突；每周一 10:00（UTC+8）另有 Actions 定时任务作为兜底。
