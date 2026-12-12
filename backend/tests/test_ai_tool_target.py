"""What a local AI tool call touched (file, program, website, MCP server, sub-agent): local_usage.tool_target."""
import pytest

from grc.modules.ai_observability.local_usage import tool_target


@pytest.mark.parametrize("name,args,want", [
    ("Edit", {"file_path": "C:/x/a.py"}, {"file": "C:/x/a.py"}),
    ("Bash", {"command": "git status && npm i"}, {"command": "git"}),
    ("exec_command", {"cmd": "FOO=1 python x.py"}, {"command": "python"}),
    ("shell", '{"command": ["bash", "-lc", "curl -s https://x"]}', {"command": "curl"}),
    ("local_shell_call", {"command": ["powershell.exe", "-Command", "Get-ChildItem"]}, {"command": "Get-ChildItem"}),
    ("WebFetch", {"url": "https://user@docs.example.com/a?b"}, {"web": "docs.example.com"}),
    ("mcp__github__create_pr", {}, {"mcp": "github"}),
    ("Task", {"prompt": "look around"}, {"subagent": True}),
    ("apply_patch", "*** Begin Patch\n*** Update File: src/a.ts\n@@", {"file": "src/a.ts"}),
    ("Read", None, {}),
])
def test_tool_target(name, args, want):
    assert tool_target(name, args) == want
