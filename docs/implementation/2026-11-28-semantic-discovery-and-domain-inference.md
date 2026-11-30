# 数据库 / Excel → LLM 业务本体与数据域：实施与验收记录

日期：2026-11-28（Asia/Shanghai）  
基线：已完成的 P0–P4；本次为原始“自动理解数据并划分业务域”目标补齐入口和真实模型调用。  
结论：**工程链路已实现，本地工程验收通过。原生 Bedrock 路径缺少可用凭据，未做真实调用。补充 OpenAI 兼容适配器后，已在合成 MySQL 与 Excel 上用真实模型（MiniCPM5-2B）完成多次成功推断并形成候选，模型调用这一环通过；真实业务库表上的域划分质量仍未验收。查询灰度保持 0。**

## 1. 现在交付的行为

管理员从主界面侧栏“本体发现与分域”进入 `/ontology-discover`，选择已配置并授权的 MySQL 源，或选择文件源上传普通 `.xlsx`。可填写业务背景；确认目录及统计向模型发送的范围后，发起一次模型推断。

模型联合观察本轮所有表，提出业务域/子域、每张表的主域、业务概念、字段映射、关系和指标建议。服务端验证这些建议，再查询关系证据；机器结果仅写入候选作业，不创建 changeset、不发布 release、不改写已有批准知识。管理员可以调整域名称、业务定义和表的主域，选取实体并填写理由后移交现有审核台。另一位管理员独立审核，随后显式发布为参考知识。

“数据库”本期具体为 **P0 已配置的 MySQL 源**；不是任意数据库连接串、PostgreSQL / SQL Server 通用连接器。“Excel”具体为普通 `.xlsx`，不含 `.xls`、宏、公式计算、复杂合并表头解释或电子表格 SQL 查询。无需先人工编写本体 JSON，但首次接入仍须由管理员配置连接、采集白名单和模型发送授权。

```mermaid
flowchart LR
    DB[授权 MySQL 表列] --> C[目录与受限聚合统计]
    X[上传普通 XLSX] --> C
    C --> L[单次 Bedrock Claude 推断]
    L --> V[结构 / 引用 / 覆盖 / 域层级校验]
    V --> E[受控关系证据验证]
    E --> R[semantic_runs 候选区]
    R --> H[人工改域与修订 / 选择移交]
    H --> P[P1 不可变变更 / 独立审核]
    P --> K[显式发布 reference / Knowledge API]
```

本次没有将确定性 P2 编译器包装成 LLM 推断。`ontology/semantic/model.py` 每轮只发起一次真实模型调用，调用失败不会返回模拟域、默认业务含义或预设“成功”结果。自动化测试中的模型响应夹具与实际模型调用分开记录。

## 2. 对 P0–P4 的复用与兼容

| 现有能力 | 本期使用方式 |
|---|---|
| P0 可信身份、服务端 source grants | 新 API 全部要求可信管理员身份和源权限；页面不接收数据库凭据 |
| P0 SQL 执行边界 | 固定元数据和聚合探针复用只读执行、参数绑定、超时与结果限额 |
| P1 Registry v2、审核、版本与知识读取 | 扩展两个实体种类，沿用摘要审核、禁止自审、CAS 发布、回滚、隔离和授权检索 |
| P2 MySQL Collector 与 policy | 复用表列白名单、受限画像、复合键与目标唯一性验证 |
| P3 指标编译 | 保持原契约与灰度；不从机器建议生成 MetricContract；明确拒绝 Excel 绑定 |
| P4 治理与协作 | 已有治理守卫和工具权限不变；发布后的新知识可经现有 Knowledge API 读取 |

旧 `/ontology-review`、P2 discovery API、旧查询入口与模型代理继续保留。新增 `/ontology-discover` 与审核台互链，移交后携带变更 ID 打开审核台。原 `/upload` 历史占位接口不承担本次 Excel 语义上传；使用新语义 API。

SQLite 增量创建 `semantic_runs` 和 `semantic_review_links`，没有重建或删除已有 P0–P4 数据表。仍为单机本地 SQLite，不能将这套串行准入和事务语义直接理解为多副本分布式实现。

## 3. 本体与域的表达

新增：

- `DataDomain`：业务定义 `definition`、可选 `parent_id`。引用父域必须声明依赖，继承现有无环依赖校验。
- `DomainMembership`：`domain_id` 与 `target_ids`（数据集）。自动推断中每张表恰好一个主域。

复用 `DataSource / Dataset / Field / BusinessConcept / Mapping / Relation / Metric / Evidence`。Excel 使用 `DataSource.engine=excel`，数据库仍为 `mysql`。物理表列标识由服务端绑定，模型只引用采集目录内的 `name`；Excel 中文工作表名与表头保留为 label，物理名规范化为 `sheet_1 / c1` 等。

LLM 输出必须满足：

1. 所有表完整覆盖，每表恰好一个主域、至少一个概念；概念域与所属表一致。
2. 域 key / 概念 key 唯一，父域存在且无环；父域可不直接承载表。
3. 字段、关系端点和键组引用采集范围内对象；键组等长，最多 8 列。
4. 每项语义建议包含非空依据和有限的 0–1 主观置信度；不把置信度当准确率。
5. 只允许约定的 JSON 字段，拒绝模型输出 SQL、权限、可执行状态或额外控制字段。
6. 最多 16 域、64 概念、4 关系、16 指标、32 个待确认问题。

契约校验之前，服务端只做两种语义等价的归一化，其余偏差一律拒绝整轮：

- 回答整体被一个 Markdown 代码块包裹时剥去代码块。夹杂正文、多个代码块或未闭合的代码块仍按无效输出处理。
- 列引用写成该列的显示名（Excel 表头 `label`）时解析为物理名，前提是该表头在本表内唯一对应一列，且自身不是任何列的物理名。有歧义、不在目录内或解析后重复的引用仍然拒绝。解析结果原地写回候选，编译绑定的是校验过的引用；`output_sha256` 记录的仍是模型原始输出。

服务端不替模型补写依据、置信度、单位或时间口径：这些字段缺失就是拒绝。归一化只改变引用的写法，不改变任何判断。

模型给出的候选多于上限时，服务端按模型自己的顺序保留前若干项，其余确定性截断，并把被截项的简要描述写入候选文档的 `migration.model_overflow`；移交时随 `semantic_handoff` 带入变更，独立审核人能看到。截断不放宽任何上限，也不改变保留项。覆盖规则仍对保留项生效：截断后仍有表没有主域或概念，整轮拒绝。实测小参数量模型经常为 8 张表提出 6 到 7 条关系，在补充截断之前，仅“关系超过 4 条”一项就使三组各 12 次的对照里有 13 次整轮失败。

身份完全相同的重复候选只保留第一个，计入 `model_overflow.duplicates`。指标的标识包含聚合方式与列，同名但聚合方式不同的两个指标是两个不同候选。

关系和指标是可选候选，其中不符合契约的单项会被逐项丢弃并记录原因，写入 `model_overflow.invalid`：例如引用了目录之外的列、键组不等长、求和却没有列、缺少单位或时间口径。域和概念决定每张表是否被覆盖，它们不符合契约时仍整轮拒绝。严格入口 `validate_claims(value, catalog)` 不带记录器，任何一项不合格都抛错；只有工作流显式传入记录器时才逐项丢弃。候选预览页会写明被截断、被丢弃和去重的候选及其数量。

提示词版本为 `business-domain-discovery/2`，由规则加一个无关领域的格式示例组成，示例把依据和置信度排在前面。更换的原因来自对小参数量带思考模型的实测：原提示词下它照抄示例占位内容、用表头代替列名，域与指标经常缺字段。提示词里**不能写“输出前逐项自查”一类指令**，实测 6 次全部使模型陷入思考循环，直到输出预算耗尽。

没有强制模型“必须猜一个明确业务域”；提示明确允许待确认域，并保留 uncertainties。模型全部返回合法 JSON 仍不等于业务正确，跨表域边界必须经人工确认。

关系机器状态始终为 `join_type=unknown / cardinality=unknown`。MySQL 验证使用前缀样本包含性 + 目标非空键全量唯一性；Excel 验证上传文件内非空复合键、目标重复与孤儿数。只有 `sampled_pass / workbook_pass` 且人工明确选择 `many-to-one` 与 `inner / left` 才能移交关系。

指标只允许 count / sum / avg / min / max / count_distinct 的参考建议，表达式由服务端生成，**没有执行授权**。Excel 不猜主键，因此指标粒度必须人工补充。界面默认选择域、归属、概念和映射，关系与指标默认不选。

## 4. 数据发送与输入边界

### 4.1 MySQL

- 连接仅使用既有 `MYSQL_*` / source_id 绑定；不接受调用方连接串、密码或 SQL。
- 复用 `ONTOLOGY_DISCOVERY_POLICY`：每轮最多 8 张表、每表 64 列，画像样本最多 1,000 行。
- 只把目录、名称、注释和聚合统计送模型；原始业务行不送模型、不写入语义候选。
- 敏感列画像/关系沿用 P2 检查。表列名称和注释本身可能含敏感信息，因此另设源级模型发送白名单。
- 模型推断后重新采集目录并比对 fingerprint；移交、HTTP 批准及发布前重新验证源绑定、策略和目录。
- 每次最多 32 条 SQL，采集预算上限 60 秒，单探针不超过 5 秒。目标键唯一性是扫描而非抽样，仍需合理安排只读源和运行窗口。

### 4.2 Excel

仅接受 Base64 编码的普通 `.xlsx`，限制：

| 项目 | 限额或行为 |
|---|---|
| 压缩文件 | 2 MiB |
| 解压规模 | 16 MiB、最多 1,000 个归档项 |
| 工作表 | 1–8 个；拒绝隐藏工作表 |
| 单表 | 最多 2,000 行数据、64 列 |
| 工作簿解析 | 最多 100,000 个单元格 |
| 表头 | 第 1–20 行之一；非空且唯一文本列名 |
| 公式 / 宏 / 外部工作簿链接 | 拒绝；公式应先转换为值 |
| XML 声明 | 拒绝 DTD、ENTITY 与不支持的编码形式 |
| 原始单元格 | 只在本次服务端请求内存中用于类型/计数/关系验证 |

不保存上传二进制、文件名或原始业务行。持久化文件 SHA-256、目录、统计、候选与证据。Excel 数据源的逻辑库名包含文件哈希，因此新文件内容形成新快照，不暗中覆盖以前批准的文件知识；同一文件重复推断可能提出不同语义，仍必须人工选择。

Flask 与 Next JSON API 保持 8 MiB 请求上限，后端镜像使用基础镜像原生 `NGINX_MAX_UPLOAD=8m` 生成唯一的 `client_max_body_size 8m`，使 2 MiB XLSX 的 Base64 请求能穿过网关。若外围另有负载均衡或网关，还需配置相容的请求大小与超时。

### 4.3 模型适配器

`ONTOLOGY_SEMANTIC_PROVIDER` 选择供应方。两种供应方共用同一套提示词、输出上限、响应解析和证据字段。

- `bedrock`（默认）：原生 **Bedrock Claude Messages**，复用已有 `server.aws.get(..., force_llm=True)`。模型 ID 使用 `ONTOLOGY_SEMANTIC_MODEL_ID`，为空则回退 `MODEL_ID`。使用服务端 IAM/标准 AWS 凭据链，或项目已有有效 ACCESS_KEY/SECRET_ACCESS_KEY 配置；不读取用户上传的凭据。SDK 连接超时 5 秒、读取超时 30 秒、重试为 0。
- `openai_compatible`：向 `ONTOLOGY_SEMANTIC_BASE_URL` 下的 `/chat/completions` 发起一次 `POST`，Bearer 密钥来自 `ONTOLOGY_SEMANTIC_API_KEY`。模型必须在 `ONTOLOGY_SEMANTIC_MODEL_ID` 中显式指定，不回退到 Bedrock 的 `MODEL_ID`。接口地址除回环地址外必须是 HTTPS，不接受内嵌凭据、查询串或片段；请求不跟随重定向，密钥只出现在请求头。连接超时 5 秒，读取超时等于本次请求的剩余预算。请求遵循进程环境的 `HTTPS_PROXY` / `NO_PROXY`。

两种供应方每轮都只有一个模型调用，无工具调用、自动重试、SQL 生成执行或模拟结果兜底。输入最多 96 KiB，输出最多 256 KiB / 8,192 tokens。输出必须完整结束且是单个 JSON（允许外包一层代码块）；截断、工具调用块、只出现在思考通道里的内容、非 JSON 和非有限数值均失败。

OpenAI 兼容请求故意是普通聊天补全，不带 `response_format`，也不带工具。实测带思考通道的模型在 JSON 模式下会把结果写进思考通道，正文为空。

失败按三类返回净化错误码，不含上游正文：`SEMANTIC_MODEL_CONFIGURATION`（配置缺失或非法，或接口以 401/403 拒绝密钥）、`SEMANTIC_MODEL_UNAVAILABLE`（连接失败、超时或其他非 2xx 状态）、`SEMANTIC_MODEL_FAILED`（输出不可用）。输出没有正常结束而是达到长度上限时单独返回 `SEMANTIC_MODEL_TRUNCATED`：这是可以重试的情况，其余输出问题重试通常无效。

`ONTOLOGY_SEMANTIC_TEMPERATURE` 控制采样温度，默认 0，须为 0 到 1 之间的数值，并记入候选证据与幂等绑定。温度保留为可配置项的原因是带思考通道的模型：贪心解码容易让它们在推理阶段陷入重复循环，把输出预算耗尽后以空正文结束。

候选记录供应方、模型 ID、提示词版本、温度、输入/输出 SHA-256、token 用量（供应方提供时）、调用次数和耗时；OpenAI 兼容路径另记录接口实际返回的模型标识 `served_model` 和 `reasoning_tokens`。思考通道的文本既不解析也不保存。置信度明确标记 `model_self_assessment`。表名、注释、表头和业务背景均按不可信输入处理，系统提示不能赋予其工具和权限；最终安全性由服务端闭合校验和审核边界保证。

现有 `LLM_PROXY_SERVER` 的历史文本流协议本期**不作为语义适配器协议**，不向未核验接口发送结构化目录。原有代理查询功能不受影响。该代理若要承担语义推断，应按 `openai_compatible` 的边界单独验收，不能把仅配置代理 URL 视为本期模型调用已就绪。

## 5. 审核、幂等和故障处理

- 幂等键绑定 namespace、actor、source、输入类别、文件哈希、业务背景、表头行、采集 policy、物理绑定、模型供应方和模型 ID。网络回放读取原作业，不再调用模型。换输入复用键报冲突。
- 全仓库最多一个运行中的语义推断；运行租约 90 秒，过期 running 置为 failed，不自动重复收费。当前同步 HTTP 工作流，没有新增后台队列。
- 候选可移交有效期 24 小时。最多 1,000 个作业、128 MiB 候选存储，单产物最多 6 MiB；达到限额拒绝新作业。
- 历史记录到期不会自动删除，部署方须按保留策略一致性备份并受控归档；本期没有开放绕过审核的清库接口。
- 失败状态只保留净化错误码，不保存 SDK 错误正文、凭据或不合格模型原文。失败、超时、损坏、过期作业不可移交。
- 带思考通道的模型可能把输出预算全部用于推理，以长度上限结束而正文为空，表现为 `SEMANTIC_MODEL_FAILED`、没有候选。适配器不自动重试；管理员先刷新作业核对状态，确认失败后再用新键重试。
- 页面“刷新作业”用于核对网络中断后的状态；同输入重试保留幂等键。“新建同范围推断”明确开启新一轮，随后再点击开始；浏览器刷新后也应先查看历史作业。
- 人工只能修改业务可编辑字段，不能通过修订改变物理源、表列、证据或机器 availability。关系端点不能脱离已验证证据。
- 人工移交补齐依赖并合并当前 active；未经显式选中的已有批准依赖保留原定义。发布采用原 CAS，活动版本改变要求重新审阅。移交记录 `semantic_handoff` 带有 `model_overflow`，独立审核人能看到模型还被截掉或丢弃了什么。
- 变更记录关联候选摘要及有效期，批准/发布时再次校验；作者不能审核自己，审核后仍须显式发布。
- 机器候选原文保留 `candidate`，人工移交形成的变更才是 `reference`；查询灰度不因发布参考知识而开启。

## 6. 配置与操作手册

先配置已有 Cognito 管理组和源 grants；文件源是逻辑授权 ID，无需配置 MySQL 密码。下例使用已有 MySQL source `demo` 和独立文件源 `excel-governance`，应合并到现有权限配置，不可覆盖已有用户授权：

```dotenv
AUTH_ADMIN_GROUPS=ontology-admins
AUTH_SOURCE_GRANTS={"group:ontology-admins":["demo","excel-governance"],"group:analysts":["demo"]}

ONTOLOGY_SEMANTIC_ENABLED=true
ONTOLOGY_SEMANTIC_SOURCES=["demo","excel-governance"]
ONTOLOGY_SEMANTIC_EXCEL_SOURCES=["excel-governance"]
# bedrock（默认）或 openai_compatible。
ONTOLOGY_SEMANTIC_PROVIDER=bedrock
# 使用本环境确实有权限、支持 Claude Messages 的模型 ID，不复制过时示例模型。
ONTOLOGY_SEMANTIC_MODEL_ID=<configured-supported-model-id>
DEFAULT_REGION=<configured-region>
# 仅 openai_compatible 需要：模型 ID 必须显式配置，接口除回环地址外必须是 HTTPS，值不加引号。
# ONTOLOGY_SEMANTIC_BASE_URL=https://<openai-compatible-host>/v1
# ONTOLOGY_SEMANTIC_API_KEY=<injected-secret>
# 可选，默认 0。带思考通道的模型可适当调高，实测值见 8.4。
# ONTOLOGY_SEMANTIC_TEMPERATURE=0

ONTOLOGY_DISCOVERY_ENABLED=true
ONTOLOGY_DISCOVERY_POLICY={"demo":{"tables":{"orders":{"columns":["id","customer_id","amount"],"profile_columns":["id","amount"],"sensitive_columns":[]},"customers":{"columns":["id","name"],"profile_columns":["id"],"sensitive_columns":["name"]}},"sample_rows":200,"relations":[]}}

ONTOLOGY_QUERY_SOURCES=[]
ONTOLOGY_PLANNER_SOURCES=[]
ONTOLOGY_PLANNER_ROLLOUT_PERCENT=0
```

`.env_template` 中新增语义功能默认关闭、发送源和文件源均为空，P3 比例依然为 0。本次没有修改本机 `.env`、任何线上配置或已有 release。

仅使用 Excel 时，配置文件源和授权即可，P2 采集可保持关闭；无需为文件伪造 MySQL 连接。运行身份应通过既有安全配置提供，优先使用工作负载 IAM 或标准 AWS 凭据链；未使用旧式 ACCESS_KEY/SECRET_ACCESS_KEY 时应避免保留可误覆盖标准凭据的占位值。

使用 `openai_compatible` 不需要 AWS 运行身份：接口地址与密钥注入服务进程环境即可，密钥不进入请求体、日志或候选。接口主机经环境代理不可达时，为服务进程设置 `NO_PROXY`。本机验证时该接口经本地代理 TLS 握手失败，直连正常。

操作顺序：

1. 打开 `/ontology-discover`，确认登录为具有该源 grant 的管理员。
2. 选择 MySQL 源（页面列明本轮表）或 Excel 源并上传整理好的 `.xlsx`；选择表头行。
3. 按需填写业务背景并确认元数据发送范围，点击“开始 LLM 推断”。
4. 核对每个域的定义、主观置信度、依据和待确认问题；必要时调整表的主域。
5. 选择需要保留的实体。概念等高级修订支持实体 ID → 字段 JSON；修改 attributes 须提供该类型完整对象。
6. 填写人工理由并移交。打开独立审核；由另一位管理员审核，核对摘要与差异后显式发布。
7. 使用已有 Knowledge API 检索批准后的名称/描述并读取定义、域归属和映射。需要执行指标时，另外建立并审核 P3 MetricContract；本次不自动授权执行。

Excel 上传本身不赋予自动查询工作簿数据的能力；后续若需分析原始 Excel，需要单独建设受控存储和执行引擎，不能将 Excel 源伪装成 MySQL。

## 7. API

所有管理 API 通过现有 `/api/ontology/...` 代理，代理再次验证管理员；Flask 接口仍独立验证身份与权限。

| 方法 | Flask 路径 | 用途 |
|---|---|---|
| GET | `/v1/ontology/semantic/config` | 当前用户可用的发送源、输入类别、供应方和模型 ID |
| GET / POST | `/v1/ontology/semantic/runs` | 授权范围内作业列表 / 发起推断 |
| GET | `/v1/ontology/semantic/runs/{id}` | 读取候选、目录、证据和模型记录 |
| POST | `/v1/ontology/semantic/runs/{id}/prepare-review` | 摘要绑定的人工修订及移交 |

MySQL 请求：

```json
{"source_id":"demo","input_kind":"mysql","idempotency_key":"domain-study-001","business_context":"零售订单及客户档案"}
```

Excel 请求将 `source_id` 换为文件源、`input_kind` 为 `excel`，增加 `workbook_base64` 与 `header_row`。请求不能添加 SQL、连接串、密码、actor、批准状态或执行契约。作业 HTTP 成功返回仍需检查 `state`；`failed` 不表示有可用候选。

移交必填：`expected_digest`、`entity_ids`、`edits`、`assignments`、`expected_active`、`expected_generation`、`reason`。`assignments` 格式为 `{membership_entity_id: domain_entity_id}`。所有后续批准、发布、回滚、隔离使用原 P1 API，没有新增自动批准入口。

## 8. 验收证据与真实边界

### 8.1 本地工程验收

- Python **286 项**通过，0 失败、0 错误、0 跳过；P0–P4 历史测试包含在内，新增 28 项。
- 前端 **51 项**通过，包含原审核台及新发现界面和代理；新增 9 项。合计 **337 项不同测试**。
- TypeScript 类型检查、`git diff --check` 通过。
- 不含 `.env* / var / .git` 的隔离副本 Next.js 生产构建通过，包含 `/ontology-discover`。保留原工程已有 Hooks/Browserslist 等告警，不将其当成本期新增失败。
- 后端 Docker 镜像构建并启动通过：health 200、无身份语义读取 401、3 MiB 请求通过 Nginx 后由身份网关返回 401、超 8 MiB 返回 413。基底镜像已自带上传指令生成器，最终使用 `NGINX_MAX_UPLOAD=8m`，避免重复指令导致启动失败。首次导出因磁盘不足失败，复用既有依赖层后完成；未清理其他项目资源。
- BrowserOS neo 检查真实 React 组件的合成页面夹具：1440px 桌面、390px 移动端；域修改、归属调整、人工移交与审核链接正常。移动端内容宽度与视口均为 390px，无横向溢出。此项不宣称已完成真实 Cognito 浏览器登录或云模型体验验收。

前端、页面与生产镜像检查：[`2026-11-28-semantic-delivery-checks.json`](../evaluation/2026-11-28-semantic-delivery-checks.json)。镜像检查为额外交付检查，不重复计入 337 项测试。

后端报告：[`2026-11-28-semantic-local-acceptance.json`](../evaluation/2026-11-28-semantic-local-acceptance.json)。报告含源文件 SHA-256，使用真实本地 MySQL、真实 HTTP/RS256 验证和真实 boto3 到本地模型响应夹具的请求。

**补充 OpenAI 兼容适配器之后重新验收（同日稍后），首轮记录原样保留：**

- Python **304 项**通过，0 失败、0 错误、0 跳过，比首轮多 18 项：OpenAI 兼容回环传输 9 项、代码块容错 1 项、合成夹具 4 项、截断/去重/逐项丢弃 4 项。报告：[`2026-11-28-semantic-local-acceptance-v2.json`](../evaluation/2026-11-28-semantic-local-acceptance-v2.json)。
- 前端 **52 项**通过，新增 1 项（界面写明供应方以及被截掉、被丢弃的候选）。TypeScript 类型检查与 `git diff --check` 通过。合计 **356 项不同测试**。
- 不含 `.env*` 的隔离副本 Next.js 生产构建再次通过，包含 `/ontology-discover`。
- 没有重做的项：后端 Docker 镜像构建与启动、浏览器检查。本次没有改动镜像定义和依赖锁，适配器新增用到的 `requests` 早已是后端依赖，界面只多了几处说明文字。这两项仍只有首轮的记录。

重点反例覆盖：

- Excel 原始姓名单元格不进入模型请求及持久候选；公式、隐藏表、重复列头、规模超限、DTD/宏/外部链接拒绝。
- 无登录、伪造/过期类型凭证、非管理员、越源读取在模型调用前阻断（凭证完整矩阵含历史 P0 测试）。
- 模型杜撰表列、漏表、重复归属、域层级环、非法置信度、额外 SQL/权限字段、截断和非 JSON 无可审核候选。
- Excel 键类型不匹配、重复目标、孤儿关系不能批准；MySQL 实测 12 条目录/画像/关系 SQL，发现 1 条孤儿记录，关系标记 sampled_fail。
- 候选隔离、原批准实体保留、修改主域、幂等重放与跨源冲突、租约过期、证据损坏/过期/撤权、禁止自审和独立发布。
- MySQL 移交后目录漂移阻断批准；Excel 即使绑定同名 MySQL 源，也在数据库探针之前被 P3 拒绝。

### 8.2 真实模型调用：原生 Bedrock 当前未通过

本机实际尝试了原生 Bedrock 调用，输入仅为合成零售工作簿的目录和统计。现有安全配置无法提供 AWS 身份，诊断为 **`NoCredentialsError`**，没有成功的模型输出，没有建立候选或发布。本期将缺少凭据转为明确的 `SEMANTIC_MODEL_CONFIGURATION`；最初尝试报告保留当时的通用失败码及后续诊断，不篡改为成功。

实际尝试记录：[`2026-11-28-semantic-real-model.json`](../evaluation/2026-11-28-semantic-real-model.json)。已请求通过既有安全配置补充可用身份/模型；不在聊天中收集密钥。

因此不能据本地夹具报告认定“真实模型分域正确率达标”或“业务端到端验收完成”。补充配置后，应先运行下面的独立 smoke，再使用业务负责人审阅的真实域划分、概念和关系样本评估遗漏、错误归域、错误关系和人工修改量。原 E1 对照、真实业务放量门槛继续未验收，灰度保持 0。

### 8.4 真实模型调用：OpenAI 兼容端点通过模型调用这一环

用 `openai_compatible` 供应方连接一个 OpenAI 兼容接口，模型为 MiniCPM5-2B（接口实际返回 `MiniCPM5-2B-0822`），是带思考通道的小参数量模型。输入是 `tests/semantic_fixtures.py` 的合成数据：8 张零售表、5 个参照业务域、7 条参照关系，并故意放入一条指向不存在客户的订单。温度取默认的 0，每种输入独立发起推断，共 30 次。逐次记录见 [`2026-11-28-semantic-real-model-minicpm.json`](../evaluation/2026-11-28-semantic-real-model-minicpm.json)。

| 输入 | 完成 | 完成者中与参照分组一致 | 平均成对精确率 / 召回率 | 平均耗时 |
|---|---|---|---|---|
| Excel，无业务背景 | 11 / 12 | 6 / 11 | 0.84 / 0.85 | 28 秒 |
| Excel，有业务背景 | 5 / 6 | 5 / 5 | 1.00 / 1.00 | 21 秒 |
| MySQL，无业务背景 | 7 / 8 | 1 / 7 | 1.00 / 0.43 | 25 秒 |
| MySQL，有业务背景 | 3 / 4 | 3 / 3 | 1.00 / 1.00 | 26 秒 |

怎么读这张表：

- **模型调用这一环通过。** 26 次形成候选，全部是 `candidate`，没有 changeset、release 或发布。4 次失败都是模型把一张表划进两个域，或漏掉一张表的概念，属于覆盖违规，服务端按设计整轮拒绝。
- **与参照不一致不等于错。** 成对精确率衡量有没有把不该合并的表合并，召回率衡量有没有把该合并的表拆开。MySQL 无背景的 7 次里有 6 次是把库存与仓库、采购与供应商各自拆开的 7 域划分，精确率 1.0，是更细的划分。把客户档案并进销售域的粗划分出现在 Excel 无背景里，11 次中 3 次。
- **业务背景作用很大。** 给出业务域提示后，完成的 8 次全部与参照分组一致，耗时也更短。实际使用时应引导管理员填写业务背景。
- **关系由证据裁决。** 30 次共提出 96 条关系，85 条与参照一致，11 条方向反或配错列。11 条错误关系全部被数据证据拦下，没有一条通过；那条指向不存在客户的订单关系每次都被判为失败。通过证据的 65 条都是与参照一致的关系。
- **截断起了作用。** 9 次运行提出的关系超过 4 条，共截掉 20 条并记录。在补充截断和逐项丢弃之前，同样输入下 Excel 的完成率是 24/46，22 次失败里有 10 次是因为关系超过 4 条。

它与 8.2 合起来才是完整的结论：原生 Bedrock 路径没有可用凭据，未做真实调用；OpenAI 兼容路径的模型调用、契约校验和证据验证已在合成数据上用真实模型跑通。**真实业务库表上的域划分是否正确仍未验收。** 合成数据的表名和表头含义一目了然，真实库表往往不是。

补充观察，证据见 [`2026-11-28-semantic-temperature-comparison.json`](../evaluation/2026-11-28-semantic-temperature-comparison.json)：

- 温度 0.6 没有表现出优势。最终代码下，Excel 无背景完成 9/12，温度 0 是 11/12；完成者中只有 1 次与参照一致，温度 0 是 6 次，划分更粗也更不稳定。默认值保持 0。
- 思考循环（输出预算耗尽、正文为空）在当天全部 123 次运行中出现 11 次：温度 0 为 9/87，温度 0.3 为 0/12，温度 0.6 为 2/24。它随批次大幅波动，同一配置出现过 12 次里 7 次，也出现过 30 次里 0 次。样本不足以判定它与温度的关系；`ONTOLOGY_SEMANTIC_TEMPERATURE` 留给其他带思考通道的模型。
- 上游接口对相同请求不是确定性的。同一输入的结果会落在几种不同的划分上，不同时段的主要失败模式也不同，单次成功不能当作稳定性的证据。

### 8.3 复现命令

```bash
# 全量本地工程验收：不得加载业务 .env，不得指向业务库。
docker run -d --name bi-semantic-test --publish 127.0.0.1::3306 \
  --env MYSQL_ROOT_PASSWORD=disposable-fixture-only mysql:8.0
docker port bi-semantic-test 3306
# 等待新容器就绪；<port> 取本次容器端口。以一次 TCP 查询成功为准，mysqladmin ping 在初始化阶段就会响应。
P0_MYSQL_TEST_PORT=<port> P0_MYSQL_TEST_ALLOW_CREATE=1 \
  P0_MYSQL_TEST_PASSWORD=disposable-fixture-only \
  .venv/bin/python scripts/evaluate_semantic.py --output /tmp/semantic-local.json
npx vitest run tests/web
npx tsc --noEmit --incremental false
# 在排除 .env* / var / .git 的临时副本中构建：
NEXT_TELEMETRY_DISABLED=1 npm run build
docker build -f DockerfileServer -t bi-semantic-server .
docker rm -f bi-semantic-test

# 独立真实模型 smoke：会尝试一次真实模型调用，使用临时 registry 和合成数据。
# 只从指定文件提取模型/AWS 配置，不加载数据库、Cognito、S3 或旧模型代理配置。
.venv/bin/python scripts/smoke_semantic_model.py --env-file .env \
  --output /tmp/semantic-real-model.json

# 真实模型多样本评估：对合成的 8 表 Excel 与一次性 MySQL 重复推断，逐次记录状态、拒绝规则、域划分一致性、关系与证据。
# 模型配置只从进程环境读取（ONTOLOGY_SEMANTIC_*），MySQL 模式复用上面的一次性实例；产生真实模型调用费用。
P0_MYSQL_TEST_PORT=<port> P0_MYSQL_TEST_ALLOW_CREATE=1 P0_MYSQL_TEST_PASSWORD=disposable-fixture-only \
  .venv/bin/python scripts/evaluate_semantic_model.py --compact --output /tmp/semantic-real-model-evaluation.json \
  --excel-runs 12 --excel-context-runs 6 --mysql-runs 8 --mysql-context-runs 4
```

smoke 不发布、不改在线灰度、不读取业务数据库。真实模型返回不合格结果也会失败，不能通过更换成本地响应夹具“完成”此项验收。

## 9. 部署、恢复与回退

部署前对 SQLite 使用一致性 backup API 备份，并保存当前 release/generation。前后端同时更新，镜像确认包含 `ontology/semantic`、新 Flask blueprint 和新页面；不能仅替换前端。启用语义发现与开启查询灰度是两个独立决策。

语义推断是同步请求，实测一次真实模型调用约 20–55 秒。部署链路上每个网关或代理的读取超时都应不小于 `QUERY_DEADLINE_SECONDS`（默认 60 秒）。否则界面会先于后端收到超时，而后端作业照常完成并计入候选；此时用“刷新作业”核对状态。同一输入再次点击开始会复用幂等键并读回原作业，不会重复调用模型。

需要停用模型推断时设置 `ONTOLOGY_SEMANTIC_ENABLED=false`，不改变灰度 0。仅停用开关仍允许在有效期内审阅现有候选；如需撤销某源的候选移交/发布，移除该源的 semantic 发送授权。已发布参考知识的撤销沿用 P1 隔离/版本流程；关闭推断不会暗中删除批准知识。

故障恢复先刷新作业、核对状态和幂等键。running 租约超时后转 failed；只有明确开始新一轮才使用新键。Schema/授权发生变化或证据过期，重新推断并重新人工审阅；不得改数据库中的摘要和过期时间绕过门槛。

旧二进制不认识新增 DataDomain/DomainMembership/Excel 实体。若已经发布含新类型的 release，二进制回退必须先停查询灰度，使用经验证的旧兼容 release 与一致性备份恢复，不可把应用回退等同于任意版本可读。源数据库和上传文件不会由本体版本回滚恢复。

## 10. 仍需验收或后续建设的内容

1. 原生 Bedrock 的可用运行身份和一次真实成功调用。OpenAI 兼容路径已在合成数据上完成真实调用（见 8.4）；两条路径都还需要在业务负责人审阅的真实库表样本上评估域划分质量，合成数据上的结果不能替代。
2. 业务规模目录的分批推断、跨批域归并、跨源实体对齐和同义词人工消歧。
3. Excel 公式/复杂表头、更多数据库连接器，以及文件数据的受控查询执行。
4. 企业模型代理的明确结构化协议、长任务异步队列、成本配额和多副本一致性。
5. 候选保留/归档操作台、领域专用审批责任人和模型版本质量基线。
6. 关系上限 4 条是否放宽。8 表测试数据里模型提出的 6 到 7 条关系基本正确，单次运行的 SQL 预算允许到 8 条；目前超出 4 条的部分被截断并记录，审核人看得到但没有途径取回。
7. 域与概念的容错边界。目前不合契约的关系和指标逐项丢弃，域和概念仍整轮拒绝。带思考通道的小模型偶尔把一张表划进两个域或漏掉一张表的概念，这类失败在最终评估里是 4/30。

以上不影响本期候选发现与人工审核工程链路的本地结果，但不能用现有合成测试代替其验收。
