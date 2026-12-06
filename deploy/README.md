# 服务器部署指南

本文说明如何在一台 Linux 服务器上跑起「fqnovel-unidbg + QQ 机器人 + 网页查询页」三件套。
**不含任何真实 IP、密钥或账号**，部署时自行替换占位符。

## 一、机器要求

| 项 | 建议 |
| --- | --- |
| 系统 | Ubuntu 22.04 LTS（64 位） |
| CPU / 内存 | 4 核 / 8G（unidbg 吃内存，低于 4G 容易 OOM） |
| 磁盘 | 40G SSD |
| 地域 | 国内（目标服务在国内，海外 IP 易被风控） |
| 备案 | 不需要（所有服务走本机回环，只出站连 QQ） |

## 二、系统依赖

```bash
apt-get update
apt-get install -y openjdk-17-jdk-headless maven python3-pip python3-venv redis-server
```

国内服务器建议先把 apt 源换成镜像，否则 `archive.ubuntu.com` 会非常慢。

Maven 也要走镜像（`~/.m2/settings.xml`，见本目录 `maven-settings.xml`）。

## 三、unidbg 签名服务

```bash
git clone https://github.com/POf-L/fqnovel-unidbg.git /opt/fqnovel-unidbg
cd /opt/fqnovel-unidbg && mvn -B package -DskipTests
```

> 注意：该仓库的 `libmetasec_ml.so`、APK 等资源走 **Git LFS**，
> 普通 clone 只会拿到几百字节的指针文件，必须 `git lfs pull`
> 或直接从 `media.githubusercontent.com` 下载真文件，否则运行时报错。

覆盖配置 `config/application.yml`（Spring Boot 外部配置优先级高于 jar 内）：

```yaml
server:
  address: 127.0.0.1
  port: 8099
spring:
  redis:
    host: 127.0.0.1
    port: 6379
    password:
fq:
  api:
    device-pool:
      enabled: true
      size: 15
```

> 仓库自带的 `application.yml` 里是作者环境的 Redis 地址和密码，**必须覆盖**。

systemd 单元见本目录 `fqnovel-unidbg.service`（第二个实例 `fqnovel-unidbg2.service` 用 `--server.port=8100`）。

## 四、机器人 + 网页

```bash
mkdir -p /opt/fanqie-bot && cd /opt/fanqie-bot   # 把本仓库代码放这里
python3 -m venv venv
./venv/bin/pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
cp qqbot/config.example.json qqbot/config.json   # 然后填 AppID / AppSecret
systemctl enable --now qqbot                     # 网页 8080 与机器人同一进程
```

配置要点：

| 字段 | 说明 |
| --- | --- |
| `official_app_id` / `official_secret` | QQ 开放平台机器人凭据 |
| `web_url` | 网页查询页对外地址，用于回传任务链接 |
| `backend` | `unidbg`（无 Cookie 全本） |
| `unidbg_api` | 可填多个实例，逗号分隔，轮询分发 |
| `daily_downloads` 等 | 共享账号时的限流 |

## 五、验证

```bash
curl http://127.0.0.1:8099/api/fqnovel/health      # {"status":"UP"}
curl http://127.0.0.1:8080/                        # 查询页 HTML
journalctl -u qqbot -f                             # 看是否 READY / 收到消息
```

## 六、安全

- `unidbg` 与网页默认只监听必要端口，公网只放行网页端口（如需外部访问）。
- `qqbot/config.json` 含密钥，权限设 `600`，且**不要提交到仓库**（已在 `.gitignore`）。
- 公网暴露网页时建议改掉默认端口并加访问校验。
