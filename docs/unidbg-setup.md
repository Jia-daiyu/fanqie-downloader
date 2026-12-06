# 无 Cookie 全本：fqnovel-unidbg 自托管方案

> 想要「不用 Cookie、不用第三方节点、稳定下全本」，正确路线是用
> [POf-L/fqnovel-unidbg](https://github.com/POf-L/fqnovel-unidbg) 自己跑签名服务，
> 让 QQ 机器人走它。

## 原理一句话

unidbg 在 JVM 里模拟番茄安卓端 `.so`，**当场生成 `x-argus` 等请求签名**，
然后按官方 App 协议注册设备、拉加密正文、AES-128-CBC 解密、gzip 解压。
全程不需要登录 Cookie，也不依赖任何人养的节点。

核心接口（unidbg 文档里扒出的）：

```
基础域    https://api5-normal-sinfonlineb.fqnovel.com
批量正文  POST /reading/reader/batch_full/v   (item_ids, req_type, aid, update_version_code)
注册密钥  /reading/crypt/registerkey
解密      AES-128-CBC + gzip
请求头    Cookie: install_id=<installId>  + x-argus/x-ladon/x-khronos 签名
```

unidbg 把这些包成了一个 HTTP 服务，本机器人直接调它即可。

## 部署 unidbg（一次性）

环境：JDK 11/17 + Maven（Redis 可选，全本下载才需要）。

```bash
git clone https://github.com/POf-L/fqnovel-unidbg.git
cd fqnovel-unidbg
./mvnw package -DskipTests          # Windows: mvnw.cmd package -DskipTests
java -jar target/unidbg-boot-server-0.0.1-SNAPSHOT.jar
```

默认监听 `8099`。资源（含模拟所需 so）都在仓库里，无需再找设备。

验证：

```bash
curl http://127.0.0.1:8099/api/fqnovel/health
```

## 接入 QQ 机器人

`qqbot/config.json`：

```jsonc
{
  "backend": "unidbg",                       // direct / node / unidbg / auto
  "unidbg_api": "http://127.0.0.1:8099",
  "unidbg_batch": 30
}
```

`auto` 会按 `unidbg → node → direct` 顺序回退。机器人用
`POST /api/fqnovel/chapters/batch` 按 30 章一批拉正文（`data.chapters` 按 item_id 对齐），
目录仍走我们自己的网页解析，两边 item_id 一致即可对齐。

## 三种方案对比

| 方案 | 全本 | 依赖 | 风险 |
| --- | --- | --- | --- |
| direct + Cookie | ✅ | 一个登录 Cookie | 共享账号多人用会风控/封号 |
| unidbg | ✅ | 自己跑一个 Java 服务 | 低（本地签名，但番茄升级需跟进） |
| 第三方节点（如 ying-ck / POf-L 的 node） | ✅ | 别人养的节点 | 高（随时 502/400，还可能要 api_key） |

**建议**：真要「无 Cookie、稳定、可控」，上 unidbg；懒得折腾就 Cookie + 限流。
