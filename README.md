# Modbus 本地调试工具

一个本地运行的 Modbus 调试工具：既当从站模拟器，又当主站调试客户端。
网页和接口全部由 **FastAPI** 提供（接口文档在 `/docs`），配置用 **YAML** 保存。

当前版本：2026-12-26-fastapi-yaml1

## 安装与运行

```bash
pip install -r requirements.txt
python3 modbus_sim.py
```

Windows 上把 `python3` 换成 `python`。启动后浏览器打开 http://localhost:8080 。

可选参数：

```bash
python3 modbus_sim.py --host 0.0.0.0 --web-port 8080
python3 modbus_sim.py --config 路径/modbus_config.yaml --log-file 路径/modbus_sim.log
python3 modbus_sim.py --no-web   # 不开网页，只跑从站（不需要 FastAPI）
```

没装 FastAPI/uvicorn 时程序会打印安装命令并退出（不再有内置服务器兜底）。
可选装 `pyyaml` 用完整 YAML 解析；不装也能用程序内置的 YAML 子集解析器。

## 功能

- **从站模拟**：多个从站（Unit ID、端口、四区点位数量、监听协议），
  协议可选标准 Modbus TCP 或 TCP 转 RTU（RTU over TCP，带 CRC）。
  添加/编辑从站用 **YAML 编辑**：直接改、粘贴导出的设备 YAML、或导入 .yaml 文件。
  单个设备可导出 YAML；点位可设只读、自增/自减/随机/翻转/正弦等模拟数据。
- **主站调试 slaveCard**：线圈 / 离散输入 / 保持寄存器 / 输入寄存器四区扫描，
  每区可设起始地址和扫描数量；可设全局轮询间隔，指定点位（监视点位）各自设间隔
  （0 = 跟随全局）。线圈点格子直接写 ON/OFF，保持寄存器点格子改值写入。
  扫描范围、轮询、监视点随连接保存，连接可 YAML 导入/导出，界面选择也保存。
- **日志**：点不同的从站/主站连接显示各自的日志，带与上一条的时间差 Δ；
  主站上下线、请求/响应报文（功能码、地址、数量、原始十六进制、异常码）、
  写入旧值→新值、配置变更都记录，可过滤/暂停滚动/清空/导出，
  同时写程序旁边的 `modbus_sim.log`。
- **配置持久化**：保存在程序旁边的 `modbus_config.yaml`，下次运行自动加载；
  旧版 `modbus_config.json` 会自动迁移成 YAML。整份配置也可 YAML/JSON/CSV 导入导出。
- 功能码 FC01/02/03/04 读，FC05/06/15/16 写；只读点位主站写不进去，
  批量写碰到只读点整批不生效；Unit ID=0 广播写不回包。
- 502 是特权端口，Linux/macOS 上若报 Permission denied，改用 1502 等高端口或用 sudo 运行。

## 当前嵌入的从站

- 1号从站 · 产线：Unit ID 1，端口 502，标准 Modbus TCP，线圈 24 / 离散输入 16 / 保持寄存器 1000 / 输入寄存器 100
- 2号从站 · 泵站：Unit ID 2，端口 502，标准 Modbus TCP，线圈 16 / 离散输入 16 / 保持寄存器 256 / 输入寄存器 64

首次运行会把嵌入配置写入 `modbus_config.yaml`，之后以该文件为准，
在网页里改完保存立即生效。

## YAML 配置示例

整份配置 `modbus_config.yaml`：

```yaml
web_port: 8080
slaves:
  - name: 1号从站 · 产线
    unit_id: 1
    port: 502
    protocol: tcp        # tcp=标准 Modbus TCP，rtu=TCP 转 RTU
    counts: {coil: 24, discrete: 16, holding: 1000, input: 100}
    points:
      - {area: coil, address: 0, name: 电机启动, value: 1, writable: true, behavior: static}
      - {area: coil, address: 1, name: 急停状态, value: 0, writable: false, behavior: static}
      - area: holding
        address: 10
        name: 产量计数器
        value: 0
        writable: true
        behavior: {kind: increment, interval_sec: 5, step: 1, min: 0, max: 100}
masters:
  - name: 本机从站
    host: 127.0.0.1
    port: 502
    unit_id: 1
    protocol: tcp
    timeout_sec: 3
    poll_interval_ms: 1000
    scan:
      coil: {start: 0, count: 24}
      discrete: {start: 0, count: 16}
      holding: {start: 0, count: 20}
      input: {start: 0, count: 20}
    watch:
      - {area: holding, address: 10, name: 产量计数器, poll_interval_ms: 0}
      - {area: coil, address: 3, name: 报警灯, poll_interval_ms: 500}
ui: {slave_id: slave-1, master_id: master-1, area: coil}
```

单个设备导出（在「添加从站（YAML）」里粘贴或导入即可加回来）：

```yaml
device:
  name: 新从站
  unit_id: 3
  port: 502
  protocol: tcp
  counts: {coil: 24, discrete: 16, holding: 1000, input: 100}
  points:
    - {area: coil, address: 0, name: 电机启动, value: 1, writable: true, behavior: static}
```

字段说明：

- `area`：coil 线圈 / discrete 离散输入 / holding 保持寄存器 / input 输入寄存器
- `behavior`：static 固定，或 `{kind: increment, interval_sec: 5, step: 1, min: 0, max: 100}`
  （kind 还有 decrement 自减 / random 随机 / toggle 翻转 / sine 正弦）
- `writable: false` 表示只读点位，主站写入会被拒绝
- `poll_interval_ms`：全局轮询间隔（毫秒）；监视点位的填 0 表示跟随全局
- `counts` 是四区点位数量，未定义地址读出来是 0；
  points 写了超出 counts 的地址会自动把 counts 扩到够用

## 接口（FastAPI）

启动后打开 http://localhost:8080/docs 看全部接口，主要有：

- `GET /api/state` 当前配置和实时数值
- `GET /api/config.yaml` / `GET /api/masters.yaml` / `GET /api/slaves/{id}.yaml` 导出 YAML
- `POST /api/slave-yaml` 用 YAML 添加/编辑单个从站
- `POST /api/masters-yaml` 导入主站连接 YAML（追加/替换）
- `POST /api/import` 导入整份配置（YAML/JSON/CSV）
- `POST /api/master/scan` slaveCard 扫描一个区域；`POST /api/master/write` 写线圈/保持寄存器
- `POST /api/master` 发送任意功能码；`POST /api/master-test` 测试连接
- `GET /api/logs?since=0` 增量日志（带 slaveId/masterId 和时间戳，可算时间差）
- `GET /api/source` 下载带当前配置的 modbus_sim.py

## 文件

- `modbus_sim.py` 程序本体（单文件，含网页）
- `requirements.txt` 依赖（fastapi、uvicorn）
- `modbus_config.yaml` 运行后生成的配置文件（可手改，重启加载）
- `modbus_sim.log` 运行日志
