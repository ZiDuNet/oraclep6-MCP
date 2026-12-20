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

## 生产部署

1. 使用独立 Windows 服务或 Linux 容器运行，数据目录持久化并限制为服务账号可读写。
2. `P6C_PUBLIC_URL` 设置公网 HTTPS 根地址，`P6C_COOKIE_SECURE=true`。
3. 设置强随机的 `P6C_SESSION_SECRET`、高强度管理员密码、`EPAY_GATEWAY`、`EPAY_PID` 和
   `EPAY_KEY`。密钥使用部署平台的 Secret 管理。
4. 反向代理限制后台上传大小和请求速率，保留 HTTPS Host，并定期备份 `data/`。
5. `data/keys/ed25519-private.pem` 与数据库需要同时备份和分别保护。私钥泄露时停止签发，
   轮换密钥并重新发布客户端公钥。
6. 通过真实客户端、一次小额真实易支付订单、通知回调、查单对账和退款流程验收后再售卖。

## 首版范围与待补能力

已实现账号、管理员、用户组、订阅、设备授权、技能版本与分组目录、订单、易支付 MD5 协议通知、
人工确认订单、需设备订阅鉴权的更新发布与签名清单、基础审计。

正式商业运营还需补充邮箱验证和找回密码、MFA、每表单一次性 CSRF 令牌、云端限流的共享存储、主动支付查单与
退款对账、企业多管理员角色、下载审计、数据库版本化迁移和生产备份恢复演练。
SQLite 适合单实例首发，扩容时使用 PostgreSQL 并集中执行令牌和订单事务。

易支付协议实现参考公开协议说明与独立实现，见 `references/epay-sdk-readme.md`。
协议来源：https://github.com/xiaodou-official/epay-sdk-python

