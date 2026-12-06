# MindMem · 记忆手账

默认角色为芙莉莲。实现依据是论文《We Are What We Remember: Mental-State-Driven Memory for Long-Term Character Dialogue》v3 的 §3.1–3.2 和附录 A。

## 网页聊天

需要 Python 3.10 或更新版本。在项目目录启动网页服务后，浏览器打开 [记忆手账](http://127.0.0.1:8765)。

```sh
python3 web_server.py
```

点右上角的「模型设置」连接一个模型。使用本机已启动的 Ollama 时，接口地址填 `http://127.0.0.1:11434/v1`，模型名填已安装的模型（例如 `qwen2.5:3b`），API Key 留空。也可以在启动时从环境变量传入同样的设置。网页里的模型设置在服务运行期间有效。

```sh
LIVO_API_BASE=http://127.0.0.1:11434/v1 LIVO_MODEL=qwen2.5:3b python3 web_server.py
```

向量索引会在后台增量更新。累计 10 轮待处理对话后自动整理状态，每批最多 20 轮，可手动整理未达阈值的对话。手账展示全部 7 类 40 个槽位，可筛选、查阅来源、版本及状态。退出网页后，只要应用服务仍在运行，整理就会继续。聊天和已整理的记忆保存在 `data/livo.sqlite3`，重新打开网页会加载同一份记录。

## 命令行演示

需要 Python 3.10 或更新版本。进入目录后运行：

```sh
python3 main.py demo
```

演示默认使用小满和预设模型输出。它会写入十轮样例对话，运行后台整理，再重新打开 SQLite。用户说“心里提不起劲”时，关键词候选里没有早先的面试对话，角色通过长期记忆的来源找到那段原文。

## 命令行聊天

在每个运行聊天或整理进程的终端里，设置文本模型的 `LIVO_API_KEY` 和 `LIVO_MODEL`。默认连接 `https://new-api.uda.cn/v1`，可以用 `LIVO_API_BASE` 改为其他兼容的 Chat Completions 接口地址。聊天和整理都会把对应的对话上下文发给配置的模型接口。

```sh
python3 main.py chat --trace
```

另开一个终端持续整理。它可以和聊天同时跑，也可以在关闭聊天后继续处理已存的对话。

```sh
python3 main.py worker
```

聊天里输入 `/memory` 查看记忆和来源编号，输入 `/exit` 退出。也可以运行以下命令手动整理一批，再查看结果。

```sh
python3 main.py consolidate
python3 main.py memory
```

默认角色档案为 `characters/frieren.json`，包含 40 个槽位及 15 个初始条目。用 `--character character.json` 可使用之前的小满，也可指定其他角色档案。SQLite 按 `--user` 和角色 ID 隔离对话与记忆，两个进程用同一个数据库和同一组标识即可共享进度。默认数据库在 `data/livo.sqlite3`，可用 `--db` 指定。

## 向量检索

嵌入使用硅基流动的 `BAAI/bge-m3`，接口为 `https://api.siliconflow.cn/v1/embeddings`。密钥从环境变量 `LIVO_EMBEDDING_API_KEY` 或项目根目录的本地 `.env` 读取。配置密钥时，后台向该接口发送已保存的对话文本以构建向量索引，在线检索时发送查询上下文。每个用户与角色的向量检索范围相互隔离，索引持久化在 SQLite。

向量检索覆盖所有已索引的历史对话，取余弦相似度 Top-20。候选不足 20 条时补充关键词召回，向量请求失败时使用关键词候选。

## 记忆运行机制

当前范围采用 MindMem 的情景记忆、向量检索与 40 槽位心智状态。关系图谱和 Memory Wiki 暂缓开发，待有明确需求时再评估。

- **情景记忆**：SQLite 保留用户和角色的原始对话、UTC 时间、回复引用的证据，按用户与角色隔离。
- **Consolidator**：读取本批 20 轮以内的对话、对应截止点的状态及近期上下文，按论文 40 个槽位提取状态，并写入来源 ID、归属依据、时间范围和 active/resolved/retracted 状态。
- **持久化心智状态**：同一 slot 和 key 的新版本追加保存，旧版可按 episode ID 截止点恢复。整理进度与状态修订一起原子提交。原有三类记忆与处理进度保留，新内核可从历史对话重新整理。
- **Mind**：按照附录 E.1 的主动回忆接口，读取当前对话、场景、交谈对象、角色设定、全部 40 个槽位与 Top-20 检索候选。目录按轮分配编号，支持文本槽和结构化条目。模型输出 `thinking` 与 `selected_slots`，结构化槽使用 `c` 选择零基条目索引。每槽最多 8 条，总预算 16 条（本地配置），允许空选择。程序将本轮目录坐标还原为持久化记忆 ID，再根据来源取证。
- **证据装配**：按所选状态的来源回查原文，合并所选向量候选，去重并在字符预算内排列，限制在当轮之前。
- **Role Agent**：消费方向、相关状态与原始证据，结合最近 10 轮对话生成自然角色回复并保存。DQA 评估使用独立事实问答提示与空生成场景，结果不会写入角色历史。

三类 LLM 使用独立配置：

| 职责 | 环境变量前缀 |
| --- | --- |
| 角色回复 | `LIVO_` |
| Mind | `LIVO_MIND_` |
| 整理 | `LIVO_CONSOLIDATOR_` |

每个前缀可配置 `MODEL`、`API_BASE`、`API_KEY`。未设置独立模型的情况下沿用回复模型及同一地址的密钥。

## 验证

```sh
python3 -m unittest discover -s tests -v
python3 main.py demo
LIVO_API_BASE=http://127.0.0.1:11434/v1 LIVO_MODEL=qwen2.5:3b python3 tests/run_benchmark.py --embedding --output data/mindmem-baseline.json
```

测试包含来源回查、隔离、版本历史、撤销、角色/化身/用户归属、统一选择预算及 DQA 写入边界。真实模型评估包含固定合成的 4 条 DQA 和 4 条 SMR 场景，记录实际回复和所选证据，答复质量需审阅。旧版基线保留原接口结果，新版 DQA 与槽位接口的评测需重新运行。

论文未公布所有槽位的 text/structured 类型映射及总选择预算。当前类型映射参见 `recall.py`，有多条独立来源的槽位采用结构化表示。离线触发阈值按本地 10 轮对话实现，论文描述为 10 条新记忆记录。当前实现限一对一会话，按用户与角色隔离，群体场景的参与者可见性协议、Mind 专门训练（SFT/GRPO）与官方 MemReal-Bench 待复现。SQLite 向量检索采用精确余弦排序，检索开销随历史量线性增长。

[MindMem 论文](https://arxiv.org/abs/2611.16223v3)
