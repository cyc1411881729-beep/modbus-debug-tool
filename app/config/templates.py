"""从站新建点位模板：项目根 templates/ 目录下的 .yaml 文件。

新增从站时可选择模板（默认选中「默认从站模板」），按模板生成点位；
用户可自己往 templates/ 里加模板文件，刷新页面即可选到。
模板格式与从站设备 YAML 相同（device: 下 points），或只有 points: 列表；
设备名称/Unit ID/端口/协议以新建表单为准，模板只提供点位。
可用环境变量 MODBUS_TEMPLATES_DIR 改模板目录（自检隔离用）。
"""
import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_TEMPLATE_FILE = "默认从站模板.yaml"


def templates_dir():
    override = os.environ.get("MODBUS_TEMPLATES_DIR")
    return Path(override) if override else ROOT_DIR / "templates"


def list_slave_templates():
    """[{file, name, default}]，默认模板排第一，其余按文件名。"""
    folder = templates_dir()
    files = []
    if folder.is_dir():
        files = sorted(
            (p.name for p in folder.iterdir()
             if p.is_file() and p.suffix.lower() in (".yaml", ".yml")),
            key=lambda n: (n != DEFAULT_TEMPLATE_FILE, n))
    return [{"file": name,
             "name": Path(name).stem,
             "default": name == DEFAULT_TEMPLATE_FILE} for name in files]


def read_slave_template(filename):
    """读模板文件文本；只允许 templates/ 目录内的 .yaml 文件名。"""
    name = Path(str(filename or "")).name
    if not name or Path(name).suffix.lower() not in (".yaml", ".yml"):
        raise ValueError("模板文件名不对：%s" % filename)
    path = templates_dir() / name
    if not path.is_file():
        raise ValueError("模板文件不存在：templates/%s（刷新页面重新选）" % name)
    return path.read_text(encoding="utf-8")
