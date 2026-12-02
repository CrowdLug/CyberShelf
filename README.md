# CyberShelf V2.0 · 灵感橱窗

CyberShelf 是一个数据库课程设计项目，用来浏览、搜索和整理电影、图书、游戏等作品。注册后可以收藏、评论、投稿，管理员可以审核投稿、编辑馆藏，并查看数据库和搜索索引的状态。

## Windows 快速启动

准备 Git 和 **64 位 Python 3.11**。Docker Desktop 用于启动 Redis 和 Chroma，演示浏览、收藏、评论和关键词搜索时可以先跳过 Docker 和模型下载。以下命令在 PowerShell 执行。

### 1. 获取代码并安装依赖

在 PowerShell 执行下面的命令即可克隆公开仓库。也可以在 GitHub Desktop 里克隆，再用 PowerShell 打开项目根目录。

```powershell
git clone https://github.com/CrowdLug/CyberShelf.git
cd CyberShelf
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

看到依赖安装完成后，执行 `.\.venv\Scripts\python.exe --version`，确认输出是 Python 3.11.x。

### 2. 初始化演示馆藏

```powershell
.\.venv\Scripts\python.exe -m scripts.seed
.\.venv\Scripts\python.exe -m scripts.enrich_demo
```

首次初始化会生成 `data/app.db`，导入 48 条演示作品和预置关系，并把管理员账号和随机密码写到 `data/demo-account.txt`。用文本编辑器打开该文件查看你这台电脑的登录信息。再次运行初始化会保留已有演示账号密码和作品下架状态，跳过涉及已下架作品的预置关系。

作品之间的关联来自人工维护的 `datasets/relations.tsv`（52 条边，覆盖全部 48 部作品，关系类型有 `INSPIRED_BY`、`REFERENCES`、`SIMILAR_TO`、`RELATED_TO`）。修改数据集后重建：

```powershell
.\.venv\Scripts\python.exe -m scripts.build_links --dry-run   # 只校验：标题是否都在馆藏、关系类型是否合法
.\.venv\Scripts\python.exe -m scripts.build_links             # 幂等写入，并清理早期脚本生成的“演示关联”行
```

关联端点默认按标题定位。遇到同名作品时，脚本会列出候选，可用 `#作品ID:作品标题` 指定。脚本不触发数据库迁移，可以在服务运行期间执行。

### 3. 准备语义搜索（可选）

需要演示「相关作品」和混合检索时，把中文 BGE 模型放到项目内。默认模型是 `bge-small-zh-v1.5`（512 维），与 `backend/config.py` 的默认值和 `.env.example` 一致。想改用 1024 维的 `bge-large-zh-v1.5` 时，除了准备模型目录，还要在 `.env` 里同时改 `CYBERSHELF_MODEL_PATH` 和 `CYBERSHELF_CHROMA_COLLECTION`。

```powershell
.\.venv\Scripts\hf.exe download BAAI/bge-small-zh-v1.5 --include '*.json' --include 'vocab.txt' --include 'model.safetensors' --local-dir models/bge-small-zh-v1.5
Test-Path .\models\bge-small-zh-v1.5\model.safetensors
```

看到 `True` 后继续。未指定模型路径时，程序先找项目内的 `models/bge-small-zh-v1.5`，再找同级 `cyber-window/models/bge-small-zh-v1.5`。默认 Chroma 集合名带 SQLite 文件路径的哈希值。[BAAI 模型文件](https://huggingface.co/BAAI/bge-small-zh-v1.5)

向量索引使用作品标题、中文类型、创作者、年份、标签和简介。升级已有馆藏时，重启 Web 和 Worker，在 Chroma 就绪后执行下列命令。第一条将旧格式的作品交给同步队列，待 Worker 完成后，第二条应显示 `missing`、`stale` 和 `orphan` 均为 0。

```powershell
.\.venv\Scripts\python.exe -m scripts.reconcile_vectors --all-users --repair
.\.venv\Scripts\python.exe -m scripts.reconcile_vectors --all-users
```

### 4. 启动并登录

启动 Docker Desktop，等到 Docker 就绪，再执行：

```powershell
.\start.cmd -Docker
```

如果暂时没有 Docker，可以运行 `.\start.cmd`。启动器会用虚拟环境里的 Chroma CLI 启动本地 Chroma。Redis 不可用时热榜由 SQLite 计算，缺少模型时搜索可使用标题和关键词结果。

终端出现 `CyberShelf http://127.0.0.1:5001` 后，用刚生成的账号登录 [本地首页](http://127.0.0.1:5001/)。初次同步可以在「管理」里看「等待同步」「失败任务」「已同步内容」。同步完成后再测试语义搜索。CPU 模型首次载入需要等待，默认搜索会优先显示已有的关键词匹配。

## 快速验收

| 想验证什么 | 操作和预期结果 |
|---|---|
| 馆藏和热榜 | 登录后打开一部作品，收藏并发表评论。详情页显示互动数据，首页热榜随有效互动更新。 |
| 搜索和作品关联 | 搜索「银翼杀手2049」，切换结果分类。再输入「未来城市里仿生人寻找自我」，体验语义结果。在「作品关联」选起点和深度，查看关联路径。 |
| 投稿与角色权限 | 注册普通账号并投稿。换管理员账号进入「管理」审核，批准后在馆藏查看该作品。 |
| 数据库与索引 | 管理页查看 SQLite、Redis、Chroma 和同步任务。性能报告展示查询计划、计时和实验结果。 |
| 问答 | 在「问答」提问，例如「有没有讨论人工智能的科幻作品？」默认可查看馆藏摘要。 |

## 可选问答服务

本地生成式问答可接 Ollama。安装并运行 Ollama 后执行 `ollama pull qwen3:1.7b`，在项目根目录的 `.env` 中加入下列设置，重启 Web。模型和地址按你自己的 Ollama 配置填写。

```dotenv
CYBERSHELF_OLLAMA_URL=http://127.0.0.1:11434
CYBERSHELF_OLLAMA_MODEL=qwen3:1.7b
```

Gemini 联网回答可用自己的 `CYBERSHELF_GEMINI_API_KEY` 启用。问答页勾选联网授权后，才会发送问题和匹配作品的公开标题、简介、创作者、年份和标签。无可用的生成服务时，页面使用馆藏摘要。

## 常见问题

| 现象 | 检查方法 |
|---|---|
| 无法克隆 | 确认 GitHub 仓库链接能打开，再检查 Git 的网络或代理设置。 |
| 网页打不开 | 在项目根目录运行启动命令，检查 `data/web.err.log`。默认 Web 端口是 5001，可在 `.env` 中修改 `CYBERSHELF_PORT`。 |
| Docker 启动报端口占用 | 默认 Redis 和 Chroma 分别用 6379 和 8000。确认端口是否被其他程序占用，或复用已有本地服务并通过 `.env` 配置地址，再运行 `.\start.cmd`。 |
| 语义搜索只有关键词结果 | 确认模型文件、Chroma 和 Worker 都就绪，检查 `data/worker.err.log`。修好后可在「管理」里重试失败任务。 |
| 找不到演示密码 | 先检查 `data/demo-account.txt`。如果旧数据库保留但密码文件已丢失，可以用 `.\.venv\Scripts\python.exe -m scripts.seed --username demo2`（使用项目虚拟环境）创建另一个演示管理员。 |

## 技术与目录

SQLite 保存作品、权限、互动、逐轮审核和索引任务，共 13 张关系表。建表定义在 `backend/db/schema.sql`，16 个显式索引在 `backend/db/indexes.sql`，FTS5、触发器与巡检视图在 `backend/db/search_index.sql`。旧库由 `backend/database.py` 事务迁移，当前 `PRAGMA user_version=6`。FTS5 以 `items.search_tokens` 为索引载荷。递归 CTE 按每一跳的作品可见范围展开，管理员可以关联不同作者的公开作品。

馆藏按创建时间和作品 ID 双向翻页。问答中的明确书目问题直接查询 SQLite，开放问题使用混合检索。默认语义模型 `bge-small-zh-v1.5` 生成 512 维向量，后台 Worker 同步到 Chroma，混合搜索以加权 RRF 合并关键词和向量结果。Redis 缓存热榜。

| 路径 | 内容 |
|---|---|
| `backend/` | Flask API、SQLite 模式与索引、检索、同步 Worker |
| `frontend/` | 页面模板、样式、脚本、封面和图表组件 |
| `datasets/` | 演示馆藏、封面来源、检索评测样本 |
| `scripts/`、`tests/` | 初始化、备份、实验和自动化测试 |
| `docs/`、`data/experiments/` | 课程设计材料、验收指南和实验结果 |

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests
.\.venv\Scripts\python.exe -m scripts.check_database --schema-diff
.\.venv\Scripts\python.exe -m scripts.benchmark_queries
```

`tests/` 目录当前收集 90 项测试。命令里的解释器优先用项目根目录的 `.venv`；本机没有 `.venv` 时，改用 `data/runtime-python.txt` 记录的绝对路径。`--schema-diff` 会把新建库的结构与当前库逐项比对，结构漂移时直接报错退出。

- [数据库 E-R 图（当前 13 张关系表）](docs/ER图.md)
- [数据库设计与实施报告](docs/数据库设计与实施报告.md)
- [产品介绍与验收报告](docs/产品介绍与验收报告.md)
- [使用与验收指南](docs/使用与验收指南.md)
- [实验说明](docs/实验说明.md)
- [封面来源](datasets/cover-sources.tsv)

本机 `.env`、演示密码、运行中的数据库及文件、虚拟环境和模型权重由各自电脑保管。仓库提供配置模板和可重新生成演示馆藏的脚本。
