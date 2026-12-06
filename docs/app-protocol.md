# 番茄小说「无 Cookie 全本」的真实实现

> 结论：`POf-L/Fanqie-novel-Downloader` 能无 Cookie 下载全本，**不是**靠网页，
> 而是复刻了番茄 App 的私有协议：设备注册 + 签名请求 + 加密正文解密。
> 本文档记录从它发布的 Tauri 二进制里逆向出的完整链路（版本 `unsigned-v2026.11.20-1136-r861`）。

## 一、链路总览

```
1. 设备注册        POST /service/2/device_register/        → device_id / install_id
2. 目录            GET  /reading/bookapi/directory/all_items/v1
3. 内容密钥协商    POST /key/crypt/register                → 内容解密 key（ECDH）
4. 正文（单章）    GET  /api/novel/book/reader/content/v1   → 加密正文
   正文（批量）    GET  /reader/batch_full/v1
   novelfm 批量    GET  /novelfm/playerapi/full/mget/v1
5. 解密 + 解压     AES 解密 → gzip 解压 → 章节文本
```

每一步都要带签名头，并挂同一个 UA：

```
User-Agent: com.ss.android.article.news/9050 (Linux; U; Android 13; zh_CN; Pixel 7; Build/TQ3A.230805.001)
```

## 二、签名四件套（硬骨头）

```
x-argus
x-ladon
x-khronos
x-ss-req-ticket
```

这是头条/番茄系接口的请求签名。实测不带签名时：

| 端点 | 无签名结果 |
| --- | --- |
| `/api/novel/book/reader/content/v1` | HTTP 404 |
| `/reading/bookapi/directory/all_items/v1` | 200 但空 body |
| `/service/2/device_register/` | 200 但 `device_id:0, install_id:0` |

`argus` 算法本身未在二进制字符串里留下明显常量（只有日志脱敏正则提到它），
复刻需要单独逆向或找开源实现，并且会随客户端升级失效。

## 三、正文是加密的

二进制里的关键字符串：

```
key/crypt/register  register_key  check_register
content_key_unavailable  decrypt_failed  stale_content_key
chapter_payload  empty_chapter_payload
decompress_failed  gzip
FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD1...   ← secp384r1 曲线素数
```

含义：内容密钥通过 ECDH（P-384）协商，正文是 AES 密文 + gzip 压缩。
所以「拿到接口」还不够，还要按它的密钥交换协议解出每本/每章的内容 key 再解密。

## 四、正文请求的真实参数串

从 `download_retry.rs` / `reading_history.rs` 附近扒出：

```
item_id=<item_id>&aid=1967&version_code=9050&version_name=<v>
&device_platform=android&os=android&device_type=Pixel%207&os_api=33&support_image=1
```

相关常量：`aid=1967`、`version_code=9050`、`com.dragon.read`（package）、
`device_manufacturer/device_platform/install_id_str/device_id_str`。

## 五、对我们 QQ 机器人的启示

- 想**立刻、稳定**拿全本：用登录 Cookie（网页路线），本项目已支持，10 分钟配好。
- 想**复刻无 Cookie 全本**：需要实现「设备注册 + argus 签名 + ECDH 内容密钥 + AES/gzip 解密」，
  是独立的一档工程量，且番茄升级即失效，维护成本高。
- 折中：把该参考程序的下载产物目录暴露给机器人（机器人负责“发书/传文件”，
  抓书仍由它完成），不复制它的协议。
