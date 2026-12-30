"""FastAPI 网页与接口层。"""
import json
import random
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import PROGRAM_VERSION
from .api_docs import API_DESC, OPENAPI_TAGS
from .config.convert import (config_to_yaml, device_to_yaml, master_area_points_to_yaml,
                             master_device_to_yaml, masters_to_yaml, parse_import_text,
                             parse_master_points_yaml_full, parse_master_yaml,
                             parse_masters_yaml, parse_slave_points_yaml_full,
                             parse_slave_template_points, parse_slave_yaml,
                             slave_points_yaml_count,
                             slave_area_points_to_yaml)
from .config.templates import list_slave_templates, read_slave_template
from .constants import AREA_LABEL, AREAS, COUNT_KEY
from .config.yamlio import yaml_dump
from .default_config import EMBEDDED_CONFIG
from . import logs as logs_module
from .logs import log
from .modbus.master import (master_connection, master_exchange, master_read_points,
                             master_scan, master_test, master_write)

STATIC_DIR = Path(__file__).parent / "static"


def _stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _safe_file_part(name):
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "-", str(name or "")).strip("-")
    return cleaned[:40] or "device"


def _attachment(filename):
    """下载文件名区分三种导出：备份 modbus-backup-时间.yaml、
    单设备 modbus-device-设备名-时间.yaml、
    点位 modbus-points-设备名-区名-时间.yaml。"""
    return {"Content-Disposition":
            "attachment; filename*=UTF-8''" + quote(filename)}


def slave_template_yaml(unit_id, port):
    header = (
        "# 用 YAML 添加从站设备：改下面的值，点「校验并添加」即可。也可以粘贴导出的设备 YAML，或导入 .yaml 文件。\n"
        "# protocol: both=Modbus RTU 和 TCP 双协议（默认，同一端口自动识别），tcp=标准 Modbus TCP，rtu=TCP 转 RTU\n"
        "# area: coil 线圈 / discrete 离散输入 / holding 保持寄存器 / input 输入寄存器\n"
        "# behavior: static 固定，或 {kind: increment, interval_sec: 5, step: 1, min: 0, max: 100} 自增（还有 decrement/random/toggle/sine）\n"
        "# counts 只是地址范围（默认点位为空，只有 points 里写的才有）；rtu_crc_check 是否校验 RTU 的 CRC（默认 true）；auto_start 是否自动启动监听（默认 true）\n"
    )
    return header + yaml_dump({"device": {
        "type": "slave",
        "name": "新从站",
        "unit_id": unit_id,
        "port": port,
        "protocol": "both",
        "rtu_crc_check": True,
        "auto_start": True,
        "counts": {"coil": 0, "discrete": 0, "holding": 0, "input": 0},
        "points": [
            {"area": "coil", "address": 0, "name": "电机启动", "value": 1,
             "writable": True, "behavior": "static"},
            {"area": "coil", "address": 1, "name": "急停状态", "value": 0,
             "writable": False, "behavior": "static"},
            {"area": "holding", "address": 10, "name": "产量计数器", "value": 0,
             "writable": True,
             "behavior": {"kind": "increment", "interval_sec": 5, "step": 1, "min": 0, "max": 100}},
        ],
    }})


def master_template_yaml(port=502):
    header = (
        "# 用 YAML 添加主站设备：改下面的值，点「校验并添加」即可。也可以粘贴导出的主站设备 YAML，或导入 .yaml 文件。\n"
        "# host/port 是要连接的地址；主站设备不填 Unit ID，站号在点位上（界面显示 1!40011）\n"
        "# protocol: tcp=标准 Modbus TCP，rtu=TCP 转 RTU；command_interval_ms 设备指令发送间隔 ms（每发一条指令等待该时间才发送下一条，0=不等待）；auto_connect 是否自动连接（开启后启动系统就自动连接设备，并且开始按配置轮询，默认 false）\n"
        "# watch 是点位（默认空，只有写了的才有）：unit_id 站号，address 协议地址（0 起，也可写 \"1!40011\"），\n"
        "# 点位 collect_interval_s 采集间隔 s（最小 0.1，0=只采集一次）；decimals 小数点；unit 工程单位\n"
    )
    return header + yaml_dump({"device": {
        "type": "master",
        "name": "新主站",
        "host": "127.0.0.1",
        "port": port,
        "default_unit_id": 1,
        "protocol": "tcp",
        "timeout_sec": 3,
        "poll_interval_ms": 0,
        "auto_connect": False,
        "watch": [{"area": "holding", "unit_id": 1, "address": 10, "name": "产量计数器",
                   "poll_interval_ms": 0, "decimals": 0, "unit": ""}],
    }})


def create_app(manager):
    from fastapi import Body, FastAPI, Path, Query
    from fastapi.responses import (HTMLResponse, JSONResponse, PlainTextResponse, Response,
                                   StreamingResponse)
    from pydantic import BaseModel, Field
    from typing import Any, Optional

    app = FastAPI(
        title="Modbus 本地调试工具 API",
        version=PROGRAM_VERSION,
        description=(
            "本机 Modbus 调试工具的接口：从站模拟（TCP / RTU over TCP / 双协议）"
            "+ 主站调试（长连接、多站号、广播丢弃）+ 日志与运行数据。\n\n"
            "网页界面和这些接口是同一套功能，界面上的每个操作都能在这里找到"
            "对应接口，自己写脚本调设备也用这套。\n\n"
            "**先看这几条**：\n"
            "- 拿当前配置/数值/运行数据：`GET /api/state`；实时变化订 "
            "`GET /api/events`（SSE）\n"
            "- 导入导出三种范围分清：备份（全部设备）/ 单设备（包含点位）/ "
            "点位（一个区），靠 `export_kind` 区分，选错入口会报错\n"
            "- 导入是替换语义：校验失败不改配置，成功以导入文件为准\n"
            "- 两个间隔别混：设备指令发送间隔单位 ms（0=不等待），"
            "点位采集间隔单位 s（最小 0.1，0=只采集一次）\n"
            "- 主站设备不填 Unit ID，站号在点位上（界面显示 `1!40011`）；"
            "地址一律协议地址 0 起\n"
            "- 错误统一返回 `{\"error\": \"中文说明\"}`，400 参数/校验问题，"
            "404 设备不存在"),
        openapi_tags=OPENAPI_TAGS)
    from fastapi.staticfiles import StaticFiles
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.middleware("http")
    async def no_cache_static(request, call_next):
        # 静态文件不缓存：程序更新后浏览器立刻拿到新界面（曾因缓存旧 JS
        # 导致主站卡片改了却看不到）。index.html 里还带 ?v=版本号 双保险。
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # 请求体模型：字段说明/示例只进 /docs 文档，不改变校验行为
    _CONN_DESC = ("连接参数对象：host IP/主机名（必填）、port 端口（默认 502）、"
                  "unitId 本次请求站号（主站设备不填 Unit ID，站号在点位上）、"
                  "protocol tcp=标准 Modbus TCP / rtu=RTU over TCP、"
                  "timeoutSec 超时秒（0.5~30，默认 3）、id/name 设备 id 与名称"
                  "（带上日志和运行数据能归到该设备）")
    _CONN_EXAMPLE = {"id": "master-abc123", "name": "网关", "host": "192.168.1.10",
                     "port": 502, "unitId": 1, "protocol": "tcp", "timeoutSec": 3}
    _AREA_DESC = ("区：coil 线圈 / discrete 离散输入 / holding 保持寄存器 / "
                  "input 输入寄存器")
    _YAML_DESC = "YAML 文本（粘贴导出文件内容，或读文件后把内容放进来）"

    class ConfigRequest(BaseModel):
        config: dict[str, Any] = Field(
            description="整份配置对象（结构同 GET /api/state 返回的 config："
                        "slaves/points/masters/ui），先改再整份提交")
        quiet: bool = Field(
            False, description="true 时不记配置变更日志（导入类操作内部用）")

    class ImportRequest(BaseModel):
        text: str = Field(max_length=5_000_000,
                          description="备份文件内容（YAML/JSON/CSV，"
                                      "export_kind: backup 的整份备份）")

    class SlaveYamlRequest(BaseModel):
        yaml: str = Field(max_length=5_000_000, description="单从站 YAML 文本"
                          "（export_kind: device，包含点位）")
        existing_id: Optional[str] = Field(
            None, description="给了 = 编辑该从站（点位以导入为准替换）；"
                              "不给 = 新建", examples=["slave-abc123"])

    class DeviceYamlRequest(BaseModel):
        type: str = Field("slave", description="设备类型：slave 从站 / master 主站，"
                                               "要和 YAML 内容一致",
                          examples=["slave", "master"])
        yaml: str = Field(max_length=5_000_000, description="单设备 YAML 文本"
                          "（export_kind: device，包含四区全部点位）")
        existing_id: Optional[str] = Field(
            None, description="给了 = 编辑该设备（点位以导入为准替换，"
                              "文件里没有的删除）；不给 = 新建")

    class MastersYamlRequest(BaseModel):
        yaml: str = Field(max_length=5_000_000,
                          description="全部主站连接 YAML 文本（旧接口）")
        mode: str = Field("append", description="append 追加 / replace 替换全部主站",
                          examples=["append", "replace"])

    class MasterPointsYamlRequest(BaseModel):
        yaml: str = Field(max_length=5_000_000, description="点位 YAML 文本"
                          "（export_kind: points）；导入替换文件涉及的区，"
                          "其他区不动，校验失败不改配置")
        area: str = Field("holding", description="当前选中区，YAML 没写 area 时套用；"
                                                 + _AREA_DESC,
                          examples=["holding"])

    class SlavePointsYamlRequest(BaseModel):
        yaml: str = Field(max_length=5_000_000, description="点位 YAML 文本"
                          "（export_kind: points，可带 count 生成数量）；"
                          "导入替换文件涉及的区，其他区不动")
        area: str = Field("holding", description="当前选中区，YAML 没写 area 时套用；"
                                                 + _AREA_DESC,
                          examples=["holding"])

    class SlaveFromTemplateRequest(BaseModel):
        slave: dict[str, Any] = Field(
            description="图形表单的从站字段（内部格式，字段名同 GET /api/state "
                        "config 里的从站：name/unitId/port/protocol 等）")
        template: str = Field(
            "", description="templates/ 下的模板文件名，空 = 不使用模板（空点位）",
            examples=["默认从站模板.yaml"])

    class SetValueRequest(BaseModel):
        slaveId: str = Field(description="从站 id", examples=["slave-abc123"])
        area: str = Field(description=_AREA_DESC, examples=["holding"])
        address: int = Field(description="协议地址（0 起）", examples=[10])
        value: float = Field(0, description="新值（原始值：线圈/离散 0/1，"
                                            "寄存器 0~65535，小数位缩放不算在这里）",
                             examples=[250])

    class PauseRequest(BaseModel):
        running: bool = Field(True, description="true 继续模拟 / false 暂停模拟"
                                                "（暂停仍监听应答，数值不变）")
        slaveId: Optional[str] = Field(
            None, description="给了只暂停/继续该从站，不给则全部从站")

    class MasterConnectionRequest(BaseModel):
        conn: dict[str, Any] = Field(description=_CONN_DESC,
                                     examples=[_CONN_EXAMPLE])
        action: str = Field("connect",
                            description="connect 连接 / disconnect 断开"
                                        "（断开后自动重连也停）",
                            examples=["connect", "disconnect"])

    class MasterRequest(BaseModel):
        conn: dict[str, Any] = Field(description=_CONN_DESC,
                                     examples=[_CONN_EXAMPLE])
        fc: int = Field(3, description="功能码：1 读线圈/2 读离散/3 读保持/"
                                       "4 读输入/5 写单线圈/6 写单寄存器/"
                                       "15 写多线圈/16 写多寄存器", examples=[3])
        address: int = Field(0, description="协议地址（0 起，0~65535）",
                             examples=[0])
        value: Any = Field("", description="读类填读取数量；写类填要写的值"
                                           "（多写逗号分隔，如 1,2,3）",
                           examples=["10"])

    class MasterTestRequest(BaseModel):
        conn: dict[str, Any] = Field(description=_CONN_DESC,
                                     examples=[_CONN_EXAMPLE])

    class SlaveTestRequest(BaseModel):
        port: int = Field(description="要测试的监听端口（1~65535）",
                          examples=[502])
        existing_id: Optional[str] = Field(
            None, description="编辑已有从站时带上，自己占的端口不算冲突")

    class MasterScanRequest(BaseModel):
        conn: dict[str, Any] = Field(description=_CONN_DESC + "；unitId 是扫描站号",
                                     examples=[_CONN_EXAMPLE])
        area: str = Field(description=_AREA_DESC, examples=["holding"])
        start: int = Field(0, description="扫描起始协议地址（0 起）", examples=[0])
        count: int = Field(10, description="扫描数量（寄存器最多 125，位最多 2000）",
                           examples=[10])
        poll: bool = Field(False, description="是否轮询扫描（前端定时扫时 true；"
                                              "手动扫描 false）")
        # 带 masterId 的手动扫描：读到的地址保存为该主站的点位写进
        # 配置文件（刷新/重启不丢）；不带则只是临时读一段看值。
        masterId: Optional[str] = Field(
            None, description="主站设备 id。带上且 poll=false 时扫描点位落盘"
                              "保存进配置文件；不带只是临时读一段看值")

    class MasterReadPointsRequest(BaseModel):
        conn: dict[str, Any] = Field(description=_CONN_DESC,
                                     examples=[_CONN_EXAMPLE])
        area: str = Field(description=_AREA_DESC, examples=["holding"])
        addresses: list[int] = Field(
            [], description="旧写法：地址数组，站号用 conn.unitId", examples=[[10, 11]])
        points: list[dict[str, Any]] = Field(
            [], description="点位列表 [{unitId, address}]，点位带站号（推荐写法）",
            examples=[[{"unitId": 1, "address": 10}, {"unitId": 2, "address": 10}]])
        poll: bool = Field(False, description="是否轮询读（日志口径区分手动/轮询）")
        intervalMs: float = Field(
            0, description="指令发送间隔 ms：发送完一条指令等待该毫秒才发送下一条"
                           "（分段/多站号之间），0=不等待。注意点位采集间隔是 s，"
                           "最小 0.1、0=只采集一次，由前端调度不在这个接口",
            examples=[100])
        intervalSec: float = Field(0, description="旧版秒字段兼容（前端已改 intervalMs）")

    class MasterWriteRequest(BaseModel):
        conn: dict[str, Any] = Field(description=_CONN_DESC + "；unitId 是目标站号",
                                     examples=[_CONN_EXAMPLE])
        area: str = Field(description="区：只能 coil 线圈 / holding 保持寄存器"
                                      "（离散/输入只读不能写）", examples=["holding"])
        address: int = Field(description="协议地址（0 起）", examples=[10])
        value: float = Field(0, description="要写的原始值（线圈 0/1，寄存器 "
                                            "0~65535；小数位缩放由界面换算）",
                             examples=[265])

    def fail(e, status=400):
        return JSONResponse({"error": str(e)}, status_code=status)

    def point_counts(items):
        counts = {}
        for it in items:
            counts[it["area"]] = counts.get(it["area"], 0) + 1
        summary = "、".join("%s %d 个" % (AREA_LABEL[a], counts.get(a, 0))
                             for a in AREAS)
        return counts, summary

    @app.exception_handler(ValueError)
    async def value_error_handler(_request, exc):
        return fail(exc)

    @app.exception_handler(OSError)
    async def os_error_handler(_request, exc):
        return fail(exc)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index():
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        html = html.replace("__PROGRAM_VERSION__", PROGRAM_VERSION)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/index.html", response_class=HTMLResponse, include_in_schema=False)
    def index_html():
        return index()

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response(status_code=204)

    @app.get("/api/state", summary="当前配置、实时数值和运行状态", tags=['系统/状态', '运行数据'], description=API_DESC['state'])
    def api_state():
        return manager.state()

    @app.get("/api/config.yaml", summary="备份：导出全部设备整份配置 YAML", tags=['导入导出'], description=API_DESC['config_yaml'])
    def api_config_yaml():
        return PlainTextResponse(
            config_to_yaml(manager.config),
            media_type="text/yaml; charset=utf-8",
            headers=_attachment("modbus-backup-%s.yaml" % _stamp()))

    @app.get("/api/masters.yaml", summary="导出主站连接 YAML（含扫描/指令发送间隔/点位设置）", tags=['导入导出'], description=API_DESC['masters_yaml_get'])
    def api_masters_yaml_export():
        return PlainTextResponse(
            masters_to_yaml(manager.config["masters"]),
            media_type="text/yaml; charset=utf-8",
            headers=_attachment("modbus-masters-%s.yaml" % _stamp()))

    @app.get("/api/slaves/{slave_id}.yaml", summary="导出单设备（包含点位）YAML", tags=['导入导出'], description=API_DESC['slave_yaml_get'])
    def api_slave_yaml_export(slave_id: str = Path(description="从站 id")):
        slave = next((s for s in manager.config["slaves"] if s["id"] == slave_id), None)
        if slave is None:
            return fail("从站不存在", 404)
        return PlainTextResponse(
            device_to_yaml(slave, manager.config["points"]),
            media_type="text/yaml; charset=utf-8",
            headers=_attachment("modbus-device-%s-%s.yaml"
                                % (_safe_file_part(slave["name"]), _stamp())))

    @app.get("/api/slave-template", summary="添加从站的 YAML 模板", tags=['模板'], description=API_DESC['slave_template'])
    def api_slave_template(
            unit_id: int = Query(1, ge=1, le=247, description="预填站号（1~247）"),
            port: int = Query(502, ge=1, le=65535, description="预填监听端口")):
        return {"yaml": slave_template_yaml(unit_id, port)}

    @app.get("/api/device-template", summary="添加设备的 YAML 模板（type=slave|master）", tags=['模板'], description=API_DESC['device_template'])
    def api_device_template(
            type: str = Query("slave", description="设备类型：slave 从站 / master 主站",
                              examples=["slave", "master"]),
            unit_id: int = Query(1, ge=1, le=247, description="预填站号（从站用）"),
            port: int = Query(502, ge=1, le=65535, description="预填端口")):
        if type == "master":
            return {"yaml": master_template_yaml(port)}
        if type != "slave":
            raise ValueError("type 只能是 slave（从站）或 master（主站）")
        return {"yaml": slave_template_yaml(unit_id, port)}

    @app.get("/api/devices/{device_type}/{device_id}.yaml", summary="导出单设备（包含点位）YAML（主站/从站）", tags=['导入导出'], description=API_DESC['device_yaml_get'])
    def api_device_yaml_export(
            device_type: str = Path(description="设备类型：slave 从站 / master 主站",
                                    examples=["slave", "master"]),
            device_id: str = Path(description="设备 id（从 GET /api/state 的 config 里取）")):
        if device_type == "slave":
            slave = next((s for s in manager.config["slaves"] if s["id"] == device_id), None)
            if slave is None:
                return fail("从站设备不存在", 404)
            return PlainTextResponse(
                device_to_yaml(slave, manager.config["points"]),
                media_type="text/yaml; charset=utf-8",
                headers=_attachment("modbus-device-%s-%s.yaml"
                                    % (_safe_file_part(slave["name"]), _stamp())))
        if device_type == "master":
            master = next((m for m in manager.config["masters"] if m["id"] == device_id), None)
            if master is None:
                return fail("主站设备不存在", 404)
            return PlainTextResponse(
                master_device_to_yaml(master), media_type="text/yaml; charset=utf-8",
                headers=_attachment("modbus-device-%s-%s.yaml"
                                    % (_safe_file_part(master["name"]), _stamp())))
        return fail("设备类型只能是 slave 或 master", 404)

    @app.get("/api/masters/{master_id}/points.yaml",
             summary="导出点位：一台主站设备一个区的点位 YAML", tags=['导入导出'], description=API_DESC['master_points_get'])
    def api_master_points_yaml_export(
            master_id: str = Path(description="主站设备 id"),
            area: str = Query("holding", description="区：coil 线圈 / discrete 离散输入 / "
                                                     "holding 保持寄存器 / input 输入寄存器",
                              examples=["holding"])):
        if area not in AREAS:
            return fail("area 只能是 coil / discrete / holding / input")
        master = next((m for m in manager.config["masters"] if m["id"] == master_id), None)
        if master is None:
            return fail("主站设备不存在", 404)
        return PlainTextResponse(
            master_area_points_to_yaml(master, area),
            media_type="text/yaml; charset=utf-8",
            headers=_attachment("modbus-points-%s-%s-%s.yaml"
                                % (_safe_file_part(master["name"]),
                                   AREA_LABEL[area], _stamp())))

    @app.post("/api/masters/{master_id}/points-yaml",
              summary="导入点位到一台主站设备（文件涉及的区以导入为准替换，其他区不动）", tags=['导入导出'], description=API_DESC['master_points_post'])
    def api_master_points_yaml_import(
            master_id: str = Path(description="主站设备 id"),
            req: MasterPointsYamlRequest = Body(...)):
        if req.area not in AREAS:
            raise ValueError("area 只能是 coil / discrete / holding / input。")
        # 先整文件严格解析校验，非法直接报错、不写配置
        current_master = next((m for m in manager.config["masters"]
                               if m["id"] == master_id), None)
        entries, areas = parse_master_points_yaml_full(
            req.yaml, default_area=req.area,
            default_unit=(current_master or {}).get("defaultUnitId", 1))
        with manager.lock:
            current = json.loads(json.dumps(manager.config))
            master = next((m for m in current["masters"] if m["id"] == master_id), None)
            if master is None:
                raise ValueError("要导入点位的主站设备不存在了，刷新页面再试")
            # 替换语义：文件涉及的区先删现有全部点位，再以导入文件为准；
            # 文件没涉及的区不动。本区导出文件只含当前区，所以只替换当前区。
            old_in_areas = [w for w in master["watch"] if w["area"] in areas]
            imported_keys = {(e["unitId"], e["area"], e["address"]) for e in entries}
            deleted = sum(1 for w in old_in_areas
                          if (w.get("unitId", 1), w["area"], w["address"]) not in imported_keys)
            kept_ids = {(w.get("unitId", 1), w["area"], w["address"]): w["id"]
                        for w in old_in_areas}
            master["watch"] = [w for w in master["watch"]
                               if w["area"] not in areas] + [
                dict(entry, id=kept_ids.get((entry["unitId"], entry["area"], entry["address"]))
                     or "watch-" + "".join(
                         random.choice("abcdefghijklmnopqrstuvwxyz0123456789")
                         for _ in range(8)))
                for entry in entries]
            cfg, warnings = manager.apply_config(current, quiet=True)
            area_counts = {}
            for entry in entries:
                area_counts[entry["area"]] = area_counts.get(entry["area"], 0) + 1
            summary = "、".join("%s %d 个" % (AREA_LABEL[a], area_counts.get(a, 0))
                                 for a in AREAS if a in areas) or "0 个"
            log("config", "已导入点位到主站「%s」：%s（替换导入，删除旧点位 %d 个，"
                "文件没涉及的区不动）" % (master["name"], summary, deleted),
                master_id=master["id"], port=master["port"])
            return {"ok": True, "config": cfg, "warnings": warnings,
                    "imported": len(entries), "deleted": deleted,
                    "areaCounts": area_counts, "summary": summary}

    @app.get("/api/slaves/{slave_id}/points.yaml",
             summary="导出点位：一台从站一个区的点位 YAML", tags=['导入导出'], description=API_DESC['slave_points_get'])
    def api_slave_points_yaml_export(
            slave_id: str = Path(description="从站 id"),
            area: str = Query("holding", description="区：coil 线圈 / discrete 离散输入 / "
                                                     "holding 保持寄存器 / input 输入寄存器",
                              examples=["holding"])):
        if area not in AREAS:
            return fail("area 只能是 coil / discrete / holding / input")
        slave = next((x for x in manager.config["slaves"] if x["id"] == slave_id), None)
        if slave is None:
            return fail("从站设备不存在", 404)
        return PlainTextResponse(
            slave_area_points_to_yaml(slave, manager.config["points"], area),
            media_type="text/yaml; charset=utf-8",
            headers=_attachment("modbus-points-%s-%s-%s.yaml"
                                % (_safe_file_part(slave["name"]),
                                   AREA_LABEL[area], _stamp())))

    @app.post("/api/slaves/{slave_id}/points-yaml",
              summary="导入点位到一台从站（文件涉及的区以导入为准替换，其他区不动）", tags=['导入导出'], description=API_DESC['slave_points_post'])
    def api_slave_points_yaml_import(
            slave_id: str = Path(description="从站 id"),
            req: SlavePointsYamlRequest = Body(...)):
        if req.area not in AREAS:
            raise ValueError("area 只能是 coil / discrete / holding / input。")
        # 先整文件严格解析校验，非法直接报错、不写配置（前端保留粘贴文本）
        entries, areas = parse_slave_points_yaml_full(req.yaml, default_area=req.area)
        file_count = slave_points_yaml_count(req.yaml)
        with manager.lock:
            current = json.loads(json.dumps(manager.config))
            slave = next((x for x in current["slaves"] if x["id"] == slave_id), None)
            if slave is None:
                raise ValueError("要导入点位的从站设备不存在了，刷新页面再试")
            old_in_areas = [pt for pt in current["points"]
                            if pt["slaveId"] == slave_id and pt["area"] in areas]
            imported_keys = {(e["area"], e["address"]) for e in entries}
            deleted = sum(1 for pt in old_in_areas
                          if (pt["area"], pt["address"]) not in imported_keys)
            kept_ids = {(pt["area"], pt["address"]): pt["id"] for pt in old_in_areas}
            new_points = []
            for entry in entries:
                point = dict(entry)
                point["id"] = kept_ids.get((entry["area"], entry["address"])) or \
                    "pt-" + "".join(random.choice(
                        "abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
                point["slaveId"] = slave_id
                new_points.append(point)
                # 地址范围自动扩到够用，绝不丢点位
                ck = COUNT_KEY[entry["area"]]
                if slave[ck] <= entry["address"]:
                    slave[ck] = entry["address"] + 1
            # count 是本区生成点位数量：文件写了就按文件（覆盖点位地址
            # 超出时自动扩）；没写 count 且 points 为空 = 清空本区
            # （生成数量归 0）；没写 count 且有点位则保持原生成数量。
            for area in areas:
                ck = COUNT_KEY[area]
                if file_count is not None and area == req.area:
                    slave[ck] = file_count
                elif not entries:
                    slave[ck] = 0
                for entry in entries:
                    if entry["area"] == area and slave[ck] <= entry["address"]:
                        slave[ck] = entry["address"] + 1
            current["points"] = [pt for pt in current["points"]
                                 if not (pt["slaveId"] == slave_id
                                         and pt["area"] in areas)] + new_points
            cfg, warnings = manager.apply_config(current, quiet=True)
            saved_slave = next(x for x in cfg["slaves"] if x["id"] == slave_id)
            area_counts = {a: saved_slave[COUNT_KEY[a]] for a in areas}
            summary = "、".join("%s %d 个" % (AREA_LABEL[a], area_counts.get(a, 0))
                                 for a in AREAS if a in areas) or "0 个"
            log("config", "已导入点位到从站「%s」：%s（替换导入，删除旧点位 %d 个，"
                "文件没涉及的区不动）" % (slave["name"], summary, deleted),
                slave_id=slave["id"], port=slave["port"])
            return {"ok": True, "config": cfg, "warnings": warnings,
                    "imported": len(entries), "deleted": deleted,
                    "areaCounts": area_counts, "summary": summary}

    @app.get("/api/slave-templates",
             summary="新增从站可选的点位模板（项目根 templates/ 目录）", tags=['模板'], description=API_DESC['slave_templates'])
    def api_slave_templates():
        return {"templates": list_slave_templates()}

    @app.post("/api/slaves/from-template",
              summary="新建从站并套用点位模板（template 为空则空点位）", tags=['模板', '设备管理'], description=API_DESC['slave_from_template'])
    def api_slave_from_template(req: SlaveFromTemplateRequest):
        entries, template_counts = [], {}
        if req.template:
            entries, template_counts = parse_slave_template_points(
                read_slave_template(req.template))
        with manager.lock:
            current = json.loads(json.dumps(manager.config))
            slave = dict(req.slave or {})
            slave["id"] = "slave-" + "".join(
                random.choice("abcdefghijklmnopqrstuvwxyz0123456789")
                for _ in range(8))
            # 先用 sanitize 校验从站字段（unit/port/协议/开关）
            probe = {"version": 1, "webPort": current.get("webPort", 8080),
                     "slaves": [slave], "points": [], "masters": []}
            from .config.model import sanitize_config as _sanitize
            slave = _sanitize(probe)["slaves"][0]
            dup = next((x for x in current["slaves"]
                        if x["unitId"] == slave["unitId"]
                        and x["port"] == slave["port"]), None)
            if dup:
                raise ValueError("端口 %d 上已经有 Unit ID %d 的从站「%s」。"
                                 "同端口换 unit_id，或换 port。"
                                 % (slave["port"], slave["unitId"], dup["name"]))
            # 模板 counts 决定每区生成多少个点位（与表单填的数量取大）；
            # 存储只存 counts + points 覆盖配置，不展开 3126 个点位落盘。
            for area in AREAS:
                ck = COUNT_KEY[area]
                slave[ck] = max(slave[ck], template_counts.get(area, 0))
            points = []
            for entry in entries:
                point = dict(entry)
                point["id"] = "pt-" + "".join(
                    random.choice("abcdefghijklmnopqrstuvwxyz0123456789")
                    for _ in range(8))
                point["slaveId"] = slave["id"]
                points.append(point)
                ck = COUNT_KEY[entry["area"]]
                if slave[ck] <= entry["address"]:
                    slave[ck] = entry["address"] + 1
            current["slaves"].append(slave)
            current["points"].extend(points)
            current["ui"]["slaveId"] = slave["id"]
            cfg, warnings = manager.apply_config(current, quiet=True)
            saved_slave = next(x for x in cfg["slaves"] if x["id"] == slave["id"])
            counts = {a: saved_slave[COUNT_KEY[a]] for a in AREAS}
            summary = "、".join("%s %d 个" % (AREA_LABEL[a], counts[a])
                                 for a in AREAS)
            log("config", "已添加从站「%s」Unit %d 端口 %d%s（点位：%s）"
                % (slave["name"], slave["unitId"], slave["port"],
                   "，套用模板 templates/%s" % req.template if req.template else "",
                   summary),
                slave_id=slave["id"], port=slave["port"])
            return {"ok": True, "config": cfg, "warnings": warnings,
                    "slaveId": slave["id"], "pointCounts": counts,
                    "summary": summary, "template": req.template}

    @app.get("/api/logs", summary="增量拉取日志（带 slaveId/masterId 和时间戳）", tags=['日志'], description=API_DESC['logs_get'])
    def api_logs(since: int = Query(0, description="上次拿到的最后一条日志 id，"
                                                    "只返回比它新的；0 返回最近一批")):
        return logs_module.LOGGER.since(since)

    @app.get("/api/events", summary="SSE 推送：状态变化和日志实时推送（前端不再轮询）",
             tags=['实时推送（SSE）'], description=API_DESC['events'])
    def api_events():
        import hashlib
        import queue as queue_module

        def gen():
            q = logs_module.LOGGER.subscribe() if logs_module.LOGGER else queue_module.Queue()
            last_hash = ""
            last_beat = 0.0
            try:
                # 先推一份当前状态和最近日志，前端打开页面即有数据
                backlog = logs_module.LOGGER.since(0) if logs_module.LOGGER else {"entries": [], "lastId": 0}
                yield "event: logs\ndata: %s\n\n" % json.dumps(backlog, ensure_ascii=False)
                while True:
                    try:
                        entry = q.get(timeout=0.5)
                        # 日志节流合并：200ms 内积压的日志攒成一批再推，
                        # 广播洪水时不逐条轰前端（前端再 rAF 合并渲染）
                        batch = [entry]
                        import time as _t
                        deadline = _t.monotonic() + 0.2
                        while _t.monotonic() < deadline:
                            try:
                                batch.append(q.get(
                                    timeout=max(0.01, deadline - _t.monotonic())))
                            except queue_module.Empty:
                                break
                        yield "".join(
                            "event: log\ndata: %s\n\n"
                            % json.dumps(e, ensure_ascii=False) for e in batch)
                    except queue_module.Empty:
                        pass
                    state = manager.state()
                    digest = hashlib.md5(json.dumps(state, ensure_ascii=False,
                                                     sort_keys=True, default=str).encode()).hexdigest()
                    if digest != last_hash:
                        last_hash = digest
                        yield "event: state\ndata: %s\n\n" % json.dumps(state, ensure_ascii=False)
                    import time as _time
                    if _time.monotonic() - last_beat > 15:
                        last_beat = _time.monotonic()
                        yield ": heartbeat\n\n"
            finally:
                if logs_module.LOGGER:
                    logs_module.LOGGER.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                        headers={"Cache-Control": "no-cache",
                                 "X-Accel-Buffering": "no"})

    @app.get("/api/logs/export", summary="导出日志文本（可按从站/连接过滤，带 Δ 时间差）", tags=['日志'], description=API_DESC['logs_export'])
    def api_logs_export(
            slave_id: str = Query("", description="只导该从站的日志，不填导全部"),
            master_id: str = Query("", description="只导该主站的日志，不填导全部")):
        port = None
        if slave_id:
            slave = next((s for s in manager.config["slaves"] if s["id"] == slave_id), None)
            port = slave["port"] if slave else None
        return PlainTextResponse(
            logs_module.LOGGER.export_text(slave_id=slave_id or None,
                               master_id=master_id or None, port=port),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="modbus_log.txt"'})

    @app.post("/api/config", summary="保存整份配置（立即生效并写 YAML 文件）", tags=['设备管理', '点位管理'], description=API_DESC['config_post'])
    def api_save_config(req: ConfigRequest):
        cfg, warnings = manager.apply_config(req.config, quiet=req.quiet)
        return {"ok": True, "config": cfg, "warnings": warnings,
                "configRev": manager.config_rev}

    @app.post("/api/reset", summary="恢复程序内嵌的示例配置", tags=['系统/状态'], description=API_DESC['reset'])
    def api_reset():
        cfg, warnings = manager.apply_config(json.loads(json.dumps(EMBEDDED_CONFIG)))
        log("config", "已恢复示例配置")
        return {"ok": True, "config": cfg, "warnings": warnings}

    @app.post("/api/import", summary="恢复：导入备份整份配置（YAML/JSON/CSV，替换当前配置）", tags=['导入导出'], description=API_DESC['import_backup'])
    def api_import(req: ImportRequest):
        cfg = parse_import_text(req.text)
        cfg, warnings = manager.apply_config(cfg)
        log("config", "恢复完成：%d 个从站、%d 个点位、%d 个主站连接"
            % (len(cfg["slaves"]), len(cfg["points"]), len(cfg["masters"])))
        return {"ok": True, "config": cfg, "warnings": warnings}

    @app.post("/api/slave-yaml", summary="导入单设备（包含点位）：添加/编辑单个从站", tags=['导入导出', '设备管理'], description=API_DESC['slave_yaml_post'])
    def api_slave_yaml(req: SlaveYamlRequest):
        slave, points = parse_slave_yaml(req.yaml)
        with manager.lock:
            current = json.loads(json.dumps(manager.config))
            existing = None
            if req.existing_id:
                existing = next((s for s in current["slaves"] if s["id"] == req.existing_id), None)
                if existing is None:
                    raise ValueError("要编辑的从站不存在了，刷新页面再试")
            if existing is not None:
                slave["id"] = existing["id"]
            else:
                slave["id"] = "slave-" + "".join(
                    random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
            for p in points:
                p["slaveId"] = slave["id"]
            dup = next((s for s in current["slaves"]
                        if s["id"] != slave["id"] and s["unitId"] == slave["unitId"]
                        and s["port"] == slave["port"]), None)
            if dup:
                raise ValueError("端口 %d 上已经有 Unit ID %d 的从站「%s」。同端口换 unit_id，或换 port。"
                                 % (slave["port"], slave["unitId"], dup["name"]))
            if existing is not None:
                current["slaves"] = [slave if s["id"] == slave["id"] else s
                                     for s in current["slaves"]]
            else:
                current["slaves"].append(slave)
            # 替换语义：已有设备的全部区点位以导入文件为准，文件里没有的删除
            old_keys = {(p["area"], p["address"]) for p in current["points"]
                        if p["slaveId"] == slave["id"]}
            deleted = len(old_keys - {(p["area"], p["address"]) for p in points})
            current["points"] = [p for p in current["points"] if p["slaveId"] != slave["id"]] + points
            current["ui"]["slaveId"] = slave["id"]
            cfg, warnings = manager.apply_config(current, quiet=True)
            saved_slave = next(x for x in cfg["slaves"] if x["id"] == slave["id"])
            counts = {a: saved_slave[COUNT_KEY[a]] for a in AREAS}
            summary = "、".join("%s %d 个" % (AREA_LABEL[a], counts[a])
                                 for a in AREAS)
            log("config", "%s从站「%s」Unit %d 端口 %d（YAML，点位以导入为准：%s，"
                "删除旧点位 %d 个）"
                % ("已按 YAML 保存" if existing else "已添加", slave["name"],
                   slave["unitId"], slave["port"], summary, deleted),
                slave_id=slave["id"], port=slave["port"])
            return {"ok": True, "config": cfg, "warnings": warnings,
                    "slaveId": slave["id"], "pointCounts": counts,
                    "deleted": deleted, "summary": summary}


    @app.post("/api/device-yaml", summary="导入单设备（包含点位）：添加/编辑单个设备（type=slave|master）", tags=['导入导出', '设备管理'], description=API_DESC['device_yaml_post'])
    def api_device_yaml(req: DeviceYamlRequest):
        if req.type == "slave":
            result = api_slave_yaml(SlaveYamlRequest(yaml=req.yaml, existing_id=req.existing_id))
            result["deviceType"] = "slave"
            result["deviceId"] = result.get("slaveId")
            return result
        if req.type != "master":
            raise ValueError("type 只能是 slave（从站）或 master（主站）")
        master = parse_master_yaml(req.yaml)
        with manager.lock:
            current = json.loads(json.dumps(manager.config))
            existing = None
            if req.existing_id:
                existing = next((m for m in current["masters"] if m["id"] == req.existing_id), None)
                if existing is None:
                    raise ValueError("要编辑的主站设备不存在了，刷新页面再试")
            deleted = 0
            if existing is not None:
                master["id"] = existing["id"]
                # 替换语义：全部区点位以导入文件为准，文件里没有的区/点位删除
                # （没写 watch 就是点位清空）。扫描范围不是点位，没写时保留原范围。
                if "scan" not in req.yaml:
                    master["scan"] = existing["scan"]
                old_keys = {(w.get("unitId", 1), w["area"], w["address"])
                            for w in existing["watch"]}
                deleted = len(old_keys - {(w.get("unitId", 1), w["area"], w["address"])
                                           for w in master["watch"]})
                current["masters"] = [master if m["id"] == master["id"] else m
                                      for m in current["masters"]]
            else:
                master["id"] = "master-" + "".join(
                    random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
                current["masters"].append(master)
            current["ui"]["masterId"] = master["id"]
            cfg, warnings = manager.apply_config(current, quiet=True)
            counts, summary = point_counts(master["watch"])
            log("config", "%s主站设备「%s」连接 %s:%d（YAML，点位以导入为准：%s，"
                "删除旧点位 %d 个）"
                % ("已按 YAML 保存" if existing else "已添加", master["name"],
                   master["host"], master["port"], summary, deleted),
                master_id=master["id"], port=master["port"])
            return {"ok": True, "config": cfg, "warnings": warnings,
                    "deviceType": "master", "deviceId": master["id"],
                    "masterId": master["id"], "pointCounts": counts,
                    "deleted": deleted, "summary": summary}

    @app.post("/api/masters-yaml", summary="导入主站连接 YAML（追加或替换）", tags=['导入导出'], description=API_DESC['masters_yaml_post'])
    def api_masters_yaml(req: MastersYamlRequest):
        imported = parse_masters_yaml(req.yaml)
        with manager.lock:
            current = json.loads(json.dumps(manager.config))
            if req.mode == "replace":
                current["masters"] = imported
            else:
                existing_ids = {m["id"] for m in current["masters"]}
                for m in imported:
                    if m["id"] in existing_ids:
                        m["id"] = "master-" + "".join(
                            random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
                    current["masters"].append(m)
            if imported:
                current["ui"]["masterId"] = imported[0]["id"]
            cfg, warnings = manager.apply_config(current, quiet=True)
            log("config", "已%s导入 %d 个主站连接（含扫描/轮询/点位设置设置）"
                % ("替换" if req.mode == "replace" else "追加", len(imported)),
                master_id=imported[0]["id"] if imported else None)
            return {"ok": True, "config": cfg, "warnings": warnings}

    @app.post("/api/set", summary="本地网页改值", tags=['点位管理', '从站模拟'], description=API_DESC['set_value'])
    def api_set(req: SetValueRequest):
        return {"ok": True, "value": manager.set_value(req.slaveId, req.area, req.address, req.value)}

    @app.post("/api/pause", summary="暂停/继续模拟（带 slaveId 只暂停该从站）", tags=['从站模拟'], description=API_DESC['pause'])
    def api_pause(req: PauseRequest):
        if req.slaveId:
            slave = manager.slaves.get(req.slaveId)
            if slave is None:
                raise ValueError("从站不存在")
            if req.running:
                manager.paused_slaves.discard(req.slaveId)
            else:
                manager.paused_slaves.add(req.slaveId)
            log("system", "从站「%s」模拟已%s（仍在监听）"
                % (slave.name, "继续" if req.running else "暂停"),
                slave_id=slave.id, port=slave.port)
            return {"ok": True, "running": manager.running,
                    "pausedSlaves": sorted(manager.paused_slaves)}
        manager.running = req.running
        log("system", "模拟已继续" if manager.running else "模拟已暂停（从站仍在监听）")
        return {"ok": True, "running": manager.running,
                "pausedSlaves": sorted(manager.paused_slaves)}

    @app.post("/api/master/connection", summary="主站长连接手动断开/连接", tags=['主站调试'], description=API_DESC['master_connection'])
    def api_master_connection(req: MasterConnectionRequest):
        return master_connection(req.conn, req.action)

    @app.post("/api/reset-values", summary="数值重置为点位初始值", tags=['点位管理', '从站模拟'], description=API_DESC['reset_values'])
    def api_reset_values():
        manager.reset_values()
        return {"ok": True}

    @app.post("/api/logs/clear", summary="清空网页日志（日志文件历史保留）", tags=['日志'], description=API_DESC['logs_clear'])
    def api_logs_clear():
        last_id = logs_module.LOGGER.clear()
        log("system", "日志已清空（日志文件历史保留）")
        return {"ok": True, "lastId": last_id}

    @app.post("/api/master", summary="主站调试：发送一帧任意功能码", tags=['主站调试'], description=API_DESC['master_exchange'])
    def api_master(req: MasterRequest):
        return master_exchange(req.conn, req.fc, req.address, req.value)

    @app.post("/api/slave-test", summary="添加/编辑从站时测试监听端口是否可用", tags=['从站模拟'], description=API_DESC['slave_test'])
    def api_slave_test(req: SlaveTestRequest):
        return manager.test_slave_port(req.port, req.existing_id)

    @app.post("/api/master-test", summary="主站调试：测试连接", tags=['主站调试'], description=API_DESC['master_test'])
    def api_master_test(req: MasterTestRequest):
        return master_test(req.conn)

    @app.post("/api/master/scan",
              summary="主站调试：扫描一个区域（带 masterId 时扫描点位保存进配置文件）", tags=['主站调试'], description=API_DESC['master_scan'])
    def api_master_scan(req: MasterScanRequest):
        result = master_scan(req.conn, req.area, req.start, req.count, poll=req.poll)
        result["addedPoints"] = 0
        result["existingPoints"] = 0
        if not req.masterId or req.poll:
            return result
        # 手动扫描落盘：扫描范围（起始/数量/Unit）保存，读到的每个地址
        # 成为配置里的点位（watch），刷新页面/重启程序都还在，导出也含。
        # 已有的同 Unit+同区+同地址点位不重复添加、不覆盖用户已设置的
        # 名称/小数点/单位/轮询间隔。扫描失败只保存范围，不生成点位。
        try:
            unit_id = int(round(float(req.conn.get("unitId", 1))))
        except (TypeError, ValueError):
            unit_id = 1
        unit_id = max(0, min(247, unit_id))
        with manager.lock:
            current = json.loads(json.dumps(manager.config))
            master = next((m for m in current["masters"]
                           if m["id"] == req.masterId), None)
            if master is None:
                return result
            master["scan"][req.area] = {"start": req.start, "count": req.count}
            master["defaultUnitId"] = unit_id
            added = existing = 0
            if not result.get("error"):
                have = {(w.get("unitId", 1), w["area"], w["address"])
                        for w in master["watch"]}
                for i in range(len(result.get("values") or [])):
                    address = req.start + i
                    if (unit_id, req.area, address) in have:
                        existing += 1
                        continue
                    master["watch"].append({
                        "id": "watch-" + "".join(
                            random.choice("abcdefghijklmnopqrstuvwxyz0123456789")
                            for _ in range(8)),
                        "area": req.area, "unitId": unit_id,
                        "address": address, "name": "",
                        "collectIntervalSec": 0, "decimals": 0, "unit": ""})
                    have.add((unit_id, req.area, address))
                    added += 1
            cfg, warnings = manager.apply_config(current, quiet=True)
            result["addedPoints"] = added
            result["existingPoints"] = existing
            result["config"] = cfg
            result["warnings"] = warnings
            if added or existing:
                log("config", "扫描%s Unit %d 地址 %d 起 %d 点：新增点位 %d 个"
                    "已保存到配置文件（刷新不丢），已有 %d 个保留原设置"
                    % (AREA_LABEL[req.area], unit_id, req.start, req.count,
                       added, existing),
                    master_id=master["id"], port=master["port"])
        return result

    @app.post("/api/master/read-points",
              summary="主站调试：一次读多个点位（同间隔同 Unit 合并，points 带站号）", tags=['主站调试'], description=API_DESC['master_read_points'])
    def api_master_read_points(req: MasterReadPointsRequest):
        return master_read_points(req.conn, req.area, req.addresses, poll=req.poll, points=req.points, interval_sec=(req.intervalMs / 1000.0 if req.intervalMs else req.intervalSec))

    @app.post("/api/master/write", summary="主站调试：写线圈/保持寄存器", tags=['主站调试'], description=API_DESC['master_write'])
    def api_master_write(req: MasterWriteRequest):
        return master_write(req.conn, req.area, req.address, req.value)

    return app
