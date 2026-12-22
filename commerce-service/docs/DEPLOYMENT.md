# 部署与运营

## 本地开发

```powershell
cd 'C:\Users\wushuo\Desktop\P6开源\技能商店与程序更新-服务端'
python -m venv .venv
.\.venv\Scripts\python -m pip install -e '.[dev]'
Copy-Item .env.example .env
# 修改 .env 的管理员邮箱和密码
.\.venv\Scripts\python -m app.main
```

打开 `http://127.0.0.1:8080/admin`，用 `.env` 中的管理员账号登录。默认密码仅用于
首次本地启动，不得作为生产密码。

## 使用锁定依赖安装

`requirements.txt` 固定了 30 个运行时包的版本，`requirements.in` 保留了直接依赖的范围。
升级依赖时先修改 `requirements.in`，再在隔离环境中解析并运行完整测试，不要手改锁文件。

```powershell
cd commerce-service
python -m venv .venv
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m app.main
```

## 邀请制内测

内测只开放 HTTPS 服务中心和受控的测试账号，不开放真实支付，不向不受信任的人分发生产密钥。

1. 设置 `P6C_ENV=production`、HTTPS 的 `P6C_PUBLIC_URL`、`P6C_COOKIE_SECURE=true`。
2. 在平台 Secret 中设置 32 个字符以上的随机 `P6C_SESSION_SECRET` 和高强度
   `P6C_BOOTSTRAP_PASSWORD`。缺少这些值或仍使用示例值时，生产模式会拒绝启动。
3. 将 `P6C_FORWARDED_ALLOW_IPS` 设为实际反向代理地址，例如单个代理的 IP。不要设置为 `*`。
   反向代理需覆盖客户端提供的 `X-Forwarded-For`，并把请求体限制为 520 MB 以下。
4. 设置 `P6C_DATA` 到独立持久化目录，定期同时备份 `commerce.db` 与 `keys/ed25519-private.pem`。
5. 启动后用健康检查确认数据库可读：

```powershell
Invoke-WebRequest https://你的域名/api/health
```

6. 管理员先在后台创建内测用户、分组和订阅，再让用户通过桌面端设备授权。首次内测只使用
   `https://你的域名`，确认客户端能登录、读取精选技能、刷新令牌和被解绑后拒绝访问。
7. 将构建时的 `P6MCP_CLOUD_URL` 与 `P6MCP_CLOUD_PUBLIC_KEY` 固定为这次部署的 HTTPS 地址和
   服务端 `data/keys/ed25519-private.pem` 对应的公钥，然后重新构建客户端。不能把本地测试地址
   或另一套密钥带进安装包。

内测版可登录管理后台「支付设置」保持在线支付停用（或在后台清除配置后不设置环境变量），
使用管理员人工确认订单验证订阅流程。不要通过未验证的支付回调给真实用户开通付费权益。
启用在线支付后，管理员在「支付设置」填写网关地址、商户 ID 与商户密钥并保存即可生效，
完整说明见 [易支付配置](PAYMENTS.md)。

## 生产部署

1. 使用独立 Windows 服务或 Linux 容器运行，数据目录持久化并限制为服务账号可读写。
2. `P6C_PUBLIC_URL` 设置公网 HTTPS 根地址，`P6C_COOKIE_SECURE=true`。
3. 设置强随机的 `P6C_SESSION_SECRET` 和高强度管理员密码。易支付商户配置在管理后台
   「支付设置」填写并保存（商户密钥用 `data/keys/epay-secret.key` 加密入库），也可以用
   部署平台 Secret 管理的 `EPAY_GATEWAY`、`EPAY_PID`、`EPAY_KEY` 作为未在后台配置时的兜底；
   两者同时存在时以管理后台保存的配置为准。
4. 反向代理限制后台上传大小和请求速率，保留 HTTPS Host，并定期备份 `data/`。
5. `data/keys/ed25519-private.pem` 与数据库需要同时备份和分别保护。私钥泄露时停止签发，
   轮换密钥并重新发布客户端公钥。若启用在线支付，`data/keys/epay-secret.key` 也必须一并备份：
   丢失后已保存的商户密钥无法解密，需要管理员在「支付设置」重新填写一次。
6. 通过真实客户端、一次小额真实易支付订单、通知回调、查单对账和退款流程验收后再售卖。

## 上线前检查

以下检查全部通过前，只能邀请测试，不应公开收费投放：

- [ ] 使用生产环境变量启动成功，弱默认密码和 HTTP Cookie 会被拒绝。
- [ ] HTTPS 证书、域名、反向代理真实 IP 传递和 HSTS 响应正常。
- [ ] 登录、停用账号、设备解绑、订阅到期、只读降级、刷新令牌重放吊销均有记录。
- [ ] 后台技能只对授权用户组和有效订阅开放，技能签名与 SHA-256 校验通过。
- [ ] 更新清单签名、安装包 SHA-256、设备绑定下载地址、灰度与撤回均经过真机验证。
- [ ] 数据库、签名私钥和上传文件完成一次备份及恢复演练。
- [ ] 安装包已做 Authenticode 签名，完成一次真实自动更新和失败回滚演练。
- [ ] 支付尚未开放时，生产页面和商品不得显示为可购买。
- [ ] 启用在线支付时，后台「支付设置」状态为「已就绪」、网关检测通过，并完成一笔小额真实订单
      验证下单跳转、异步通知自动开通与重复回调幂等。

## 首版范围与待补能力

已实现账号、管理员、用户组、订阅、设备授权、技能版本与分组目录、订单、易支付 MD5 协议通知、
后台可视化支付设置（加密保存商户密钥、网关连通性检测）、人工确认订单、需设备订阅鉴权的
更新发布与签名清单、基础审计。

正式商业运营还需补充邮箱验证和找回密码、MFA、每表单一次性 CSRF 令牌、云端限流的共享存储、主动支付查单与
退款对账、企业多管理员角色、下载审计、数据库版本化迁移和生产备份恢复演练。
SQLite 适合单实例首发，扩容时使用 PostgreSQL 并集中执行令牌和订单事务。

易支付协议实现参考公开协议说明与独立实现，见 `references/epay-sdk-readme.md`。
协议来源：https://github.com/xiaodou-official/epay-sdk-python

