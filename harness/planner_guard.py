"""
PlannerGuard / Architect Output Guard

职责：
1. 防止 Architect 对明显需要工具的请求直接 AWAITING USER INPUT。
2. 对简单明确的 delegation 生成确定性 tool_call。
3. 支持从 FileTracker 的目录缓存中解析“那个 tex 文件”这类指代。
4. 保护多行写入 delegation，不截断 mcp_write_file / patch / append 的 payload。
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional, List


@dataclass
class DelegationPlan:
    instruction: str
    tool_name: str
    args: Dict[str, Any]
    reason: str


class PlannerGuard:
    FILE_RE = re.compile(
        r"([A-Za-z0-9_\-./\\]+?\.(?:py|txt|md|json|yaml|yml|toml|ini|csv|js|ts|tsx|jsx|html|css|env|tex))",
        re.IGNORECASE,
    )

    DESTRUCTIVE_RE = re.compile(
        r"(删除|删掉|清空|delete|remove|rm\s+|wipe|clean)",
        re.IGNORECASE,
    )

    # ★★★ Web Search 自主触发检测 ★★★
    # 仅当用户任务涉及具体库/框架/API 时才强制先搜索
    SEARCH_TRIGGER_RE = re.compile(
        r"\b(flask|django|fastapi|sqlalchemy|pandas|numpy|scipy|matplotlib|"
        r"seaborn|sklearn|scikit|tensorflow|pytorch|keras|transformers|huggingface|"
        r"langchain|langgraph|chromadb|pinecone|weaviate|openai|anthropic|ollama|"
        r"react|vue|angular|svelte|next\.?js|nuxt|express|koa|hapi|"
        r"docker|kubernetes|k8s|terraform|ansible|pulumi|"
        r"redis|mongodb|postgresql|mysql|sqlite|elasticsearch|kafka|rabbitmq|"
        r"aws|azure|gcp|cloudflare|vercel|netlify|heroku|"
        r"tailwind|bootstrap|sass|less|webpack|vite|esbuild|"
        r"electron|tauri|flutter|react.native|expo|"
        r"pytest|jest|mocha|cypress|selenium|playwright|"
        r"grpc|graphql|rest.api|websocket|socket\.io|"
        r"celery|rabbitmq|redis|memcached|"
        r"jwt|oauth|openid|saml|ldap|"
        r"pydantic|marshmallow|cerberus|"
        r"polars|dask|ray|spark|hadoop|"
        r"opencv|pillow|ffmpeg|"
        r"nltk|spacy|gensim|textblob|"
        r"gitlab|jenkins|github.actions|circleci|travis|"
        r"prometheus|grafana|datadog|sentry|"
        r"airflow|prefect|dagster|luigi|"
        r"mcp|fastmcp|model.context.protocol"
        r")\b",
        re.IGNORECASE,
    )

    WORKSPACE_LIST_RE = re.compile(
        r"("
        r"当前工作目录|工作目录|workspace|目录下|项目里|有什么文件|有哪些文件|"
        r"list files|what files|show files|what'?s in|目录内容|文件列表"
        r")",
        re.IGNORECASE,
    )

    LIST_INTENT_RE = re.compile(
        r"(有什么|有哪些|列出|看看|看一下|告诉我|show|list|what|inspect|找不到)",
        re.IGNORECASE,
    )

    READ_INTENT_RE = re.compile(
        r"(读取|读一下|查看|打开|看看|read|show|inspect|cat)",
        re.IGNORECASE,
    )

    SEARCH_INTENT_RE = re.compile(
        r"(搜索|查找|grep|search|find)",
        re.IGNORECASE,
    )

    TEX_REF_RE = re.compile(
        r"(\.tex|tex文件|latex|LaTeX|那个tex|那个 tex)",
        re.IGNORECASE,
    )

    FIX_INTENT_RE = re.compile(
        r"(语法错误|错误|修复|修改|改一下|fix|syntax|compile|编译|找不到)",
        re.IGNORECASE,
    )

    WRITE_TOOL_RE = re.compile(
        r"(mcp_write_file|mcp_append_file|mcp_apply_patch)",
        re.IGNORECASE,
    )

    def __init__(self, tool_names: Optional[List[str]] = None, file_tracker=None):
        self.tool_names = set(tool_names or [])
        self.file_tracker = file_tracker

    # ─────────────────────────────────────────────
    # Architect 保护
    # ─────────────────────────────────────────────

    def plan_for_user_request(
        self,
        user_text: str,
        has_coder_report: bool = False,
    ) -> Optional[DelegationPlan]:
        """
        根据用户原始请求判断是否必须使用工具。
        只处理高置信度场景。
        """
        if not user_text or has_coder_report:
            return None

        text = user_text.strip()

        # 破坏性请求不自动 delegate，必须走 Architect 确认流程
        if self.DESTRUCTIVE_RE.search(text):
            return None

        # ★★★ 自主搜索触发：涉及不熟悉的库/框架/API，强制先搜索 ★★★
        if self.SEARCH_TRIGGER_RE.search(text) and self._tool_available("rag_search"):
            query = self._extract_search_query(text)
            return DelegationPlan(
                instruction=f'Use rag_search query="{query}" to research this task.',
                tool_name="rag_search",
                args={"query": query},
                reason="User task involves unfamiliar library/framework/API. Search first to avoid incorrect code.",
            )

        # 1. 当前工作目录 / workspace 有什么文件
        if self.WORKSPACE_LIST_RE.search(text) and self.LIST_INTENT_RE.search(text):
            if self._tool_available("mcp_list_dir"):
                return DelegationPlan(
                    instruction="Use mcp_list_dir to list the workspace root.",
                    tool_name="mcp_list_dir",
                    args={"directory": "."},
                    reason="User asks to inspect workspace files.",
                )

        # 2. “那个 tex 文件 / tex 文件有语法错误”这类指代
        if self.TEX_REF_RE.search(text) and self.FIX_INTENT_RE.search(text):
            tex_file = self._find_unique_file_by_ext(".tex")
            if tex_file and self._tool_available("mcp_read_file"):
                return DelegationPlan(
                    instruction=f'Use mcp_read_file to read "{tex_file}".',
                    tool_name="mcp_read_file",
                    args={"file_path": tex_file},
                    reason="User references the unique .tex file in workspace.",
                )

            # 不知道是哪一个 tex，就先列目录
            if self._tool_available("mcp_list_dir"):
                return DelegationPlan(
                    instruction="Use mcp_list_dir to list the workspace root and identify the .tex file.",
                    tool_name="mcp_list_dir",
                    args={"directory": "."},
                    reason="User references a .tex file but exact path is unknown.",
                )

        # 3. 读取明确文件
        file_path = self._extract_file_path(text)
        if file_path and self.READ_INTENT_RE.search(text):
            if self._tool_available("mcp_read_file"):
                return DelegationPlan(
                    instruction=f'Use mcp_read_file to read "{file_path}".',
                    tool_name="mcp_read_file",
                    args={"file_path": file_path},
                    reason="User asks to read a specific file.",
                )

        # 4. 搜索类请求不强猜 regex
        if self.SEARCH_INTENT_RE.search(text):
            return None

        return None

    def pre_delegate(
        self,
        user_text: str,
        has_coder_report: bool = False,
    ) -> Optional[str]:
        plan = self.plan_for_user_request(user_text, has_coder_report)
        return plan.instruction if plan else None

    def normalize_architect_output(
        self,
        user_text: str,
        content: str,
        has_coder_report: bool = False,
    ) -> str:
        """
        修正 Architect 违规输出。

        重点：
        - 如果已有 DELEGATE，保留 delegation。
        - 对 mcp_write_file / append / patch 的多行 payload 绝不截断。
        - 如果同时出现 AWAITING，只移除 AWAITING 之后的内容。
        """
        content = (content or "").strip()
        if not content:
            return content

        if "DELEGATE TO CODER:" in content:
            delegation = self._extract_delegation(content)
            if delegation:
                return f"DELEGATE TO CODER: {delegation}"

        forced = self.pre_delegate(user_text, has_coder_report)
        if forced and not has_coder_report:
            return f"DELEGATE TO CODER: {forced}"

        return content

    # ─────────────────────────────────────────────
    # Coder 快路径
    # ─────────────────────────────────────────────

        # ─────────────────────────────────────────────
    # Coder 保护：简单 delegation 直接转 tool_call
    # ─────────────────────────────────────────────

    # 匹配 "create/overwrite/write/update/append X.ext" 中的文件名
    _WRITE_TARGET_RE = re.compile(
        r"(?:create|overwrite|write(?:\s+to)?|update|append(?:\s+to)?|to)\s+"
        r"['\"`]?([A-Za-z0-9_\-./\\]+\.[a-zA-Z0-9]+)['\"`]?",
        re.IGNORECASE,
    )
    _FILE_PATH_KW_RE = re.compile(
        r"file_path\s*[=:]\s*['\"]([^'\"]+)['\"]",
        re.IGNORECASE,
    )

    def _extract_write_target(self, text: str) -> Optional[str]:
        """从 delegation 里抽取写入目标文件路径。"""
        m = self._FILE_PATH_KW_RE.search(text)
        if m:
            return m.group(1).strip().replace("\\", "/")
        m = self._WRITE_TARGET_RE.search(text)
        if m:
            path = m.group(1).strip().strip("\"'`")
            if path.startswith("./"):
                path = path[2:]
            return path.replace("\\", "/")
        return self._extract_file_path(text)

    def _extract_code_block(self, text: str) -> Optional[str]:
        """
        从 delegation 中抽取 ``` 包裹的代码块。
        用 first-open + last-close 的贪婪策略，正确处理 Markdown 内嵌代码块。
        """
        open_m = re.search(r"```[a-zA-Z0-9_+.\-]*[ \t]*\r?\n", text)
        if not open_m:
            # 也允许没有语言标记的 ```
            open_m = re.search(r"```[ \t]*\r?\n", text)
            if not open_m:
                return None
        start = open_m.end()
        end = text.rfind("```")
        if end <= start:
            return None
        return text[start:end].rstrip("\n").rstrip("\r")

    def parse_delegation_to_tool_call(self, delegation: str) -> Optional[Dict[str, Any]]:
        """
        把简单明确的 delegation 转成 LangChain AIMessage.tool_calls 格式。
        这可以绕过弱模型不稳定的 tool-calling 行为。
        """
        if not delegation:
            return None

        text = delegation.strip()
        low = text.lower()

        # ⛔ MULTI-TOOL GUARD: 如果 delegation 包含 2+ 个不同的 MCP 工具名，
        #    这是多阶段计划（如 Scaffold Phase 1-4），PlannerGuard 不能处理。
        #    必须返回 None 让 Coder LLM 按正确顺序执行所有阶段。
        #    否则 PlannerGuard 只会提取第一个匹配的工具（按搜索顺序是 mcp_list_dir）
        #    导致创建/写入被跳过、只执行验证 → "Directory not found" 死循环。
        mcp_tools = set(re.findall(r'mcp_\w+', text))
        if len(mcp_tools) >= 2:
            return None

        # mcp_list_dir
        if "mcp_list_dir" in low:
            directory = self._extract_kwarg(text, ["directory", "dir", "path"]) or "."
            return self._tool_call("mcp_list_dir", {"directory": directory})

        # mcp_find_files
        if "mcp_find_files" in low:
            pattern = self._extract_kwarg(text, ["pattern"]) or "*.*"
            directory = self._extract_kwarg(text, ["directory", "dir"]) or "."
            return self._tool_call("mcp_find_files", {"pattern": pattern, "directory": directory})

        # mcp_read_file
        if "mcp_read_file" in low:
            fp = (
                self._extract_kwarg(text, ["file_path", "path", "file"])
                or self._extract_file_path(text)
            )
            if fp:
                return self._tool_call("mcp_read_file", {"file_path": fp})

        # mcp_search_files
        if "mcp_search_files" in low:
            regex = self._extract_kwarg(text, ["regex", "query", "pattern"])
            file_pattern = self._extract_kwarg(text, ["file_pattern"]) or "*.*"
            if regex:
                return self._tool_call(
                    "mcp_search_files",
                    {"regex": regex, "file_pattern": file_pattern},
                )

        # rag_search — web search
        if "rag_search" in low:
            query = self._extract_kwarg(text, ["query", "q"])
            if not query:
                # Extract the text after "rag_search" as the query
                idx = low.find("rag_search")
                after = text[idx + len("rag_search"):].strip().lstrip(": ").strip("\"'")
                query = after[:200] if after else text[:200]
            return self._tool_call("rag_search", {"query": query})

        # memories_search / memories_read / memories_list
        if "memories_search" in low:
            query = self._extract_kwarg(text, ["query", "q"])
            if query:
                return self._tool_call("memories_search", {"query": query})
        if "memories_read" in low:
            path = self._extract_kwarg(text, ["path", "file"])
            if path:
                return self._tool_call("memories_read", {"path": path})
        if "memories_list" in low:
            path = self._extract_kwarg(text, ["path"]) or ""
            return self._tool_call("memories_list", {"path": path})

        # mcp_delete_file
        if "mcp_delete_file" in low:
            fp = (
                self._extract_kwarg(text, ["file_path", "path", "file"])
                or self._extract_file_path(text)
            )
            if fp:
                return self._tool_call("mcp_delete_file", {"file_path": fp})

        # mcp_move_file
        if "mcp_move_file" in low:
            source = self._extract_kwarg(text, ["source", "src", "from"])
            dest = self._extract_kwarg(text, ["destination", "dest", "dst", "to"])
            if source and dest:
                return self._tool_call("mcp_move_file", {"source": source, "destination": dest})

        # mcp_move_files (batch) — sources from list-like text
        if "mcp_move_files" in low:
            dest_dir = self._extract_kwarg(text, ["destination_dir", "dest_dir", "to", "directory"]) or "."
            # extract sources: all quoted strings that are NOT destination_dir value
            all_quoted = re.findall(r'"([^"]+)"|\'([^\']+)\'', text)
            all_quoted = [s[0] or s[1] for s in all_quoted if s[0] or s[1]]
            sources = [s for s in all_quoted if s != dest_dir and not s.endswith("/" + dest_dir) and dest_dir not in (s,)]
            if sources:
                return self._tool_call("mcp_move_files", {"sources": sources, "destination_dir": dest_dir})
            return None  # let Coder LLM handle fuzzy extraction

        # mcp_create_directory
        if "mcp_create_directory" in low:
            path = self._extract_kwarg(text, ["path", "directory", "dir"])
            if path:
                return self._tool_call("mcp_create_directory", {"path": path})

        # git tools (always delegate to Coder LLM — no deterministic path needed)
        # git_status and git_diff are simple enough to recognize by name
        if "mcp_git_status" in low:
            return self._tool_call("mcp_git_status", {})
        if "mcp_git_diff" in low:
            fp = self._extract_kwarg(text, ["file_path", "path", "file"]) or ""
            staged = "staged" in low
            return self._tool_call("mcp_git_diff", {"file_path": fp, "staged": staged})

        # mcp_write_file / mcp_append_file — extract file_path from delegation text
        if "mcp_write_file" in low or "mcp_append_file" in low:
            # ⛔ STRUCTURAL GUARD: 检测树形图/目录结构描述 — PlannerGuard 不能处理这类指令
            #   必须放行给 Coder LLM，否则会把目录树文本当成文件内容写入
            if _is_structural_instruction(text):
                return None

            tool = "mcp_write_file" if "mcp_write_file" in low else "mcp_append_file"
            fp = self._extract_write_target(text)
            content = self._extract_code_block(text)
            if fp and content is not None:
                return self._tool_call(tool, {"file_path": fp, "content": content})
            return None

        # mcp_write_files (batch) — multi-file write
        # 留给 Coder LLM 生成实际内容，确定性路径不写空文件
        if "mcp_write_files" in low:
            return None

        # ── 语义匹配：中文 delegation 不含工具名时，根据语义推断 ──
        # 只处理不需要内容的操作（创建目录）。文件写入必须有实际代码，
        # 让 Coder LLM 来生成内容，确定性路径不生成空文件。

        # "创建一个名为 X 的目录" / "创建 X 目录"
        dir_match = re.search(
            r'(?:创建|新建|mkdir|make\s+dir)(?:一个)?(?:名为|叫)?\s*[`"\']?'
            r'([A-Za-z0-9_\-./]+)'
            r'[`"\']?\s*(?:的?\s*)?(?:目录|文件夹|项目目录|project\s*directory)',
            text, re.I,
        )
        if dir_match and self._tool_available("mcp_create_directory"):
            path = dir_match.group(1)
            return self._tool_call("mcp_create_directory", {"path": path})

        return None

    # ─────────────────────────────────────────────
    # 内部工具
    # ─────────────────────────────────────────────

    def _tool_available(self, tool_name: str) -> bool:
        return not self.tool_names or tool_name in self.tool_names

    def _tool_call(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "name": name,
            "args": args,
            "id": f"harness_{uuid.uuid4().hex[:8]}",
        }

    def _extract_file_path(self, text: str) -> Optional[str]:
        m = self.FILE_RE.search(text)
        if not m:
            return None
        path = m.group(1).strip().strip("\"'")
        if path.startswith("./"):
            path = path[2:]
        return path.replace("\\", "/")

    def _extract_search_query(self, text: str) -> str:
        """从用户请求中提取一个好的搜索查询词。"""
        # 去除常见的口语前缀，保留核心技术关键词
        cleaned = re.sub(
            r"(帮我|帮我写|写一个|创建一个|做一个|开发|请|麻烦|可以|能不能|如何|怎么)",
            "", text, flags=re.IGNORECASE,
        )
        # 只取前 150 个字符作为搜索查询
        return cleaned.strip()[:150]

    def _extract_quoted_path(self, text: str) -> Optional[str]:
        m = re.search(r'["\']([^"\']+\.[A-Za-z0-9]+)["\']', text)
        if not m:
            return None
        path = m.group(1).strip()
        if path.startswith("./"):
            path = path[2:]
        return path.replace("\\", "/")

    def _extract_kwarg(self, text: str, names: List[str]) -> Optional[str]:
        for name in names:
            m = re.search(
                rf"{re.escape(name)}\s*=\s*['\"]([^'\"]+)['\"]",
                text,
                flags=re.IGNORECASE,
            )
            if m:
                return m.group(1).strip()

            m = re.search(
                rf"{re.escape(name)}\s*:\s*['\"]([^'\"]+)['\"]",
                text,
                flags=re.IGNORECASE,
            )
            if m:
                return m.group(1).strip()
        return None

    def _extract_delegation(self, content: str) -> str:
        if "DELEGATE TO CODER:" not in content:
            return ""

        raw = content.split("DELEGATE TO CODER:", 1)[-1]

        # 如果模型违反规则同时输出 AWAITING，则只删除 AWAITING 及其后续
        raw = raw.split("AWAITING USER INPUT")[0].strip()

        # 写入/patch 类 delegation 可能携带多行 payload，必须完整保留
        if self.WRITE_TOOL_RE.search(raw) or "```" in raw:
            return raw

        # ── 智能保留详细指令 ──
        # 之前的逻辑（lines[0]）会导致 Architect 的多行详细规格被截断：
        #   "Please update two files:\n1. **`x.py`**: do A\n2. **`y.py`**: do B"
        #   → 变成 "Please update two files:" (Coder 只能瞎猜)
        #
        # 新逻辑：检测到详细指令特征时完整保留（上限 2000 chars），
        #   只有真正单行的简短 delegation 才保持原样。
        lines = [l.strip() for l in raw.splitlines() if l.strip()]
        if len(lines) <= 1:
            return lines[0] if lines else raw

        has_detail = (
            bool(re.search(r'^\d+[\.\)、]\s', raw, re.MULTILINE)) or  # 1. 2. 3.
            bool(re.search(r'\*\*`[^`]+`\*\*', raw)) or                # **`file.py`**
            bool(re.search(r'`[^`]+\.[a-z]{1,6}`', raw)) or           # `file.ext`
            len(raw) > 300                                              # 长内容 → 有料
        )

        if has_detail:
            return raw[:2000]  # 保留完整指令，上限防膨胀

        # 短内容且无结构化标记 → 大概率是解释 → 只取首行
        return lines[0]

    def _known_files_from_dir_listings(self) -> List[str]:
        """
        从 FileTracker 的目录缓存中提取已知文件名。
        兼容你当前 FileTracker._dir_listings: dict[str, tuple[str, float]]
        """
        if not self.file_tracker:
            return []

        listings = getattr(self.file_tracker, "_dir_listings", {}) or {}
        files: List[str] = []

        for directory, entry in listings.items():
            try:
                content = entry[0] if isinstance(entry, tuple) else str(entry)
            except Exception:
                continue

            base = "" if directory in ("", ".") else directory.rstrip("/\\") + "/"

            for line in content.splitlines():
                line = line.strip()
                if line.startswith("[FILE] "):
                    name = line.replace("[FILE] ", "", 1).strip()
                    if name:
                        files.append((base + name).replace("\\", "/"))

        return files

    def _find_unique_file_by_ext(self, ext: str) -> Optional[str]:
        ext = ext.lower()
        matches = [
            f for f in self._known_files_from_dir_listings()
            if f.lower().endswith(ext)
        ]
        if len(matches) == 1:
            return matches[0]
        return None


# ── Module-level helper ──────────────────────────────────────────

# 树形图 / 目录结构描述字符
_TREE_CHARS_RE = re.compile(r"[├└│─┌┐┘└├┬┴┼╔╚║═]")


def _is_structural_instruction(text: str) -> bool:
    """
    检测 delegation 是否是一个「目录结构/项目脚手架」指令，
    而非对单个文件的内容写入指令。

    触发条件（任一满足即返回 True）：
    1. 包含树形图字符 (├──, └──, │ 等)
    2. 包含 structural 关键词 (directory structure, placeholder files 等)
    3. 包含 3+ 个不同路径前缀的文件名 (表明是多文件项目结构)
    """
    if _TREE_CHARS_RE.search(text):
        return True

    low = text.lower()
    structural_keywords = [
        "directory structure", "placeholder file", "empty file",
        "create the following", "project structure", "scaffold",
        "创建目录结构", "占位文件", "目录结构", "项目结构",
    ]
    if any(kw in low for kw in structural_keywords):
        return True

    # 检测 3+ 个文件路径，且它们有不同父目录 → 表明是多文件结构操作
    paths = re.findall(
        r"(?:knowbase-agent|frontend|backend|knowledge|data|src|tests?|docs?|scripts?|config|api|core|models?)"
        r"[/\\\\][A-Za-z0-9_./\\\\-]+\.[a-zA-Z0-9]+",
        text,
    )
    if len(paths) >= 3:
        # 用前两级路径 (e.g., "project/backend", "project/frontend") 判断不同父目录
        prefixes = set("/".join(p.split("/")[:2]) for p in paths)
        if len(prefixes) >= 2:
            return True

    return False