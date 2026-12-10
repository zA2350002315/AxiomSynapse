"""向后兼容别名：实际实现位于 app.a2a.mcp_server。"""
if __name__ == "__main__":
    import runpy as _runpy
    _runpy.run_module("app.a2a.mcp_server", run_name="__main__")
else:
    import sys as _sys
    from app.a2a import mcp_server as _impl

    _sys.modules[__name__] = _impl
