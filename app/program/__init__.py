"""编译范式：Agent 即编译器。

工件（program artifact）= 一份可复执行的图程序，是「一次会话的交付物」。
格式复用项目既有的 graph_config.json 拓扑约定，扩展四个字段：
budget（预算）/ tier（模型档位）/ acceptance（验收契约）/ provenance（溯源）。

设计纪律：工件只描述拓扑 + 在节点属性里声明模型档位与验证门；行为
（handler）仍由引擎代码注册——与现有「配置描述拓扑 + 代码注册行为」约定一致，
不另起炉灶。执行直接复用 SynapseGraph，interrupt/resume/熔断/写承诺门全部继承。
"""

from app.program.schema import (
    Acceptance,
    Budget,
    NodeSpec,
    ProgramArtifact,
    Provenance,
    load_artifact,
)
from app.program.runner import ProgramRegistry, ProgramRunner

__all__ = [
    "ProgramArtifact",
    "NodeSpec",
    "Budget",
    "Acceptance",
    "Provenance",
    "load_artifact",
    "ProgramRunner",
    "ProgramRegistry",
]
