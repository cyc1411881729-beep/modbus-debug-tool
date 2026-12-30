"""OpenAPI（/docs、/redoc）分类与接口详细注释。

只放文档元数据：分类说明（OPENAPI_TAGS）和每个接口的详细描述
（API_DESC，键与 web.py 里装饰器的 description=API_DESC[...] 对应）。
改接口行为时顺手同步这里的说明，别让文档和实际对不上。
"""

# 通用说明片段，拼进多个接口描述里保持口径一致
_AREA = ("`area` 四区可选值：`coil` 线圈（参考地址 00001 起）、"
         "`discrete` 离散输入（10001 起）、`holding` 保持寄存器（40001 起）、"
         "`input` 输入寄存器（30001 起）。接口里的 `address` 一律是协议地址"
         "（0 起），界面显示的 40001 对应协议地址 0。")
_CONN = ("`conn` 是连接参数对象：`host` IP/主机名（必填）、`port` 端口"
         "（默认 502）、`unitId` 本次请求的站号（主站设备本身不填 Unit ID，"
         "站号在点位上，如界面显示 `1!40011`）、`protocol` 协议"
         "（`tcp` 标准 Modbus TCP / `rtu` TCP 转 RTU over TCP）、"
         "`timeoutSec` 响应超时秒数（0.5~30，默认 3）、`id`/`name` 设备 id 和名称"
         "（带上则日志和运行数据能归到该设备）。同一 IP:端口共享一条长连接，"
         "不同站号的请求串行排队、按站号匹配响应；网关广播/不匹配帧会被"
         "记日志并丢弃，不会断开连接。")
_INTERVAL = ("两个间隔别混：设备级「指令发送间隔」单位 **ms**"
             "（`command_interval_ms`，每发一条指令等待该毫秒才发下一条，"
             "0=不等待）；点位级「采集间隔」单位 **s**"
             "（`collect_interval_s`，最小 0.1，可填 0.1/1/10，"
             "**0=只采集一次**）。")
_EXPORT_KIND = ("三种导出文件靠顶层 `export_kind` 区分：`backup` 备份（全部设备）、"
                "`device` 单设备（包含点位）、`points` 点位（一个区）。"
                "导入选错类型会明确报错说该用哪个入口，配置不变。")
_IMPORT_RULE = ("导入是**替换语义**：先整文件校验，校验失败直接报错、"
                "不改现有配置；成功后以导入文件为准，文件里没有的旧点位删除。")
_BEHAVIOR = ("从站点位模拟行为 `behavior`：`static` 固定值；"
             "`{kind: increment, interval_sec, step, min, max}` 自增；"
             "还有 `decrement` 自减、`random` 随机、`toggle` 翻转、"
             "`sine` 正弦。`writable=false` 的点位外部写入会回异常码 2。")
_LOG_TYPES = ("日志分类 `types` 可选值：`conn` 连接、`frame` 报文、"
              "`write` 写入、`error` 异常、`system` 系统、`config` 配置"
              "（一条日志可同时属多类，如写入同时是报文）。")

OPENAPI_TAGS = [
    {"name": "系统/状态",
     "description": "程序整体状态与恢复示例配置。先调 `GET /api/state` 拿当前"
                    "配置、实时数值和运行状态，是其他接口的入口数据。"},
    {"name": "设备管理",
     "description": "主站/从站设备的增删改查。界面上的图形表单最终都走"
                    "`POST /api/config` 保存整份配置（设备和点位一起）；"
                    "用 YAML 添加/编辑单个设备走「导入导出」分类的 "
                    "`POST /api/device-yaml`；套模板新建从站走「模板」分类。"
                    "保存立即生效并写回 `modbus_config.yaml`。"},
    {"name": "点位管理",
     "description": "点位的新增/编辑/删除/清空随整份配置保存"
                    "（`POST /api/config`）或点位 YAML 导入"
                    "（「导入导出」分类的 points-yaml，替换语义，"
                    "导入空 `points: []` 即清空本区）完成；本分类是直接"
                    "改从站点位当前值、重置数值。默认点位为空，"
                    "配置文件里有才有。" + _INTERVAL},
    {"name": "导入导出",
     "description": "三种范围分清，不要混用：" + _EXPORT_KIND +
                    "备份/恢复是全部设备；单设备包含该设备四区全部点位；"
                    "点位只是一个区。" + _IMPORT_RULE},
    {"name": "主站调试",
     "description": "主站连接真实设备/网关调试：测试连接、手动连接/断开、"
                    "扫描、批量读点位、写入、发送任意功能码。典型顺序："
                    "先 `POST /api/master-test` 测通，再扫描或读点位，"
                    "需要时写入。长连接按 IP:端口共享，多站号串行排队。" +
                    _CONN},
    {"name": "从站模拟",
     "description": "本机从站模拟：暂停/继续模拟、测试监听端口。"
                    "从站协议 `protocol`：`both` Modbus RTU 和 TCP 双协议"
                    "（默认，同一端口自动识别帧类型）、`tcp` 标准 Modbus TCP、"
                    "`rtu` RTU over TCP；`rtu_crc_check` 是否校验 RTU 的 CRC"
                    "（默认校验，关掉时 CRC 错的帧也应答）；"
                    "`auto_start` 是否自动启动监听（默认开）。"
                    "在线连接列表和收发统计在 `GET /api/state` 的 "
                    "`slaveConns`/`slaveStats` 里。" + _BEHAVIOR},
    {"name": "日志",
     "description": "增量拉取、导出、清空日志。" + _LOG_TYPES +
                    "前端实时日志走 SSE（「实时推送」分类），"
                    "这里供手动刷新和外部调用。"},
    {"name": "运行数据",
     "description": "是否在线、上线时间、发送/收到数据量、最近收发时间等"
                    "运行统计都在 `GET /api/state` 里：主站看 `masterConns`"
                    "（按连接统计，同 IP:端口多设备合并），从站看 "
                    "`slaveStats`（按站号统计）和 `slaveConns`（对端列表）。"
                    "口径：本次运行累计、重连不清零、重启清零。"},
    {"name": "模板",
     "description": "添加设备的 YAML 模板和从站点位模板。点位模板放在项目根 "
                    "`templates/` 目录，默认模板 `默认从站模板.yaml` 带四区"
                    "示例点位和全部模拟行为；自己往目录里加 `.yaml` 文件，"
                    "刷新后就能在新增从站时选到。模板只在新建时套用。"},
    {"name": "实时推送（SSE）",
     "description": "Server-Sent Events 单向推送：状态变化和新日志实时推给"
                    "前端，前端不再定时轮询。外部程序想实时跟状态也可以订这个流。"},
]

API_DESC = {
    "state": (
        "一次拿全：当前配置、从站实时数值、主站读到的点位值、运行数据。\n\n"
        "返回 JSON 主要字段：\n"
        "- `version` 程序版本号；`webPort` 网页端口；`running` 模拟是否运行；"
        "`pausedSlaves` 已暂停模拟的从站 id 列表\n"
        "- `config` 整份配置（`slaves` 从站、`points` 从站点位、"
        "`masters` 主站、`ui` 界面选择）；`configRev` 配置修订号\n"
        "- `values` 从站点位当前值，键为 `从站id:区:地址`；"
        "`times` 每点位修改/读取时间\n"
        "- `masterValues`/`masterTimes` 主站读到的点位值和时间；"
        "`masterAuto` 自动连接/自动轮询状态\n"
        "- `masterConns` 主站长连接运行数据（是否在线、上线时间、收发字节/帧数、"
        "最近收发时间、请求/异常/超时/广播丢弃计数）；"
        "`slaveConns` 从站在线连接列表（对端 IP:端口/协议/连接时间）；"
        "`slaveStats` 从站运行统计\n"
        "- `configFile`/`logFile` 配置文件和日志文件路径；"
        "`portErrors` 监听端口错误；`slaveTemplates` 可选点位模板\n\n"
        "只读接口，不改任何状态。前端实时更新走 SSE，这个接口供手动刷新/外部调用。"),
    "config_yaml": (
        "**备份**：导出全部设备整份配置为 YAML 文件下载，文件名 "
        "`modbus-backup-日期时间.yaml`，顶层 `export_kind: backup`。\n\n"
        "包含全部主站、从站和点位。恢复用 `POST /api/import`。"
        "注意这是整份备份，不要拿它去导单设备/点位入口，会报错。"),
    "masters_yaml_get": (
        "旧接口（界面已无入口，保留兼容）：导出全部主站连接 YAML，"
        "含扫描设置、指令发送间隔和点位设置。\n\n"
        "新用法请用备份（`GET /api/config.yaml`）或单设备导出"
        "（`GET /api/devices/master/{id}.yaml`）。导入对应 "
        "`POST /api/masters-yaml`。"),
    "slave_yaml_get": (
        "旧接口（保留兼容）：导出单个从站（包含点位）YAML，文件名 "
        "`modbus-device-设备名-时间.yaml`，`export_kind: device`。\n\n"
        "等价于 `GET /api/devices/slave/{slave_id}.yaml`，新调用请用后者。"
        "从站不存在返回 404。"),
    "slave_template": (
        "旧接口（保留兼容）：返回添加从站的 YAML 模板文本 `{\"yaml\": ...}`，"
        "等价于 `GET /api/device-template?type=slave`。\n\n"
        "参数 `unit_id` 站号（1~247）、`port` 监听端口只是预填进模板，"
        "改完文本后用 `POST /api/device-yaml` 提交。"),
    "device_template": (
        "返回添加设备的 YAML 模板文本 `{\"yaml\": ...}`，带中文注释说明每个字段。\n\n"
        "- `type=slave` 从站模板（默认双协议 both）；"
        "`type=master` 主站模板（主站不填 Unit ID，站号在点位上）\n"
        "- `unit_id`/`port` 只是预填值\n\n"
        "改完文本后提交 `POST /api/device-yaml`（`type` 要一致）。"
        + _BEHAVIOR + _INTERVAL),
    "device_yaml_get": (
        "**导出单设备（包含点位）**：一台主站或从站的完整 YAML，"
        "含四区全部点位，文件名 `modbus-device-设备名-时间.yaml`，"
        "`export_kind: device`。\n\n"
        "路径参数 `device_type` 只能是 `slave`/`master`，"
        "`device_id` 是设备 id（从 `GET /api/state` 的 config 里取）。"
        "设备不存在返回 404。导入用 `POST /api/device-yaml`："
        "导入到已有设备点位以文件为准替换，不带 `existing_id` 则新建。"),
    "master_points_get": (
        "**导出点位**：一台主站设备一个区的点位 YAML，文件名 "
        "`modbus-points-设备名-区名-时间.yaml`，`export_kind: points`。\n\n"
        + _AREA + "\n\n只导出配置里实际存在的点位（默认点位为空，"
        "扫描落盘的点位也在内）。点位带 `unit_id` 站号和协议地址，"
        "界面显示如 `1!40011`。导入用同设备的 points-yaml 接口。"),
    "master_points_post": (
        "**导入点位**到一台主站设备。" + _IMPORT_RULE + "\n\n"
        "- 文件涉及的区先删现有全部点位再导入，**其他区不动**；"
        "本区导出文件只含当前区，所以只替换当前区\n"
        "- 请求体 `yaml` 是点位 YAML 文本；`area` 是当前选中区，"
        "YAML 里没写 `area` 时套用它\n"
        "- 点位写法两种都认：`unit_id` + 协议地址，或 `address: \"1!40011\"`"
        "（站号!参考地址，按区换算）\n"
        "- 拿备份/单设备文件来导会报错并说明该用哪个入口\n\n"
        "返回 `imported` 导入点位数、`deleted` 删除旧点位数、"
        "`areaCounts` 各区点位数、`summary` 中文摘要、`config` 最新配置。"),
    "slave_points_get": (
        "**导出点位**：一台从站一个区的点位 YAML，文件名 "
        "`modbus-points-设备名-区名-时间.yaml`，`export_kind: points`。\n\n"
        + _AREA + "\n\n文件带 `count`（本区生成点位数量，模板 counts 的"
        "126/1000 那种）和 `points` 覆盖配置（名称/模拟行为/小数位/单位）。"
        "存储是 counts + 覆盖点位，不展开上千个点位。"),
    "slave_points_post": (
        "**导入点位**到一台从站。" + _IMPORT_RULE + "\n\n"
        "- 文件涉及的区先删现有全部点位再导入，其他区不动\n"
        "- 文件写了 `count` 就按它定本区生成点位数量；"
        "没写且 `points: []` 为空 = 清空本区（生成数量归 0）\n"
        "- 覆盖点位地址超出生成范围时自动扩范围，绝不丢点位\n"
        "- 请求体 `yaml` 点位 YAML 文本，`area` 当前选中区（文件没写 area 时套用）\n\n"
        "返回 `imported`/`deleted`/`areaCounts`/`summary`/`config`，"
        "含义同主站点位导入。" + _BEHAVIOR),
    "slave_templates": (
        "列出新增从站可选的点位模板：项目根 `templates/` 目录下的 `.yaml` 文件。\n\n"
        "返回 `{\"templates\": [...]}`，默认模板 `默认从站模板.yaml` 排前面。"
        "自己往 `templates/` 加模板文件后重新调这个接口就能选到。"),
    "slave_from_template": (
        "新建一台从站，可选套用点位模板。\n\n"
        "- 请求体 `slave` 是图形表单的从站字段（名称/Unit ID/端口/协议/"
        "CRC 校验/自动监听等内部格式，字段名同 `GET /api/state` config 里的从站）\n"
        "- `template` 是 `templates/` 下的模板文件名，空字符串 = 不使用模板"
        "（空点位）\n"
        "- 模板 `counts` 决定每区生成多少个点位（默认模板线圈 126、"
        "其余三区各 1000），与表单数量取大；`points` 覆盖同地址配置\n"
        "- 同端口已有相同 Unit ID 的从站会报错\n\n"
        "返回 `slaveId`、`pointCounts` 四区点位数、`summary`、`config`。"
        "模板只在新建时套用，不影响已有设备。"),
    "logs_get": (
        "增量拉取日志。参数 `since` 是上次拿到的最后一条日志 id，"
        "只返回比它新的；`since=0` 返回最近一批。\n\n"
        "返回 `entries` 日志列表和 `lastId`。每条含 `id`、`time` 时间、"
        "`types` 分类、`msg` 内容、报文十六进制（有的话）、"
        "`slaveId`/`masterId`/`port` 归属（全局日志无归属）。" + _LOG_TYPES),
    "events": (
        "SSE 实时推送流（`text/event-stream`），前端靠它实时刷新，不轮询。\n\n"
        "事件类型：\n"
        "- `logs`：连接建立先推最近日志补齐\n"
        "- `log`：一条新日志（200ms 内积压的合并成一批推，广播洪水不逐条轰）\n"
        "- `state`：状态变化时推整份状态（结构同 `GET /api/state`）\n"
        "- `: heartbeat` 注释行保活\n\n"
        "在 /docs 里点 Try it out 会一直挂着等推送，属正常；"
        "实际使用用浏览器 `EventSource` 或 curl 看流。断线重连后会先补最近日志。"),
    "logs_export": (
        "导出日志为文本文件下载（`modbus_log.txt`），每行带时间和与上一条的"
        " Δ 时间差，方便对照抓包。\n\n"
        "可选过滤：`slave_id` 只导该从站的，`master_id` 只导该主站的；"
        "都不填导全部。"),
    "config_post": (
        "保存整份配置：界面上设备/点位的增删改最终都走这里。\n\n"
        "- 请求体 `config` 是整份配置对象（结构同 `GET /api/state` 返回的 "
        "`config`：`slaves`/`points`/`masters`/`ui`），先改再整份提交\n"
        "- `quiet=true` 时不记配置变更日志（导入类操作内部用）\n"
        "- 保存前整份校验清洗，立即生效并原子写回 `modbus_config.yaml`；"
        "从站增删会同步启停监听，主站自动连接按新配置走\n"
        "- 零个从站/主站都合法（删光设备可以保存）\n\n"
        "返回 `config` 保存后的配置（可能被清洗修正）、`warnings` 警告列表、"
        "`configRev` 修订号。校验不过返回 400 且不改现有配置。"),
    "reset": (
        "恢复程序内嵌的示例配置，替换当前全部设备和点位并写回配置文件。\n\n"
        "**慎用**：当前配置会被覆盖，先用 `GET /api/config.yaml` 备份。"
        "返回 `config` 和 `warnings`。"),
    "import_backup": (
        "**恢复**：导入备份整份配置，替换当前全部设备和点位。\n\n"
        "- 请求体 `text` 是备份文件内容，支持 YAML/JSON/CSV\n"
        "- 只认 `export_kind: backup` 的整份备份；拿单设备/点位文件来恢复"
        "会报错并说明该用哪个入口\n"
        "- 先整文件校验，失败不改现有配置\n\n"
        "返回 `config` 和 `warnings`。"),
    "slave_yaml_post": (
        "旧接口（保留兼容）：用 YAML 添加/编辑单个从站（包含点位），"
        "等价于 `POST /api/device-yaml` 且 `type=slave`。\n\n"
        "请求体 `yaml` 单设备 YAML 文本；`existing_id` 给了就是编辑该从站"
        "（点位以导入为准替换），不给则新建。"),
    "device_yaml_post": (
        "**导入单设备（包含点位）**：用 YAML 添加或编辑一台主站/从站。\n\n"
        "- `type` 设备类型 `slave`/`master`，要和 YAML 内容一致\n"
        "- `yaml` 单设备 YAML 文本（`export_kind: device`；"
        "模板从 `GET /api/device-template` 拿）\n"
        "- `existing_id` 给了 = 编辑该设备：全部区点位以导入文件为准替换，"
        "文件里没有的区/点位删除（主站没写 `watch` 就是点位清空；"
        "扫描范围不是点位，没写时保留原范围）；不给 = 新建设备\n"
        "- 拿备份/点位文件来导会报错；校验失败不改配置\n\n"
        "返回 `deviceId`、`pointCounts` 各区点位数、`deleted` 删除旧点位数、"
        "`summary`、`config`。" + _INTERVAL),
    "masters_yaml_post": (
        "旧接口（界面已无入口，保留兼容）：导入全部主站连接 YAML"
        "（对应 `GET /api/masters.yaml` 的导出）。\n\n"
        "`mode=append` 追加（id 撞了自动换新 id），`mode=replace` 替换全部主站。"
        "新用法请用备份恢复或单设备导入。"),
    "set_value": (
        "直接改一台从站点位的当前值（界面上点卡片改值走这里），"
        "外部主站下次读就读到新值。\n\n"
        "请求体：`slaveId` 从站 id、`area` 区、`address` 协议地址、"
        "`value` 新值（线圈/离散填 0/1，寄存器填原始值，"
        "小数位缩放是界面显示的事，这里是原始值）。" + _AREA +
        "\n\n返回 `{\"ok\": true, \"value\": 实际写入值}`。"),
    "pause": (
        "暂停/继续从站模拟。暂停后点位数值不再按模拟行为变化，"
        "但从站仍在监听、仍应答外部主站读写。\n\n"
        "请求体 `running`：`true` 继续、`false` 暂停；"
        "`slaveId` 给了只暂停该从站，不给则全部从站。"
        "返回 `running` 和 `pausedSlaves` 已暂停列表。"),
    "master_connection": (
        "主站长连接手动连接/断开。\n\n"
        "请求体 `conn` 连接参数、`action` 动作：`connect` 连接、"
        "`disconnect` 断开（断开后自动重连也停，点连接才恢复）。\n\n"
        "注意同 IP:端口共享一条连接，断开会影响共用该连接的全部主站设备。"
        "返回 `ok` 和 `connState` 连接状态。" + _CONN),
    "reset_values": (
        "全部从站点位数值重置为点位配置的初始值（模拟行为重新从初始值跑）。"
        "不改配置，只重置运行数值。返回 `{\"ok\": true}`。"),
    "logs_clear": (
        "清空网页里显示的日志（内存列表），日志文件里的历史保留不动。\n\n"
        "返回 `lastId`，之后增量拉取从这个 id 之后开始。"),
    "master_exchange": (
        "主站调试：手动发送一帧任意功能码，看原始响应。\n\n"
        "请求体：`conn` 连接参数、`fc` 功能码（1 读线圈/2 读离散/"
        "3 读保持/4 读输入/5 写单线圈/6 写单寄存器/15 写多线圈/16 写多寄存器）、"
        "`address` 协议地址、`value` 随功能码变：读类填数量，"
        "写类填要写的值（多写填逗号分隔，如 `1,2,3`）。\n\n"
        "数量故意填超限也会原样发出，方便看从站回的异常码。"
        "返回响应解析结果（数值/异常码/原始报文等）。" + _CONN),
    "slave_test": (
        "添加/编辑从站前测试监听端口是否可用：只试绑定后立即释放，"
        "不真正监听。\n\n"
        "请求体 `port` 端口、`existing_id` 编辑已有从站时带上"
        "（自己占的端口不算冲突）。\n\n"
        "返回 `available` 是否可用和 `text` 中文说明：可用 / 已被本程序从站"
        "占用（同端口可再加不同 Unit ID）/ 被其他程序占用 / 无权限"
        "（特权端口换 1502 等高端口）。"),
    "master_test": (
        "主站调试：测试连接目标地址能不能连上（建立/复用长连接，"
        "成功后连接保持）。\n\n"
        "请求体只有 `conn` 连接参数。返回 `text` 结果说明、"
        "失败时 `error=true`，和 `connState` 连接状态。"
        "只测 TCP 连接通不通，不发 Modbus 报文；"
        "要验证设备应答再用扫描/读点位。" + _CONN),
    "master_scan": (
        "主站调试：扫描一个区的一段地址，一次读回。\n\n"
        "请求体：`conn` 连接参数（`unitId` 是扫描的站号）、`area` 区、"
        "`start` 起始协议地址、`count` 数量（寄存器最多 125、位最多 2000）、"
        "`poll` 是否轮询扫描（前端定时扫时为 true）、"
        "`masterId` 主站设备 id。\n\n"
        "**扫描落盘**：带 `masterId` 且 `poll=false` 的手动扫描，"
        "读到的每个地址会保存为该主站的点位写进配置文件"
        "（刷新/重启不丢，导出也含）；已有同站号同区同地址点位不重复、"
        "不覆盖已设置的名称/小数位/单位/采集间隔；扫描失败只保存扫描范围、"
        "不生成点位。不带 `masterId` 只是临时读一段看值。\n\n"
        "返回 `values` 读到的值数组，及 `addedPoints` 新增点位数、"
        "`existingPoints` 已有点位数。" + _AREA),
    "master_read_points": (
        "主站调试：一次读多个点位（开始轮询/单读都走这里）。\n\n"
        "请求体：`conn` 连接参数、`area` 区、`points` 点位列表"
        "（`[{unitId, address}]`，点位带站号；旧写法 `addresses` 地址数组、"
        "站号用 `conn.unitId`，仍兼容）、`poll` 是否轮询读、"
        "`intervalMs` 指令发送间隔 ms。\n\n"
        "同站号同区地址自动排序去重分段合并成批量读"
        "（相邻间隔不大合并、间隔太大分段，整段不超协议上限），"
        "多站号按站号分组串行发。`intervalMs` 是每发一条指令后等待的毫秒数"
        "（分段/多站号之间），0=不等待；旧字段 `intervalSec` 秒仍兼容。\n\n"
        "注意采集节奏（多久采一次、0=只采一次）是点位的采集间隔 s，"
        "由前端调度，这个接口只负责读这一批。"
        "返回 `values`，键为 `站号:地址`（同时保留旧的纯地址键）。" + _INTERVAL),
    "master_write": (
        "主站调试：写线圈或保持寄存器（离散输入/输入寄存器只读不能写）。\n\n"
        "请求体：`conn` 连接参数（`unitId` 目标站号）、`area` 区"
        "（`coil`/`holding`）、`address` 协议地址、`value` 要写的原始值"
        "（线圈 0/1，寄存器 0~65535；小数位缩放由界面换算，这里是原始值，"
        "如界面写 26.5、点位 1 位小数，这里传 265）。\n\n"
        "值只有收到设备正常响应才算写成功；异常响应/超时返回错误，"
        "旧值保留。写入会记日志（旧值→新值）。" + _CONN),
}
