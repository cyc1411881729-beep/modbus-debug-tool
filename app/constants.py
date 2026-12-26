"""四区、功能码等共享常量。"""

AREAS = ("coil", "discrete", "holding", "input")
COUNT_KEY = {
    "coil": "coilCount",
    "discrete": "discreteCount",
    "holding": "holdingCount",
    "input": "inputCount",
}
AREA_LABEL = {"coil": "线圈", "discrete": "离散输入", "holding": "保持寄存器", "input": "输入寄存器"}
MASTER_WRITABLE = {"coil": True, "discrete": False, "holding": True, "input": False}
BIT_AREAS = {"coil", "discrete"}
LOG_LABEL = {"conn": "连接", "frame": "报文", "write": "写入",
             "error": "异常", "system": "系统", "config": "配置"}
EXCEPTION_TEXT = {
    1: "非法功能码", 2: "非法数据地址（含写只读点位）", 3: "非法数据值",
    4: "从站设备故障", 5: "确认（处理中）", 6: "从站忙", 8: "存储奇偶校验错误",
    10: "网关路径不可用", 11: "网关目标设备无响应",
}
FC_AREA = {1: "coil", 5: "coil", 15: "coil", 2: "discrete",
           3: "holding", 6: "holding", 16: "holding", 4: "input"}
AREA_READ_FC = {"coil": 1, "discrete": 2, "holding": 3, "input": 4}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
