# yuc-wiki-data

将 **長門番堂（Yuc's Anime List，https://yuc.wiki/）** 整理的日本新番、剧场版/OVA/SP 与内地院线动画档期自动规整为可直接消费的 **静态 JSON API**，由 Git 追踪版本并持续自动同步。

> 原文作者：**長門有C** · 数据来源：<https://yuc.wiki/> · 数据协议：[CC BY-NC-SA 4.0](data/LICENCE) · 代码协议：[MIT](LICENSE)

---

## 静态 API 入口

无需部署后端，直接通过 CDN 或 GitHub Raw 拉取 `data/` 下的 JSON 文件（自带 gzip/brotli 压缩，单季文件传输约 20 KB）：

- **自建 CDN（推荐）**：`https://raw.github.gumi.dev/ACGMN-I-Project/yuc-wiki-data/main/data`
- **jsDelivr**：`https://cdn.jsdelivr.net/gh/ACGMN-I-Project/yuc-wiki-data@main/data`
- **jsDelivr 备用镜像**：`https://gcore.jsdelivr.net/gh/ACGMN-I-Project/yuc-wiki-data@main/data`
- **GitHub Raw**：`https://raw.githubusercontent.com/ACGMN-I-Project/yuc-wiki-data/main/data`

> 注意：`BASE` 应指向 `data/` 目录本身，**不要**把 `index.json` 拼进 `BASE`。`cdn.jsdelivr.net` 在部分网络下可能偶发超时或连接重置，命令行请求建议优先使用 `raw.github.gumi.dev`，或带重试参数 / 改用 `gcore.jsdelivr.net`。

### 端点总览

| 端点路径 | 源站页面 | 用途与内容 |
|---|---|---|
| `index.json` | — | 全局路由清单、版权署名及各端点计数与时间戳；客户端入口 |
| `catalog.json` | 全站聚合 | 轻量全量检索索引（不含 `staff`/`cast`/`links`/`streams`），命中后按 `src` 懒加载详情 |
| `seasons/YYYY-MM.json` | `https://yuc.wiki/YYYYMM/` | 指定季度完整番剧（2019-10 起全部；周历 + 详表合并为一物一条，含跨季续播与季末简略条目） |
| `upcoming.json` | <https://yuc.wiki/new/> | 新番卫星观测站（未来未定档 / 预排期新番） |
| `sp.json` | <https://yuc.wiki/sp/> | 剧场版、OVA、OAD、TVSP / WebSP 上映、放送与发售日程 |
| `movies.json` | <https://yuc.wiki/movie/> | 日本动画电影内地院线档期与票房数据 |

---

## 使用例

### 1. 命令行快速查询（`curl` + `jq`）

获取最新一季的周播追番表（按星期与时刻排序，输出中文名、播出时间与平台）。

说明：较新的季度（如 `2026-10`）使用结构化的 `air.weekday` / `air.time`；部分早期季度与尚未生成周历的未来季度（如 `2027-01`）只有详表原文 `air.raw`（例如 `1/8周五深夜`），下面的 `jq` 会同时兼容两种来源。

```bash
BASE="https://raw.github.gumi.dev/ACGMN-I-Project/yuc-wiki-data/main/data"

# 从 index.json 取最新季度路径
LATEST=$(curl -fsS --retry 3 --retry-all-errors -m 30 "$BASE/index.json" \
  | jq -r '.endpoints.seasons[-1].path')

# 列出该季可解析出星期的新番
curl -fsS --retry 3 --retry-all-errors -m 30 "$BASE/$LATEST" | jq -r '
  def wdn:   {"一":1,"二":2,"三":3,"四":4,"五":5,"六":6,"日":7};
  def slotn: {"早间":0,"上午":1,"午间":2,"中午":2,"下午":3,"晚间":4,"深夜":5};
  .items
  | map(. + {
      wd: (.air.weekday // ((.air.raw // "") | capture("周(?<c>[一二三四五六日])")? | wdn[.c])),
      tm: (.air.time // ((.air.raw // "") | capture("(?<s>早间|上午|午间|中午|下午|晚间|深夜)")? | .s))
    })
  | map(select(.wd != null))
  | sort_by(.wd, (if .tm then (slotn[.tm] // 9) else 9 end), .tm)
  | .[]
  | "周\(.wd) \(.tm // "--") | \(.title)"
    + ((.streams // []) | map(.platform) | unique
       | if length > 0 then " [\(join(","))]" else "" end)
'
```

备用入口：

```bash
# jsDelivr
BASE="https://cdn.jsdelivr.net/gh/ACGMN-I-Project/yuc-wiki-data@main/data"
# 或 jsDelivr 备用镜像
BASE="https://gcore.jsdelivr.net/gh/ACGMN-I-Project/yuc-wiki-data@main/data"
```

### 2. 前端 / TypeScript（检索 + 按需加载详情）

先拉取 `catalog.json` 在客户端过滤，用户点击某部作品时再按 `item.src` 请求对应的详细文件：

```ts
const BASE = "https://raw.github.gumi.dev/ACGMN-I-Project/yuc-wiki-data/main/data";

// 1) 加载全局轻量目录并按关键字/标签搜索
const catalog: CatalogDoc = await fetch(`${BASE}/catalog.json`).then((r) => r.json());

function searchAnime(keyword: string, origin?: Origin): CatalogItem[] {
  const q = keyword.trim().toLowerCase();
  return catalog.items.filter((item) => {
    if (origin && item.origin !== origin) return false;
    return (
      item.title.toLowerCase().includes(q) ||
      (item.title_jp?.toLowerCase().includes(q) ?? false) ||
      (item.tags?.some((t) => t.toLowerCase().includes(q)) ?? false)
    );
  });
}

// 2) 按 src 懒加载完整详情（如 staff / cast / streams）
async function loadDetail(hit: CatalogItem) {
  const doc = await fetch(`${BASE}/${hit.src}.json`).then((r) => r.json());
  return doc.items.find((x: { id: string }) => x.id === hit.id);
}

// 示例：搜索原创机战番并查看第一条的完整信息
const hits = searchAnime("机战", "original");
if (hits[0]) {
  const detail = await loadDetail(hits[0]);
  console.log(detail.title, detail.staff, detail.streams);
}
```

### 3. Python（统计内地院线票房 Top 10）

```python
import requests

BASE = "https://raw.github.gumi.dev/ACGMN-I-Project/yuc-wiki-data/main/data"
movies = requests.get(f"{BASE}/movies.json", timeout=15).json()["items"]

ranked = sorted(
    (m for m in movies if "box_office" in m),
    key=lambda m: m["box_office"]["cny_wan"],
    reverse=True,
)
for i, m in enumerate(ranked[:10], 1):
    wan = m["box_office"]["cny_wan"]
    amount = f"{wan / 10000:.2f}亿" if wan >= 10000 else f"{wan:.1f}万"
    print(f"{i:2d}. {m['title']} ({m.get('date', '未知')}) — {amount}")
```

---

## 数据结构（Schema v4）

所有数据文件均采用 **2 空格缩进 UTF-8 JSON**，并遵循以下约定：

- **稀疏输出**：省略全部 `null`、`""`、`[]`、`{}` 字段，消费端直接按可选字段判断。
- **一物一条**：季度页自动合并周历卡与详表卡（优先按封面 URL，次选归一化标题），未匹配详表的周历项标 `continuing: true`，季末简略卡标 `brief: true`。
- **源站语义映射**：直接从源站 CSS 类与平台图标还原 `Origin`、`SpCategory`、`AirStatus`、`StreamPlatform`，并清洗笔误与模板占位符坏链。
- **稳定短 ID**：格式 `<scope>:<sha1前8位>`（基于 `scope + 日文/中文名` 哈希，冲突追加 `-2`），不随页面排序或更换封面而漂移。

### 公共枚举与基础类型

```ts
/** 改编来源（由源站 CSS type_a..e / future_type_a..e 决定） */
export type Origin = "original" | "manga" | "novel" | "game" | "other";

/** /sp/ 三大分类（由源站 CSS type-m / type-o / type-s 决定） */
export type SpCategory = "movie" | "ova" | "sp";

/** 季度番剧放送状态（由周历角标 imgtext2/3/4 等推导） */
export type AirStatus = "airing" | "finished" | "hiatus" | "delayed" | "split";

/** 内地院线阶段（/movie/） */
export type MovieStage = "showing" | "ended" | "delayed";

/** 相关链接类型 */
export type LinkKind = "official" | "pv" | "cm" | "x" | "related" | "other";

/** 已知正版播放平台（由平台图标文件名 + URL 域名共同映射） */
export type StreamPlatform =
  | "bilibili"
  | "bahamut"
  | "netflix"
  | "iqiyi"
  | "tencent"
  | "youku"
  | "acfun"
  | "crunchyroll"
  | "viu"
  | "disney_plus"
  | "prime_video"
  | "mgtv"
  | "migu"
  | "youtube"
  | "other";

export interface LinkItem {
  kind: LinkKind;
  /** 仅在有细分信息时输出，如 "PV2"、"PV1~3"、"第1期" */
  label?: string;
  /** 规范化 https:// 链接（已剔除模板占位符坏链） */
  url: string;
}

export interface StreamItem {
  platform: StreamPlatform;
  /** 播出地区，如 "大陆"、"港台"、"台湾"、"香港"、"环大陆" */
  area?: string;
  /** 源站标红 [独家] 时为 true */
  exclusive?: true;
  url: string;
}

export interface AirSchedule {
  /** ISO 星期：1=周一 … 7=周日；网络放送省略 */
  weekday?: 1 | 2 | 3 | 4 | 5 | 6 | 7;
  /** 播出时刻，如 "20:30"、"24:35"（去掉尾部 ~） */
  time?: string;
  /** 开播日期 ISO 格式 "YYYY-MM-DD"（按所属季度补全年份） */
  start?: string;
  /** 属于「网络放送」分组或 div_date_ 无固定周播时刻时为 true */
  web?: true;
  /** 详表放送原文（如 "10/3周六深夜"），仅周历未覆盖或含补充信息时保留 */
  raw?: string;
  /** 详表放送补充说明（来自 broadcast_ex），如 "全7话"、"半年番" */
  note?: string;
}

export interface BoxOffice {
  /** 票房数值，单位：万元人民币（亿元自动 ×10000） */
  cny_wan: number;
  /** 票房类别，默认 "内地总票房" 时可省，特殊类别如 "重映总票房" 时输出 */
  kind?: string;
}
```

### 顶层信封 & `index.json`

```ts
/** 数据文件统一顶层信封（seasons/*.json、upcoming.json、sp.json、movies.json） */
export interface ApiDoc<T> {
  v: 4;
  type: "season" | "upcoming" | "sp" | "movies";
  /** 仅 type="season" 时存在，如 "2026-10" */
  season?: string;
  /** 来源页面规范 URL，如 "https://yuc.wiki/202610/" */
  source_url: string;
  /** 来源页自身最后更新时间（YYYY-MM-DD 或 UTC ISO-8601） */
  updated_at?: string;
  /** 本文件内容最近一次发生变化的构建时间（UTC ISO-8601）；内容无变化时不推进 */
  built_at: string;
  count: number;
  items: T[];
}

export interface EndpointMeta {
  /** 相对 data/ 的文件路径，如 "sp.json"、"seasons/2026-10.json" */
  path: string;
  source_url: string;
  updated_at?: string;
  built_at: string;
  count: number;
}

export interface SeasonEndpointMeta extends EndpointMeta {
  season: string;
}

/** data/index.json */
export interface IndexDoc {
  v: 4;
  built_at: string;
  attribution: {
    author: "長門有C";
    url: "https://yuc.wiki/";
    license: "CC BY-NC-SA 4.0";
    license_url: "https://creativecommons.org/licenses/by-nc-sa/4.0/";
  };
  /** 合并去重后的全部数据条目总数 */
  total: number;
  endpoints: {
    catalog: {
      path: "catalog.json";
      built_at: string;
      count: number;
    };
    upcoming: EndpointMeta;
    sp: EndpointMeta;
    movies: EndpointMeta;
    seasons: SeasonEndpointMeta[];
  };
}
```

### 各端点条目接口

```ts
/** data/seasons/YYYY-MM.json 条目（周历 + 详表已合并，一物一条） */
export interface SeasonItem {
  /** 稳定短 ID，如 "2026-10:f6dcb675"（内容哈希，不随页面顺序漂移） */
  id: string;
  /** 中文名（扁平字符串） */
  title: string;
  /** 日文原名（仅详表存在时输出） */
  title_jp?: string;
  /** 封面图 URL */
  cover?: string;
  /** 改编来源枚举 */
  origin?: Origin;
  /** 仅当原文细分与大类不同时输出，如 "游戏衍生"、"韩漫"、"法漫" */
  origin_note?: string;
  /** 题材标签 */
  tags?: string[];
  /** 放送状态 */
  status?: AirStatus;
  /** 跨季续播（周历 imgtext5，无本季详表） */
  continuing?: true;
  /** 季末简略收录（动态漫/泡面番/限制级等不再详细介绍的作品） */
  brief?: true;
  /** 仅 brief=true 时存在，如 "泡面番"、"动态漫"、"限制级"、"法国番" */
  brief_label?: string;
  /** 话数/篇幅，如 "全12话"、"P1=12话"、"年番"、"长篇"（已去外层括号） */
  episodes?: string;
  /** 播出排期 */
  air?: AirSchedule;
  /** 制作人员（键名全角转半角，修复竖排兼任，零 null） */
  staff?: Record<string, string>;
  /** 声优列表：无角色 "花江夏树"；早期带角色 "桂木真己: 花江夏树" */
  cast?: string[];
  links?: LinkItem[];
  streams?: StreamItem[];
}

/** data/upcoming.json 条目（/new/ 新番卫星观测站） */
export interface UpcomingItem {
  id: string;
  title: string;
  cover?: string;
  origin: Origin;
  origin_note?: string;
  /** 预计年份，如 2027 */
  year?: number;
  /** 预计开播季起始月 "YYYY-MM"（春→04、夏→07、秋→10、冬→01）；未定季省略 */
  season?: string;
  /** 所在阶段分组，如 "即将着陆 [春季档]"、"即将定档（已预订2027年年内）" */
  bucket?: string;
}

/** data/sp.json 条目（/sp/ Movie/OVA/OAD/SP 日程） */
export interface SpItem {
  id: string;
  title: string;
  cover?: string;
  category: SpCategory;
  /** 规整后的形态文案，如 "Movie"、"OVA"、"OAD"、"TVSP"、"WebSP"、"剧场先行" */
  format?: string;
  /** 上映/放送/发售开始日期："YYYY-MM-DD" 或 "YYYY-MM" */
  date?: string;
  /** 区间结束日期："YYYY-MM-DD"（非区间省略） */
  date_end?: string;
  /** 去掉日期后的说明，如 "上映"、"放送"、"发售" */
  date_note?: string;
  /** 仅 date 无法解析时兜底保留原文（如源站笔误 "20262/20放送"） */
  date_raw?: string;
}

/** data/movies.json 条目（/movie/ 内地院线档期与票房） */
export interface MovieItem {
  id: string;
  title: string;
  cover?: string;
  stage: MovieStage;
  date?: string;
  date_end?: string;
  date_note?: string;
  date_raw?: string;
  box_office?: BoxOffice;
}

/** data/catalog.json（轻量全量检索索引，替代原 all.json） */
export interface CatalogDoc {
  v: 4;
  built_at: string;
  count: number;
  items: CatalogItem[];
}

export interface CatalogItem {
  id: string;
  /** 所属详情端点："seasons/2026-10" | "upcoming" | "sp" | "movies" */
  src: string;
  title: string;
  title_jp?: string;
  cover?: string;
  origin?: Origin;
  /** 统一大类，便于跨端点筛选 */
  category: "tv" | "movie" | "ova" | "sp";
  tags?: string[];
  /** 统一排序日期：季度为 YYYY-MM，定档/院线为 YYYY-MM-DD 或 YYYY-MM */
  date?: string;
  status?: AirStatus | MovieStage;
}
```

### 字段清洗细则

- **日期与跨年**：区间未写结束年份（如 `2024/12/27~2/16`）且结束月小于开始月时自动年份 +1；源站笔误不强行解析，省略 `date` 并保留 `date_raw`。
- **制作与声优**：`staff` 键名全角转半角（`ＣＧ导演` → `CG导演`）并归并竖排兼任；`cast` 去除末尾 `等`，带角色按 `"角色: 声优"` 输出。
- **链接与平台**：过滤 `href="url"`、`href="PV"` 等非 `http(s)` 占位符；`streams` 优先按平台图标文件名映射，缺失时按域名回退。
- **时间戳**：`built_at` 仅在文件内容发生实质变化时更新；`updated_at` 依次取页面内「最后更新于」→ `dateModified` → `atom.xml`。

---

## 本地运行抓取

环境要求：Python 3.11+。

```bash
python3 -m pip install requests beautifulsoup4
python3 src/cli.py --output data
```

常用选项：

```bash
# 调大请求间隔、仅输出汇总行
python3 src/cli.py --output data --delay 0.8 --timeout 20 --retries 6 --quiet

# 指向镜像或本地测试站
python3 src/cli.py --base-url http://127.0.0.1:8000 --output /tmp/yuc-data
```

内建安全机制：

- **无损幂等**：对比磁盘上已有文件，除 `built_at` 外无任何变化时跳过写入，不产生空 diff。
- **异常熔断**：写入前校验已有 `index.json`（同为 v4 时），任一来源为 0 条或条目数骤降超过 20% 立即中止，避免源站改版写坏历史数据。

---

## 自动同步架构

数据由 `.github/workflows/backup.yml` 统一执行抓取与提交，支持两路触发：

```mermaid
flowchart LR
    R["RSS 监控主机<br/>yuc_monitor.py"] -- "Atom 变化 → workflow_dispatch" --> W["GitHub Actions<br/>backup.yml"]
    C["定时兜底<br/>每周一 10:00 UTC+8"] --> W
    W --> P["抓取 & 规整为 Schema v4"]
    P --> D{"data/ 有实质变更？"}
    D -- 否 --> N["跳过写入，无 commit"]
    D -- 是 --> G["推进 built_at 并推送 main"]
```

- **主动触发（主）**：在任意低功耗主机运行 [monitor/yuc_monitor.py](monitor/yuc_monitor.py) 监听 `atom.xml`，源站一更新即派发构建，部署与使用例见 [monitor/README.md](monitor/README.md)。
- **定时兜底（备）**：GitHub Actions 每周一 10:00（UTC+8）例行全量校对一次。

---

## 目录结构

```
.
├── .github/workflows/backup.yml   # 自动抓取与提交工作流
├── data/
│   ├── LICENCE                    # CC BY-NC-SA 4.0 协议全文与署名说明
│   ├── index.json                 # 全局端点清单与署名
│   ├── catalog.json               # 轻量全量检索索引
│   ├── upcoming.json              # 新番卫星观测站
│   ├── sp.json                    # Movie / OVA / OAD / SP 日程
│   ├── movies.json                # 内地院线档期与票房
│   └── seasons/YYYY-MM.json       # 按季存放的合并后新番数据
├── monitor/                       # 零依赖 RSS 变更监控器与 systemd 模板
├── src/
│   ├── fetch.py                   # 页面发现与 HTTP 抓取
│   ├── normalize.py               # 清洗、枚举映射与稳定 ID
│   ├── parse.py                   # HTML/Atom 解析与季度合并
│   ├── build.py                   # v4 文档组装、校验与幂等写入
│   └── cli.py                     # 命令行入口
├── pyproject.toml
└── LICENSE                        # MIT
```

## 许可与署名

| 范围 | 协议 | 说明 |
|---|---|---|
| 程序代码（`src/`、`monitor/`、`.github/`） | [MIT](LICENSE) | 自由使用与修改 |
| 全部数据文件（`data/`） | [CC BY-NC-SA 4.0](data/LICENCE) | 源自 長門有C（<https://yuc.wiki/>），二次分发请保留署名、来源链接、非商业用途与相同方式共享 |
