"""向后兼容别名：实际实现位于 app.services.agent_worker。"""
if __name__ == "__main__":
    import runpy as _runpy
    _runpy.run_module("app.services.agent_worker", run_name="__main__")
else:
    import sys as _sys
    from app.services import agent_worker as _impl

    _sys.modules[__name__] = _impl
