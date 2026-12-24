# 小满翻译 · 统一仓库（历史版本全部保留）

当前正本：**小满翻译v5**（`userscript/xiaoman-translate-v5.user.js`，5.0.0，1404 行）
服务器正本：三载体单文件 V5 910 行（`archive/server/repo-server-v5-910.py` 为快照，线上以 GitHub `server.py/server.py` 为准）
许可证：AGPL-3.0-or-later（公开源码，保留各融合项目署名，见脚本头注释）

## 版本索引

| 版本 | 日期 | 主要变化 | 文件 |
|---|---|---|---|
| v4.4 | 2026-12-24 | Argos+LibreTranslate 融合，离线兜底 | archive/versions/xiaoman-translate-v44.user.js |
| v4.5 | 2026-12-24 | 合并 fix-optimize：自定义后端、图像预处理、快捷键 | archive/versions/xiaoman-translate-v45.user.js |
| v4.6 | 2026-12-24 | 沉浸式翻译思路自研：段落双语、划词、输入框、EPUB | archive/versions/xiaoman-translate-v46.user.js |
| v4.7 | 2026-12-24 | 修翻译中断：整页循环、漫画退避重试 | archive/versions/xiaoman-translate-v47.user.js |
| v4.8 | 2026-12-24 | 移动版合并：语言包、气泡去重、OCR 默认关 | archive/versions/xiaoman-translate-v48.user.js |
| v4.9 | 2026-12-24 | Noctra 思路融合：三载体、字幕文件、截帧、查看器 | archive/versions/xiaoman-translate-v49.user.js |
| v4.10 | 2026-12-24 | M3MONs 融合：嵌字样式 | archive/versions/xiaoman-translate-v410.user.js |
| v4.11 | 2026-12-24 | Libre 融合：拟声词门控、擦字填充、术语表 | archive/versions/xiaoman-translate-v411.user.js |
| v4.12 | 2026-12-24 | Koharu 精简：竖排、校对记忆、顺序、导出 | archive/versions/xiaoman-translate-v412.user.js |
| v4.13 | 2026-12-24 | Kites 融合：字色、扩容、长按、ZIP、裁剪 | archive/versions/xiaoman-translate-v413.user.js |
| v4.14 | 2026-12-24 | 整章上下文上送服务器 | archive/versions/xiaoman-translate-v414.user.js |
| **v5.0.0** | 2026-12-24 | 统一优化包：修 WeakSet bug、安全 DOM、服务器复核/SSRF/限长 | userscript/xiaoman-translate-v5.user.js |

## 服务器历史

| 文件 | 说明 |
|---|---|
| archive/server/repo-server-790.py | V5 前三载体版（上下文记忆合并版） |
| archive/server/repo-api-index-pre-v5.py | V5 前 Vercel 入口 |
| archive/server/repo-server-v5-910.py | V5 服务器快照 |
| archive/server/repo-api-index-v5.py | V5 Vercel 入口快照 |

## 结构归档
`archive/structure/`：V5 前目录树、软链接映射、里程碑、manifest。

退回旧版：把 archive 里对应文件拷回原路径即可。无密钥文件，自定义后端地址由用户本地配置。
