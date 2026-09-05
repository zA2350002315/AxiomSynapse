"""memory-tidy-report 程序验收 smoke：确定性前提——memory_tidy 可运行且产出可汇报。

由验收门经 sandbox run_file 执行（pass 条件：脚本零退出）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.tools_builtin import memory_tidy

r = memory_tidy(dry_run=True)
assert isinstance(r, str), f"memory_tidy 应返回字符串，实际 {type(r)}"
assert len(r) > 20, f"产出过短，不像体检报告：{r[:80]!r}"
print("memory_tidy ok:", r[:100].replace("\n", " "))
