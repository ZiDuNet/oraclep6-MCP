# 客户端活动统计（后台「客户端活动」）

面向运营的后台页面：看客户端版本分布、活跃设备、工具使用频次，以及**未授权/被改动副本的使用痕迹**。
统计只含安装级基础信息，不含任何客户业务内容（项目、作业、资源、文件、路径、工具参数与结果都不采集）。

## 客户端上报

- 端点：`POST /api/v1/presence/report`（无需登录；带有效 Bearer 时绑定到账号，不带或令牌无效也照常入库，只做标记）
- 触发时机：托盘启动 / 每 30 分钟一次活动心跳 / 退出前冲刷；MCP 服务进程（stdio、http、remote）每次启动；
  工具调用累计满 20 次或距上次满 5 分钟；本地授权校验拦下启动时（`blocked: true`）。
- 字段白名单（`p6mcp/activity.py` 的 `payload()`）：
  `v, kind, install_id, hwid, app_version, channel, packaging, os{name,version,arch}, device_name,
  license{mode,valid,plan}, transport, blocked, tools{tool:count}, tool_calls, denied{...}, denied_calls`
  - `install_id`：设备登录用的同一个随机安装标识（登出后保留）
  - `hwid`：`sha256("primapilot|MachineGuid|系统盘卷序列号")[:32]`，原始值不出机
  - `packaging`：`frozen`（安装包/便携版）或 `source`（源码运行）
- 可靠性：4 秒超时、后台线程发送，失败进本地队列（`%LOCALAPPDATA%\PrimaPilot\activity\queue.jsonl`，最多 40 条）随下次补发；
  任何异常都不影响主程序。`P6MCP_ACTIVITY=0` 可在单机关闭；测试环境默认关闭。
- 另有两条**由服务端自己记录**的活动，不依赖客户端上报：设备登录签发令牌（`login`）与令牌续期（`refresh`），
  带服务端时间与来源 IP。

## 服务端处理（`app/presence.py`）

- 表：`presence_installs`（每安装一行汇总）、`presence_events`（原始事件，保留 120 天）、`presence_days`、`presence_tools`（按北京时间自然日汇总，长期保留）。
  首次启动自动建表（幂等），无需手工迁移。
- 限流：每 IP 每小时 600 条；正文上限 96 KB；未知字段一律丢弃，超长截断。
- 响应恒为 `{"ok": true}`，不回显授权判定。
- `licensed` = 本次带有效会话 Token，或该安装已绑定账号且订阅有效。
- 标记（`flags`）：

  | 标记 | 含义 | 计入疑似 |
  | --- | --- | --- |
  | `no_account` | 调用工具但从未关联账号 | 是 |
  | `unlicensed_use` | 没有有效订阅却调用了工具 | 是 |
  | `expired_use` | 账号订阅到期/停用后仍在使用 | 是 |
  | `source_run` | 从源码运行而非安装包 | 是 |
  | `hwid_changed` | 同一安装标识换了机器（指纹变化） | 是 |
  | `token_missing` | 自称已授权但服务端未收到有效令牌 | 是 |
  | `token_rejected` | 所带令牌无效、过期或已被吊销 | 是 |
  | `device_mismatch` | 令牌所属设备与上报的安装标识不一致 | 是 |
  | `blocked_start` | 启动时被本地授权校验拦下 | 否 |

  仅有启动/心跳、尚未登录的全新安装不打任何标记。

## 后台页面

- `GET /admin/activity`：概览卡片、每日活跃、版本分布、工具调用排行、标记说明、设备列表（搜索、状态筛选、7/30/90 天窗口）。
- `GET /admin/activity/{install_id}`：设备详情、最近 200 条活动、工具调用分布、运营备注。
- `POST /admin/activity/{install_id}/note`：保存备注，写审计 `activity.note`。

## 部署注意

- 更新 `commerce-service` 代码并重启即可，新表自动创建；无需改 `.env`。
- 若前面有反向代理，请让它把真实客户端地址写入 `X-Forwarded-For` 并让 uvicorn 信任代理（`--proxy-headers` / `FORWARDED_ALLOW_IPS`），
  否则 `最近 IP` 只会是代理地址；原始链会同时记在 `ip_chain` 里。
- 客户端改动需要发布新版本后才生效；旧版本客户端不会出现在「客户端活动」里，但其登录/续期仍会被服务端记为活动。