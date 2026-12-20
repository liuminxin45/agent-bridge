# Easel 交付记录

Agent Bridge 通过 `bridge.evidence.lookup(workspace, run_id)` 读取这台设备上 Easel 已落盘的结果。调用方应从目标节点的会话元数据取得工作区，不能把客户端提供的任意路径当作会话归属。查询不启动 Easel，不运行构建，不请求外部网页，不上传游戏，也不新建采集任务。

## 信任范围

默认运行根目录为 `D:\Services\EaselWorkbench`。其他安装位置可以在启动 Bridge 的主机环境设置 `AGENT_BRIDGE_EASEL_ROOT`。解析游戏源码根时，先读取主机环境的 `EASEL_GAMES_SOURCE_ROOT`，再使用运行目录中 `data/games/settings.json` 的 `sourceRoot`。只接受本机绝对路径。

游戏项目归属取自源码根的 `projects.json`。工作区必须与登记的工程目录完全一致，或是已配置的游戏源码根。前者只查询本项目，后者可查询清单内所有项目。缺少清单、重复标识、重复路径、目录越界、符号链接或缺少可信字段均返回未连接。不会凭目录名猜测项目，也不会读取工作区自行提供的数据库。

## 查询与输出

| run_id | 数据来源 | 结果 |
| --- | --- | --- |
| 32 位小写十六进制 ID | `data/games/runs.sqlite` 的 `game_runs` | 按工作区和指定 ID 精确查找终态记录，未命中时不退到最新一次 |
| 空字符串 | 同上 | 按更新时间及 ID 取最近一次终态，跳过排队中和运行中 |
| `radar` | `data/desk.sqlite` 的 `collection_slots`、`collection_tasks`、`collection_run_tasks` 和 `collection_runs` | 返回游戏赛事最近一次已结束的定时采集。按任务验证时段归属，重复时段不累加计数，不混入手动采集 |

返回值包含 `connected`、`kind`、`runId`、`projectId`、`updatedAt`、`status`、`version`、`playUrl` 和 `summary`。时间保留 Easel 的时区。消费方按目标节点、`kind` 和原始 `runId` 去重。若无法验证来源或当前没有可用记录，`connected` 为假，`status` 为 `disconnected`，摘要为“未连接”。

- 游戏返回 `kind=game` 和 `action`。状态包括 `completed`、`failed`、`interrupted`。版本为源码 SHA-256 摘要的前 12 位，完整摘要见 `sourceDigest`。若在快照前失败，版本留空。失败摘要只包含动作与可识别的超时或退出码，不输出日志、配置和绝对路径。
- 仅成功的网页构建且具备 `web-zip` 记录、匹配运行 ID 的试玩路径和非空 `play/index.html` 时提供 `/api/games/runs/{id}/play/`。调用方须经对应 Easel 受信挂载打开。路径可验证本机产物存在，不能证明远程网络可达或已经上传 TapTap Maker。
- 赛事返回 `kind=radar`，含新增、更新和重复条数。状态包括 `completed`、`partial`、`failed`。这是游戏工坊共享的采集记录，项目与试玩字段为空。机会库 `data/games/opportunities.sqlite3` 的 `source_runs` 只记录各来源最近尝试，不含原始批次 ID，不能代替定时采集回执。

## 验证

运行 `python -m unittest discover -s tests -p test_evidence.py -v`。测试只使用临时目录，覆盖工作区隔离、指定 ID、无效路径、终态筛选、试玩缺失、失败摘要、活动 WAL、缺失数据库及赛事时段去重。
