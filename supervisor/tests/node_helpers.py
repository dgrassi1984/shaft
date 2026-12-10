"""Executable requirements for tests, including the shared Node timeout."""

import shutil
import unittest


def requires_tool(tool: str):
    return unittest.skipUnless(shutil.which(tool), f"{tool} is not installed")


NODE = shutil.which("node")
requires_node = requires_tool("node")

# Allow for process startup and scheduling delays on loaded machines.
NODE_TIMEOUT_S = 60
