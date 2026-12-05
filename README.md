# OpenRouter Cache Proxy（让 WorkBuddy / Open WebUI 用上 Claude 提示词缓存价）

一个**单文件、零依赖**（只用 Python 3.8+ 标准库）的本地小代理。
它夹在 WorkBuddy（或任何 OpenAI 兼容客户端）和 OpenRouter 之间，自动给发往 Claude 的请求加上缓存参数，
让多轮对话 / Agent 工具调用中重复发送的上下文按 **0.1 倍输入价** 计费（缓存命中）。

```
WorkBuddy ──http://127.0.0.1:8787──▶ 本代理（加 cache_control + session_id）──(可走 Clash)──▶ https://openrouter.ai
```

## 1. 它做了什么

OpenRouter 上的 Claude 必须在请求里**主动声明**才会缓存（官方文档：
<https://openrouter.ai/docs/guides/best-practices/prompt-caching>）。WorkBuddy 的自定义模型配置里没法加额外字段，所以由本代理来加：

| 动作 | 条件 |
|---|---|
| 在请求体顶层加 `"cache_control": {"type": "ephemeral"}`（Anthropic「自动缓存」：缓存断点会随对话增长自动后移） | 模型名以 `anthropic/`（或 `~anthropic/`）开头，且客户端请求里**任何位置**都还没有 `cache_control` |
| 加 `"session_id": "ocp-<哈希>"`（OpenRouter 粘性路由，让同一会话固定打到同一家供应商，缓存才能命中） | 同上，且客户端没有自己发 `session_id` / `x-session-id` / `prompt_cache_key` |
| 其他一切原样转发 | 包括 Authorization（你的 OpenRouter Key）、流式 SSE（逐块转发、不缓冲）、错误码和错误内容、`GET /v1/models` |

- 价格（OpenRouter 文档）：缓存写入 1.25 倍（5 分钟 TTL）或 2 倍（1 小时 TTL），缓存读取 **0.1 倍**。
- 太短的提示词不会被缓存（例如 Sonnet 4.x 最少 1024 tokens，部分模型 4096）。WorkBuddy 这类 Agent 的系统提示 + 工具定义通常远超这个长度。
- 非 Claude 模型（OpenAI、Gemini、DeepSeek…）默认不改动，直接转发（它们多数本来就自动缓存）。

### 为什么这样生成 session_id
`session_id` = SHA-256（第一条 system/developer 消息 + 第一条非 system 消息）。
- 这和 OpenRouter 默认识别“同一会话”的方式一致，但**显式**传 `session_id` 有一个好处：OpenRouter 文档说明，带 `session_id` 时粘性路由从**第一次成功请求**就生效；不带时要等观察到缓存命中后才开始粘住。也就是第二轮请求（第一次可能读缓存的时候）就能打到写入缓存的那家供应商。
- 只取“开头两条消息”，所以 Agent 后面怎么追加/改写工具结果、历史消息，同一会话的 id 都不变；不同任务（开头的用户消息不同）会得到不同 id，自然分散到不同供应商。
- 还能在 OpenRouter 后台 Logs 的 Sessions 视图里按会话归组查看。

## 2. 文件清单

| 文件 | 用途 |
|---|---|
| `openrouter_cache_proxy.py` | 代理本体（唯一必需的文件） |
| `config.env` | 可选配置（Clash 端口、缓存 TTL 等），用记事本/文本编辑器改 |
| `start-mac.command` | macOS 双击启动 |
| `install-mac-autostart.command` / `uninstall-mac-autostart.command` | macOS 登录自启（launchd）安装/卸载 |
| `start-windows.bat` | Windows 双击启动（有黑色窗口） |
| `start-windows-hidden.vbs` | Windows 无窗口后台启动（日志写到 `proxy.log`） |
| `install-windows-autostart.bat` / `uninstall-windows-autostart.bat` | Windows 开机自启（启动文件夹快捷方式）安装/卸载 |
| `tests/` | 测试用的模拟上游、CONNECT 代理和测试脚本（普通使用不需要） |

## 3. 安装 Python（只需一次）

**macOS**：终端运行 `python3 --version`，显示 3.8 以上即可。
- 没有的话：从 <https://www.python.org/downloads/macos/> 安装，或 `brew install python`，或 `xcode-select --install`（苹果自带的 python3）。
- 用 python.org 安装包的，**安装后请双击运行** `/Applications/Python 3.x/Install Certificates.command`，否则可能出现 `CERTIFICATE_VERIFY_FAILED`。

**Windows**：
- 从 <https://www.python.org/downloads/windows/> 安装（勾选 *Add python.exe to PATH*），或在终端运行：`winget install Python.Python.3.12`
- python.org 安装包会带 `py` 启动器，启动脚本优先用 `py -3`，找不到再用 `python`。
- 注意：Windows 自带的 “python” 可能只是微软商店的占位程序（运行后提示去商店安装），脚本会自动跳过它。

## 4. 启动

**macOS**
1. 把整个文件夹放到个人目录，例如 `~/openrouter-cache-proxy`（**不要放在 桌面/文稿/下载/iCloud**，否则开机自启会被 macOS 隐私保护拦截）。
2. 双击 `start-mac.command`。第一次如果提示“无法验证开发者”：右键 → 打开；或终端执行
   `xattr -dr com.apple.quarantine ~/openrouter-cache-proxy`。
3. 看到 `listening on http://127.0.0.1:8787` 就是启动成功，窗口不要关。
4. （可选）开机自启：双击 `install-mac-autostart.command`。日志在 `~/Library/Logs/openrouter-cache-proxy.log`，
   查看：`tail -f ~/Library/Logs/openrouter-cache-proxy.log`。卸载：双击 `uninstall-mac-autostart.command`。

**Windows**
1. 解压到任意文件夹（建议不带中文和空格的路径，如 `C:\Tools\openrouter-cache-proxy`）。
2. 双击 `start-windows.bat`，看到 `listening on http://127.0.0.1:8787` 即成功，窗口不要关。
   首次运行如果 Windows 防火墙弹窗，可以点“取消”——默认只监听本机 127.0.0.1，不需要放行。
3. （可选）开机自启：双击 `install-windows-autostart.bat`（会在“启动”文件夹建一个快捷方式，登录后无窗口后台运行，日志在 `proxy.log`）。
   手动方式：`Win+R` 输入 `shell:startup`，把 `start-windows-hidden.vbs` 的**快捷方式**放进去。
   卸载/停止：双击 `uninstall-windows-autostart.bat`。

检查是否在运行：浏览器打开 <http://127.0.0.1:8787/health>。

## 5. WorkBuddy 设置

在 WorkBuddy「设置 → 模型 → 自定义模型」中编辑你原来的 OpenRouter 模型，只改 URL：

| 字段 | 值 |
|---|---|
| URL | `http://127.0.0.1:8787/v1/chat/completions` |
| API Key | 你的 OpenRouter Key（`sk-or-v1-...`，照旧填写，代理原样转发） |
| 模型 | `anthropic/claude-sonnet-5`（照旧） |
| 工具调用 | 开启（照旧） |
| 自定义协议 | **保持关闭即可**。WorkBuddy 文档说明：关闭时使用标准 `/chat/completions` 路径并自动校验补全；我们填的就是以 `/chat/completions` 结尾的完整地址。开启也没问题——代理接受任何以 `/chat/completions` 结尾的路径。 |

对应的 `models.json` 写法示例：
```json
{
  "id": "anthropic/claude-sonnet-5",
  "name": "Claude Sonnet 5 (缓存代理)",
  "vendor": "OpenAI",
  "url": "http://127.0.0.1:8787/v1/chat/completions",
  "apiKey": "sk-or-v1-你的key",
  "maxInputTokens": 200000,
  "maxOutputTokens": 32000,
  "supportsToolCall": true,
  "supportsImages": true,
  "supportsReasoning": true
}
```
（`vendor`、token 上限等沿用你原来的配置即可，这里只是示例。）

## 6. Open WebUI 设置（可选）

**方法 A：直接用本代理（推荐，和 WorkBuddy 共用）**
- 「管理员设置 → 外部连接 → OpenAI API」新增连接：
  - Open WebUI 直接装在本机（pip/桌面版）：URL `http://127.0.0.1:8787/v1`，Key 填 OpenRouter Key。
  - Open WebUI 跑在 Docker 里：URL `http://host.docker.internal:8787/v1`，并在 `config.env` 里设置 `LISTEN_HOST=0.0.0.0` 后重启代理
    （Linux 上的 Docker 还需在 `docker run` 加 `--add-host=host.docker.internal:host-gateway`）。
    注意 0.0.0.0 会让局域网其他设备也能访问代理；**此时不要在 config.env 里设置 OPENROUTER_API_KEY**，并建议用系统防火墙只允许本机/Docker 访问。
- 模型列表会经代理从 OpenRouter 拉取（`/v1/models` 透传）。

**方法 B：不用代理，Open WebUI 自带“自定义参数”**
- 「管理员设置 → 模型 → 编辑 Claude 模型 → 高级参数 → 添加自定义参数」：名称 `cache_control`，值 `{"type":"ephemeral"}`。
  Open WebUI 会把自定义参数（JSON 字符串会被解析）合并到请求体顶层。缺点：没有按会话的 session_id（OpenRouter 会用默认的消息哈希做粘性路由，一般也够用）。
  *此方法依据 Open WebUI 源码（`backend/open_webui/utils/payload.py`），本项目未实际测试。*

**提升 Open WebUI 缓存命中率**（Open WebUI 官方文档 “Prompt Caching” 页）：系统提示里不要用 `{{CURRENT_DATETIME}}` / `{{CURRENT_TIME}}` 等变量（每次请求都会变，整段缓存失效）；关闭模型的 File Context 和 Citations、改用工具按需检索；Memory 注入也会改写系统提示。

## 7. Clash 设置

OpenRouter 上的 Anthropic 模型对中国大陆、香港、澳门出口 IP 会返回
`403 This model is not available in your region`（Anthropic 支持地区列表不含这些地区）。所以**发往 openrouter.ai 的流量必须经 Clash 走美国/日本/新加坡/台湾等支持地区的节点**。

代理按以下优先级决定上游怎么走：
1. `config.env` 里设置了 `UPSTREAM_PROXY=http://127.0.0.1:端口` → 一律走这个 HTTP 代理（HTTPS 用 CONNECT 隧道）。
2. 没设置 → 自动读取**系统代理**（环境变量 `HTTPS_PROXY`、Windows 注册表的 Internet 选项、macOS 系统设置）。Clash 开着“系统代理”时会自动走 Clash。
3. `UPSTREAM_PROXY=none` → 一律直连（比如你用 TUN 模式时）。
- 发往 127.0.0.1 / localhost 的请求永远不走代理。

**怎么选：**
- **系统代理模式**：什么都不用配；更稳妥的做法是在 `config.env` 写上 `UPSTREAM_PROXY=http://127.0.0.1:7890`，这样即使系统代理被关掉也照样走 Clash。
- **端口**：Clash for Windows / ClashX / 老配置一般是混合端口 **7890**；**Clash Verge Rev 新版默认是 7897**。请在 Clash 设置里看「端口设置 / 混合端口(mixed-port)」的实际数字。只支持 HTTP 代理端口（混合端口即可），不支持 socks5://。
- **TUN 模式**：不需要任何设置，系统流量会被 TUN 接管；本机 127.0.0.1 的流量走回环网卡，不受影响。
- **规则模式**：确认 `openrouter.ai` 命中的是“代理”而不是 DIRECT，必要时在 Clash 规则里加：
  `DOMAIN-SUFFIX,openrouter.ai,<你的美国/日本/新加坡节点组名>`。不要用香港节点。
- **端口冲突**：本代理默认 8787，与 Clash 常用的 7890/7891/7897/9090/9097 不冲突。若 8787 被占用，在 `config.env` 改 `PORT=8788`，WorkBuddy 的 URL 同步改端口。
- WorkBuddy 访问 `127.0.0.1:8787` 不会被 Clash 劫持：Clash 系统代理的默认绕过列表已包含 localhost / 127.0.0.1。

## 8. 如何确认缓存命中

1. **看代理窗口/日志**，每个请求一行，例如：
   ```
   2026-10-08 22:01:20 POST /v1/chat/completions status=200 model=anthropic/claude-sonnet-5 stream=y prompt=18234 cached=17950 cache_write=270 completion=412 cost=0.0102 cache_ctl=injected sid=ocp-be290967 provider=Anthropic via=127.0.0.1:7890 3.21s
   ```
   - 第一轮：`cache_write` 大、`cached=0`（写入缓存）。
   - 之后几轮：`cached` 接近 `prompt`，说明命中（这部分按 0.1 倍计费）。
   - `cache_ctl=injected` 表示代理加了缓存参数；`client` 表示客户端自己带了；`off` 表示非 Claude 模型未处理。
   - `via=` 显示上游走的是直连还是哪个代理。
   - 日志**不会**记录 API Key 和对话内容。
2. **OpenRouter 网页**：<https://openrouter.ai/activity> → 点某条记录的详情，可看到缓存读/写 token 与节省金额（cache discount）；Logs 的 Sessions 视图会按 session_id 归组。

## 9. 配置项（config.env 或环境变量）

| 名称 | 默认 | 说明 |
|---|---|---|
| `LISTEN_HOST` | `127.0.0.1` | Docker 场景可设 `0.0.0.0` |
| `PORT` | `8787` | 监听端口 |
| `UPSTREAM_PROXY` | 空（=系统代理） | 如 `http://127.0.0.1:7890`；`none` 直连 |
| `USE_SYSTEM_PROXY` | `1` | 设 `0` 则不读系统代理 |
| `CACHE_TTL` | 空（5 分钟） | `1h` = 1 小时缓存（写入 2 倍价） |
| `OPENROUTER_API_KEY` | 空 | 仅当客户端不带 Authorization 时使用 |
| `FORCE_ENV_KEY` | `0` | `1` = 总是用上面的 Key 替换客户端的 |
| `CACHE_MODEL_PREFIXES` | `anthropic/,~anthropic/` | 哪些模型注入缓存参数 |
| `FORCE_CACHE_CONTROL` / `DISABLE_CACHE_CONTROL` | `0` | 强制所有模型注入 / 完全不注入 |
| `SESSION_ID_MODE` | `auto` | `auto`=仅对注入缓存的请求加；`all`=所有模型；`off`=不加 |
| `UPSTREAM_BASE` | `https://openrouter.ai/api/v1` | 上游地址（测试用） |
| `UPSTREAM_TIMEOUT` | `600` | 上游读超时（秒） |
| `LOG_FILE` | 空 | 同时写入日志文件 |

命令行参数：`--host`、`--port`、`--upstream-proxy`、`--upstream`、`--config`。

## 10. 什么时候缓存会“不命中”

- 两次请求间隔超过 TTL（默认 5 分钟；思考/操作间隔经常超过 5 分钟的，可以试 `CACHE_TTL=1h`）。
- 系统提示里有每次都变的内容（时间戳等）→ 前缀变了，整段失效。
- WorkBuddy 触发“上下文压缩”后历史被改写 → 那一轮重新写入缓存，之后恢复命中。
- 切换模型、改工具列表、开关思考模式都会导致前缀变化。
- 被路由到不同供应商（session_id 已尽量避免；粘性会话 10 分钟无活动过期）。

## 11. 常见问题

| 现象 | 处理 |
|---|---|
| WorkBuddy 报连接失败 | 代理窗口是否开着？浏览器打开 <http://127.0.0.1:8787/health> 看看 |
| 返回 `403 This model is not available in your region` | 上游没走 Clash 或走了香港/大陆节点：设置 `UPSTREAM_PROXY`，检查日志里的 `via=`，切换到美/日/新节点 |
| 返回 502 `cannot reach upstream` | 网络/代理不通：检查 Clash 是否运行、端口是否正确（7890 还是 7897） |
| 500 `unsupported upstream proxy scheme 'socks5'` | 系统里只配了 socks 代理，请设置 `UPSTREAM_PROXY=http://127.0.0.1:<混合端口>` |
| `CERTIFICATE_VERIFY_FAILED`（macOS） | 运行 python.org 自带的 `Install Certificates.command`，或改用 Homebrew 的 python3 |
| `cannot listen on 127.0.0.1:8787` | 代理已经在运行（比如开机自启了），或端口被占用：改 `PORT` |
| 401 `User not found` / `No auth credentials` | OpenRouter Key 填错或没填 |
| 日志里 `cached` 一直是 0 | 见第 10 节；另外确认 `cache_ctl=injected`、模型名以 `anthropic/` 开头 |

## 12. 自测（开发者）

```bash
python3 tests/run_tests.py            # 离线：模拟上游，验证注入、流式、并发、错误透传等
python3 tests/run_tests.py --online   # 额外经本地 CONNECT 代理访问真实 openrouter.ai（无需 Key）
```
