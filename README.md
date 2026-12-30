# Modbus 本地调试工具

一个本地运行的 Modbus 调试工具：既当从站模拟器，又当主站调试客户端。
网页和接口全部由 **FastAPI** 提供（接口文档在 `/docs`），配置用 **YAML** 保存。

当前版本：2026-12-30-logscan1（网页顶部和页脚都会显示版本号；每次修改程序递增版本号，单一来源是 `app/__init__.py` 的 `PROGRAM_VERSION`）

## 安装与运行

```bash
git clone https://github.com/cyc1411881729-beep/modbus-debug-tool.git
cd modbus-debug-tool
pip install -r requirements.txt
python3 run.py
```

Windows 上把 `python3` 换成 `python`。启动后浏览器打开 http://localhost:8080 。

可选参数：

```bash
python3 run.py --host 0.0.0.0 --web-port 8080
python3 run.py --config 路径/modbus_config.yaml --log-file 路径/modbus_sim.log
python3 run.py --no-web   # 不开网页，只跑从站（不需要 FastAPI）
```

没装 FastAPI/uvicorn 时程序会打印安装命令并退出。
可选装 `pyyaml` 用完整 YAML 解析；不装也能用程序内置的 YAML 子集解析器。

## 一键自检

```bash
python3 selftest.py
```

用隔离的临时配置和临时端口启动程序，逐项验证三层导入导出（全部设备 / 本设备 / 本区点位，只含配置里有的点位）、旧配置 Unit 迁移、1!10001 地址解析、同连接双 Unit 分组读、RTU CRC 校验开关、日志分类齐全、广播帧不匹配丢弃不断开、重启保留，并汇总每项通过还是失败（全部通过退出码 0）。自检不读写根目录现有的 `modbus_config.yaml`，也不连接真实网关。真实网关、真手机布局、按钮文案等人工确认项见 [MANUAL-CHECKLIST.md](MANUAL-CHECKLIST.md)。

## 目录结构

```
modbus-debug-tool/
├── run.py                  # 入口：python3 run.py 一条命令启动
├── requirements.txt        # fastapi / uvicorn（pyyaml 可选）
├── README.md
├── app/
│   ├── __init__.py         # 程序版本号
│   ├── main.py             # 启动：参数解析、从站 + 网页拉起
│   ├── web.py              # FastAPI 路由与接口（含设备 YAML 接口）
│   ├── constants.py        # 四区、功能码等共享常量
│   ├── default_config.py   # 首次运行的示例配置
│   ├── logs.py             # 日志：内存缓冲 + 日志文件、按设备过滤、时间差
│   ├── config/
│   │   ├── yamlio.py       # YAML 解析/生成（PyYAML 或内置子集解析器）
│   │   ├── model.py        # 配置模型：默认值、清洗校验
│   │   └── convert.py      # 配置 <-> YAML 互转、设备 YAML 解析/导出
│   ├── modbus/
│   │   ├── protocol.py     # 协议编解码：CRC、PDU 处理、报文摘要
│   │   ├── slave.py        # 从站数据模型与点位模拟行为
│   │   ├── server.py       # 从站监听服务（TCP / RTU over TCP）
│   │   ├── master.py       # 主站客户端：连接、扫描、写入
│   │   └── manager.py      # 管理器：配置加载/保存、从站生命周期
│   └── static/
│       ├── index.html      # 网页结构
│       ├── style.css       # 网页样式
│       └── app.js          # 网页逻辑
└── examples/
    ├── slave-device.yaml   # 从站设备示例
    ├── master-device.yaml  # 主站设备示例
    └── full-config.yaml    # 整份配置示例
```

运行时在项目根目录生成（不进 Git）：`modbus_config.yaml` 配置文件、`modbus_sim.log` 日志文件。

## 功能

- **设备列表**：主站和从站统一展示（标注类型），点设备看详情和它自己的日志。
- **添加设备**：点「添加设备」先选类型——**从站**（模拟设备，被主站连接）或
  **主站**（连接从站调试）。两种添加方式可切换：**图形填写**（主站填名称、
  IP/端口/协议/**轮询间隔 ms（默认 0）**，**不填 Unit ID，站号在点位上**；
  从站填名称/Unit ID/端口/协议/四区地址范围/**RTU 是否校验 CRC**，不用写 YAML）
  或 **YAML 导入/编辑**（粘贴或导入 `.yaml` 文件，可带点位）。示例见 `examples/`。
  单个设备可导出 YAML（带 `type: slave|master`），整份配置也可 YAML 导入/导出。
- **导入导出层级**（三层，按钮文案写清范围）：
  顶部标题栏「导出全部设备 / 导入全部设备」= 整份配置（所有主站、从站及点位，
  导入会替换当前配置）；设备详情「导出本设备 YAML（含点位）」= 只导出当前这台
  设备，含配置里全部四个区的点位（**默认点位为空，只有配置文件里有的才显示
  和导出**，不按扫描范围/地址范围生成，与当前选中的区无关），
  在「添加设备」里选对应类型导入即可加回；导入到已有
  设备时点位以导入文件为准，文件里没有的区/点位会被删除。主站调试标题栏
  「导出本区点位 YAML / 导入点位 YAML / ＋ 新增点位」= 只针对当前主站设备、
  当前选中的那个区（如选保持寄存器就只导出保持寄存器区配置里有的点位：
  站号/地址/名称/轮询间隔/小数点/单位），导入时这个区的点位以导入文件为准替换
  （先删现有本区点位）、其他区点位不动，整文件校验失败在弹窗内报错、
  保留粘贴文本且不改配置。
  新增点位也在主站调试标题栏（弹窗里填 Unit ID 和地址，地址可直接填
  `1!10001` 这种 Unit!参考地址，区为当前选中区；同站号同地址已有时
  保存即修改那个点位），卡片上的「编辑」改单个点位不变；主站区底部不再有
  添加点位表单。旧的全部主站连接导入导出入口已从界面移除，后端旧接口保留兼容。
- **界面布局**：顶部标题栏有「导出全部设备 / 导入全部设备」；
  下面依次是设备列表、设备详情（从站可暂停/继续该从站模拟，主站可手动
  断开连接/连接长连接）、四区选择（线圈 / 离散输入 / 保存寄存器 /
  输入寄存器）、点位卡片（每页 10 个，可快速选择第几页，名称可编辑）。
  点哪台设备下方就显示它的详情——从站显示点位区，主站卡片下才显示
  主站调试；没有独立的主站调试大区，页面底部也没有导入导出区。
- **从站模拟**：多个从站（Unit ID、端口、四区地址范围、监听协议），
  默认没有点位，只有配置里定义的才显示/导出（地址范围只是允许读写的范围，
  新增点位会自动扩）。协议可选标准 Modbus TCP、TCP 转 RTU（RTU over TCP），或
  **同时支持 TCP 和 RTU**（`both`，同一端口逐帧自动识别，两种协议读写
  同一份点位数据，日志注明协议；同端口混配 tcp/rtu 从站也会自动双协议）。
  **RTU 可选择是否校验 CRC**（添加/编辑从站表单开关，YAML `rtu_crc_check`，
  默认校验）：关闭后 CRC 不对的 RTU 帧也应答（应答 CRC 正常计算，日志会注明），
  开启时 CRC 不对丢弃不回包；TCP 模式不受影响。
  点位可设只读、自增/自减/随机/翻转/正弦等模拟数据。
- **点位卡片与时间**：主站和从站的线圈 / 离散输入 / 保持寄存器 / 输入寄存器
  四区点位统一用卡片网格显示。卡片第一行是「名称（参考地址）」+「编辑」
  （名称为空显示「点位 地址」），第二行是值和单位，下面是输入框+「修改」
  （线圈选 ON/OFF、保持寄存器填数值；只读区无输入框）、轮询状态
  （如「3s 后轮询」；间隔为 0 的显示「只轮询一次」，读完显示「已只轮询一次」）。
  主站卡片标题是「名称（Unit!参考地址）」如 `产量（1!40011）`。
  读取时间紧跟在状态/值后面，修改时间在卡片下方。主站点位的
  名称、小数点、单位、轮询间隔等全部设置都在点「编辑」打开的弹窗里，
  不散在卡片上。
  每张卡片状态/值后面显示**读取时间**，卡片下方显示**修改时间**（值最后变化/被写入）
  （主站最后成功读到 / 从站最后被主站读到；没有则显示「—」）。
  模拟行为改变值也算修改；时间重启程序后重置，不写入配置文件。
- **主站调试（主站卡片下方）**：界面和从站一样——上方选择框切
  线圈 / 离散输入 / 保持寄存器 / 输入寄存器，下方逐个点位显示。
  每区有扫描工具（Unit ID + 起始地址 + 数量）：**扫描读到的地址会
  保存为点位写进配置文件**（watch，名称为空、间隔 0），刷新页面/
  重启程序都还在，导出也包含；已有的同 Unit+同区+同地址点位不重复
  添加、不覆盖已设的名称/小数点/单位/间隔。扫描的起始/数量/Unit
  设置也随配置保存。点位默认空，扫描或新增后才有卡片，点卡片「编辑」可单独命名、
  设**小数点**（显示值 = 原始值 / 10^小数点，如原始 250 显示 25.0，写入时
  按显示值反算回原始整数）和**单位**，并可单独设轮询间隔。
  **轮询规则（没有监视/监听开关，单位 ms）**：设备轮询间隔默认 **0**，
  「开始轮询」旁也可改。**间隔 0 = 只轮询一次**：开始轮询值为 0 时
  全部点位只轮询一次，读一遍自动停止，再点一次再读一遍。
  点位自己设了间隔（>0）按自己的持续轮询；点位没设（0）按设备间隔；
  两者都为 0 该点位只轮询一次。参与轮询的只有配置里有的点位。
  **实际间隔相同的点位自动分组，同区同 Unit 合并成一次请求读多个点位**
  （如三个保持寄存器同为 1s，一次 FC03 读回，日志注明一次请求读了
  几个点位、哪些地址；地址间隔太大自动分段，不读错位），不同间隔
  各按各的节奏，卡片倒计时与实际请求节奏一致。卡片输入框点「修改」后先显示
  「写入中…等待设备回复」，**回复正常才改变卡片状态/值**并提示写入成功；
  回复异常、超时或无回复时卡片内提示「写入异常」和原因，值保持原样，
  提示几秒后自动消失（日志照常记录）。
- **主站长连接与网关适应**：长连接按 IP:端口+协议复用，扫描/轮询/写入/
  都复用同一条 TCP 连接；界面显示连接状态（已连接/重连中/已断开），
  断线按 1/2/5/10/30 秒退避自动重连，上下线记日志。对方是网关、连接上
  广播其他设备（A/B）的轮询数据时，后台读线程持续读取：事务号/Unit ID/
  功能码与当前请求不匹配的帧（及无法解析的垃圾数据）直接丢弃并记日志，
  空闲时收到的广播帧也立即记日志打印（注明无待响应请求/Unit/功能码/十六进制），
  不断开连接；超时只算本次请求失败，连接保持。同一个网关 IP:端口下挂
  多个 485 从站时，**一个主站设备下不同 Unit 的点位**（如 `1!40011` 和
  `2!40011`）共享同一条物理连接，按 Unit 分组发请求、匹配响应，
  请求串行排队。RTU over TCP 同理按帧长/CRC 校验丢弃不匹配帧。
  手动发送功能码折叠在下方（带 Unit ID 字段，地址也可填 `1!40001`），
  点发送后立即自动折叠，结果看日志/结果框。点位名称、点位设置随主站设备
  保存（YAML 里是 `watch`，每条带 `unit_id`；**旧配置主站设备上的
  `unit_id` 会自动迁移为其点位的站号**，旧点位没写站号的归到该站号，
  名称/小数点/单位/间隔不丢），界面选择也保存。
- **从站在线连接**：从站设备信息显示「在线 N 个连接」，点击展开每个连接
  对方的 IP:端口、协议、最近 Unit、连接时间和已连接时长，断开后自动消失。
- **添加设备测试连接**：添加/编辑从站时有「测试连接（端口）」，测监听端口
  是否可用、已被本程序从站占用、被其他程序占用或无权限。主站没有测试连接按钮，设备详情里「断开连接 / 连接」只显示一个，按状态切换。
- **日志**：点不同的设备显示各自的日志（系统/配置/连接上线等全局日志
  在任何设备下都显示），可按分类筛选——全部/连接/报文/写入/异常/系统/配置，
  下拉里带每类条数，一条日志可属多类（如写入同时是报文，标签显示
  「写入·报文」）；带与上一条的时间差 Δ；
  主站上下线、请求/响应报文（功能码、地址、数量、原始十六进制、异常码；
  主站收到任何消息立即打印，包括轮询响应和丢弃的不匹配广播帧）、
  写入旧值→新值、配置变更都记录，可过滤/暂停滚动/清空/导出，
  同时写项目根目录的 `modbus_sim.log`。
- **配置持久化**：保存在项目根目录的 `modbus_config.yaml`，下次运行自动加载；
  旧版 `modbus_config.json` 会自动迁移成 YAML。整份配置也可 YAML/JSON/CSV 导入导出。
- 功能码 FC01/02/03/04 读，FC05/06/15/16 写；只读点位主站写不进去，
  批量写碰到只读点整批不生效；Unit ID=0 广播写不回包。
- 502 是特权端口，Linux/macOS 上若报 Permission denied，改用 1502 等高端口或用 sudo 运行。

## YAML 示例

从站设备（`examples/slave-device.yaml`）：

```yaml
device:
  type: slave
  name: 示例从站
  unit_id: 3
  port: 1502
  protocol: tcp        # tcp=标准 Modbus TCP，rtu=TCP 转 RTU，both=同时支持两种
  rtu_crc_check: true  # RTU 是否校验 CRC，false 时 CRC 不对也应答
  counts: {coil: 0, discrete: 0, holding: 0, input: 0}  # 只是地址范围，默认点位为空
  points:
    - {area: coil, address: 0, name: 电机启动, value: 1, writable: true, behavior: static}
    - area: holding
      address: 10
      name: 产量计数器
      value: 0
      writable: true
      behavior: {kind: increment, interval_sec: 5, step: 1, min: 0, max: 100}
```

主站设备（`examples/master-device.yaml`）：

```yaml
device:
  type: master
  name: 示例主站
  host: 127.0.0.1      # 要连接的 IP/主机名（主站不填 Unit ID，站号在点位上）
  port: 1502
  default_unit_id: 1   # 新增点位时的默认站号
  protocol: tcp
  timeout_sec: 3
  poll_interval_ms: 0  # 轮询间隔 ms，0=只轮询一次
  watch:               # 默认点位为空，只有写了的才有
    - {area: holding, unit_id: 1, address: 10, name: 产量计数器, poll_interval_ms: 0, decimals: 1, unit: 个}
    - {area: discrete, address: "1!10001", name: 上限位开关, poll_interval_ms: 500}
```

整份配置见 `examples/full-config.yaml`。字段说明：

- `type`：slave 从站 / master 主站（添加设备时选的类型要和 YAML 一致）
- `area`：coil 线圈 / discrete 离散输入 / holding 保持寄存器 / input 输入寄存器
- `behavior`：static 固定，或 `{kind: increment, interval_sec: 5, step: 1, min: 0, max: 100}`
  （kind 还有 decrement 自减 / random 随机 / toggle 翻转 / sine 正弦）
- `writable: false` 表示只读点位，主站写入会被拒绝
- `poll_interval_ms`：轮询间隔（毫秒，默认 0）；**0 = 只轮询一次**。
  点位自己设了间隔（>0）按自己的持续轮询，没设按设备间隔，两者都为 0 只读一次
- 主站 `watch` 点位：`unit_id` 是站号，`address` 是协议地址（0 起）；
  也可写 `address: "1!10001"`（Unit!参考地址，离散 10001/输入 30001/
  保持 40001/线圈 00001 起，按区换算成协议地址）。导出统一写
  `unit_id` + 协议地址。还可设 `decimals` 小数点位数（0~6，
  显示=原始/10^decimals，写入反算）和 `unit` **工程单位**（和站号分开）
- `default_unit_id`：主站新增点位时的默认站号；旧版主站设备上的
  `unit_id` 导入时自动迁移为点位站号
- `rtu_crc_check`：从站 RTU 是否校验 CRC（默认 true）
- `counts` 是四区地址范围（不是点位数量），范围内未定义地址读出来是 0；
  points 写了超出 counts 的地址会自动把 counts 扩到够用，点位不会丢

## 网页与后端如何通讯

- **页面**：浏览器打开 `/`，FastAPI 返回 `app/static/index.html`，再加载
  `/static/style.css` 和 `/static/app.js`（带版本号防缓存）。
- **实时推送（SSE）**：前端用 `EventSource` 连 `GET /api/events`
  （Server-Sent Events）。后端状态有变化时推 `state` 事件（配置、实时数值、
  修改/读取时间、主站长连接状态、从站在线连接），新日志产生即推 `log`
  事件，连接建立先推 `logs`（最近日志）补齐。前端收到推送只更新数据区域，
  输入框聚焦/编辑期间不重渲染该区域，手机键盘不会被刷新收起。
  SSE 断线浏览器会自动重连。选 SSE 而不是 WebSocket：这里只有后端→前端
  单向推送，SSE 简单可靠、断线自动重连，不用维护双向协议。
- **操作请求（REST）**：保存配置、扫描、写入、手动发送功能码、
  导入导出等都是前端发 `fetch` POST/GET 到 `/api/...` 接口，后端处理后
  返回 JSON 结果；结果引起的日志/状态变化再经 SSE 推回页面。
- 前端**不再定时轮询** `/api/state`、`/api/logs` 刷新整页（只剩主站轮询
  功能本身的定时扫描，那是调设备用的）。`/api/state`、`/api/logs` 接口保留，
  供手动刷新和外部调用。

## 接口（FastAPI）

启动后打开 http://localhost:8080/docs 看全部接口，主要有：

- `GET /api/state` 当前配置、实时数值、每点位修改/读取时间（`times` 从站、`masterTimes` 主站）和主站长连接状态（`masterConns`）、从站在线连接（`slaveConns`：对方 IP:端口/连接时间/时长/协议）
- `GET /api/device-template?type=slave|master` 添加设备的 YAML 模板
- `POST /api/device-yaml` 用 YAML 添加/编辑单个设备（body: `{type, yaml, existing_id}`；
  编辑已有设备时全部区点位以导入文件为准替换，返回各区点位数和删除数）
- `GET /api/devices/{slave|master}/{id}.yaml` 导出本设备 YAML（含配置里四区的点位）
- `GET /api/masters/{id}/points.yaml?area=holding` 导出该主站一个区配置里有的点位 YAML
- `POST /api/masters/{id}/points-yaml` 导入点位 YAML 到该主站（body: `{yaml, area}`，
  文件涉及的区以导入为准替换、其他区不动，返回各区点位数和删除数；
  area 是当前选中区，YAML 没写 area 时套用）
- `GET /api/config.yaml` 导出全部设备（整份配置）
- `POST /api/import` 导入全部设备（整份配置，YAML/JSON/CSV，替换当前配置）
- 旧接口 `GET /api/masters.yaml`、`POST /api/masters-yaml`（全部主站连接导入导出）
  保留兼容，界面上已无入口
- `POST /api/master/scan` 主站扫描一个区域；`POST /api/master/write` 写线圈/保持寄存器
- `POST /api/master/read-points` 一次读多个点位（body 带 `points: [{unitId, address}]`，同 Unit 合并、地址间隔大自动分段；旧 `addresses` 写法兼容）
- `POST /api/master` 发送任意功能码
- `GET /api/events` SSE 推送（state 状态变化 / log 新日志 / logs 最近日志）
- `POST /api/slave-test` 添加从站测试监听端口（body: `{port, existing_id}`）
- `GET /api/logs?since=0` 增量日志（带 slaveId/masterId 和时间戳，可算时间差）
- 旧接口 `/api/slave-yaml`、`/api/slaves/{id}.yaml`、`/api/slave-template` 保留兼容
