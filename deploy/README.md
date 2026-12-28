# 2 核 2 GB 生产部署

生产环境使用独立的 `compose.prod.yml`，默认项目名为 `patentcompass-prod`。API、Worker 和迁移命令使用同一个后端镜像，保留 Agent、MCP、中文字体、图表渲染及旧 Word 文档转换能力。前端使用 Next.js standalone 运行产物。生产运行不挂载应用源码，数据库、Redis 及业务文件分别保存在命名卷中。

## 构建和启动

在有充足构建资源的机器上，从仓库根目录构建镜像。

```sh
docker build -f deploy/worker.Dockerfile -t patentcompass-backend:prod .
docker build -f deploy/web.Dockerfile -t patentcompass-web:prod web
```

若构建环境为 Docker Hub 配置的镜像站无法提供固定基础镜像，可对后端构建指定 `--build-arg BASE_REGISTRY=registry-1.docker.io/library`，保持基础镜像摘要一致并直连官方仓库。

正式发布使用与源码提交对应的固定镜像标签，通过镜像仓库或 `docker save` / `docker load` 提供给目标服务器，并在配置文件中设置 `PATENTCOMPASS_BACKEND_IMAGE` 和 `PATENTCOMPASS_WEB_IMAGE`。目标服务器无需执行应用构建。

复制 `deploy/prod.env.example` 为 `deploy/prod.env`。为 `POSTGRES_PASSWORD` 设置随机的 URL 安全密码，例如 `openssl rand -hex 24` 的输出。模型能力默认关闭，按需配置真实模型服务及密钥。自定义环境文件路径时，同时设置 `PATENTCOMPASS_ENV_FILE`，使服务运行时读取同一文件。按下文先建立专用 cgroup 并填写 `PATENTCOMPASS_CGROUP_PARENT`，之后启动服务。

```sh
docker compose --env-file deploy/prod.env -f deploy/compose.prod.yml config --quiet
docker compose --env-file deploy/prod.env -f deploy/compose.prod.yml up -d --no-build --wait
docker compose --env-file deploy/prod.env -f deploy/compose.prod.yml ps -a
```

默认监听 `127.0.0.1:8080`。API、MCP、上传、下载和 SSE 经同一反向代理转发，健康检查位于 `http://127.0.0.1:8080/health/ready`。数据库和 Redis 仅通过 Compose 内网访问。当前应用使用固定开发所有者，在需要远程使用时应通过私有网络或已配置身份验证和 HTTPS 的外层代理访问。

升级前停止提交新任务，等待当前运行的任务结束，并备份数据库及业务文件。停止该生产项目的 `proxy web api worker` 后，切换镜像并重新执行 `up -d --no-build --wait`，迁移服务成功退出后 API 和 Worker 才启动。保留原镜像及与迁移一致的备份以支持回滚。

## 资源配置

| 服务 | 内存硬限制 | CPU 上限 |
| --- | ---: | ---: |
| PostgreSQL | 450 MiB | 2.00 |
| Redis | 100 MiB | 0.25 |
| FastAPI | 350 MiB | 1.00 |
| Celery Worker 及其子进程 | 750 MiB | 1.25 |
| Next.js | 200 MiB | 0.75 |
| Nginx | 24 MiB | 0.25 |

常态运行容器各自的内存硬限制合计 1,874 MiB，迁移服务单独限制为 220 MiB。配置要求指定共同的父 cgroup，以约束它们的聚合占用。实际内存为 2 GiB 的主机须为操作系统及 Docker 预留 300 MiB，应用父组上限为 1,748 MiB 和 2 个 CPU；实际 MemTotal 更小时按实际值保留宿主余量，并重新验收。所有服务禁止容器级 swap，并设置日志轮转。

PostgreSQL 采用较小统计采样目标和单 autovacuum worker，降低包含向量的大表维护时的内存峰值。后台任务保留一个 prefork 子进程及有界派发，语义任务内部并行度亦受限制。

### 配置生产聚合资源限制

先在 Linux 服务器核对 cgroup v2、Docker 驱动和实际内存预算。

```sh
docker info --format '{{.CgroupVersion}} {{.CgroupDriver}}'
budget_mib=$(awk '/^MemTotal:/ {m=int($2/1024)-300; if(m>1748)m=1748; print m}' /proc/meminfo)
```

`cgroupfs` 驱动可新建专用父组。以下操作仅在首次创建该项目独立父组时执行。

```sh
group=/sys/fs/cgroup/patentcompass-prod
sudo mkdir "$group" || exit 1
printf '+cpu +memory +pids\n' | sudo tee "$group/cgroup.subtree_control"
printf '200000 100000\n' | sudo tee "$group/cpu.max"
printf '%s\n' "$((budget_mib * 1024 * 1024))" | sudo tee "$group/memory.max"
printf '0\n' | sudo tee "$group/memory.swap.max"
```

在 `prod.env` 设置 `PATENTCOMPASS_CGROUP_PARENT=/patentcompass-prod`。cgroupfs 父组配置需随宿主机启动恢复，在自动启动容器前确认限额已经生效。

`systemd` 驱动使用专用 slice 名称作为父组。创建并启动 `patentcompass.slice`，例如 `/etc/systemd/system/patentcompass.slice` 使用以下资源配置，其中 `MemoryMax` 按上面算出的预算填写。

```ini
[Unit]
Description=PatentCompass resource budget

[Slice]
CPUQuota=200%
MemoryMax=1748M
MemorySwapMax=0
```

```sh
sudo systemctl daemon-reload
sudo systemctl start patentcompass.slice
```

在 `prod.env` 设置 `PATENTCOMPASS_CGROUP_PARENT=patentcompass.slice`。两种驱动的父组命名及 slice 资源设置可参阅 [Docker cgroup parent 配置](https://docs.docker.com/reference/cli/dockerd/) 与 [systemd 资源控制](https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html)。

部署后核对每个运行容器的 `HostConfig.CgroupParent`，直接读取该父组内的 `memory.max`、`memory.swap.max` 和 `cpu.max`，并安排目标机器的实际资源验收。

## 受限环境验证

在 cgroup v2、`cgroupfs` Docker 驱动的大资源机器上，可以另建专用父组模拟 2 核主机为应用保留的预算。以下命令仅针对新测试组，要求当前用户有权限创建 cgroup，且该目录此前不存在。

```sh
group=/sys/fs/cgroup/patentcompass-2c2g-test
sudo mkdir "$group" || exit 1
printf '+cpu +memory +pids\n' | sudo tee "$group/cgroup.subtree_control"
printf '200000 100000\n' | sudo tee "$group/cpu.max"
printf '1832910848\n' | sudo tee "$group/memory.max"
printf '0\n' | sudo tee "$group/memory.swap.max"
```

测试环境使用专用项目名、非生产端口及独立配置文件。设置 `PATENTCOMPASS_CGROUP_PARENT=/patentcompass-2c2g-test`，再运行 `docker compose -p patentcompass-2c2g-test ...`，并核对容器的 `HostConfig.CgroupParent`。此时父组最多可使用 2 个 CPU 和 1,748 MiB 内存，额外预留 300 MiB 作为宿主机及 Docker 的预算。

采集父组的资源使用量及累计 OOM、节流计数，持续时间由最后一个参数指定，`0` 表示持续采样。

```sh
sudo sh deploy/observe-cgroup.sh "$group" 1 3600 > cgroup-monitor.csv
```

`memory_current_bytes` 包含文件页缓存，可结合 `inactive_file_bytes` 判断可回收缓存。累计事件和 CPU 时间使用各阶段起止样本的差值。受限父组不能实测真实服务器上的宿主机内存消耗及 MemAvailable，正式验收仍需在目标服务器上检查全机资源及功能完整性。

## 独立故障恢复验收

在独立测试项目中，先生成和保存当前目标 API 的端到端验收结果。

```sh
uv run --project api --frozen python scripts/smoke-test.py \
  --base-url http://127.0.0.1:18080 --output-root /path/to/isolated-acceptance
```

确认没有其他测试任务运行后，将该命令输出的 `result.json` 路径传给故障验收脚本，明确限定 Compose 项目名、配置环境和 API 地址。

```sh
uv run --project api --frozen python scripts/failure-smoke-test.py \
  --compose-file deploy/compose.prod.yml \
  --compose-project patentcompass-2c2g-test \
  --env-file /path/to/isolated.env \
  --base-url http://127.0.0.1:18080 \
  --result /path/to/isolated-acceptance/<acceptance-id>/result.json \
  --checks redis worker worker-interrupted postgres
```

该脚本会实际停止和恢复指定测试项目的服务，校验任务恢复、冻结报告及文件持久化结果。不要对正在处理用户任务的实例执行。
