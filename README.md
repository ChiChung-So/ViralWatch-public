# 爆款哨兵 · ViralWatch

> **公开版说明**：本仓库已脱敏，不含真实账号、cookie、数据库和飞书 webhook。首次使用请执行 `cp config.demo.json config.json`，再填入你自己的配置。仓库不附带 Chrome for Testing，请先在 macOS 安装 Google Chrome，或在 `config.json → browser.chrome` 中指定浏览器路径。

盯着你自己的社媒号（**抖音 / 快手 / B站 / 小红书 / 得物**，一个平台可以挂一堆矩阵号），每隔几分钟抓一次每条作品的播放量，换算成「播放/小时」，冲起来就推一条飞书消息。

**默认无头运行**：Chrome 在后台跑，不弹窗、不抢焦点，你该干嘛干嘛。

```
播放量采样 ──► 增速 = Δ播放 / Δ时间 ──► 阈值 + 自身基线 ──► 连续确认 ──► 飞书卡片
     ▲                                                              │
     └──────────── 网页面板（实时增速榜 / 预警记录）◄────────────────┘
```

## 三步跑起来

```bash
cd viral-watch

# 1. 加号（矩阵号就多跑几次，每个号自动分配独立登录态）
./bin/viralwatch add douyin 抖音-01
./bin/viralwatch add douyin 抖音-02
./bin/viralwatch add bilibili B站主号 --handle 你的UID

# 2. 逐个登录（B站不用登）。每登好一个按一次回车
./bin/viralwatch login

# 3. 常驻
./bin/viralwatch run
```

面板：<http://127.0.0.1:8787>

飞书推送要单独开：群设置 → 群机器人 → 添加自定义机器人 → 复制 webhook 地址，
填进 `config.json → notify.feishu.webhook`，把 `dry_run` 改成 `false`。先验通道：`./bin/viralwatch test`。

## 静默运行是怎么回事

`config.json → browser.headless` 默认 `true`，Chrome 用 `--headless=new` 起，**完全不出窗口**。

- 只有 `./bin/viralwatch login` 会强制开窗口（不然你没法扫码登录），登完那几个窗口直接关掉就行。
- 平时轮询、抓数据全在后台，不抢焦点、不弹提示。
- 万一某个平台在无头模式下认不到作品（少数站会检测无头），把 `headless` 改成 `false`——窗口还是不会挡你，因为可以拖到副屏/另一个桌面。

同时最多开几个 Chrome 由 `browser.max_concurrent` 控制（默认 2），空闲 `idle_minutes`（默认 15 分钟）自动回收，矩阵号多了也不会把内存吃干净。

## 关于「爆款」的判定

一条作品同时满足下面几条才推（都能在 `config.json → rules` 里改）：

| 规则 | 默认值 | 意思 |
|---|---|---|
| `abs_views_per_hour` | 5000 | 每小时新增播放 ≥ 5000 |
| `baseline_multiple` | 3.0 | 或达到你近 14 天自身中位增速的 3 倍（号大了自动抬高门槛） |
| `min_delta_views` | 800 | 单次采样至少涨 800，避免小数字抖动 |
| `confirm_samples` | 2 | **连续 2 次**采样都达标才报 |
| `min_window_seconds` | 120 | 两次采样间隔太短的增速不算数 |
| `min_age_minutes` | 15 | 刚发 15 分钟内的数据不稳，先不判 |
| `max_post_age_hours` | 168 | 只看 7 天内的作品 |
| `cooldown_minutes` | 360 | 同一作品 6 小时内不重复报 |
| `escalate_multiple` | 1.6 | 但增速又涨了 60% 以上，再报一次 |
| `daily_cap_per_account` | 8 | 单个号一天最多推 8 条，防矩阵号刷屏 |

轮询间隔 `poll_interval_sec` 默认 300 秒，每个号带 ±45 秒的固定错峰——几十个号也不会同一秒一起冲平台。

## 五个平台怎么抓

| 平台 | 数据从哪来 | 要登录 | 稳定性 |
|---|---|---|---|
| 抖音 | 创作服务平台「作品管理」页 | 是 | 稳 |
| 快手 | 创作者中心「作品管理」页 | 是 | 较稳 |
| B站 | 空间接口（填 UID 就行） | **不用** | 会被风控，自动重试 6 次 |
| 小红书 | 创作中心「笔记管理」页 | 是 | 一般（改版勤） |
| 得物 | 得物创作者后台 | 是 | **待验证**（入口可能不同） |

没有写死任何一家的 CSS 选择器，两层兜底：先递归扫页面 XHR 里的 JSON 找「带播放量字段的记录数组」，再退到扫页面文字。两层都认不出来时会明确报「需要标定」，而不是假装成功。

### 认不出来就标定

```bash
./bin/viralwatch calibrate douyin
```

导出 `logs/calibrate-douyin-<profile>.json`：页面正文、作品链接、抓到的接口列表、两层各自解析出的前 10 条。把这个文件发我，我加个字段名就行。

## 矩阵号怎么组织

一个号 = 一个 `profile` = 一个独立 Chrome 登录态（目录在 `.chrome-profiles/<profile>/`），互不串号。

```bash
./bin/viralwatch add douyin 抖音-03          # 自动 profile = douyin-03
./bin/viralwatch add douyin 抖音-04 --profile dy-main   # 或自己指定
./bin/viralwatch accounts                    # 看现在有哪些号
./bin/viralwatch rm 抖音-03                  # 删（只删配置，历史数据留着）
```

加完记得 `login` 把新号登一遍。

## 飞书消息长这样

红色卡片，标题「🔥 爆款预警 · 抖音」，正文是作品标题、当前播放、增速、这个窗口涨了多少、阈值多少，底下带「打开作品」按钮。

群机器人开了**签名校验**就把密钥填到 `notify.feishu.secret`，会自动带 `timestamp + sign`。

## 常驻 / 开机自启

```bash
./bin/install-agent.sh      # LaunchAgent：开机自启、挂了自动拉起
./bin/uninstall-agent.sh
tail -f logs/agent.out.log
```

合盖休眠时不跑。要真 7×24，关掉自动休眠，或者丢到常开的小主机上。

## 命令一览

```
./bin/viralwatch add <平台> <名字> [--profile X] [--handle UID]   加号
./bin/viralwatch rm <名字/profile>                              删号（配置）
./bin/viralwatch accounts                                       列出所有号
./bin/viralwatch login [--profile X] [--all]                    逐个登录
./bin/viralwatch once                                           强制采一轮
./bin/viralwatch run                                            常驻：轮询 + 面板 + 推送
./bin/viralwatch serve                                          只开面板
./bin/viralwatch status                                         库里现状
./bin/viralwatch test                                           发测试消息
./bin/viralwatch calibrate <平台> [--profile X]                  导出标定样本
./bin/start-browser.sh <profile> [--windowed]                   手动预热某个 Chrome
python3 tests/selftest.py                                       端到端自测
python3 tests/demo_seed.py && ./bin/viralwatch --config config.demo.json serve   看演示面板
```

全局 `--config <路径>` 可以换一套配置。

## 目录

```
viral-watch/
├── config.json            账号 / 阈值 / 飞书 / 浏览器（主要改这个）
├── platforms.json         各家从哪个页面抓、作品链接长什么样
├── .chrome-profiles/      每个号的登录态（别手动删）
├── viralwatch.py          命令行入口
├── monitor/
│   ├── runner.py         轮询调度（按号错峰到期）
│   ├── detect.py         增速判定
│   ├── notify.py         飞书卡片 + 签名
│   ├── db.py             SQLite
│   ├── browser.py        CDP 客户端 + Chrome 池（无头 / 按需 / 回收）
│   ├── net.py            HTTP（直连，绕开系统代理）
│   ├── server.py         面板 + JSON 接口
│   └── adapters/         creator_center（通用）/ bilibili（免登录）
├── web/index.html        面板
├── data/                 SQLite 库
└── logs/                 运行日志、Chrome 日志、dry-run 消息、标定样本
```

## 排错

**面板全是「要登录」** → 登录态掉了。`./bin/viralwatch login` 重登。

**「Chrome 起不来」** → 看 `logs/<profile>.chrome.log`，里面是 Chrome 自己的输出。

**B站一直 -352** → 风控。`./bin/viralwatch once` 多跑两次会自动重试；还不行就把 `platforms.json` 里 bilibili 的 `adapter` 改成 `creator_center`，用登录态走页面。

**飞书没收到** → `./bin/viralwatch test`；检查 `dry_run` 是否还开着；检查机器人是否被移出群。

**想更快** → 调小 `poll_interval_sec`，但别低于 120 秒。这是拿你自己的登录态刷你自己后台，太猛会被当爬虫。
