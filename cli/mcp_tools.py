"""
MCP stdio 工具 → LangChain tools 的适配层（CLI 分支自包含）。

与仓库原始入口 ``main.py`` 中的工具定义保持一致；独立放在 ``cli/`` 命名空间，
是为了让本分支不依赖任何其它分支/会话提供的装配代码。
"""
from __future__ import annotations

from langchain_core.tools import tool


async def create_mcp_tools(session) -> list:
    """把 MCP Server 的 15 个工具包装为 LangChain @tool。"""

    @tool
    async def mcp_list_dir(directory: str = ".") -> str:
        """List directory contents in the workspace."""
        res = await session.call_tool("list_dir", arguments={"directory": directory})
        return res.content[0].text

    @tool
    async def mcp_read_file(file_path: str, start_line: int = 1, end_line: int = None) -> str:
        """Read file content with optional line range."""
        args = {"file_path": file_path, "start_line": start_line}
        if end_line is not None:
            args["end_line"] = end_line
        res = await session.call_tool("read_file", arguments=args)
        return res.content[0].text

    @tool
    async def mcp_search_files(regex: str, file_pattern: str = "*.*") -> str:
        """Search for a regex pattern in project files."""
        res = await session.call_tool(
            "search_files", arguments={"regex": regex, "file_pattern": file_pattern}
        )
        return res.content[0].text

    @tool
    async def mcp_execute_bash(command: str) -> str:
        """Execute a shell command in the workspace."""
        res = await session.call_tool("execute_bash", arguments={"command": command})
        return res.content[0].text

    @tool
    async def mcp_write_file(file_path: str, content: str) -> str:
        """OVERWRITE-write a file. Use mcp_append_file to append instead."""
        res = await session.call_tool(
            "write_file", arguments={"file_path": file_path, "content": content}
        )
        return res.content[0].text

    @tool
    async def mcp_append_file(file_path: str, content: str) -> str:
        """APPEND content to a file. Creates the file if it does not exist."""
        res = await session.call_tool(
            "append_file",
            arguments={"file_path": file_path, "content": content, "add_newline": True},
        )
        return res.content[0].text

    @tool
    async def mcp_apply_patch(file_path: str, original: str, replacement: str) -> str:
        """Apply a targeted patch: replace exact text in a file."""
        res = await session.call_tool(
            "apply_patch",
            arguments={"file_path": file_path, "original": original, "replacement": replacement},
        )
        return res.content[0].text

    @tool
    async def mcp_delete_file(file_path: str) -> str:
        """Delete a file in the workspace."""
        res = await session.call_tool("delete_file", arguments={"file_path": file_path})
        return res.content[0].text

    @tool
    async def mcp_write_files(files: list[dict]) -> str:
        """Batch create/overwrite files. files=[{"file_path": "a.py", "content": "..."}]."""
        res = await session.call_tool("write_files", arguments={"files": files})
        return res.content[0].text

    @tool
    async def mcp_find_files(pattern: str = "*.*", directory: str = ".", max_depth: int = None) -> str:
        """Find files by glob pattern. Use this to discover project structure."""
        args = {"pattern": pattern, "directory": directory}
        if max_depth is not None:
            args["max_depth"] = max_depth
        res = await session.call_tool("find_files", arguments=args)
        return res.content[0].text

    @tool
    async def mcp_create_directory(path: str) -> str:
        """Create a directory (and parent dirs if needed)."""
        res = await session.call_tool("create_directory", arguments={"path": path})
        return res.content[0].text

    @tool
    async def mcp_move_file(source: str, destination: str) -> str:
        """Move or rename a file/directory within the workspace."""
        res = await session.call_tool(
            "move_file", arguments={"source": source, "destination": destination}
        )
        return res.content[0].text

    @tool
    async def mcp_move_files(sources: list[str], destination_dir: str) -> str:
        """Batch move multiple files into a target directory."""
        res = await session.call_tool(
            "move_files", arguments={"sources": sources, "destination_dir": destination_dir}
        )
        return res.content[0].text

    @tool
    async def mcp_git_status() -> str:
        """Show the working tree status (staged, unstaged, untracked changes)."""
        res = await session.call_tool("git_status", arguments={})
        return res.content[0].text

    @tool
    async def mcp_git_diff(file_path: str = "", staged: bool = False) -> str:
        """Show git diff for a file or all changes."""
        res = await session.call_tool(
            "git_diff", arguments={"file_path": file_path, "staged": staged}
        )
        return res.content[0].text

    return [
        mcp_list_dir, mcp_read_file, mcp_search_files, mcp_execute_bash,
        mcp_write_file, mcp_append_file, mcp_apply_patch, mcp_delete_file,
        mcp_write_files, mcp_find_files, mcp_create_directory, mcp_move_file,
        mcp_move_files, mcp_git_status, mcp_git_diff,
    ]


__all__ = ["create_mcp_tools"]
