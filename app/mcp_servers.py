"""向后兼容别名：实际实现位于 app.mcp.servers。"""
if __name__ == "__main__":
    import runpy as _runpy
    _runpy.run_module("app.mcp.servers", run_name="__main__")
else:
    import sys as _sys
    from app.mcp import servers as _impl

    _sys.modules[__name__] = _impl
