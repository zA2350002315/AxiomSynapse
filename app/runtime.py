"""向后兼容别名：实际实现位于 app.infra.runtime。"""
if __name__ == "__main__":
    import runpy as _runpy
    _runpy.run_module("app.infra.runtime", run_name="__main__")
else:
    import sys as _sys
    from app.infra import runtime as _impl

    _sys.modules[__name__] = _impl
