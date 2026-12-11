# 📺 fuck-isp-tv-addict

用浏览器同时挂多个 CCTV 电视直播 Tab，疯狂刷下行流量，附带一个 Web 面板实时看刷了多少。

## 💡 初衷

傻逼运营商把上行限速了，据说是按**上行/下行比例**简单粗暴判断是否 PCDN 节点。那就他妈把下行刷上去，把比例拉回来。

## ⚙️ 工作原理

基于 Playwright 启动一个 Chromium 窗口，把配置里的直播频道各开一个 Tab 同时播放（自动静音、允许自动播放），统计总下行流量、实时速率、每个频道的流量，以及浏览器进程树的内存占用，并通过 FastAPI + Jinja2 的 Web 面板实时展示。

## 🧰 技术栈

[![Python](https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![uv](https://img.shields.io/badge/uv-package%20manager-DE5FE9?logo=python&logoColor=white)](https://docs.astral.sh/uv/)
[![Playwright](https://img.shields.io/badge/Playwright%20%2B%20Chrome-1.65%2B-2EAD33?logo=googlechrome&logoColor=white)](https://playwright.dev/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Uvicorn](https://img.shields.io/badge/Uvicorn-0.32%2B-499848?logo=python&logoColor=white)](https://www.uvicorn.org/)
[![Jinja2](https://img.shields.io/badge/Jinja2-3.1-B41717?logo=jinja&logoColor=white)](https://jinja.palletsprojects.com/)
[![Chart.js](https://img.shields.io/badge/Chart.js-4.4-FF6384?logo=chartdotjs&logoColor=white)](https://www.chartjs.org/)
[![SQLite](https://img.shields.io/badge/SQLite-3-003B57?logo=sqlite&logoColor=white)](https://sqlite.org/)
[![psutil](https://img.shields.io/badge/psutil-6.0-3776AB?logo=python&logoColor=white)](https://github.com/giampaolo/psutil)

| 类别 | 技术 | 用途 |
|------|------|------|
| 语言 / 运行时 | Python 3.13+ | 主程序 |
| 依赖管理 | [uv](https://docs.astral.sh/uv/) | 安装、锁定依赖与运行 |
| 浏览器自动化 | [Playwright](https://playwright.dev/) + 系统 Chrome/Chromium | 多 Tab 挂播、CDP 流量计量 |
| Web 框架 | [FastAPI](https://fastapi.tiangolo.com/) + [Uvicorn](https://www.uvicorn.org/) | HTTP API、SSE 实时推送 |
| 模板 / 静态 | [Jinja2](https://jinja.palletsprojects.com/) + 原生 JS/CSS | 服务端渲染面板 |
| 图表 | [Chart.js](https://www.chartjs.org/) 4.4（jsDelivr CDN） | 速率 / 内存曲线 |
| 存储 | SQLite（标准库 `sqlite3`） | 历史采样与持久化计数 |
| 系统信息 | [psutil](https://github.com/giampaolo/psutil) | 浏览器进程树内存采集 |
| 配置 | [PyYAML](https://pyyaml.org/) | `config/config.yaml` 解析 |

## 📸 预览

单个 Chrome 窗口内多 Tab 同时挂播（自动静音）：

![Chrome 多 Tab 挂播](preview/preview.chrome.png)

Web 面板实时展示累计下行、实时速率、进程内存与各频道流量：

![Web 面板预览](preview/preview.webui.png)

## ✨ 功能特性

1. 多 Tab 同时挂机播放，单窗口不炸屏；面板完全由配置驱动，`channels` 增删频道后自动生成对应曲线
2. 累计下行流量 / 实时速率 / 运行时长 / 活跃 Tab 一览
3. 下行流量基于 CDP 精确计量（HLS 分片没有 `content-length` 也不漏计），并统计每频道流量与播放状态（播放中 / 暂停 / 停播缓冲 / 探测失败）
4. 自愈看门狗：浏览器 / Tab 断开自动重启，播放器暂停自动恢复 / 重载，播放探测连续异常（超时或页面挂死）也会强制重载，长时间无流量自动刷新（对停播频道退避重试）；面板连续无响应自动退出等待外部重启
5. 浏览器定时回收（默认 24 小时，可关闭），回收时保留本次会话各频道流量
6. 每频道自动切换画质（超清/高清/标清/流畅/自动），所选画质不可用时自动逐级回退（720→540→480→360），全部失败再退避重试
7. 浏览器进程树内存占用采集（PID 去重；Linux 用 PSS，避免共享内存重复计数）
8. 下行速率折线图（Chart.js）+ 时间范围切换（30 秒 ~ 30 天）
9. 历史数据 SQLite 持久化（`data/stats.db`），自动清理过期数据；数据库占用卡片实时显示已用 / 上限 / 保留天数
10. 浏览器重启次数、统计重置次数、最近回收时间持久化到 SQLite；轻量 `GET /api/health` 健康检查；深色面板（LXGW 文楷，jsDelivr CDN）

## 📊 数据采样与存储

展示与入库解耦（思路同 [Beszel](https://github.com/henrygd/beszel)）：基础采样率 1 秒，数据先进入**内存环形缓冲**按档位粒度聚合、通过 SSE 推给前端（1 秒刷新，仅展示）；SQLite（`data/stats.db`，已被 git 忽略）所有档位统一按 **60 秒**入库，长档位查询时再按展示粒度聚合，避免高频写盘。

| 档位 | 展示粒度 | 点数上限 | 数据保留期 |
|------|----------|----------|------------|
| 30 秒 | 1s | 30 | 1 小时 |
| 1 分钟 | 1s | 60 | 1 小时 |
| 1 小时 | 5s | 720 | 2 小时 |
| 12 小时 | 60s | 720 | 13 小时 |
| 24 小时 | 120s | 720 | 25 小时 |
| 1 周 | 15min | 672 | 8 天 |
| 30 天 | 1h | 720 | 31 天 |

> 入库粒度现统一为 **60s**（所有档位一致）；长档位曲线在查询时按上表展示粒度聚合。

重启后，内存中尚未落库的最近数据会丢失：短档位曲线会先显示已入库的 60s 点（30s 档可能短暂为空），随后按 1s 实时补满；长档位历史完整保留。历史累计下行、浏览器重启次数、统计重置次数与最近回收时间同样持久化在 SQLite 中，重启进程不会丢失。

**磁盘占用估算**（默认 5 频道：total + memory + ch0~ch4 共 7 条序列）：

- 每行约 90 B（含 SQLite 页/索引开销），7 条序列全档存满约 41 万行
- **稳态约 25~30 MB，30 天最大约 38 MB**（含 WAL），可忽略不计
- 两个可配置上限：`storage.max_disk_mb`（默认 **128 MB**）与 `storage.max_age_days`（默认 **31 天**）；超限时自动裁剪最老的长档位数据并回收空间，防止意外膨胀

## 📈 下行流量估算

按 **5 Mbps**（即 0.625 MB/s）持续跑满计算的下行流量：

| 周期 | 下行流量（十进制） | 约合（GiB） |
|------|------------------|------------|
| 1 小时 | 2.25 GB | 2.10 GiB |
| 1 天 | 54 GB | 50.3 GiB |
| 1 周 | 378 GB | 352 GiB |
| 30 天 | 1.62 TB | 1.47 TiB |
| 一季度（90 天） | 4.86 TB | 4.42 TiB |
| 一年（365 天） | 19.71 TB | 17.9 TiB |

换算口径：**1 Mbps ≈ 2.25 GB/小时 ≈ 5.4 GB/天**，其他速率按倍数直接换算。

> [!NOTE]
> - 上表是理论满速值，实际以面板「实时速率」为准；CCTV 超清单路码率通常 2~6 Mbps 波动，5 Mbps 约等于 1~2 路超清的保守估计。
> - 注意单位：若指 **5 MB/s**（即 40 Mbps），数值 ×8 → 18 GB/小时、432 GB/天、3.02 TB/周、12.96 TB/月。

## 📁 项目结构

```
fuck-isp-tv-addict/
├── main.py                      # 入口（薄封装，调用包内 runner）
├── config/
│   ├── config.example.yaml
│   └── config.yaml              # 本地配置（git 忽略）
├── pyproject.toml
├── preview/                     # README 预览截图
├── data/                        # SQLite 采样数据库（运行时生成，git 忽略）
└── src/
    └── fuck_isp_tv_addict/
        ├── __init__.py
        ├── __main__.py          # python -m fuck_isp_tv_addict
        ├── runner.py            # 启动浏览器 watcher + uvicorn
        ├── config.py            # 配置加载
        ├── stats.py             # 多档位聚合 + SQLite 持久化
        ├── console.py           # 带 emoji / 颜色的终端日志
        ├── watcher.py           # Playwright 浏览器管理 + 流量/内存采集
        └── web/
            ├── server.py        # FastAPI app + 路由
            ├── templates/
            │   └── index.html
            └── static/
                ├── css/style.css
                └── js/app.js
```

## 🚀 快速开始

需要 Python 3.13+，推荐用 [uv](https://docs.astral.sh/uv/)：

```bash
# 安装依赖
uv sync

# 复制配置并按需修改（频道、面板端口等）
cp config/config.example.yaml config/config.yaml

# 运行（Ctrl+C 停止）
uv run main.py
```

> [!IMPORTANT]
> 运行前记得在 `config/config.yaml` 里配置好你系统中的 Chrome 路径（`browser.executable_path`），例如 Windows 的 `C:\Program Files\Google\Chrome\Application\chrome.exe` 或 Linux 的 `/usr/bin/google-chrome`。本项目强制使用系统浏览器，**不会**通过 Playwright 下载 Chromium（避免偷偷占用磁盘）；路径留空会直接启动失败。

启动后打开 <http://127.0.0.1:61209/> 查看面板。

## 🔧 配置说明

见 `config/config.example.yaml`，主要项：

- `browser.headless`：无头模式。`false` 有头（本地调试能看到窗口在播）；`true` 无头（服务器常驻）
- `browser.mute_audio`：静音，防止多个 Tab 同时外放
- `browser.disable_images`：禁页面图片，降低渲染 / 解码 CPU，默认 `true`（视频播放不受影响）
- `browser.extra_chrome_args`：额外透传给 Chrome 的参数列表（每项以 `--` 开头），默认空
- `browser.recycle_hours`：定时回收浏览器（小时），默认 `24`；`0` 关闭。回收时按频道名保留本次会话流量
- `browser.executable_path`：系统浏览器路径，留空会启动失败（不会下载 Playwright 自带 Chromium）
- `channels`：要挂的直播频道列表（名称 + URL），同一个窗口内各开一个 Tab；面板曲线随频道数量自动生成。默认开启 CCTV 2~6 共 5 路（CCTV-1 的 stream 老是 unknown，默认从 2 开始）
- `check_interval_seconds`：状态巡检 / 速率统计间隔
- `storage.max_disk_mb`：SQLite 文件大小上限（MB），默认 `128`，超限自动裁剪最老的长档位数据
- `storage.max_age_days`：采样数据最长保留天数，默认 `31`
- `web.host` / `web.port`：Web 面板监听地址与端口。本机用 `127.0.0.1`；局域网访问改成 `0.0.0.0`

## 🖥️ 使用场景

- **本机 Win11**：`headless: false`，有头浏览器直接看效果，本地测试
- **局域网 Linux 机器**：`headless: true` + `web.host: "0.0.0.0"`，无头常驻，局域网内用浏览器看面板

Linux 常驻建议用 systemd 或 screen：

```bash
screen -S tv-addict
uv run main.py
# Ctrl+A, D 脱离会话
```

> [!TIP]
> 也可以把它挂到 [MCSM](https://github.com/MCSManager/MCSManager)（MCSManager 面板）里当一个实例常驻：新建一个通用/命令行实例，启动命令填 `uv run main.py`（或 `python -m fuck_isp_tv_addict`），工作目录指向项目根目录即可，配合面板的自动重启、日志和开机自启更省心。
>
> MCSM 实例配置示例（**以下仅为示范，请务必替换成你自己环境的实际路径、`uv` 安装位置和端口**；MCSM 环境的 PATH 可能不含 `~/.local/bin`，建议 `uv` 写绝对路径）：
>
> | 项 | 值（示例，按实际环境替换） |
> |----|----|
> | 项目绝对路径 | `/data/fastapi/fuck-isp-tv-addict` |
> | 启动指令 | `/root/.local/bin/uv run main.py` |
> | 工作目录 | `/data/fastapi/fuck-isp-tv-addict`（必须，否则找不到 `config/config.yaml`） |
> | 面板地址 | `http://192.168.31.233:61209/` |
>
> 服务器常驻时记得：`browser.headless: true`、`browser.executable_path` 指向系统 Chrome（如 `/usr/bin/google-chrome`）、`web.host: "0.0.0.0"`（否则只能本机访问）。

## ⚠️ 声明

> [!WARNING]
> **叠加声明：本工具仅供学习研究，请自行斟酌使用，出事了别怪作者。**
>
> - 使用本工具可能违反你的运营商服务合约（如被判定为 PCDN / 异常流量），可能导致限速、停网、封号乃至法律纠纷，一切后果由使用者自行承担。
> - 作者不对任何直接或间接损失负责，也不提供任何形式的担保。
> - 本项目采用 [MIT License](LICENSE)，在许可证范围内按「现状」提供。
> - 继续使用即代表你已阅读并同意以上全部条款。
