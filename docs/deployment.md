# 本地部署说明

本文面向新的独立开发环境。已有数据库、集合、容器或目录必须先核对归属和配置；同名资源存在时停止，不重建、不清空。发布整理没有执行本文的服务初始化命令，也没有修改既有服务。

## 1. Python 与前端工具链

安装 Python 3.11、Git、Node.js / npm、PostgreSQL 15 的客户端和服务端，以及支持 Linux 容器的 Docker。将 PostgreSQL 的 bin 目录加入当前终端 PATH。

在项目根目录创建新环境，示例为 PowerShell：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

在 Linux 中可用 `python3.11 -m venv .venv` 后 `source .venv/bin/activate`。Windows 是历史主要验证平台，Linux 业务全链路仍待验证。

先选择 PyTorch 构建。历史 GPU 组合为 2.10.0 / CUDA 12.8；需要兼容的 NVIDIA 驱动：

```powershell
python -m pip install torch==2.10.0 --index-url https://download.pytorch.org/whl/cu128
python -m pip install -r requirements.txt -c constraints.txt
python -m pip check
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

没有 NVIDIA GPU 时，可将第一条命令的索引替换为 `https://download.pytorch.org/whl/cpu`。CPU 模式存在于代码，但尚未完成完整模型业务验收，不保证内存和延迟表现。其他硬件组合按 [PyTorch 官方版本说明](https://pytorch.org/get-started/previous-versions/)选择并单独验证。本项目不使用 torchvision / torchaudio 的业务接口。

constraints 只约束安装解析，不会单独安装依赖。新环境解析、`pip check` 和真实模型导入均需验证；不要用 `--no-deps`、忽略冲突或修改原环境来强行安装。

## 2. 准备真实模型

权重不随项目分发。下载到用户自行选择的目录，并记录所用模型 revision。官方来源：

- [BAAI/bge-m3](https://huggingface.co/BAAI/bge-m3)。
- [BAAI/bge-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3)。
- [Hugging Face Hub 0.36 CLI](https://huggingface.co/docs/huggingface_hub/v0.36.0/guides/cli)。

仅在首次下载终端允许联网；不要在已经设置 offline 环境变量的终端下载：

```powershell
hf download BAAI/bge-m3 --local-dir ./models/bge-m3
hf download BAAI/bge-reranker-v2-m3 --local-dir ./models/bge-reranker-v2-m3
```

这是完整下载，不是 `git clone` 指针文件。下载后将两个目录解析成真实绝对路径，写入 `.env`。不要建立空权重文件、删除校验或让运行时偷偷下载。

当前加载器至少要求：

| 模型 | 显式检查的文件 |
| --- | --- |
| BGE-M3 | `pytorch_model.bin`、`sparse_linear.pt`、`colbert_linear.pt`、`config.json`、`tokenizer_config.json` |
| Reranker | `model.safetensors`、`config.json`、`tokenizer_config.json` |

还需要模型仓库的完整 tokenizer 等配套文件；上表不是可裁剪下载清单。应用运行时固定开启 `HF_HUB_OFFLINE` 和 `TRANSFORMERS_OFFLINE`。模型供应方的许可与本项目源码许可独立。

## 3. 填写配置

```powershell
Copy-Item .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(36))"
```

重复生成独立随机值，分别用于数据库应用密码、JWT 和 MCP；不要共用。DB 密码至少 24 字符，JWT / MCP 至少 32 字符，JWT 与 MCP 必须不同。模板中的 `CHANGE_ME` 只是公开占位符，不能作为实际密码。

填写内容：

- `BGE_M3_MODEL_PATH`、`RERANKER_MODEL_PATH`：存在且完整的绝对目录，建议用正斜杠。
- `REPO_ALLOWED_ROOTS`：JSON 字符串数组，填允许登记仓库的绝对父目录。可先创建项目下的 `data/repositories`，再用 PowerShell `Resolve-Path` 获取路径。
- `DB_PASSWORD`：与下一节创建的 `devagent_user` 密码相同。
- `DEEPSEEK_API_KEY`：自己申请的 Key；模型名应是该账号当前可用的模型。保留为空仅支持无模型初始化，实际模型调用会失败。
- 端口默认 PostgreSQL 5433、Milvus 19531、后端 8010、前端 3001。改变前后端端口时也要同步 Vite 代理 / CORS 配置。

```powershell
New-Item -ItemType Directory -Force data/repositories
Resolve-Path data/repositories
python -B -s -c "from backend.config import get_settings; get_settings(); print('Configuration validated; no model inference or service probe performed.')"
```

最后一条只检查配置和文件存在，不加载权重、不联网、不建表。不要输出 Settings 或 `.env` 来排错。此项目不会展开 `~`，也不接受模型相对目录。

## 4. PostgreSQL 服务与角色

若已自行准备独立 PostgreSQL 15 服务，直接核对下面角色和权限。若从空目录创建本地实例，可在项目根执行：

```powershell
New-Item -ItemType Directory -Force volumes
initdb -D ./volumes/postgres -U postgres -A scram-sha-256 --pwprompt
pg_ctl -D ./volumes/postgres -o "-h 127.0.0.1 -p 5433" -l ./volumes/postgres/server.log start
psql -h 127.0.0.1 -p 5433 -U postgres -d postgres -W
```

已有目录或端口占用时停止，不运行第二套实例覆盖它。实例数据位于忽略的 volumes 目录，管理密码由命令交互读取。

在新的 psql 管理会话中执行，密码通过 `\password` 交互设置：

```sql
CREATE ROLE eduagent_user LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
\password eduagent_user
CREATE ROLE devagent_user LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
\password devagent_user
CREATE DATABASE devagent OWNER eduagent_user;
REVOKE ALL ON DATABASE devagent FROM PUBLIC;
GRANT CONNECT ON DATABASE devagent TO devagent_user;
\connect devagent
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO eduagent_user;
GRANT USAGE ON SCHEMA public TO devagent_user;
\quit
```

`eduagent_user` 是本项目迁移脚本要求的数据库管理角色名，需在新实例中设置独立密码。运行时只使用 `devagent_user`，不要把管理角色密码写入 `.env`，不要给应用账号 superuser、DDL、TEMP 或额外角色成员资格。

配置和真实模型文件准备好后，在项目根执行：

```powershell
python -s -m scripts.init_db --admin-user eduagent_user
python -s -m scripts.init_db --admin-user eduagent_user --check
python -s -m scripts.seed_demo --admin-user eduagent_user --username demo
```

迁移建立三张业务表及技术迁移记录，并授予受限权限。脚本校验库、Owner、应用权限、迁移 checksum 和结构；已有不受管理的同名表会停止，不接管。应用启动不执行迁移。

账号初始化会交互读取 Owner 密码和新的业务登录密码（12–72 个 UTF-8 字节）。已有任何业务账号则停止，不重置密码。记录返回的业务 `user_id`，后续可信 CLI 使用它。

## 5. Milvus 服务与集合

使用独立 Milvus 2.4 Standalone。官方安装说明：[Docker Compose](https://milvus.io/docs/v2.4.x/install_standalone-docker-compose.md)、[Windows / Docker Desktop](https://milvus.io/docs/v2.4.x/install_standalone-windows.md)。不要把宿主 Docker 的 `unconfined` 配置当成本项目测试沙箱策略。

官方 2.4 Compose 文档提供 v2.4.23 安装文件。可将其保存到忽略的 `volumes/milvus` 目录，启动前人工检查：

1. 使用新的项目目录 / 容器名；已有同名 Milvus、etcd 或 MinIO 时停止，不重建。
2. 将 Milvus 的宿主端口映射设为 `127.0.0.1:19531:19530`，使 `.env` 与之相同；其他宿主端口也只绑定回环，未使用的控制台端口可不暴露。
3. 将上游配置中的存储访问凭据替换成独立值，并同步服务端和客户端配置；不要提交下载后的真实服务配置。
4. 确认数据卷只指向这个独立安装目录，再在该目录执行 `docker compose -p devagent-milvus up -d`，用 `docker compose -p devagent-milvus ps` 查看状态。

本版不随附第三方服务安装脚本，不把未实测的 Compose 文件宣称为一键部署。应用当前没有 Milvus 用户认证配置，定位回环网络上的本机服务。

回到项目根目录初始化新集合：

```powershell
python -s -m scripts.init_milvus
```

集合固定名 `devagent_code`，Dense 1024 维和 Sparse 两路索引；已有集合时脚本停止，不 drop / reset。创建后不自动 load，首次业务使用由 KnowledgeBaseClient 显式加载。已有集合是否属于本项目必须人工确认。

## 6. 首次构建 Docker pytest 镜像

```powershell
python -s -m scripts.build_pytest_image --rebuild
```

发布的 `docker/pytest/image.lock.json` 保留历史构建输入 hash 和镜像 ID。新机器没有该 ID，必须显式 `--rebuild`，脚本会更新本地锁；不要手写 ID 或跳过校验。后续普通检查可执行 `python -s -m scripts.build_pytest_image`。

Dockerfile 固定基础 digest 和 pytest 依赖；运行时 `--pull=never`，不联网装包。沙箱保持非 root、禁网、只读根 / 挂载、seccomp、no-new-privileges、1 CPU / 512 MiB / 128 进程和超时。详见[安全说明](../security/README.md)。构建镜像需要下载依赖；本次发布整理没有构建或启动容器。

## 7. 启动应用

项目根目录：

```powershell
python -s -m uvicorn backend.main:app --host 127.0.0.1 --port 8010 --workers 1
```

前端独立终端：

```powershell
cd frontend
npm ci
npm run dev
```

访问 `http://127.0.0.1:3001`。只使用单后端 worker；真实长任务不使用 reload。`localhost` 和 `127.0.0.1` 是不同 Origin，默认只允许后者。

健康检查：

```powershell
Invoke-RestMethod http://127.0.0.1:8010/livez
Invoke-RestMethod http://127.0.0.1:8010/readyz
```

`readyz` 不探测 Milvus、供应商、模型推理或完整迁移漂移。完整结构检查使用 Owner 的 `init_db --check`。

## 8. 准备演示仓库

```powershell
python -s -m scripts.prepare_demo_repository
```

命令只复制公开 examples 文件，在忽略的 data/repositories 中建立新的干净本地 Git 演示仓库，不执行演示函数。接着把返回路径和初始化账号时的 UUID 填入：

```powershell
python -s -m scripts.repo_qa --user-id <USER_UUID> register --path <ABSOLUTE_DEMO_PATH> --alias demo
python -s -m scripts.repo_qa --user-id <USER_UUID> index --repo-id <REPO_UUID>
```

`<...>` 是说明性占位符，执行前替换整个参数。索引会真实读取仓库、计算向量并写入自己的 Milvus 数据。仓库必须干净、位于白名单父目录内、没有链接或外部 Git 对象存储。限制为最多 300 个可索引 Python / Markdown 文件，单文件不超过 1 MiB。

之后从前端选择仓库：Repo QA / Bug Locator 需要匹配提交的 ready 索引；Test Gen 需要固定提交但无需先索引；Code Review 可直接上传 Diff。

## 9. 测试与部署边界

离线入口见[根 README](../README.md)与[评测说明](../evaluation/README.md)。集成测试必须使用隔离的测试实例：部分夹具会插入 / 清理测试行或本次 UUID 的向量，不得对有价值的数据直接运行整套 integration。

本版没有生产反向代理、TLS、团队权限、服务队列或远程 Git 集成。前端生产构建只生成静态文件，部署时还要配置 `/api` 代理；Vite preview 本身没有 dev server 的代理行为。本次整理没有验证全新机器安装、服务初始化和真实模型链路，见[发布验证](release_validation.md)。

## 平台公共仓库只读发布（2026-12-04）

服务器Settings支持PUBLIC_REPOSITORY_IDS，类型为UUID JSON数组，默认[]，没有发布API。管理员先在原repositories中核对真实仓库归属、来源/许可证、可用固定Commit与目录只读条件，再明确选择发布UUID。可以沿原scripts/repo_qa.py register/index管理自己的平台源码，不自动公开已登记用户仓库，不把公共知识来源清单当公共代码库。

配置修改需重新加载服务Settings；当前单进程、无reload的正常服务需要按原流程受控重启，先确认无processing任务/活跃SSE，并接受进程内Checkpoint限制。本轮未实现在线发布、热更新或新的管理员权限系统。撤销时移除UUID并加载配置；生效后每次列表、详情、源码和任务准入重新检查，不使用旧页面缓存授权。在途已读上下文不会被瞬间销毁，不承诺配置文件未加载前已生效。

GET /api/v1/repositories保持当前用户自有列表；另两个GET /api/v1/repositories/public、/public/{repo_id}要求真实登录且active，只返回已发布行，不暴露root_path和owner_id。公共源码访问使用Catalog.read_locked，返回无数据库连接/状态写方法的只读会话；Catalog.locked仍是owner管理。公共读取不授权登记他人仓库、索引写/删或任何源码编辑。Report、Session、测试产物仍属于实际执行者。

本轮正常8010已加载代码，但PUBLIC_REPOSITORY_IDS保持空；真实发布/撤销正向测试只使用隔离8011与新建合成仓库UUID，没有发布任何旧数据。验收结果见docs/DevAgent_平台公共仓库目录与只读权限验收报告.md。
