# 依赖许可元数据检查

本表只读取本机已安装的直接 Python 依赖元数据，以及前端锁文件中的声明。没有分发依赖包。字段缺失不代表无许可，元数据也不替代完整许可文件及传递依赖审查。

## Python 直接依赖

| 包 | 已安装版本 | 声明或分类器 |
| --- | --- | --- |
| langchain | 1.2.10 | MIT License |
| langchain-core | 1.2.16 | MIT License |
| langchain-openai | 1.1.10 | MIT License |
| langchain-community | 0.4.1 | MIT |
| langchain-text-splitters | 1.1.1 | MIT License |
| langgraph | 1.0.9 | MIT |
| langgraph-checkpoint | 2.1.2 | MIT |
| langgraph-prebuilt | 1.0.8 | MIT |
| langgraph-sdk | 0.3.15 | MIT |
| langsmith | 0.14.11 | MIT License |
| openai | 2.54.0 | Apache Software License |
| tiktoken | 0.14.0 | MIT License |
| mcp | 1.26.0 | MIT License |
| fastapi | 0.117.1 | MIT License |
| uvicorn | 0.32.1 | BSD License |
| starlette | 0.48.0 | BSD-3-Clause |
| sse-starlette | 2.1.3 | BSD License |
| python-multipart | 0.0.20 | Apache-2.0 |
| pydantic | 2.11.4 | MIT |
| pydantic-settings | 2.11.0 | MIT |
| python-dotenv | 1.0.1 | BSD License |
| PyYAML | 6.0.3 | MIT License |
| SQLAlchemy | 2.0.36 | MIT License |
| asyncpg | 0.30.0 | Apache Software License |
| psycopg | 3.3.6 | LGPL-3.0-only |
| psycopg-pool | 3.3.3 | LGPL-3.0-only |
| pymilvus | 2.4.9 | Apache Software License |
| torch | 2.10.0+cu128 | BSD-3-Clause |
| FlagEmbedding | 1.4.2 | MIT；已核对安装包随附 LICENSE，依据见下文 |
| sentence-transformers | 3.3.1 | Apache Software License |
| transformers | 4.51.0 | Apache Software License |
| huggingface-hub | 0.36.2 | Apache Software License |
| datasets | 2.19.0 | Apache Software License |
| numpy | 1.26.4 | BSD License |
| scikit-learn | 1.9.1 | BSD-3-Clause |
| scipy | 1.17.1 | BSD License |
| PyJWT | 2.15.1 | MIT |
| bcrypt | 4.0.1 | Apache Software License |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| httpx | 0.28.1 | BSD License |
| requests | 2.34.2 | Apache Software License |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT |
| tenacity | 9.2.1 | Apache-2.0 |
| psutil | 7.2.2 | BSD-3-Clause |
| pytest | 8.3.4 | MIT License |
| pytest-asyncio | 0.24.0 | Apache Software License |

## 前端直接依赖

| 包 | 锁定版本 | 锁文件许可字段 |
| --- | --- | --- |
| @element-plus/icons-vue | 2.3.2 | MIT |
| @types/markdown-it | 14.1.2 | MIT |
| @types/uuid | 10.0.0 | MIT |
| @vitejs/plugin-vue | 5.2.4 | MIT |
| axios | 1.18.1 | MIT |
| element-plus | 2.14.2 | MIT |
| highlight.js | 11.11.1 | BSD-3-Clause |
| markdown-it | 14.2.0 | MIT |
| pinia | 2.3.1 | MIT |
| typescript | 5.9.3 | Apache-2.0 |
| uuid | 10.0.0 | MIT |
| vite | 5.4.21 | MIT |
| vue | 3.5.39 | MIT |
| vue-router | 4.6.4 | MIT |
| vue-tsc | 2.2.12 | MIT |

## 限制

FlagEmbedding 1.4.2 的许可依据是该版本安装包中的 `flagembedding-1.4.2.dist-info/licenses/LICENSE`，不是缺失的元数据分类器。已读取完整条款，标题为 MIT License，版权行为 `Copyright (c) 2022 staoxiao`；文件 SHA-256 为 `587a673933425dbc36ec61268d3b954051b2d3ef3c9b322ede357976055ffdd5`。版本号与同目录 METADATA 的 1.4.2 一致。核对副本仅保留在忽略的本地审查归档中，没有分发依赖包。

这项确认只适用于该依赖版本的随附许可，不扩展为模型权重、原始报告、复用项目源码或本项目整体的 MIT 授权。

复用项目源码没有在本地找到覆盖范围明确的根许可，见[来源说明](../THIRD_PARTY_NOTICES.md)。随附 Moby / ItsDangerous 材料保留各自许可。本表未在线扫描漏洞，未核验所有传递依赖的授权兼容性，不据此添加根 LICENSE。
