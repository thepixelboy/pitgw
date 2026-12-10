"""Declare the private Linux launcher for the Setuptools build backend."""

import platform
import sys
import sysconfig

from setuptools import Extension, setup

extensions = []
if sys.platform == "linux":
    if (
        platform.machine() not in {"x86_64", "aarch64"}
        or sys.implementation.name != "cpython"
        or sysconfig.get_config_var("Py_GIL_DISABLED")
    ):
        raise RuntimeError(
            "The Linux launcher requires standard CPython on x86_64 or aarch64"
        )
    extensions.append(
        Extension(
            "pitgw.supervision._launch",
            ["src/pitgw/supervision/_launch.c"],
            define_macros=[("Py_LIMITED_API", "0x030C0000")],
            extra_compile_args=[
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Wpedantic",
            ],
            py_limited_api=True,
        )
    )
setup(
    ext_modules=extensions,
    options={"bdist_wheel": {"py_limited_api": "cp312"}} if extensions else {},
)
