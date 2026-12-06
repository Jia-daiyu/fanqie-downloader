# 番茄小说下载器

> ⚠️ **免责声明（请先阅读）**
>
> 本项目仅用于**个人学习、技术研究与自用备份**，**不包含也不分发任何小说正文**；
> 通过本项目获取的内容，著作权归原作者与发布平台所有。
> 禁止商业使用、批量采集、二次分发或搭建面向公众的下载站。
> 使用产生的一切后果（账号限制、IP 屏蔽、法律责任等）由使用者自行承担。
> 本项目与番茄小说 / 字节跳动 / 腾讯 QQ 无任何隶属或授权关系。
>
> 完整条款见 **[DISCLAIMER.md](DISCLAIMER.md)**。
> 若你是权利人并希望停止相关内容，请提交 Issue，我会立即处理。

抓取 [fanqienovel.com](https://fanqienovel.com) 的书籍目录与正文，自动还原网页字体反混淆，
导出 **TXT** 与 **EPUB3**。纯本地运行，带断点续传。

```
python run.py 7143038691944959011                 # 全书（未登录只能拿到前 10 章正文）
python run.py https://fanqienovel.com/page/7143038691944959011
python run.py 7143038691944959011 --chapters 1-50 -j 8 --format txt
python run.py 7143038691944959011 --dry-run        # 只看目录
python run.py --selftest                           # 自检解码链路
```

## 安装

```bash
pip install -r requirements.txt        # fonttools / brotli / pillow / numpy
```

首次运行会自动下载参考字体（SourceHanSansSC-Normal，约 16 MB）到 `assets/`。
网络受限时手动放到 `assets/SourceHanSansSC-Normal.otf`，或用环境变量指定：

```bash
set FANQIE_REF_FONT=D:\fonts\SourceHanSansSC-Normal.otf
```

## 参数

| 参数 | 说明 |
| --- | --- |
| `source` | 书籍 URL（`/page/`、`/reader/`）、分享链接或裸 `book_id` |
| `-o, --output` | 输出根目录，默认 `./downloads` |
| `-j, --jobs` | 并发线程数，默认 6 |
| `--format` | `txt,epub`（默认两者），可只写 `txt` |
| `--start / --end / --limit` | 按章节序号裁剪 |
| `--chapters` | 区间写法：`1-50,60,70-` |
| `--volume` | 只处理指定卷，可重复 |
| `--skip-locked` | 跳过付费/锁定章节 |
| `--force` | 忽略缓存全量重抓 |
| `--dry-run` | 只列目录，不抓正文 |
| `--via-api` | 强制走目录 API（页面结构变动时的备用路径） |
| `--cookie` | 登录 Cookie，`@file` 表示从文件读 |
| `--proxy` | HTTP(S) 代理 |
| `--delay / --retries` | 请求间隔、重试次数 |
| `--min-score` | 字形比对阈值，默认 0.92 |
| `--selftest` | 自检：抓一章已知正文并校验解码 |

## 输出结构

```
downloads/
└── 书名_作者/
    ├── chapters/00001_7173216089122439711.txt   # 章节缓存，续传靠它
    ├── 书名.txt
    └── 书名.epub                                # 含封面、分卷目录
```

章节缓存按 `序号_itemId` 落盘，中断后重跑会跳过已完成的章节；
`--force` 才会覆盖。TXT 按卷分节，EPUB 用卷做二级目录。

## 字体反混淆原理（核心）

网页把正文里约 60% 的字换成了私用区码点（`U+E3E8` 这类），再配一个按内容哈希命名的
woff2 子集字体把码点渲染回真实字形。码点数值只是从 `0xE000` 起的枚举偏移，**不携带字符身份**，
唯一的线索是字形本身。

实现走两级匹配：

1. **粗筛**：把子集字体里每个私用码点渲染成 32×32 归一化位图，
   与参考字库（`SourceHanSansSC-Normal` 全字表，28371 个字形）做余弦相似度，取 top-4 候选；
2. **细比**：查询字形与候选在 96×96 上做带 ±1px 平移搜索的归一化相关，重排取最高分。

单靠 32×32 无法区分「下 / 丅」这类只差一个短笔画、笔画粗细又不同的近形字，
细比阶段能把它们分开（`下` 0.9918 vs `丅` 0.93）。同形歧义（「了 / 」「一 / －」）
再叠一层字符优先级裁决：正体汉字 > 扩展 A > 中文标点 > ASCII > 全角 > 兼容区。

实测：单章 362 个字形，细比分最低 0.9645、中位 0.9923，解码耗时约 1.2 秒。
**该字体是站点全局共用的**（同一本书 120 章只出现 1 个 woff2，不同书也常常相同），
所以映射表按字体哈希缓存在 `cache/fontmap/`；另有按「粗筛向量哈希」索引的
`shape_map.json` 缓存形状→字符，字体轮换后仍能复用，解码成本基本一次性。

## 已验证的行为

- 120 章连续抓取（并发 10）零失败，约 8 章/秒（7.5 秒完成 60 个新章节）；
- 冷启动 6 章（并发 6）3.5 秒，同一本书的并发请求只会解码 **1 个** woff2（加锁去重，
  之前会重复解码 3 次）；
- 换另外三本书（连载/完结，含《我不是戏神》1928 章 6 卷）首几章正文完整、
  无残留私用区字符、无近形字误判；
- EPUB 通过结构校验：`mimetype` 首条且不压缩、manifest/spine 自洽、XHTML 全部良构；
- 参考字库构建 5.0 秒 / 8.3 MB，二次启动直接载入缓存。

## 免费额度的真实边界

用《我不是戏神》（book_id `7276384138653862966`）实测：

| 观察 | 结果 |
| --- | --- |
| 目录 | 1928 章 / 6 卷，第 11 章起目录自带 `isChapterLock: true` |
| 第 1–10 章 | 完整，1998–3331 字 |
| 第 11–12 章 | 仅 238–240 字（约 200 字节 HTML）试读 |
| 第 500 / 1000 章 | 同样 200 字节试读，`declared 2003 / 2041 字` |
| 全新会话（换 UA、无历史） | 第 11 章仍是 200 字节 |

结论：这不是「第 10 章」的章节边界，而是**账号/IP 级的免费额度**，
换 UA、开新会话都不影响；`api/reader/full` 直接返回空（要签名参数），
`api/reader/directory/detail` 只提供目录。补齐正文只能靠登录 Cookie。

## 已知限制

- **未登录只给前 10 章正文**。第 11 章起服务端返回 `isChapterLock: true` 且正文只有约 200 字节试读
  （脚本会识别并按「试读片段」标注）。补齐需要 `--cookie` 传登录后的 Cookie，付费书还需账号本身有权限。
- 站点改版会破坏 DOM/JSON 结构解析，届时需要更新 `book.py` 的选择器。
- 正文里的插图目前以 `[插图]` 占位，不下载图片。
- 仅供个人阅读备份使用；请遵守站点条款与作者权益，不要二次分发。

## 目录

```
fanqie/
  config.py   UA、资源地址、比对阈值等常量
  http.py     UA 轮换、gzip 解压、退避重试、礼貌限速
  font.py     私用码点还原（两级字形匹配 + 字库缓存）
  book.py     目录/章节解析、试读判定、HTML 转段落
  output.py   章节缓存、TXT 拼装、EPUB3 打包
  cli.py      命令行、并发调度、进度与导出
qqbot/        QQ 机器人接入层（OneBot v11，纯标准库，见 qqbot/README.md）
docs/reference/  同类项目「完本」实现的参考片段（节点批量接口 + 文本对齐）
assets/       参考字体（首次运行自动下载）
cache/        参考字库缓存 refbank.npz、字体映射表 fontmap/
downloads/    输出
```

## QQ 机器人

`qqbot/` 把下载器挂到 QQ：群里发 `/番茄 下载 <链接>`，机器人抓好 TXT/EPUB 并上传群文件。

```bash
copy qqbot\config.example.json qqbot\config.json   # 改 onebot_api / admin_users / cookie
python qqbot\run.py                                 # 需要 NapCat 开 HTTP API + HTTP 上报
python qqbot\selfcheck.py                           # 不连 QQ 也能验证整条链路
```

纯标准库实现（不需要 NoneBot / aiohttp），任务串行排队、按用户冷却、
支持范围选择与取消。完本能力取决于 `cookie`，或把 `backend` 换成 `node` 并填入可用节点。

## 排错

| 现象 | 处理 |
| --- | --- |
| `参考字体下载失败` | 手动放置字体到 `assets/`，或设 `FANQIE_REF_FONT` |
| 正文出现 `\ue3xx` 方框字 | 提高 `--min-score` 无效，多为字体已轮换；删 `cache/fontmap` 重跑 |
| `HTTP 403 / 429` | 降低 `--jobs`、加大 `--delay`，或换 `--proxy` |
| 大量章节显示「试读片段」 | 未登录额度用尽，加 `--cookie` |
| unidbg 启动即报 `UnsatisfiedLinkError` | 仓库资源走 Git LFS，需 `git lfs pull` 取到真 `.so` |

## 仓库不包含什么

本仓库只放代码，以下内容被 `.gitignore` 排除，**克隆后需自行生成或配置**：

| 排除项 | 原因 |
| --- | --- |
| `assets/` | 参考字体（16MB 二进制），首次运行会自动下载 |
| `cache/` | 字形库与字体映射缓存，可重建 |
| `downloads/` | **下载得到的小说正文，属第三方版权内容，不随代码分发** |
| `qqbot/config.json` | 含 AppID / AppSecret / Cookie，只提供 `config.example.json` 模板 |

## 免责声明

本项目仅用于个人学习、技术研究与自用备份。请勿用于批量传播、商业分发或侵犯作者与平台权益的用途；
使用产生的一切后果由使用者自行承担。若相关平台提出要求，请立即停止使用并删除相关内容。

完整的七条条款（用途限制、内容版权、无担保、责任限制、合规义务、第三方组件、无隶属关系）见
**[DISCLAIMER.md](DISCLAIMER.md)**。

## 许可

MIT，见 [LICENSE](LICENSE)。`fqnovel-unidbg`、`NapCat` 等外部组件遵循各自的许可证。

