# MarketRadar 热度预警与定时采集

适用于 alu12138/MarketRadar 的 master。三种运行方式选一种。部署后会按原有配置发送飞书消息。请勿同时开两个独立采集器。

| 方式 | 采集与状态 | 条件与限制 |
| --- | --- | --- |
| Mac 定时触发 GitHub，推荐 | GitHub 负责采集、飞书和历史，Mac 只检查时间、按需触发 | Mac 用户保持登录，能访问 GitHub。Mac 休眠时仍有云端定时任务。GitHub 服务异常时会延迟。 |
| 只用 GitHub Actions | 仅合入配套工作流和代码，保留原飞书 Secret | 无需 Mac。定时事件可能延迟或丢失，不能保证每小时采到。 |
| Mac 本地采集 | 关闭云端任务后，导入最新历史，由 Mac 独立采集和发送 | 需要稳定联网、能访问 Google News 等来源、持有机器人地址并保持登录与唤醒。 |

## 一、云端配置

完整合入本次修改到 master。保留现有 FEISHU_WEBHOOK_URL，使用标准 ubuntu-latest、原有 uv.lock 和免费源。无需增加付费 API。定时任务仅在默认分支生效。确认 Actions → Get Hot News 已启用。

每小时第 17 和 47 分钟各尝试一次，运行中的任务不会被下一次触发取消。恢复并校验同仓 master 的最新 market-radar-heat-state，间隔不足 50 分钟就退出，避免重复采集与重复推送。50 分钟是任务节流时间，热度判定仍按原始 30–150 分钟执行。失败或过密的运行不会伪造样本。正常情况下每小时采一次，实际取决于队列和网络。

若需要手动运行，使用 Actions → Get Hot News → Run workflow，选择 master，保持 new_baseline 关闭。重新运行旧任务会被跳过，以避免重复。手动触发也受 50 分钟限制。不要运行 Check In，它会清理历史任务。

## 二、Mac 定时触发 GitHub

在登录的 Mac 终端运行。先完成第一节，再安装。用独立目录，安装后保留目录和 Python 路径。已安装并登录的工具可以跳过相应步骤。

```bash
brew install gh python
gh auth login --hostname github.com
git clone https://github.com/alu12138/MarketRadar.git "$HOME/MarketRadar-hourly"
cd "$HOME/MarketRadar-hourly"
python3 trendradar/radar.py install clock
```

安装时检查 master 的配套工作流，读取并校验最新归档。系统立即检查一次，此后每小时第 08、23、38、53 分钟检查。归档达到 50 分钟且没有在途任务时才请求一次 workflow_dispatch。云端获得并发锁后再次检查。Mac 用 gh 的已登录账号，需要仓库 Actions 写权限，无需把飞书地址、令牌写入 plist。机器休眠时不会定时采集，唤醒后检查一次，不回填漏掉的小时。

```bash
cd "$HOME/MarketRadar-hourly"
python3 trendradar/radar.py check
launchctl print "gui/$(id -u)/com.alu12138.marketradar"
tail -n 40 "$HOME/Library/Application Support/MarketRadar/agent.log"
```

check 只读，不触发任务。停止 Mac 辅助调度用 `python3 trendradar/radar.py stop`，云端仍按计划执行。若账号、Python 或 gh 路径变更，停止后重新安装。

## 三、完全在 Mac 采集，替代方案

仅当可以长期在线并访问所需来源时使用。使用含有 trendradar/radar.py 的独立仓库副本，在根目录执行。请先按上节登录 gh。若已安装 clock，先执行 stop。不要在多个账号或设备启动 local。

```bash
brew install uv
uv sync --frozen --no-dev --python 3.12
.venv/bin/python -m unittest discover -s tests -p 'test_market_radar*.py' -v
gh workflow disable crawler.yml -R alu12138/MarketRadar
.venv/bin/python trendradar/radar.py install local
```

如尚有任务在途，等它结束后重试最后一条。安装时会检查云端已经手工停用，下载最新归档，静默输入一条飞书机器人的 Webhook。若本机已有更新历史就继续沿用。安装或连通性检查失败时请及时恢复云端工作流。切换前不要删除原状态。

本地每 15 分钟检查，到期才运行一次。通过 GITHUB_ACTIONS=true 禁止自动打开浏览器。沿用 config/config.yaml、config/frequency_words.txt 与原中文飞书渲染器。保留 RSS 分析和关键词新闻，隐藏单独订阅区。不要把 display.regions.rss 改成 false，否则会连分析也跳过。登录项不会继承终端的代理环境。若来源不足，请检查网络与当前配置中的 advanced.rss，保持至少 75% 来源成功。开机后需登录用户，Mac mini 可在系统设置中允许显示器关闭时防止自动睡眠。

状态、上次备份、日志和 webhook 位于 `~/Library/Application Support/MarketRadar/`，webhook 为用户私有明文文件，权限 600。不要提交到 Git。爬虫的数据库和报告仍保存在独立项目的 output 等原路径，勿将该工作目录用于推送代码。

```bash
.venv/bin/python trendradar/radar.py status
tail -n 40 "$HOME/Library/Application Support/MarketRadar/agent.log"
```

恢复云端前先执行以下命令，确保本地停止成功。两端各自保留历史，本地数据不会自动上传。切回云端时若历史已落后，建议距上次云端统计超过 150 分钟再启用，避免把本地已处理的资讯判成云端新增。常规榜单仍会包含现有新闻。

```bash
.venv/bin/python trendradar/radar.py stop && gh workflow enable crawler.yml -R alu12138/MarketRadar
```

## 四、观察恢复

- 在 Actions 摘要或本地日志看实际间隔、有效样本数和各组最少样本数。超过 150 分钟时只建立去重基线。来源不足时跳过，热度状态没有推进会标记失败。飞书常规消息成功不代表热度有效。
- 过去 24 小时须有至少 6 个此前的有效样本。若刚建立基线且历史全无效，每小时连续成功 6 次后，第 7 次才有普通预警资格。政策线索仍要求当前间隔有效，不受 6 条限制。没有突增不会发送普通预警。
- 状态仍为 v1。样本滚动 30 天，指纹 7 天，普通告警冷却 6 小时，升级可提前提示。云端新归档设置保留 30 天，受仓库上限约束，不会延长旧归档寿命。归档缺失或损坏时先检查权限、网络、历史归档与备份，默认暂停本轮发送，避免重置去重。仅当确实没有可用归档和备份时，才手工勾选 new_baseline 重新建基线。
- 发现热度发送失败时任务会报错，不写成功冷却。不会自动重放已过时的提醒。若发送成功而状态上传失败，下一轮存在重复风险。请优先检查 Save heat history 步骤。
- 测试命令仅使用模拟数据、模拟通知与离线渲染，不会实际发飞书。线上采集间隔需实际观察至少 7 个有效间隔。

[GitHub 定时事件](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) · [费用说明](https://docs.github.com/en/actions/concepts/billing-and-usage) · [Apple 定时任务](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/ScheduledJobs.html)
