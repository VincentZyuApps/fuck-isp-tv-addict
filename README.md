# fuck-isp-tv-addict

用浏览器同时挂多个电视直播 Tab，疯狂刷下行流量，附带一个 Web 面板实时看刷了多少。

## 初衷

傻逼运营商把上行限速了，据说是按**上行/下行比例**简单粗暴判断是否 PCDN 节点。上行刷不动，那就把下行刷上去，把比例拉回来。

## 工作原理

基于 Playwright 启动一个 Chromium 窗口，把配置里的直播频道各开一个 Tab 同时播放（自动静音、允许自动播放），统计总下行流量、实时速率、每个频道的流量，以及浏览器进程树的内存占用，并通过 FastAPI + Jinja2 的 Web 面板实时展示。

## 功能特性

- 多 Tab 同时挂机播放，单窗口不炸屏
- 累计下行流量 / 实时速率 / 运行时长 / 活跃 Tab
- 每个频道的单独下行流量统计
- 浏览器进程树内存占用（RSS）采集
- 下行速率折线图（Chart.js）
- 深色 Web 面板，LXGW 文楷字体（jsDelivr CDN）

## 项目结构

```
fuck-isp-tv-addict/
├── main.py                      # 入口（薄封装，调用包内 runner）
├── config.example.yaml
├── config.yaml                  # 本地配置（git 忽略）
├── pyproject.toml
└── src/
    └── fuck_isp_tv_addict/
        ├── __init__.py
        ├── __main__.py          # python -m fuck_isp_tv_addict
        ├── runner.py            # 启动浏览器 watcher + uvicorn
        ├── config.py            # 配置加载
        ├── stats.py             # 流量/速率/内存统计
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

## 快速开始

需要 Python 3.13+，推荐用 [uv](https://docs.astral.sh/uv/)：

```bash
# 安装依赖
uv sync

# 安装 Playwright 自带 Chromium（如果用系统浏览器可跳过）
uv run playwright install chromium

# 复制配置并按需修改（频道、浏览器路径、面板端口等）
cp config.example.yaml config.yaml

# 运行（Ctrl+C 停止）
uv run main.py
```

启动后打开 <http://127.0.0.1:61209/> 查看面板。

## 配置说明

见 `config.example.yaml`，主要项：

- `browser.headless`：无头模式。`false` 有头（本地调试能看到窗口在播）；`true` 无头（服务器常驻）
- `browser.mute_audio`：静音，防止多个 Tab 同时外放
- `browser.executable_path`：系统浏览器路径，留空则用 Playwright 自带 Chromium
- `channels`：要挂的直播频道列表（名称 + URL），同一个窗口内各开一个 Tab
- `check_interval_seconds`：状态巡检 / 速率统计间隔
- `web.host` / `web.port`：Web 面板监听地址与端口。本机用 `127.0.0.1`；局域网访问改成 `0.0.0.0`

## 使用场景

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

## 声明

> [!WARNING]
> **叠加声明：本工具仅供学习研究，请自行斟酌使用，出事了别怪作者。**
>
> - 使用本工具可能违反你的运营商服务合约（如被判定为 PCDN / 异常流量），可能导致限速、停网、封号乃至法律纠纷，一切后果由使用者自行承担。
> - 作者不对任何直接或间接损失负责，也不提供任何形式的担保。
> - 本项目采用 [MIT License](LICENSE)，在许可证范围内按「现状」提供。
> - 继续使用即代表你已阅读并同意以上全部条款。
