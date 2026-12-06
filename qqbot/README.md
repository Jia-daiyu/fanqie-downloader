# 番茄小说 QQ 机器人

把本项目的下载器挂到 QQ 上：群里发一条链接，机器人抓好 TXT / EPUB 直接上传到群文件或私聊。

纯标准库实现，只依赖本项目已有的 `fanqie` 包，不引入 NoneBot / aiohttp。

## 零、群内使用（最简步骤）

1. **NapCat 登录机器人 QQ，把它拉进目标群，给「管理员」权限**（上传群文件需要）。
2. NapCat「网络配置」开两样：
   - **HTTP 服务器**：`http://127.0.0.1:3000`
   - **HTTP 上报**：地址 `http://127.0.0.1:8099/onebot`
     - 上报格式选 `CQ码` 或 `json` 都行，类型勾「消息」即可
     - token 留空（仅本机）或与下面配置一致
3. 配置：

```bash
copy qqbot\config.example.json qqbot\config.json
```

`config.json` 只改三处：

```jsonc
{
  "onebot_api": "http://127.0.0.1:3000",
  "allowed_groups": [换成你的群号],   // 空数组 = 所有群都能用
  "admin_users": [换成你的QQ号],
  "cookie": ""                        // 想拿全本就填（见下）
}
```

4. 启动：

```bash
python qqbot\run.py --check     # 先验证 OneBot 通不通
python qqbot\run.py             # 通了就正式跑
```

5. 到群里发 `/番茄 帮助`，机器人回你指令列表就成功了。

## 一、部署（NapCat + OneBot v11）

1. **装 NapCat**（或 Lagrange / LLOneBot），登录机器人 QQ。
2. 打开 NapCat 的 **网络配置**，开两样东西：
   - **HTTP 服务器**（给机器人调 API 用）：`http://127.0.0.1:3000`
   - **HTTP 上报**（把群消息推给机器人）：
     - 地址：`http://127.0.0.1:8099/onebot`
     - 勾选「消息」「事件」，数据格式 `json`
     - Token 与配置里的 `token` 保持一致（两边都留空也可以，仅限本机）
3. 复制配置并改：

```bash
copy qqbot\config.example.json qqbot\config.json
```

```jsonc
{
  "onebot_api": "http://127.0.0.1:3000",
  "token": "",                       // 和 NapCat 的 token 一致
  "listen_port": 8099,
  "prefix": "/番茄",
  "admin_users": [你的QQ号],
  "allowed_groups": [群号],           // 空数组 = 所有群都能用
  "max_chapters": 300,               // 单次最多抓多少章
  "cookie": "",                      // 想拿免费额度之后的正文就填这里
  "backend": "direct"
}
```

4. 启动：

```bash
python qqbot\run.py
python qqbot\run.py --check      # 只测 OneBot 通不通
```

> 群文件上传失败（机器人非管理员）时会自动转私聊发给请求者；私聊也失败则回服务器路径。

## 二、指令

| 指令 | 说明 |
| --- | --- |
| `/番茄 下载 <链接或ID> [范围]` | 排队下载并回传文件 |
| `/番茄 状态 [编号]` | 查看进行中的任务 |
| `/番茄 取消 [编号]` | 取消（普通用户只能取消自己的） |
| `/番茄 版本` | 版本 / 后端 / Cookie 状态 |
| `/番茄 帮助` | 指令列表 |

范围写法：`全部` / `1-50` / `50-` / `前20` / `30`（前 30 章）。

链接直接从番茄 App 分享或网页复制都行，`?book_id=`、`/page/`、`/reader/` 三种形式都能识别。

## 三、完本是怎么拿到的（以及这里的取舍）

同类项目（如 `POf-L/Fanqie-novel-Downloader`）的「完本」**不是**自己啃番茄的签名，而是：

```
GET {node}/api/content?tab=批量&book_id=<book_id>
→ {"code":200,"data":{"<item_id>":"<整章正文>", ...}}
   ↓ 按 item_id 与目录对齐；失败退到 per-chapter
GET {node}/api/chapter?item_id=<item_id>
```

节点是第三方自建的聚合服务，番茄的签名 / 登录 / 设备注册都在服务端解决
（它们还有 `/api/ios/register`、`/api/device/pool` 这类设备池接口）。
客户端只负责：**节点探活 → 批量拉整本 → 与目录按 item_id 对齐 → 逐章兜底 → 导出**。
文本对齐逻辑在 `core/text_parser.py`（标题正则 + 核心标题模糊匹配 + `第x章` 兜底）。

本机器人把这条路做成了可配置后端：

```jsonc
"backend": "node",
"nodes": ["https://your-node.example.com"]
```

但实测该项目内置的几个公开节点**当前全部不可用**（502 / 521 / 400），
所以默认走 `direct`：直接用本项目的爬虫抓，能拿多少拿多少；配上 `cookie` 就能拿完本。

```jsonc
"cookie": "@D:\\secrets\\fanqie-cookie.txt"   // @开头表示从文件读
```

Cookie 从浏览器 F12 → Network → 任一请求的 `Cookie` 头整段复制；两年有效期，过期重取。

### 无 Cookie 全本：unidbg 后端（自托管）

想要「不用 Cookie、不靠别人节点、稳定下全本」，用
[POf-L/fqnovel-unidbg](https://github.com/POf-L/fqnovel-unidbg) 自己跑签名服务：

```bash
git clone https://github.com/POf-L/fqnovel-unidbg.git && cd fqnovel-unidbg
./mvnw package -DskipTests
java -jar target/unidbg-boot-server-0.0.1-SNAPSHOT.jar   # 默认 8099
```

```jsonc
"backend": "unidbg",
"unidbg_api": "http://127.0.0.1:8099",
"unidbg_batch": 30
```

详细原理与三方案对比见 [docs/unidbg-setup.md](../docs/unidbg-setup.md)。

## 四、限流与安全

- 任务**串行**执行，避免同时抓多本书把上游或节点打挂。
- 每个用户 `cooldown` 秒冷却；`max_chapters` 限制单次规模。
- `daily_downloads` / `daily_chapters` / `per_user_daily` 控制总量，
  多人共享同一 Cookie 时务必设上限，降低账号被风控/封号的风险。
- `allowed_groups` 白名单，`admin_users` 可跨用户取消任务、无冷却。
- 上传体积超过 `max_file_mb` 时不传，只回服务器路径（QQ 群文件本身也有上限）。
- 机器人需要**群管理员**才能上传群文件；私聊上传受 QQ 侧限制，失败会回路径。

## 五、自检

不连 QQ 也能验证整条链路：

```bash
python qqbot\selfcheck.py
```

它会用假 OneBot 端注入一条群消息，真下载 2 章，检查文件产出与上传动作。

## 六、接入 NoneBot2（可选）

如果你已经有 NoneBot2 项目，不必用 HTTP 上报，直接复用下载层：

```python
from nonebot import on_command
from nonebot.adapters.onebot.v11 import MessageEvent, Message, GroupMessageEvent
from qqbot.settings import Settings
from qqbot.jobs import JobManager

cfg = Settings.load("qqbot/config.json")
manager = JobManager(cfg)

dl = on_command("番茄下载", priority=5)

@dl.handle()
async def _(event: MessageEvent):
    book_id = Message(str(event.get_message())).extract_plain_text().split()[-1]
    job = manager.submit(book_id=book_id, label=book_id, requester=event.user_id,
                         scope="group" if isinstance(event, GroupMessageEvent) else "private",
                         target=getattr(event, "group_id", event.user_id),
                         fmts=("txt",))
    await dl.finish(f"已受理 #{job.id}")
```

再把 `manager` 的 `on_finish` 接到 `bot.upload_group_file` 即可。
