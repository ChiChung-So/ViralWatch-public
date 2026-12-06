# 爆款哨兵 · ViralWatch v2.0

> **v2.0**（2026-12-03）——在 1.0 基础上新增：网页面板、账号按平台分组、增删改名、批量删除 + 回收站、看后搜关键词占比推送、作品榜电商式排序、开机自启与桌面快捷方式。完整变更见文末 [更新日志](#九更新日志)。

盯着自己的社媒号（抖音 / 快手 / B站 / 小红书 / 得物），每隔几分钟抓一次播放量，换算成「播放/小时」，冲起来就推一条飞书消息。

**同一个代码库，三平台通用**：macOS（原生）· Linux（Debian/Ubuntu）· Windows 10/11。

```
播放量采样 ──► 增速 = Δ播放 / Δ时间 ──► 阈值 + 自身基线 ──► 连续确认 ──► 飞书卡片
     ▲                                                              │
     └──────────── 网页面板（实时增速榜 / 预警记录）◄────────────────┘
```

面板地址：<http://127.0.0.1:8946>

---

## 零、Windows 一键启动（本机已配好）

这台 Windows 机器已经装好 Python 和独立 Chrome，直接：

1. **双击桌面快捷方式「ViralWatch Panel」** —— 面板没跑就静默启动，再打开浏览器（推荐）
   - 项目里的 `open-panel.vbs` 是这个快捷方式的本体，可直接双击
1. **双击 `start.bat`** —— 前台启动服务并打开面板（带黑窗口，按 Ctrl+C 停止）
2. 浏览器进 <http://127.0.0.1:8946>
3. 面板顶部「一键操作台」：
   - **「➕ 新增账号」** → 选平台、填名字 → 添加后点该账号的「登录」
   - 每个账号卡片：**「登录」**（弹独立 Chrome）、**「停用/启用」**、**「改名」**、**「删」**（移入回收站）
   - **「✏️ 改名」** → 输入新名字 → 保存。**只改显示名，账号 ID 和历史数据都不变**
   - **「🗑️ 批量删除」** → 进入勾选模式 → 勾选多个账号（或「全选」）→「删除选中」→ 确认；「取消」退出
   - **「♻️ 回收站」** → 恢复 / 彻底删除（连点两次确认）；登录态目录一直保留，恢复不用重新扫码
   - **「↻ 刷新面板」** 手动拉最新数据（平时每 10 秒自动刷）
   - **「立即采集一轮」** 真去平台抓数据（跟刷新面板不同）
   - **「页面标定」/「看后搜标定」** 导出页面 JSON 样本
   - **「日志/数据/配置文件」** 一键打开对应目录

**作品榜排序**：榜单标题右侧有排序下拉 + 升降序按钮，也可直接点表头切换。可选：

| 排序依据 | 说明 |
|---|---|
| ↗ 实时增速 | 当前每小时播放增速（默认降序） |
| ▶ 播放量 | 总播放数 |
| ⚡ 峰值增速 | 历史最高增速 |
| 📅 发布时间 | 作品发布时间（按「最新发布」排很直观） |
| 🕐 首次发现 | 本系统第一次抓到该作品的时间 |
| ⏳ 作品年龄 | 发布至今多久 |
| 🔤 标题 | 按标题名排序 |

再点一次同一项（或点 ↑↓ 按钮）切换升序/降序。排序在前端做，不影响采集和数据。

> 面板里的登录是两步式（开窗口 → 完成），不需要在命令行按回车。
> 增删账号写的是 `config.json`，并同步数据库账号表；历史作品/预警数据不会删。
> 独立 Chrome 在 `bin/chrome-win64/`，跟你平时用的 Chrome **完全隔离**：
> 不同 exe、不同进程、不同登录态目录，互不干扰。

**举例：删掉 B站-示例号（bili-c1），新增一个视频号**
- 删单个：在卡片上找到「B站-示例号」→ 点 **删** → 确认
- 批量删：点 **「🗑️ 批量删除」** → 勾选要删的账号 → **「删除选中」** → 确认
- 加：点 **「➕ 新增账号」** → 平台选「视频号」→ 名字填「视频号-公司主号」→ profile 留空自动编号（或填 `sph-c1`）→ 添加 → 点新卡片的「登录」用微信扫码

### ♻️ 回收站（删除可后悔）

删账号不会直接消失，而是**先移进回收站**：

- 在卡片上点「删」或走「批量删除」→ 账号从面板消失，进回收站
- 点顶部 **「♻️ 回收站」** → 列出所有删掉的账号（带删除时间）
  - **恢复**：一键加回面板，profile 冲突时自动改名，**不用重新扫码登录**
  - **彻底删除**：第一次点只是进入确认状态（按钮变「⚠️ 再点一次确认」），再点一次才真删；6 秒不点自动取消
  - **清空回收站**：同样要连点两次确认

> 删除只动 `config.json` 的账号列表，历史数据（作品/预警）、浏览器登录态目录（profile）**都不删**。
> 之前删空所有账号后数据库没跟着清、面板还能看到旧账号的问题已修——现在全删会正确清库。

> 视频号走 `channels.weixin.qq.com/platform/post/list`，**需要微信扫码登录，会话容易掉**；
> 字段是否匹配需要跑一次「页面标定」验证，不匹配的话把样本发我加字段。

换机器或重装时：先跑 `bin\setup-chrome.ps1` 装独立 Chrome（自动探测，无需改配置）。

---

## 一、快速开始（三个平台）

### 前置：Python

项目只用 Python 标准库，**不需要 pip 装依赖**（`vendor/` 里自带 websocket-client）。
需要 Python 3.8+。

| 平台 | 安装 Python |
|---|---|
| macOS | 系统自带，或 `brew install python@3` |
| Debian/Ubuntu | `sudo apt install python3` |
| Windows | [python.org](https://www.python.org/downloads/) 安装时勾选 **Add Python to PATH** |

### 前置：浏览器

项目通过 CDP 控制一个本机 Chrome/Chromium 抓数据。推荐用**项目自带的独立 Chrome**（Chrome for Testing），
因为它不写注册表、不关联协议、不碰你的主力浏览器，登录态也单独存放。

| 平台 | 一键安装独立 Chrome | 探测优先级 |
|---|---|---|
| Windows | `powershell -ExecutionPolicy Bypass -File bin\setup-chrome.ps1` | 项目自带 → 系统 Chrome |
| macOS | 下载 Chrome for Testing 解压到 `bin/chrome-mac/` | 项目自带 → 系统 Chrome |
| Debian/Ubuntu | `sudo apt install chromium` | 项目自带 → `/usr/bin/chromium` |

> 探测顺序：`CHROME_BIN` 环境变量 → 项目自带 `bin/chrome-*` → 系统默认路径。
> 独立 Chrome 优先，保证监控用的实例跟你日常浏览器完全隔离。也可以在 `config.json → browser.chrome` 里写死路径。

### 三步跑起来

```bash
# 1. 从模板生成配置，填飞书 webhook（见下文「配置」）
cp config.example.json config.json

# 2. 加号 + 登录（B站不用登录，填 UID 即可）
./bin/viralwatch add douyin 抖音-01
./bin/viralwatch login              # Windows 用 .\bin\viralwatch.bat login

# 3. 常驻运行
./bin/viralwatch run
```

打开 <http://127.0.0.1:8946> 看面板。

---

## 二、开机自启（三平台各自的方式）

| 平台 | 安装 | 卸载 | 机制 |
|---|---|---|---|
| macOS | `bash deploy/macos/install-agent.sh` | `bash deploy/macos/uninstall-agent.sh` | launchd LaunchAgent |
| Linux | `sudo bash deploy/linux/install.sh <用户名>` | `systemctl disable --now viralwatch@<用户名>` | systemd |
| Windows | `powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1` | `deploy\windows\uninstall.ps1` | 任务计划程序 |

查看运行状态：

```bash
# macOS
tail -f logs/agent.out.log

# Linux
systemctl status viralwatch@<用户名>
journalctl -u viralwatch@<用户名> -f

# Windows（PowerShell）
Get-ScheduledTask -TaskName ViralWatch | Get-ScheduledTaskInfo
```

> Linux / Windows 的安装脚本会顺手关掉合盖休眠——笔记本当服务器必须做这一步，否则盖盖子就停了。

### 开机自启（Windows，启动文件夹方式）

- 安装：把项目里的 `start-panel-autostart.vbs` 复制到
  `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\`，改名为 `ViralWatch-Panel.vbs`
- 卸载：删掉启动文件夹里的 `ViralWatch-Panel.vbs` 即可
- 原理：登录时检查 8946 端口（只认 LISTENING，TIME_WAIT 不算），空闲才用 `pythonw.exe` 静默启动
  **`viralwatch.py run`（采集 + 面板 + 飞书推送 + 定时报告，无黑窗口）**，不重复开进程

> ⚠️ **务必是 `run` 不能是 `serve`**：`serve` 只开只读面板，不采集、不推送、不发报告。
> 之前踩过这个坑——面板能打开但永远没推送，就是因为自启脚本用了 `serve`。
> 桌面快捷方式「ViralWatch Panel」走的 `open-panel.vbs` 同样是 `run`。

**排查为什么没自启**：双击 `check-autostart.bat`，它会显示启动脚本是否安装、最近启动记录、当前面板状态、系统开机时间。

> 常见原因：**电脑没重启过**。启动文件夹只在「登录」时触发，睡眠唤醒/注销重登都不会跑。
> 每次脚本触发都会往 `logs\autostart.log` 写记录（英文）——有日志说明跑过，没日志说明没被触发；
> 日志末尾 `Run rc=0 (0=ok)` 表示启动成功。
>
> 注意：`start-panel-autostart.vbs` 必须保持**纯 ASCII**。中文 Windows 的 VBScript 按 ANSI 解码，
> 文件里带中文会触发「未结束的字符串常量 / 800A0409」编译错误并弹窗。日志也刻意用英文写。

---

## 三、配置（config.json）

`.gitignore` 已把 `config.json` 排除，**真实配置不会上传 GitHub**。仓库里只有脱敏的 `config.example.json`。

必填项：

| 字段 | 说明 |
|---|---|
| `browser.chrome` | Chrome 路径，留空则自动探测 |
| `notify.feishu.webhook` | 飞书群机器人 webhook 地址 |
| `notify.feishu.secret` | 开了签名校验才填 |
| `notify.feishu.dry_run` | 调试时 `true`（只写日志不发消息），确认没问题改 `false` |
| `web.host` | 默认 `127.0.0.1` 只本机访问；要局域网访问改 `0.0.0.0` 并自行加防火墙 |
| `web.port` | 默认 8946 |

**爆款判定规则**（都在 `config.json → rules` 可调）：

| 规则 | 默认 | 意思 |
|---|---|---|
| `abs_views_per_hour` | 5000 | 每小时新增播放 ≥ 5000 |
| `baseline_multiple` | 3.0 | 或达到近 14 天自身中位增速的 3 倍 |
| `min_delta_views` | 800 | 单次采样至少涨 800，避免抖动 |
| `confirm_samples` | 2 | 连续 2 次达标才报 |
| `min_window_seconds` | 120 | 采样间隔太短不算数 |
| `min_age_minutes` | 15 | 刚发 15 分钟内不判 |
| `max_post_age_hours` | 168 | 只看 7 天内作品 |
| `cooldown_minutes` | 360 | 同一作品 6 小时内不重复报 |
| `daily_cap_per_account` | 8 | 单号一天最多推 8 条 |

---

## 四、命令一览

```
bin/viralwatch add <平台> <名字> [--profile X] [--handle UID]   加号
bin/viralwatch rm <名字/profile>                              删号（配置）
bin/viralwatch accounts                                       列出所有号
bin/viralwatch login [--profile X] [--all]                    逐个登录
bin/viralwatch once                                           强制采一轮
bin/viralwatch run                                            常驻：轮询 + 面板 + 推送
bin/viralwatch serve                                          只开面板
bin/viralwatch status                                         库里现状
bin/viralwatch test                                           发测试消息
bin/viralwatch calibrate <平台> [--profile X]                  导出作品列表标定样本
bin/viralwatch calibrate-search <平台> [--profile X] [--post-id] 导出看后搜字段标定样本
python3 tests/selftest.py                                     端到端自测
python3 tests/selftest_extras.py                              评论热词/看后搜自测
```

Windows 把 `bin/viralwatch` 换成 `bin\viralwatch.bat`。全局 `--config <路径>` 可以换一套配置。

---

## 五、五个平台怎么抓

| 平台 | 数据来源 | 要登录 | 稳定性 |
|---|---|---|---|
| 抖音 | 创作服务平台「作品管理」页 | 是 | 稳 |
| 快手 | 创作者中心「作品管理」页 | 是 | 较稳 |
| B站 | 空间接口（填 UID 就行） | 不用 | 会被风控，自动重试 |
| 小红书 | 创作中心「笔记管理」页 | 是 | 一般（改版勤） |
| 得物 | 得物创作者后台 | 是 | 待验证 |

没有写死 CSS 选择器：先递归扫页面 XHR 里的 JSON 找播放量字段，再退到扫页面文字。两层都认不出来会明确报「需要标定」，而不是假装成功。

认不出来时：

```bash
./bin/viralwatch calibrate douyin
# 把 logs/calibrate-douyin-<profile>.json 发给维护者加字段名
```

---

## 五·五、评论区热词 + 看后搜（新功能）

### 评论区热词

面板底部「评论区热词」区块，按时间窗汇总所有平台的评论/弹幕高频词，还能分平台看。算法是纯 Python 的 n-gram（不装 jieba），中文短文本够用。

**采集覆盖**：

| 平台 | 来源 | 要登录 |
|---|---|---|
| B站 | 公开评论接口 + 弹幕接口 | 不用 |
| 抖音/快手/小红书/得物 | 登录态浏览器打开作品详情页，听网络 JSON | 是（复用已有 profile） |

配置在 `texts` 段：

```json
"texts": {
  "enabled": true,
  "hotword_window_hours": 24,
  "max_posts_per_cycle": 2,
  "comment": {
    "json_filter": ["comment", "reply", "list"],
    "comment_keys": ["text", "content", "comment", "desc"]
  }
}
```

`comment_keys` 是评论正文的候选字段名，代码递归扫 JSON 命中就用；认不出来就返回空，不会瞎猜。想改某个平台的专属行为，在 `comment` 下加同名平台键（如 `"douyin": {"scroll": 3, "mobile": false}`）。

### 看后搜（作品流量来源搜索词）

抓的是「单条作品 → 流量分析 → 用户搜了什么词刷到这条」这组数据。没有公开 API，靠登录态浏览器打开作品数据页、听网络 JSON。**默认关闭**，要开就改 `config.json` 里的 `search_terms.enabled = true`。

```json
"search_terms": {
  "enabled": true,
  "refresh_hours": 24,
  "max_age_hours": 168,
  "min_count": 10,
  "in_push": true,
  "push_top": 8,
  "platforms": {
    "douyin": {
      "url": "https://creator.douyin.com/creator-micro/data/content/video/{id}",
      "word_keys": ["word", "keyword", "search_word", "query"],
      "count_keys": ["count", "value", "search_cnt", "uv"],
      "json_filter": ["search", "flow", "data"]
    }
  }
}
```

`{id}` 会替换成作品 ID。**这个 url 和字段名需要你按自己后台的实际情况标定一次**：

```bash
./bin/viralwatch login --profile douyin-c1          # 先登录
./bin/viralwatch calibrate-search douyin --profile douyin-c1
# 把 logs/calibrate-search-douyin-<profile>.json 发我，我据此锁定 word_keys/count_keys
```

标定脚本会打开 Chrome 窗口、加载作品数据页、把抓到的所有 JSON 样本落盘。之后把 `platforms.douyin.url` 改成你后台真实的作品数据页地址即可。

> 说明：巨量星图那种「看后搜人数/次数/率」是付费投后数据，跟这里的自然流量搜索词不是一回事，本功能抓的是后者。

#### 推送里带上「看后搜关键词占比」

两种推送都会自动带这个区块：

- **爆款预警**：显示**这条爆款作品**的看后搜关键词占比
- **定时数据报告**：显示**最近一次采到看后搜数据的那条作品**的占比，标题里带作品名

格式长这样：

```
🔍 看后搜关键词占比
　·　露营装备　60.0%（6000）
　·　轻量帐篷　40.0%（4000）
　合计搜索 10000 次
```

占比 = 该词搜索次数 ÷ 这条作品所有词的总量，按次数降序。相关配置：

| 字段 | 默认 | 作用 |
|---|---|---|
| `in_push` | `true` | 设为 `false` 则两种推送都不带这个区块 |
| `push_top` | `8` | 推送里最多列几个词 |

> **没数据就不显示**：看后搜默认关闭，且要按上面步骤用登录态标定 + 跑采集后库里才会有词。库里没数据或查询失败时，推送卡片保持原样，不会推空区块，也不会影响主预警发出。

---

## 六、目录结构

```
.
├── start.bat               Windows 双击启动（面板 + 服务）
├── viralwatch.py           命令行入口（共用）
├── monitor/                采集/判定/通知/面板（共用）
│   ├── platforms_compat.py 跨平台适配层：独立 Chrome 优先探测 + 进程清理
│   ├── actions.py          面板一键操作：后台任务 + 账号增删 + 登录/标定
│   ├── server.py           网页面板 + JSON API（含一键操作接口）
│   ├── pageprobe.py        通用页面探测：听网络 JSON 递归找词 + DOM 兜底
│   ├── texts.py            评论/弹幕采集（B站公开接口 + 其他平台浏览器）
│   ├── hotwords.py         中文热词提取（n-gram）
│   └── search_terms.py     看后搜/流量来源搜索词采集
├── web/index.html          面板 + 一键操作台（共用）
├── vendor/websocket/       自带依赖（共用）
├── config.example.json     脱敏配置模板（上传）
├── config.json             真实配置（.gitignore 排除，不上传）
├── platforms.json          各平台抓取规则（共用）
├── bin/
│   ├── viralwatch          macOS / Linux 入口
│   ├── viralwatch.bat      Windows 命令行入口
│   ├── setup-chrome.ps1    一键下载独立 Chrome（Windows）
│   └── chrome-win64/       独立 Chrome 本体（.gitignore 排除，不上传）
├── deploy/
│   ├── macos/              launchd 自启脚本（原版）
│   ├── linux/              systemd 服务 + 一键安装
│   └── windows/            计划任务 + 一键安装
├── tests/                  自测脚本
└── data/                   SQLite 库（.gitignore 排除，不上传）
```

---

## 七、换机器迁移须知

- **登录态不跨机器**：`.chrome-profiles/` 没进仓库，换机器要重新 `login` 扫码（抖音/快手/小红书/得物），B站 cookie 要重新 harvest。
- **历史数据可选**：`data/viralwatch.db` 被 `.gitignore` 排除。想迁移历史数据就手动拷贝这个文件和 `data/cookies-*.json`。
- **飞书 webhook 保密**：`config.json` 含机器人地址，泄露会导致别人往群里发消息。

## 八、排错

| 现象 | 处理 |
|---|---|
| 面板全是「要登录」 | 登录态掉了，`./bin/viralwatch login` 重登 |
| 「Chrome 起不来」 | 看 `logs/<profile>.chrome.log`；确认 `browser.chrome` 路径正确 |
| B站一直 -352 | 风控，`./bin/viralwatch once` 多跑几次会自动重试 |
| 飞书没收到 | `./bin/viralwatch test`；检查 `dry_run` 和机器人是否被移出群 |
| Linux 上服务半夜停了 | 检查是否合盖休眠，`install.sh` 已处理；或 `loginctl enable-linger <用户名>` |

---

## 九、更新日志

### v2.0 — 2026-12-03

在 1.0（命令行 + 飞书预警）基础上，补齐了可视化管理、账号生命周期和推送内容：

**网页面板**
- 新增 `web/index.html` 实时面板：增速榜、预警记录、关键指标一眼可见
- 一键操作台：新增账号、登录、停用/启用、改名、删除、批量删除、回收站、刷新、立即采集、页面标定
- 账号按平台分组展示，组内支持「选中本组」批量操作
- 增速榜电商式排序：按发布时间 / 播放量 / 峰值增速 / 作品年龄 / 标题等排序，点表头切换升降序

**账号生命周期**
- 改名只改显示名，锁定账号 ID，历史数据不断链
- 批量删除一次写盘 + 一次数据库同步
- 回收站（后悔药）：删除先进回收站，可一键恢复（登录态目录保留，不用重新扫码）；彻底删除需二次确认
- 修复「配置删空时数据库未同步清理」导致面板仍显示已删账号的 bug

**推送增强**
- 爆款预警和定时报告都带「最新视频看后搜关键词占比」，可配置开关与条数，无数据不显示空区块

**启动与运维**
- Windows 启动文件夹自启脚本（静默、无黑窗口），启动完整 `run`（采集 + 面板 + 推送 + 报告）
- 桌面快捷方式一键启动；开机自启排查脚本 `check-autostart.bat`
- 端口检测只认 LISTENING，避免 TIME_WAIT 误判；VBS 脚本纯 ASCII 规避中文编码问题

### v1.0 — 2026-11

初版：多平台播放量采样、增速阈值判定、飞书卡片预警、三平台部署脚本。
