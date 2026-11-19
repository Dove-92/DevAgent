# 公开故障演示

faults.py包含五个故意触发的异常：缺key、None调用、空列表索引、字符串加整数、读取不存在配置。不是实际事故，也不是修复示例；不得从这里推断生产业务应采用的默认返回值。

`python -m scripts.prepare_bug_demo`只复制公开代码、在data下建立新Git快照，不执行faults.py。真实Traceback由显式集成用例通过既有Docker pytest Runner产生，保存到examples/tracebacks；随后Bug Locator本身只读取固定commit与已有索引，不执行或修改目标代码。
