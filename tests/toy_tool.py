"""The toy random-walk simulator as a simmgr tool, through SubprocessTool (named in sheets as ``toy_tool:tool``)."""

import sys
from pathlib import Path

from simmgr.subprocess_tool import SubprocessTool

TOY_COMMAND = [sys.executable, str(Path(__file__).with_name("toy_walk.py"))]
tool = SubprocessTool(TOY_COMMAND, name="toywalk", features=False)
