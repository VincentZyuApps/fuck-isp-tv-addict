# AGENTS.md

本文件给 AI 编码代理（agent）使用，记录本项目的约定。

## 日志风格（必须遵守）

所有终端日志统一走 `src/fuck_isp_tv_addict/console.py`，不要直接 `print`。风格：

- **emoji 前缀 + 彩色 `[标签]` + 正文**，格式 `🚀 [启动] 正文`
- 语义对应：

  | 函数 | emoji | 颜色 | 用途 |
  |------|-------|------|------|
  | `launch` | 🚀 | magenta | 启动类 |
  | `info` | ℹ️ | cyan | 一般信息 |
  | `channel` | 📺 | blue | 频道 / Tab |
  | `stats` | 📊 | green | 流量速率统计 |
  | `mem` | 🧠 | cyan | 内存 |
  | `ok` | ✅ | green | 成功 / 完成 |
  | `warn` | ⚠️ | yellow | 警告 |
  | `error` | ❌ | red | 错误 |
  | `bye` | 👋 | magenta | 退出 |

- 新增日志请复用上表函数；确需新语义时在 `console.py` 里加一个同风格的函数，不要内联 ANSI 转义。
- 颜色通过 `paint()` 统一处理，自动尊重 `NO_COLOR` / 非 TTY / `TERM=dumb`，不要绕过。

## 退出行为

- 必须**优雅退出**：首次 Ctrl+C 优雅关闭浏览器并打印 👋 告别；再次 Ctrl+C 才强制退出。
- 信号处理在 `runner.py`；`uvicorn` 的 `capture_signals` 已被禁用（`nullcontext`），避免重复处理信号导致 traceback。
- `watcher.shutdown()` 里对 `self._task` 要先取局部引用再判断，禁止对可能为 `None` 的 task 直接调用方法。

## 代码结构

- `src/` 布局，包名 `fuck_isp_tv_addict`；`main.py` 只是薄入口。
- Web 层在 `src/fuck_isp_tv_addict/web/`（FastAPI + Jinja2，模板 `templates/`，静态资源 `static/`）。
- 前端第三方资源默认走 **jsDelivr CDN**（如 LXGW 文楷字体、Chart.js）。

## 运行 / 测试

```bash
uv sync
uv run main.py
```

- 默认 Web 面板端口 `61209`。
- 本地快速自测可用无头 + 少量频道 + 独立端口的临时 config（通过环境变量 `FITA_CONFIG` 指定路径）。

## 声明

- 项目定位是「刷下行流量对抗运营商 PCDN 上/下行比例判定」，README 中保留叠加免责声明，LICENSE 为 MIT。
